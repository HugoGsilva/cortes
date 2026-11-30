"""API mínima: sobe um vídeo, acompanha a fila, baixa os clipes."""

from __future__ import annotations

import base64
import hmac
import os
import re
import secrets
import shutil
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, Depends, FastAPI, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse

from app import youtube
from app.ingest import vod_url
from app.worker import Store, remove_job_files, run_forever

_ID = re.compile(r"^[a-f0-9]{32}$")
_SUFFIXES = {".mp4", ".mkv", ".mov", ".webm", ".m4v", ".ts"}

store: Store | None = None
data_dir = Path(os.environ.get("DATA_DIR", "/data"))


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    global store
    _require_token()
    _require_basic()
    data_dir.mkdir(parents=True, exist_ok=True)
    store = Store(data_dir / "cortes.db")
    threading.Thread(target=run_forever, args=(store, data_dir), daemon=True).start()
    yield


app = FastAPI(title="cortes", docs_url=None, redoc_url=None, lifespan=_lifespan)


def _require_token() -> str:
    token = os.environ.get("TOKEN", "")
    if len(token) < 16:
        raise RuntimeError("defina TOKEN com pelo menos 16 caracteres")
    return token


def _require_basic() -> None:
    user = os.environ.get("BASIC_USER", "")
    password = os.environ.get("BASIC_PASSWORD", "")
    if len(user) < 3 or len(password) < 16:
        raise RuntimeError("defina BASIC_USER e BASIC_PASSWORD")


def _same(supplied: str, expected: str) -> bool:
    if not expected or len(supplied) != len(expected):
        return False
    return hmac.compare_digest(supplied, expected)


def _basic_ok(authorization: str) -> bool:
    if not authorization.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(authorization[6:].strip(), validate=True).decode()
    except (ValueError, UnicodeDecodeError):
        return False
    user, sep, password = decoded.partition(":")
    if not sep:
        return False
    return _same(user, os.environ.get("BASIC_USER", "")) and _same(password, os.environ.get("BASIC_PASSWORD", ""))


def _auth(authorization: str | None = Header(default=None)) -> None:
    header = authorization or ""
    bearer = header.removeprefix("Bearer ").strip()
    if header.startswith("Bearer ") and _same(bearer, _require_token()):
        return
    if _basic_ok(header):
        return
    raise HTTPException(
        status_code=401,
        detail="acesso negado",
        headers={"WWW-Authenticate": 'Basic realm="cortes"'},
    )


def _job_or_404(job_id: str) -> dict:
    if store is None or not _ID.fullmatch(job_id):
        raise HTTPException(status_code=404, detail="job não encontrado")
    job = store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job não encontrado")
    return job


@app.get("/health")
def health() -> dict:
    return {"ok": True, "busy": bool(store and store.active_count())}


@app.get("/", response_class=HTMLResponse)
def index(_auth_ok: None = Depends(_auth)) -> str:
    return (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")


@app.get("/youtube/status")
def youtube_status(_auth_ok: None = Depends(_auth)) -> dict:
    return youtube.status(data_dir)


@app.get("/youtube/connect")
def youtube_connect(_auth_ok: None = Depends(_auth)) -> dict:
    try:
        return {"url": youtube.connect_url(data_dir, secrets.token_urlsafe(24))}
    except RuntimeError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get("/youtube/callback", response_class=HTMLResponse)
def youtube_callback(code: str = "", state: str = "", error: str = "") -> str:
    if error or not code:
        return "<p>YouTube não autorizou. Volte ao Cortes e conecte de novo.</p>"
    try:
        channel = youtube.finish_connect(data_dir, code, state)
    except RuntimeError as failure:
        return f"<p>{failure}</p>"
    return f"<p>YouTube conectado: {channel}. Pode fechar esta aba e postar o clipe.</p>"


@app.get("/youtube/branding")
def youtube_branding(_auth_ok: None = Depends(_auth)) -> dict:
    try:
        return youtube.channel_profile(data_dir)
    except RuntimeError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post("/youtube/branding")
def youtube_branding_update(payload: dict = Body(...), _auth_ok: None = Depends(_auth)) -> dict:
    try:
        return youtube.update_channel(
            data_dir,
            description=str(payload.get("description") or ""),
            keywords=str(payload.get("keywords") or ""),
            country=str(payload.get("country") or "BR"),
            language=str(payload.get("language") or "pt"),
        )
    except RuntimeError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post("/youtube/banner")
async def youtube_banner(file: UploadFile, _auth_ok: None = Depends(_auth)) -> dict:
    image = await file.read()
    mime = file.content_type or "image/jpeg"
    try:
        return youtube.set_banner(data_dir, image, mime)
    except RuntimeError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.delete("/youtube/videos/{video_id}")
def youtube_delete(video_id: str, _auth_ok: None = Depends(_auth)) -> dict:
    try:
        youtube.remove(data_dir, video_id)
    except RuntimeError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"deleted": video_id}


@app.post("/jobs/{job_id}/clips/{index}/youtube")
def youtube_post(job_id: str, index: int, _auth_ok: None = Depends(_auth)) -> dict:
    video = _clip_path(job_id, index, ".mp4")
    srt_path = video.with_suffix(".srt")
    script = srt_path.read_text(encoding="utf-8") if srt_path.is_file() else ""
    spoken = "\n".join(youtube.caption_lines(script))
    title = youtube.caption_title(script)
    try:
        return youtube.publish(data_dir, video, title, spoken)
    except RuntimeError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get("/jobs")
def list_jobs(_auth_ok: None = Depends(_auth)) -> dict:
    assert store is not None
    return {"jobs": store.list_jobs()}


@app.post("/jobs/url", status_code=202)
def create_url_job(payload: dict = Body(...), _auth_ok: None = Depends(_auth)) -> dict:
    assert store is not None
    if store.active_count() >= 1:
        raise HTTPException(status_code=429, detail="já tem um vídeo na fila; espere este terminar")
    try:
        url = vod_url(str(payload.get("url") or ""))
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    job_id = uuid.uuid4().hex
    folder = data_dir / "jobs" / job_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "source.url").write_text(url, encoding="utf-8")
    store.insert(job_id, url)
    return {"id": job_id}


@app.post("/jobs", status_code=202)
async def create_job(file: UploadFile, _auth_ok: None = Depends(_auth)) -> dict:
    assert store is not None
    if store.active_count() >= 1:
        raise HTTPException(status_code=429, detail="já tem um vídeo na fila; espere este terminar")
    job_id = uuid.uuid4().hex
    folder = data_dir / "jobs" / job_id
    folder.mkdir(parents=True, exist_ok=True)
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in _SUFFIXES:
        suffix = ".mp4"
    dest = folder / f"source{suffix}"
    limit = int(os.environ.get("MAX_UPLOAD_MB", "1500")) * 1024 * 1024
    size = 0
    try:
        with dest.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(status_code=413, detail="arquivo passa do limite")
                out.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="arquivo vazio")
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    store.insert(job_id, Path(file.filename or dest.name).name)
    return {"id": job_id}


@app.get("/jobs/{job_id}")
def get_job(job_id: str, _auth_ok: None = Depends(_auth)) -> dict:
    return _job_or_404(job_id)


@app.delete("/jobs/{job_id}")
def delete_job(job_id: str, _auth_ok: None = Depends(_auth)) -> dict:
    job = _job_or_404(job_id)
    if job["status"] in {"queued", "running"}:
        raise HTTPException(status_code=409, detail="esse vídeo ainda está na fila")
    assert store is not None
    remove_job_files(data_dir, job_id)
    store.delete(job_id)
    return {"ok": True}


@app.get("/jobs/{job_id}/clips/{index}/video")
def clip_video(job_id: str, index: int, _auth_ok: None = Depends(_auth)) -> FileResponse:
    path = _clip_path(job_id, index, ".mp4")
    return FileResponse(path, media_type="video/mp4", filename=f"{index:03}.mp4")


@app.get("/jobs/{job_id}/clips/{index}/srt")
def clip_srt(job_id: str, index: int, _auth_ok: None = Depends(_auth)) -> FileResponse:
    path = _clip_path(job_id, index, ".srt")
    return FileResponse(path, media_type="application/x-subrip", filename=f"{index:03}.srt")


def _clip_path(job_id: str, index: int, suffix: str) -> Path:
    _job_or_404(job_id)
    if index < 0 or index > 999:
        raise HTTPException(status_code=404, detail="clipe não encontrado")
    path = data_dir / "jobs" / job_id / "clips" / f"{index:03}{suffix}"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="clipe não encontrado")
    return path
