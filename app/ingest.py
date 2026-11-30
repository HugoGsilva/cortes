"""Baixa um VOD já encerrado. O link só entra quando alguém cola na fila."""

from __future__ import annotations

import subprocess
from pathlib import Path
from urllib.parse import urlparse

_HOSTS = {
    "twitch.tv",
    "www.twitch.tv",
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
    "kick.com",
    "www.kick.com",
}


def vod_url(value: str) -> str:
    text = (value or "").strip()
    if not text or len(text) > 400 or any(char.isspace() for char in text):
        raise ValueError("link inválido")
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or parsed.username or parsed.password or host not in _HOSTS:
        raise ValueError("use um link https de VOD do Twitch, YouTube ou Kick")
    if parsed.path in {"", "/"}:
        raise ValueError("esse link não aponta para um VOD")
    return text


def download_vod(url: str, dest: Path, max_mb: int) -> None:
    checked = vod_url(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            [
                "yt-dlp",
                "--no-playlist",
                "--no-progress",
                "--no-warnings",
                "--match-filters",
                "!is_live",
                "--max-filesize",
                f"{max_mb}M",
                "-f",
                "bv*[height<=720]+ba/b[height<=720]/b",
                "--merge-output-format",
                "mp4",
                "-o",
                str(dest.parent / f"{dest.stem}.%(ext)s"),
                checked,
            ],
            capture_output=True,
            text=True,
            timeout=3600,
        )
    except subprocess.TimeoutExpired as error:
        _cleanup_download(dest)
        raise RuntimeError("o download do VOD passou de 1 hora") from error
    produced = dest if dest.is_file() and dest.stat().st_size > 0 else None
    if produced is None:
        matches = [
            path
            for path in dest.parent.glob(f"{dest.stem}.*")
            if path.is_file() and path.suffix.lower() == ".mp4" and path.stat().st_size > 0
        ]
        if len(matches) == 1:
            matches[0].replace(dest)
            produced = dest
    if proc.returncode != 0 or produced is None:
        _cleanup_download(dest)
        raise RuntimeError(_download_error(proc.stderr))


def _cleanup_download(dest: Path) -> None:
    dest.unlink(missing_ok=True)
    for path in dest.parent.glob(f"{dest.stem}.*"):
        if path.is_file():
            path.unlink(missing_ok=True)


def _download_error(stderr: str) -> str:
    text = (stderr or "").lower()
    if "does not pass filter" in text or "is_live" in text:
        return "esse link é uma live. manda o VOD já encerrado"
    if "max-filesize" in text or "larger than max" in text:
        return "o VOD passa do limite de tamanho"
    lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    detail = lines[-1][:180] if lines else "sem detalhe"
    return f"não consegui baixar esse VOD: {detail}"
