"""Publica um clipe já pronto no YouTube. O refresh token fica só no disco do servidor."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPES = "https://www.googleapis.com/auth/youtube.force-ssl"
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def configured() -> bool:
    return bool(os.environ.get("YOUTUBE_CLIENT_ID") and os.environ.get("YOUTUBE_CLIENT_SECRET"))


def redirect_uri() -> str:
    return os.environ.get(
        "YOUTUBE_REDIRECT_URI",
        "https://cortes.hugogsilva.dev/youtube/callback",
    )


def _account_path(data_dir: Path) -> Path:
    return data_dir / "youtube.json"


def _state_path(data_dir: Path) -> Path:
    return data_dir / "youtube-state"


def status(data_dir: Path) -> dict:
    account = _read_json(_account_path(data_dir))
    return {
        "configured": configured(),
        "connected": bool(account.get("refresh_token")),
        "channel": account.get("channel") or "",
    }


def connect_url(data_dir: Path, state: str) -> str:
    if not configured():
        raise RuntimeError("YouTube não está configurado no servidor")
    _state_path(data_dir).write_text(state, encoding="utf-8")
    return AUTH_URL + "?" + urllib.parse.urlencode(
        {
            "client_id": os.environ["YOUTUBE_CLIENT_ID"],
            "redirect_uri": redirect_uri(),
            "response_type": "code",
            "scope": SCOPES,
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
        }
    )


def finish_connect(data_dir: Path, code: str, state: str) -> str:
    saved = _state_path(data_dir).read_text(encoding="utf-8") if _state_path(data_dir).is_file() else ""
    _state_path(data_dir).unlink(missing_ok=True)
    if not saved or saved != state:
        raise RuntimeError("autorização expirada, conecte de novo")
    token = _form(
        TOKEN_URL,
        {
            "code": code,
            "client_id": os.environ["YOUTUBE_CLIENT_ID"],
            "client_secret": os.environ["YOUTUBE_CLIENT_SECRET"],
            "redirect_uri": redirect_uri(),
            "grant_type": "authorization_code",
        },
    )
    channel = _channel_name(token["access_token"])
    _account_path(data_dir).write_text(
        json.dumps(
            {
                "refresh_token": token.get("refresh_token") or "",
                "access_token": token["access_token"],
                "expires_at": time.time() + int(token.get("expires_in") or 3600) - 60,
                "channel": channel,
            }
        ),
        encoding="utf-8",
    )
    return channel


def channel_profile(data_dir: Path) -> dict:
    item = _mine(data_dir)
    branding = item.get("brandingSettings") or {}
    channel = branding.get("channel") or {}
    image = branding.get("image") or {}
    snippet = item.get("snippet") or {}
    return {
        "id": item.get("id") or "",
        "title": snippet.get("title") or "",
        "description": channel.get("description") or "",
        "keywords": channel.get("keywords") or "",
        "country": channel.get("country") or "",
        "defaultLanguage": channel.get("defaultLanguage") or "",
        "banner": bool(image.get("bannerExternalUrl")),
        "madeForKids": (item.get("status") or {}).get("madeForKids"),
    }


def update_channel(
    data_dir: Path,
    *,
    description: str,
    keywords: str,
    country: str,
    language: str,
) -> dict:
    item = _mine(data_dir)
    branding = item.get("brandingSettings") or {}
    current = branding.get("channel") or {}
    channel = {
        key: current[key]
        for key in _CHANNEL_FIELDS
        if current.get(key) not in (None, "")
    }
    channel["description"] = description.strip()[:1000]
    channel["keywords"] = keywords.strip()[:500]
    channel["country"] = country.strip()
    channel["defaultLanguage"] = language.strip()
    body: dict = {"id": item["id"], "brandingSettings": {"channel": channel}}
    banner = (branding.get("image") or {}).get("bannerExternalUrl")
    if banner:
        body["brandingSettings"]["image"] = {"bannerExternalUrl": banner}
    _request(
        "https://www.googleapis.com/youtube/v3/channels?part=brandingSettings",
        _access_token(data_dir),
        method="PUT",
        payload=body,
    )
    _request(
        "https://www.googleapis.com/youtube/v3/channels?part=status",
        _access_token(data_dir),
        method="PUT",
        payload={"id": item["id"], "status": {"selfDeclaredMadeForKids": False}},
    )
    return channel_profile(data_dir)


def set_banner(data_dir: Path, image: bytes, mime: str) -> dict:
    if mime not in {"image/jpeg", "image/png"}:
        raise RuntimeError("o banner precisa ser JPEG ou PNG")
    if not image or len(image) > 6_000_000:
        raise RuntimeError("o banner passa de 6 MB")
    uploaded = _upload_banner(_access_token(data_dir), image, mime)
    url = uploaded.get("url")
    if not url:
        raise RuntimeError("YouTube não devolveu a URL do banner")
    item = _mine(data_dir)
    branding = item.get("brandingSettings") or {}
    current = branding.get("channel") or {}
    channel = {
        key: current[key]
        for key in _CHANNEL_FIELDS
        if current.get(key) not in (None, "")
    }
    _request(
        "https://www.googleapis.com/youtube/v3/channels?part=brandingSettings",
        _access_token(data_dir),
        method="PUT",
        payload={
            "id": item["id"],
            "brandingSettings": {
                "channel": channel,
                "image": {"bannerExternalUrl": url},
            },
        },
    )
    return channel_profile(data_dir)


_CHANNEL_FIELDS = (
    "country",
    "description",
    "defaultLanguage",
    "keywords",
    "trackingAnalyticsAccountId",
    "unsubscribedTrailer",
)


def remove(data_dir: Path, video_id: str) -> None:
    if not _VIDEO_ID.fullmatch(video_id):
        raise RuntimeError("id de vídeo inválido")
    access = _access_token(data_dir)
    request = urllib.request.Request(
        "https://www.googleapis.com/youtube/v3/videos?id=" + urllib.parse.quote(video_id),
        method="DELETE",
        headers={"Authorization": f"Bearer {access}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            response.read()
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return
        raise RuntimeError(_google_error(error)) from error


def publish(data_dir: Path, video: Path, title: str, description: str, *, privacy: str = "unlisted") -> dict:
    if privacy not in {"public", "unlisted", "private"}:
        raise RuntimeError("visibilidade inválida")
    access = _access_token(data_dir)
    body = json.dumps(
        {
            "snippet": {
                "title": title[:100],
                "description": description[:4900],
                "categoryId": "22",
            },
            "status": {
                "privacyStatus": privacy,
                "selfDeclaredMadeForKids": False,
            },
        }
    ).encode()
    start = urllib.request.Request(
        "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status&notifySubscribers=false",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {access}",
            "Content-Type": "application/json; charset=utf-8",
            "X-Upload-Content-Length": str(video.stat().st_size),
            "X-Upload-Content-Type": "video/mp4",
        },
    )
    try:
        with urllib.request.urlopen(start, timeout=60) as response:
            location = response.headers.get("Location")
    except urllib.error.HTTPError as error:
        raise RuntimeError(_google_error(error)) from error
    if not location:
        raise RuntimeError("YouTube não devolveu a URL de upload")
    upload = urllib.request.Request(
        location,
        data=video.read_bytes(),
        method="PUT",
        headers={"Authorization": f"Bearer {access}", "Content-Type": "video/mp4"},
    )
    try:
        with urllib.request.urlopen(upload, timeout=180) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(_google_error(error)) from error
    video_id = payload["id"]
    return {"id": video_id, "url": f"https://www.youtube.com/shorts/{video_id}"}


def caption_lines(srt: str) -> list[str]:
    lines = []
    for line in srt.splitlines():
        if "-->" in line:
            continue
        text = line.strip().replace("<", "").replace(">", "")
        if text and not text.isdigit():
            lines.append(text)
    return lines


def caption_title(srt: str) -> str:
    lines = caption_lines(srt)
    return lines[0][:100] if lines else "Cortes"


def _access_token(data_dir: Path) -> str:
    account = _read_json(_account_path(data_dir))
    if not account.get("refresh_token"):
        raise RuntimeError("YouTube não está conectado")
    if account.get("access_token") and float(account.get("expires_at") or 0) > time.time():
        return account["access_token"]
    token = _form(
        TOKEN_URL,
        {
            "client_id": os.environ["YOUTUBE_CLIENT_ID"],
            "client_secret": os.environ["YOUTUBE_CLIENT_SECRET"],
            "refresh_token": account["refresh_token"],
            "grant_type": "refresh_token",
        },
    )
    account["access_token"] = token["access_token"]
    account["expires_at"] = time.time() + int(token.get("expires_in") or 3600) - 60
    _account_path(data_dir).write_text(json.dumps(account), encoding="utf-8")
    return account["access_token"]


def _mine(data_dir: Path) -> dict:
    payload = _request(
        "https://www.googleapis.com/youtube/v3/channels?part=snippet,brandingSettings,status&mine=true",
        _access_token(data_dir),
    )
    items = payload.get("items") or []
    if not items:
        raise RuntimeError("essa conta Google não tem canal do YouTube")
    return items[0]


def _upload_banner(access: str, image: bytes, mime: str) -> dict:
    boundary = "cortesBanner"
    body = b"".join(
        [
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode(),
            b"{}\r\n",
            f"--{boundary}\r\nContent-Type: {mime}\r\n\r\n".encode(),
            image,
            f"\r\n--{boundary}--\r\n".encode(),
        ]
    )
    request = urllib.request.Request(
        "https://www.googleapis.com/upload/youtube/v3/channelBanners/insert?uploadType=multipart",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {access}",
            "Content-Type": f"multipart/related; boundary={boundary}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(_google_error(error)) from error


def _request(url: str, access: str, *, method: str = "GET", payload: dict | None = None, timeout: int = 30) -> dict:
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Authorization": f"Bearer {access}"}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        raise RuntimeError(_google_error(error)) from error
    if not raw:
        return {}
    return json.loads(raw)


def _channel_name(access_token: str) -> str:
    url = "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {access_token}"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(_google_error(error)) from error
    items = payload.get("items") or []
    if not items:
        raise RuntimeError("essa conta Google não tem canal do YouTube")
    return items[0]["snippet"]["title"]


def _form(url: str, fields: dict) -> dict:
    data = urllib.parse.urlencode(fields).encode()
    request = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(_google_error(error)) from error


def _google_error(error: urllib.error.HTTPError) -> str:
    raw = error.read().decode("utf-8", "replace")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return f"YouTube recusou ({error.code})"
    detail = payload.get("error_description") or payload.get("error")
    if isinstance(detail, dict):
        detail = detail.get("message") or detail.get("status")
    return f"YouTube recusou: {detail or error.code}"


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))
