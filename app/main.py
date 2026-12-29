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

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from app import achados as achados_mod
from app import fila_vps, scheduler, twitch, youtube
from app.ingest import vod_url
from app.store import Store
from app.worker import remove_job_files, run_forever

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
    threading.Thread(target=scheduler.run_forever, args=(store, data_dir), daemon=True).start()
    threading.Thread(target=fila_vps.run_forever, args=(data_dir,), daemon=True).start()
    threading.Thread(target=fila_vps.run_envios, args=(data_dir,), daemon=True).start()
    threading.Thread(target=fila_vps.run_buffer, args=(data_dir,), daemon=True).start()
    yield


app = FastAPI(title="cortes", docs_url=None, redoc_url=None, lifespan=_lifespan)

_ROTAS_ACHADOS = ("/achados/img/", "/ir/", "/achados/v")


@app.middleware("http")
async def _dominio_achados(request: Request, call_next):
    """No domínio público dos achados só existem a página (na raiz), as fotos e os redirecionamentos."""
    host = request.headers.get("host", "").split(":")[0].lower()
    if host not in achados_mod.HOSTS:
        return await call_next(request)
    caminho = request.url.path
    if caminho in ("/", "/achados"):
        return HTMLResponse(_pagina_achados(request))
    if caminho.startswith(_ROTAS_ACHADOS):
        return await call_next(request)
    return PlainTextResponse("não encontrado", status_code=404)


def _registrar_achado(request: Request, tipo: str, n: int | None = None, **extra) -> None:
    h = request.headers
    achados_mod.registrar(data_dir, tipo, h.get("user-agent", ""), n, requested_with=h.get("x-requested-with", ""),
                          origem=request.query_params.get("o", ""), **extra)


def _pagina_achados(request: Request) -> str:
    _registrar_achado(request, "visita", referer=request.headers.get("referer", ""))
    return achados_mod.pagina(achados_mod.carregar())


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


@app.get("/achados", response_class=HTMLResponse)
def achados(request: Request) -> str:
    """Pública: é o link do perfil do canal da Luzinha."""
    return _pagina_achados(request)


@app.get("/ir/{n}")
def achados_ir(n: int, request: Request) -> RedirectResponse:
    """Botão da página: conta o clique e manda para o link de afiliado."""
    link = achados_mod.destino(n)
    if link is None:
        raise HTTPException(status_code=404, detail="achado não encontrado")
    _registrar_achado(request, "clique", n, sessao=request.query_params.get("s", ""))
    return RedirectResponse(link, status_code=302, headers={"Cache-Control": "no-store"})


@app.api_route("/achados/v", methods=["GET", "POST"], status_code=204)
def achados_aviso(request: Request, e: str = "", n: int | None = None) -> Response:
    """Beacon do JS da página: 'pessoa' ao abrir (navegador de verdade) e 'busca' ao tocar numa placa #N."""
    if e in ("pessoa", "busca"):
        _registrar_achado(request, e, n if e == "busca" and n is not None and 0 < n < 1000 else None,
                          sessao=request.query_params.get("s", ""), referer=request.query_params.get("r", ""))
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@app.get("/achados/stats", response_class=PlainTextResponse)
def achados_stats(dias: int = 7, _auth_ok: None = Depends(_auth)) -> str:
    return achados_mod.resumo(data_dir, dias)


@app.get("/achados/img/{nome}")
def achados_img(nome: str) -> FileResponse:
    caminho = achados_mod.imagem(nome)
    if caminho is None:
        raise HTTPException(status_code=404, detail="não encontrado")
    return FileResponse(caminho, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})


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
    job = _job_or_404(job_id)
    if job.get("auto") and index == 0:
        return _post_now(job)
    video = _clip_path(job_id, index, ".mp4")
    srt_path = video.with_suffix(".srt")
    script = srt_path.read_text(encoding="utf-8") if srt_path.is_file() else ""
    spoken = "\n".join(youtube.caption_lines(script))
    title = youtube.caption_title(script)
    try:
        return youtube.publish(data_dir, video, title, spoken)
    except RuntimeError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _post_now(job: dict) -> dict:
    assert store is not None
    if job["status"] != "done":
        raise HTTPException(status_code=409, detail="esse clipe ainda não ficou pronto")
    try:
        return scheduler.post_job(store, data_dir, job)
    except RuntimeError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _auto_job(job_id: str) -> dict:
    job = _job_or_404(job_id)
    if not job.get("auto"):
        raise HTTPException(status_code=400, detail="só clipes automáticos entram na agenda")
    return job


@app.post("/jobs/{job_id}/post-now")
def post_now(job_id: str, _auth_ok: None = Depends(_auth)) -> dict:
    return _post_now(_auto_job(job_id))


@app.post("/jobs/{job_id}/skip")
def skip_post(job_id: str, _auth_ok: None = Depends(_auth)) -> dict:
    assert store is not None
    _auto_job(job_id)
    store.set_post(job_id, "skipped", error="tirado da agenda")
    return {"ok": True}


@app.post("/jobs/{job_id}/requeue")
def requeue_post(job_id: str, _auth_ok: None = Depends(_auth)) -> dict:
    assert store is not None
    job = _auto_job(job_id)
    if job.get("post_status") == "posted":
        raise HTTPException(status_code=409, detail="esse clipe já foi postado")
    store.set_post(job_id, "pending")
    return {"ok": True}


@app.get("/schedule")
def get_schedule(_auth_ok: None = Depends(_auth)) -> dict:
    assert store is not None
    return scheduler.schedule(store, data_dir)


@app.post("/schedule")
def set_schedule(payload: dict = Body(...), _auth_ok: None = Depends(_auth)) -> dict:
    assert store is not None
    store.set_setting("posting_paused", "1" if payload.get("paused") else "0")
    return scheduler.schedule(store, data_dir)


def _limits(payload: dict, current: dict | None = None) -> tuple[int, int]:
    base = current or {"per_day": 3, "min_views": 50}
    try:
        per_day = int(payload.get("per_day", base["per_day"]))
        min_views = int(payload.get("min_views", base["min_views"]))
    except (TypeError, ValueError) as error:
        raise HTTPException(status_code=400, detail="use números inteiros") from error
    if not 0 <= per_day <= 20:
        raise HTTPException(status_code=400, detail="clipes por dia vai de 0 a 20")
    if not 0 <= min_views <= 10_000_000:
        raise HTTPException(status_code=400, detail="mínimo de views inválido")
    return per_day, min_views


def _channel_or_404(name: str) -> dict:
    assert store is not None
    try:
        login = twitch.channel_name(name)
    except ValueError as error:
        raise HTTPException(status_code=404, detail="canal não encontrado") from error
    channel = store.get_channel(login)
    if channel is None:
        raise HTTPException(status_code=404, detail="canal não encontrado")
    return channel


@app.get("/channels")
def list_channels(_auth_ok: None = Depends(_auth)) -> dict:
    assert store is not None
    return {"channels": store.list_channels()}


@app.post("/channels", status_code=201)
def add_channel(payload: dict = Body(...), _auth_ok: None = Depends(_auth)) -> dict:
    assert store is not None
    try:
        name = twitch.channel_name(str(payload.get("name") or ""))
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    per_day, min_views = _limits(payload)
    if not store.add_channel(name, per_day, min_views):
        raise HTTPException(status_code=409, detail="esse canal já está vinculado")
    return store.get_channel(name) or {}


@app.patch("/channels/{name}")
def update_channel(name: str, payload: dict = Body(...), _auth_ok: None = Depends(_auth)) -> dict:
    assert store is not None
    channel = _channel_or_404(name)
    per_day, min_views = _limits(payload, channel)
    enabled = bool(payload.get("enabled", channel["enabled"]))
    store.update_channel(channel["name"], enabled=enabled, per_day=per_day, min_views=min_views)
    return store.get_channel(channel["name"]) or {}


@app.delete("/channels/{name}")
def delete_channel(name: str, _auth_ok: None = Depends(_auth)) -> dict:
    assert store is not None
    channel = _channel_or_404(name)
    store.delete_channel(channel["name"])
    return {"ok": True}


@app.post("/channels/{name}/check")
def check_channel(name: str, _auth_ok: None = Depends(_auth)) -> dict:
    assert store is not None
    channel = _channel_or_404(name)
    found = scheduler.check_channel(store, data_dir, channel["name"])
    return {"found": found, "channel": store.get_channel(channel["name"])}


@app.get("/jobs")
def list_jobs(_auth_ok: None = Depends(_auth)) -> dict:
    assert store is not None
    return {"jobs": store.list_jobs()}


@app.post("/jobs/url", status_code=202)
def create_url_job(payload: dict = Body(...), _auth_ok: None = Depends(_auth)) -> dict:
    assert store is not None
    if store.active_count(manual_only=True) >= 1:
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
    if store.active_count(manual_only=True) >= 1:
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


# ---------- fila das campanhas (antes rodava no PC) ----------

@app.get("/fila/estado")
def fila_estado(_auth_ok: None = Depends(_auth)) -> dict:
    from datetime import datetime
    return {
        "ativa": fila_vps.ativa(data_dir),
        "proxima_rodada": fila_vps.proxima_rodada(datetime.now(fila_vps.FUSO)).isoformat(),
        "planos": fila_vps.planos(),
        "args": fila_vps.ARGS,
        "envio_campanha": {k: v for k, v in fila_vps._ler_json(fila_vps.pasta(data_dir) / "cr_estado.json", {}).items()
                           if k != "cookie"} or "sem cookie",
    }


@app.post("/fila/ativa")
def fila_ativa(payload: dict = Body(...), _auth_ok: None = Depends(_auth)) -> dict:
    fila_vps.definir_ativa(data_dir, bool(payload.get("ativa")))
    return {"ativa": fila_vps.ativa(data_dir)}


@app.get("/fila/lista")
def fila_lista(_auth_ok: None = Depends(_auth)) -> dict:
    return fila_vps.lista(data_dir)


@app.put("/fila/arquivo")
async def fila_enviar(
    caminho: str, request: Request, parte: int = 0, ultima: bool = True, _auth_ok: None = Depends(_auth),
) -> dict:
    """Arquivo grande vai em partes (o proxy corta requisições que passam de ~60 s): a parte 0
    começa o .parcial, as seguintes acrescentam e a `ultima` troca pelo arquivo final."""
    try:
        destino = fila_vps.caminho_seguro(data_dir, caminho, escrita=True)
    except ValueError as erro:
        raise HTTPException(status_code=400, detail=str(erro)) from erro
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_name(destino.name + ".parcial")
    if parte > 0 and not tmp.is_file():
        raise HTTPException(status_code=409, detail="parte fora de ordem: comece pela parte 0")
    total = 0
    with tmp.open("wb" if parte == 0 else "ab") as arquivo:
        async for pedaco in request.stream():
            arquivo.write(pedaco)
            total += len(pedaco)
    if ultima:
        tmp.replace(destino)
    return {"ok": True, "caminho": caminho, "parte": parte, "bytes": total, "tamanho": (destino if ultima else tmp).stat().st_size}


@app.get("/fila/arquivo")
def fila_baixar(caminho: str, _auth_ok: None = Depends(_auth)) -> FileResponse:
    try:
        origem = fila_vps.caminho_seguro(data_dir, caminho, escrita=False)
    except ValueError as erro:
        raise HTTPException(status_code=400, detail=str(erro)) from erro
    if not origem.is_file():
        raise HTTPException(status_code=404, detail="arquivo não encontrado")
    return FileResponse(origem)


@app.get("/fila/painel", response_class=PlainTextResponse)
async def fila_painel(api: bool = True, _auth_ok: None = Depends(_auth)) -> str:
    return await run_in_threadpool(fila_vps.painel, api)


@app.post("/fila/buffer", response_class=PlainTextResponse)
async def fila_buffer(agendar: bool = False, _auth_ok: None = Depends(_auth)) -> str:
    """Instagram e Pinterest da Luzinha. Por padrão só simula."""
    return await run_in_threadpool(fila_vps.buffer, data_dir, agendar=agendar)


@app.post("/fila/rodada", response_class=PlainTextResponse)
async def fila_rodada(dry_run: bool = True, _auth_ok: None = Depends(_auth)) -> str:
    """Por padrão só simula. Rodada de verdade fora do horário exige dry_run=false e a fila ativa."""
    if not dry_run and not fila_vps.ativa(data_dir):
        raise HTTPException(status_code=409, detail="a fila está desligada: ative antes de rodar de verdade")
    return await run_in_threadpool(fila_vps.rodada, data_dir, dry_run=dry_run)
