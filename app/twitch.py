"""Lista os clipes mais vistos do dia de um canal da Twitch. Sem chave: yt-dlp lê a página pública."""

from __future__ import annotations

import json
import re
import subprocess
from urllib.parse import urlparse

_LOGIN = re.compile(r"^[a-z0-9_]{3,25}$")
MIN_SECONDS = 10.0
MAX_SECONDS = 60.0


def channel_name(value: str) -> str:
    """Aceita `nome`, `@nome` ou um link `twitch.tv/nome` e devolve o login em minúsculas."""
    text = (value or "").strip()
    if "twitch.tv" in text:
        if "://" not in text:
            text = "https://" + text
        parts = [part for part in urlparse(text).path.split("/") if part]
        text = parts[0] if parts else ""
    name = text.lstrip("@").lower()
    if not _LOGIN.fullmatch(name):
        raise ValueError("nome de canal da Twitch inválido")
    return name


def top_clips(name: str, limit: int = 20) -> list[dict]:
    """Clipes das últimas 24h, do mais visto para o menos visto."""
    login = channel_name(name)
    try:
        proc = subprocess.run(
            [
                "yt-dlp",
                "--flat-playlist",
                "--no-warnings",
                "-J",
                "--playlist-end",
                str(limit),
                f"https://www.twitch.tv/{login}/clips?filter=clips&range=24hr",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("a Twitch demorou demais para listar os clipes") from error
    except OSError as error:
        raise RuntimeError(f"yt-dlp não rodou: {error}") from error
    if proc.returncode != 0:
        lines = [line.strip() for line in (proc.stderr or "").splitlines() if line.strip()]
        raise RuntimeError(f"não consegui listar os clipes: {lines[-1][:160] if lines else 'sem detalhe'}")
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as error:
        raise RuntimeError("a Twitch devolveu uma lista ilegível") from error
    return parse_clips(payload)


def parse_clips(payload: dict) -> list[dict]:
    clips = []
    for entry in payload.get("entries") or []:
        url = str(entry.get("url") or "")
        clip_id = str(entry.get("id") or "")
        if not clip_id or "/clip/" not in url:
            continue
        clips.append(
            {
                "id": clip_id,
                "url": url,
                "title": " ".join(str(entry.get("title") or "").split()),
                "views": int(entry.get("view_count") or 0),
                "duration": float(entry.get("duration") or 0),
                "created": float(entry.get("timestamp") or 0),
            }
        )
    clips.sort(key=lambda clip: clip["views"], reverse=True)
    return clips


def pick(clips: list[dict], *, seen: set[str], room: int, min_views: int) -> list[dict]:
    """Os mais vistos que ainda não entraram, dentro do limite diário do canal."""
    if room <= 0:
        return []
    chosen = []
    for clip in clips:
        if clip["id"] in seen or clip["views"] < min_views:
            continue
        if not MIN_SECONDS <= clip["duration"] <= MAX_SECONDS:
            continue
        chosen.append(clip)
        if len(chosen) >= room:
            break
    return chosen
