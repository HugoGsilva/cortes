"""YouTube pela API, rodando local: login, organizar o canal e publicar clipes prontos.

Credenciais ficam em .data/ (fora do git) e nunca são impressas.

    python -m app.yt login                      # abre o navegador, guarda o refresh token
    python -m app.yt canal                      # mostra o perfil do canal
    python -m app.yt organizar --descricao "..." --palavras "..." --idioma en
    python -m app.yt publicar campanhas/mumford.json --so 01 --agora
    python -m app.yt publicar campanhas/mumford.json --inicio 2026-12-08T19:00 --fuso America/New_York --a-cada 2.5 --janela 10-23
    python -m app.yt fila campanhas/*.json           # sobe pendentes intercalando campanhas até o limite do dia
    python -m app.yt fila campanhas/*.json --dry-run # só mostra o que subiria, sem chamar a API
    python -m app.yt status campanhas/mumford.json   # views, likes e comentários do que já subiu
    python -m app.yt analise campanhas/*.json        # retenção e de onde vieram as views (precisa do login novo)
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

from app.musica import carregar_plano

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
# Analytics serve para ver de onde vêm as views (feed de Shorts etc.); exige refazer o login.
SCOPES = "https://www.googleapis.com/auth/youtube.force-ssl https://www.googleapis.com/auth/yt-analytics.readonly"
ANALYTICS = "https://youtubeanalytics.googleapis.com/v2/reports"
PORTA = 8765
REDIRECT = f"http://localhost:{PORTA}/"

DADOS = Path(".data")
CLIENTE = DADOS / "google_client.json"  # JSON baixado do Google Cloud (cliente OAuth)
CONTA = DADOS / "youtube_local.json"  # refresh token desta máquina
PAUSA = DADOS / "fila_pausa.json"  # {"pausado_ate": ...} depois que o canal bateu o limite diário
PAUSA_HORAS = 24
# A tarefa roda nos mesmos horários todo dia: uma pausa gravada às 16:00:02 não pode
# barrar a rodada das 16:00:00 do dia seguinte por causa de segundos.
FOLGA_PAUSA = timedelta(minutes=10)
# Mesmo problema no teto de 24h: os envios de ontem às 20:00:08 ainda contavam na rodada
# das 20:00:02 de hoje e empurravam a vaga para a rodada seguinte (~4h de atraso por dia).
# A rodada leva segundos, então 10 min bastam e quase não alargam o limite do canal.
JANELA_TETO = timedelta(hours=24) - timedelta(minutes=10)


class ErroYouTube(SystemExit):
    """Recusa do Google com o código HTTP e o `reason` (ex.: uploadLimitExceeded).
    Herda de SystemExit para o CLI continuar saindo com a mensagem, como antes."""

    def __init__(self, texto: str, status: int | None = None, motivo: str | None = None):
        super().__init__(texto)
        self.status = status
        self.motivo = motivo

    def tipo(self) -> str:
        """'upload' = limite diário do canal; 'cota' = cota da API do projeto; 'token' = login vencido."""
        msg = str(self).lower()
        if self.motivo == "uploadLimitExceeded" or "exceeded the number of videos" in msg:
            return "upload"
        if self.motivo in ("quotaExceeded", "dailyLimitExceeded") or (self.status == 403 and "quota" in msg):
            return "cota"
        if self.motivo == "invalid_grant":
            return "token"
        return "outro"


# ---------- credenciais ----------

def _cliente() -> dict:
    if not CLIENTE.is_file():
        raise SystemExit(f"falta {CLIENTE}: copie o client_secret_*.json do Google Cloud para lá")
    bruto = json.loads(CLIENTE.read_text(encoding="utf-8"))
    return bruto.get("web") or bruto.get("installed") or bruto


def _form(url: str, campos: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(campos).encode(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as erro:
        raise _erro_google(erro) from erro


def login() -> None:
    cliente = _cliente()
    estado = secrets.token_urlsafe(24)
    url = AUTH_URL + "?" + urllib.parse.urlencode(
        {
            "client_id": cliente["client_id"],
            "redirect_uri": REDIRECT,
            "response_type": "code",
            "scope": SCOPES,
            "access_type": "offline",
            "prompt": "consent",
            "state": estado,
        }
    )
    recebido: dict = {}

    class Retorno(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (nome exigido pelo http.server)
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" in query or "error" in query:
                recebido.update({k: v[0] for k, v in query.items()})
            ok = "code" in query
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "Pronto, pode fechar esta aba." if ok else "Login não concluído. Veja o terminal."
            self.wfile.write(f"<h2>{msg}</h2>".encode())

        def log_message(self, *_args) -> None:
            return

    servidor = HTTPServer(("localhost", PORTA), Retorno)
    servidor.timeout = 5
    print("Abrindo o navegador para o login do Google...", flush=True)
    print(url, flush=True)
    webbrowser.open(url)
    limite = time.time() + 600
    while not recebido and time.time() < limite:
        servidor.handle_request()
    servidor.server_close()
    if not recebido:
        raise SystemExit("tempo esgotado esperando o login (10 min)")
    if recebido.get("error"):
        raise SystemExit(f"Google recusou: {recebido['error']}")
    if recebido.get("state") != estado:
        raise SystemExit("state não confere; rode o login de novo")
    token = _form(
        TOKEN_URL,
        {
            "code": recebido["code"],
            "client_id": cliente["client_id"],
            "client_secret": cliente["client_secret"],
            "redirect_uri": REDIRECT,
            "grant_type": "authorization_code",
        },
    )
    if not token.get("refresh_token"):
        raise SystemExit("Google não devolveu refresh token; rode o login de novo")
    _salvar_conta(token)
    canal = _mine("snippet")["snippet"]["title"]
    print(f"ok: conectado ao canal '{canal}'")


def _salvar_conta(token: dict, anterior: dict | None = None) -> dict:
    conta = dict(anterior or {})
    if token.get("refresh_token"):
        conta["refresh_token"] = token["refresh_token"]
    conta["access_token"] = token["access_token"]
    conta["expires_at"] = time.time() + int(token.get("expires_in") or 3600) - 60
    DADOS.mkdir(exist_ok=True)
    CONTA.write_text(json.dumps(conta), encoding="utf-8")
    return conta


def _acesso() -> str:
    if not CONTA.is_file():
        raise SystemExit("não conectado: rode `python -m app.yt login`")
    conta = json.loads(CONTA.read_text(encoding="utf-8"))
    if conta.get("access_token") and float(conta.get("expires_at") or 0) > time.time():
        return conta["access_token"]
    cliente = _cliente()
    token = _form(
        TOKEN_URL,
        {
            "client_id": cliente["client_id"],
            "client_secret": cliente["client_secret"],
            "refresh_token": conta["refresh_token"],
            "grant_type": "refresh_token",
        },
    )
    return _salvar_conta(token, conta)["access_token"]


# ---------- chamadas ----------

def _erro_google(erro: urllib.error.HTTPError) -> ErroYouTube:
    bruto = erro.read().decode("utf-8", "replace")
    try:
        payload = json.loads(bruto)
    except json.JSONDecodeError:
        return ErroYouTube(f"YouTube recusou ({erro.code})", erro.code)
    if not isinstance(payload, dict):
        return ErroYouTube(f"YouTube recusou ({erro.code})", erro.code)
    erro_api = payload.get("error")
    motivo = None
    if isinstance(erro_api, dict):  # API do YouTube: {"error": {"message", "errors": [{"reason"}]}}
        detalhe = erro_api.get("message") or erro_api.get("status")
        itens = erro_api.get("errors") or []
        if itens and isinstance(itens[0], dict):
            motivo = itens[0].get("reason")
    else:  # OAuth: {"error": "invalid_grant", "error_description": "..."}
        detalhe = payload.get("error_description") or erro_api
        motivo = erro_api if isinstance(erro_api, str) else None
    codigo = f"{erro.code}, {motivo}" if motivo else f"{erro.code}"
    return ErroYouTube(f"YouTube recusou ({codigo}): {detalhe}", erro.code, motivo)


def _api(caminho: str, *, metodo: str = "GET", corpo: dict | None = None) -> dict:
    dados = None if corpo is None else json.dumps(corpo).encode()
    headers = {"Authorization": f"Bearer {_acesso()}"}
    if dados is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(API + caminho, data=dados, method=metodo, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            bruto = resp.read()
    except urllib.error.HTTPError as erro:
        raise _erro_google(erro) from erro
    return json.loads(bruto) if bruto else {}


def _mine(partes: str) -> dict:
    itens = _api(f"/channels?part={partes}&mine=true").get("items") or []
    if not itens:
        raise SystemExit("essa conta Google não tem canal do YouTube")
    return itens[0]


# ---------- canal ----------

def canal() -> None:
    item = _mine("snippet,brandingSettings,statistics,status")
    branding = (item.get("brandingSettings") or {}).get("channel") or {}
    stats = item.get("statistics") or {}
    print(json.dumps(
        {
            "id": item["id"],
            "nome": item["snippet"]["title"],
            "handle": item["snippet"].get("customUrl", ""),
            "descricao": branding.get("description", ""),
            "palavras": branding.get("keywords", ""),
            "pais": branding.get("country", ""),
            "idioma": branding.get("defaultLanguage", ""),
            "videos": stats.get("videoCount"),
            "inscritos": stats.get("subscriberCount"),
        },
        ensure_ascii=False,
        indent=2,
    ))


_CAMPOS_CANAL = ("country", "description", "defaultLanguage", "keywords", "trackingAnalyticsAccountId", "unsubscribedTrailer")


def organizar(descricao: str, palavras: str, idioma: str) -> None:
    item = _mine("brandingSettings")
    branding = item.get("brandingSettings") or {}
    atual = branding.get("channel") or {}
    # A API substitui o bloco inteiro: reenvia o que já existe para não apagar nada.
    novo = {k: atual[k] for k in _CAMPOS_CANAL if atual.get(k) not in (None, "")}
    novo["description"] = descricao.strip()[:1000]
    novo["keywords"] = palavras.strip()[:500]
    novo["defaultLanguage"] = idioma
    corpo: dict = {"id": item["id"], "brandingSettings": {"channel": novo}}
    banner = (branding.get("image") or {}).get("bannerExternalUrl")
    if banner:
        corpo["brandingSettings"]["image"] = {"bannerExternalUrl": banner}
    _api("/channels?part=brandingSettings", metodo="PUT", corpo=corpo)
    canal()


# ---------- vídeos ----------

def _upload(video: Path, snippet: dict, status: dict) -> str:
    corpo = json.dumps({"snippet": snippet, "status": status}).encode()
    inicio = urllib.request.Request(
        f"https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
        data=corpo,
        method="POST",
        headers={
            "Authorization": f"Bearer {_acesso()}",
            "Content-Type": "application/json; charset=utf-8",
            "X-Upload-Content-Length": str(video.stat().st_size),
            "X-Upload-Content-Type": "video/mp4",
        },
    )
    try:
        with urllib.request.urlopen(inicio, timeout=60) as resp:
            destino = resp.headers.get("Location")
    except urllib.error.HTTPError as erro:
        raise _erro_google(erro) from erro
    envio = urllib.request.Request(
        destino,
        data=video.read_bytes(),
        method="PUT",
        headers={"Authorization": f"Bearer {_acesso()}", "Content-Type": "video/mp4"},
    )
    try:
        with urllib.request.urlopen(envio, timeout=600) as resp:
            return json.load(resp)["id"]
    except urllib.error.HTTPError as erro:
        raise _erro_google(erro) from erro


def _registro(plano_path: Path) -> tuple[dict, Path]:
    plano, _ = carregar_plano(plano_path)
    caminho = Path(plano["saida_dir"]) / "publicados.json"
    return (json.loads(caminho.read_text(encoding="utf-8")) if caminho.is_file() else {}), caminho


def _na_janela(quando: datetime, janela: tuple[int, int] | None, fuso: str) -> datetime:
    """Empurra o horário para dentro da janela diária (horas no fuso do público)."""
    if not janela:
        return quando
    de, ate = janela
    local = quando.astimezone(ZoneInfo(fuso))
    if local.hour < de:
        local = local.replace(hour=de, minute=0)
    elif local.hour >= ate:
        local = (local + timedelta(days=1)).replace(hour=de, minute=0)
    return local


def publicar(
    plano_path: Path, so: str | None, agora: bool, inicio: str | None, fuso: str, a_cada: float,
    janela: tuple[int, int] | None = None,
) -> None:
    plano, clipes = carregar_plano(plano_path)
    if so:
        prefixos = [p.strip() for p in so.split(",") if p.strip()]
        clipes = [c for c in clipes if any(c.id.startswith(p) for p in prefixos)]
    feitos, caminho = _registro(plano_path)
    pendentes = [c for c in clipes if c.id not in feitos]
    for pulado in [c for c in clipes if c.id in feitos]:
        print(f"= {pulado.id}: já publicado ({feitos[pulado.id]['url']}), pulando")
    if not pendentes:
        return
    if not agora and not inicio:
        raise SystemExit("diga quando: --agora ou --inicio AAAA-MM-DDTHH:MM")
    quando = None
    if inicio:
        quando = datetime.fromisoformat(inicio).replace(tzinfo=ZoneInfo(fuso))
        if quando <= datetime.now(timezone.utc) + timedelta(minutes=15):
            raise SystemExit("--inicio precisa estar pelo menos 15 min no futuro")
    for clipe in pendentes:
        if quando is not None:
            quando = _na_janela(quando, janela, fuso)
        _enviar(plano, clipe, quando, feitos, caminho)
        if quando is not None:
            quando += timedelta(hours=a_cada)


def _enviar(plano: dict, clipe, quando: datetime | None, feitos: dict, caminho: Path) -> None:
    """Sobe um clipe (público agora, ou privado com publishAt) e grava no publicados.json."""
    hashtags = clipe.hashtags_de(plano)
    tags = [h.lstrip("#") for h in hashtags.split()] + list(plano.get("tags", []))
    titulo = clipe.titulo
    if hashtags and len(f"{titulo} {hashtags}") <= 100:
        titulo = f"{titulo} {hashtags}"
    snippet = {
        "title": titulo[:100],
        "description": f"{clipe.descricao_de(plano)}\n\n{hashtags}".strip(),
        "tags": tags,
        "categoryId": str(plano.get("categoria_youtube", "10")),
        "defaultLanguage": plano.get("idioma", "en"),
        "defaultAudioLanguage": plano.get("idioma", "en"),
    }
    status = {"selfDeclaredMadeForKids": False, "embeddable": True, "publicStatsViewable": True}
    if quando is None:
        status["privacyStatus"] = "public"
    else:
        status["privacyStatus"] = "private"
        status["publishAt"] = quando.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    video = Path(plano["saida_dir"]) / f"{clipe.id}.mp4"
    print(f"> {clipe.id}: enviando ({video.stat().st_size // 1_000_000} MB)...", flush=True)
    video_id = _upload(video, snippet, status)
    enviado_em = datetime.now(timezone.utc).isoformat(timespec="seconds")
    feitos[clipe.id] = {
        "video_id": video_id,
        "url": f"https://www.youtube.com/shorts/{video_id}",
        "publica_em": status.get("publishAt") or enviado_em,
        "enviado_em": enviado_em,  # hora real do upload (mede a janela de 24h do limite do canal)
    }
    caminho.write_text(json.dumps(feitos, indent=2), encoding="utf-8")
    real = (_api(f"/videos?part=status&id={video_id}").get("items") or [{}])[0].get("status", {})
    aviso = ""
    if quando is None and real.get("privacyStatus") != "public":
        aviso = "  << ATENÇÃO: pedi público e voltou privado (projeto sem auditoria?)"
    print(f"  {feitos[clipe.id]['url']}  [{real.get('privacyStatus')}, publica {feitos[clipe.id]['publica_em']}]{aviso}", flush=True)


def _quando_iso(texto: str) -> datetime:
    return datetime.fromisoformat(texto.replace("Z", "+00:00"))


def pausada_ate(agora: datetime | None = None) -> datetime | None:
    """Até quando a fila está pausada (None = livre). Pausa vencida é apagada."""
    if not PAUSA.is_file():
        return None
    agora = agora or datetime.now(timezone.utc)
    try:
        ate = _quando_iso(json.loads(PAUSA.read_text(encoding="utf-8"))["pausado_ate"])
    except (ValueError, KeyError, TypeError):
        return None  # arquivo estragado não pode travar a fila para sempre
    if agora + FOLGA_PAUSA >= ate:
        PAUSA.unlink(missing_ok=True)
        return None
    return ate


def pausar(motivo: str, agora: datetime | None = None) -> datetime:
    agora = agora or datetime.now(timezone.utc)
    ate = agora + timedelta(hours=PAUSA_HORAS)
    PAUSA.parent.mkdir(parents=True, exist_ok=True)
    PAUSA.write_text(json.dumps({
        "pausado_ate": ate.isoformat(timespec="seconds"),
        "desde": agora.isoformat(timespec="seconds"),
        "motivo": motivo,
    }, indent=2), encoding="utf-8")
    return ate


def _local(quando: datetime) -> str:
    return quando.astimezone().strftime("%d/%m/%Y %H:%M")


def montar_fila(planos: list[Path], com: str | None = None) -> tuple[list, datetime]:
    """Pendentes já renderizados de todos os planos, intercalados (um de cada campanha
    por vez), e o horário do último post já agendado no canal."""
    carregados = []
    ultimo = datetime.now(timezone.utc)
    for p in planos:
        plano, clipes = carregar_plano(p)
        feitos, caminho = _registro(p)
        for info in feitos.values():
            if "estacionado" not in info:  # tirado do ar de propósito: não ocupa horário
                ultimo = max(ultimo, _quando_iso(info["publica_em"]))
        # Só entra na fila o que já foi renderizado.
        pendentes = [
            c for c in clipes
            if c.id not in feitos and (Path(plano["saida_dir"]) / f"{c.id}.mp4").is_file() and (not com or com in c.id)
        ]
        if pendentes:
            carregados.append((plano, pendentes, feitos, caminho))
    # Intercala: um de cada campanha por vez, na ordem dos planos.
    ordem = []
    while any(pend for _, pend, _, _ in carregados):
        for plano, pend, feitos, caminho in carregados:
            if pend:
                ordem.append((plano, pend.pop(0), feitos, caminho))
    return ordem, ultimo


def enviados_24h(planos: list[Path], agora: datetime | None = None) -> list[datetime]:
    """Horários de upload (`enviado_em`) das últimas 24h somando todas as campanhas.
    Registros antigos, sem `enviado_em`, não contam."""
    agora = agora or datetime.now(timezone.utc)
    recentes = []
    for p in planos:
        feitos, _ = _registro(p)
        for info in feitos.values():
            try:
                quando = _quando_iso(info["enviado_em"])
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
            if quando.tzinfo is not None and agora - JANELA_TETO < quando <= agora:
                recentes.append(quando)
    return sorted(recentes)


def _vaga_em(recentes: list[datetime], teto: int) -> datetime:
    """Quando sai da janela de 24h o envio que libera a próxima vaga."""
    return recentes[len(recentes) - teto] + JANELA_TETO


def fila(
    planos: list[Path], maximo: int, fuso: str, a_cada: float, janela: tuple[int, int] | None,
    com: str | None = None, dry_run: bool = False, max_24h: int = 4,
) -> None:
    """Sobe o que estiver pendente em todos os planos, intercalando campanhas, até o YouTube
    recusar, bater `maximo` na rodada ou `max_24h` envios nas últimas 24h (todas as campanhas).
    Cada post vai para o próximo horário livre depois do último já agendado no canal. Feito para
    rodar várias vezes ao dia: depois de um uploadLimitExceeded, as rodadas seguintes saem sem
    tentar nada por 24h. `dry_run` só mostra o que enviaria."""
    pausa = pausada_ate()
    if pausa and not dry_run:
        print(f"= fila pausada até {_local(pausa)} (limite diário de uploads do canal); nada tentado. "
              f"Para forçar, apague {PAUSA}.")
        return
    recentes = enviados_24h(planos)
    vagas = max(max_24h - len(recentes), 0)
    if not vagas:
        linha = (f"= teto diário atingido ({len(recentes)}/{max_24h} nas últimas 24h), "
                 f"próximo envio possível às {_vaga_em(recentes, max_24h).astimezone():%H:%M (%d/%m)}")
        if not dry_run:
            print(linha)
            return
        print(f"(dry-run) {linha}: uma rodada de verdade não enviaria nada agora")
    ordem, ultimo = montar_fila(planos, com)
    if not ordem:
        print("fila vazia: nada pendente")
        return
    quando = max(ultimo + timedelta(hours=a_cada), datetime.now(timezone.utc) + timedelta(minutes=30))
    if dry_run:
        if pausa:
            print(f"(dry-run) a fila está pausada até {_local(pausa)}: uma rodada de verdade não enviaria nada agora")
        limite = min(maximo, vagas or max_24h)  # sem vaga, mostra o que iria quando o teto liberar
        print(f"(dry-run) {len(ordem)} na fila; {len(recentes)}/{max_24h} enviados nas últimas 24h; "
              f"enviaria {min(limite, len(ordem))} (--max {maximo}, --max-24h {max_24h}), sem chamar a API:")
        for plano, clipe, _, _ in ordem[:limite]:
            quando = _na_janela(quando, janela, fuso)
            video = Path(plano["saida_dir"]) / f"{clipe.id}.mp4"
            print(f"  {Path(plano['saida_dir']).parent.name:10} {clipe.id:28} publica {quando.astimezone(ZoneInfo(fuso)):%d/%m %H:%M} "
                  f"{fuso}  ({video.stat().st_size // 1_000_000} MB)")
            quando += timedelta(hours=a_cada)
        return
    enviados = 0
    for plano, clipe, feitos, caminho in ordem[:min(maximo, vagas)]:
        quando = _na_janela(quando, janela, fuso)
        try:
            _enviar(plano, clipe, quando, feitos, caminho)
        except ErroYouTube as erro:
            resto = f"{enviados} enviados, {len(ordem) - enviados} na fila"
            tipo = erro.tipo()
            if tipo == "upload":
                ate = pausar(f"{erro}")
                print(f"! limite diário de uploads do CANAL (uploadLimitExceeded, não é cota da API): {erro}. "
                      f"{resto}. Fila pausada até {_local(ate)}.")
                return
            if tipo == "cota":
                print(f"! cota da API do PROJETO Google Cloud esgotada (quotaExceeded): {erro}. "
                      f"{resto}. Renova à meia-noite do Pacífico.")
                return
            if tipo == "token":
                print(f"! login do Google vencido ou revogado: {erro}. {resto}. Rode `python -m app.yt login`.")
                raise
            print(f"! erro inesperado do YouTube em {clipe.id}: {erro}. {resto}. Parando.")
            raise
        enviados += 1
        quando += timedelta(hours=a_cada)
    print(f"ok: {enviados} enviados, {len(ordem) - enviados} na fila")


def _relatorio(**params) -> list[list]:
    url = ANALYTICS + "?" + urllib.parse.urlencode({"ids": "channel==MINE", **params})
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {_acesso()}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.load(resp).get("rows") or []
    except urllib.error.HTTPError as erro:
        raise SystemExit(f"{_erro_google(erro)}  (rode `python -m app.yt login` de novo e ative a YouTube Analytics API no projeto)") from erro


def analise(planos: list[Path]) -> None:
    """Retenção e origem das views de cada vídeo público (dados do Analytics têm ~2 dias de atraso)."""
    videos = {}
    for p in planos:
        feitos, _ = _registro(p)
        for clipe_id, info in feitos.items():
            if "estacionado" not in info:
                videos[info["video_id"]] = f"{p.stem}/{clipe_id}"
    hoje = datetime.now(timezone.utc).date().isoformat()
    base = {"startDate": "2026-01-01", "endDate": hoje}
    linhas = _relatorio(**base, metrics="views,engagedViews,averageViewDuration,averageViewPercentage",
                        dimensions="video", filters="video==" + ",".join(videos), sort="-views")
    print(f"{'vídeo':38} {'views':>6} {'engaj.':>6} {'seg':>5} {'% visto':>7}  origem")
    for vid, views, engajadas, dur, pct in linhas:
        origem = _relatorio(**base, metrics="views", dimensions="insightTrafficSourceType", filters=f"video=={vid}")
        fontes = ", ".join(f"{t.lower()} {v}" for t, v in sorted(origem, key=lambda r: -r[1]))
        print(f"{videos.get(vid, vid):38} {views:>6} {engajadas:>6} {dur:>5} {pct:>6.0f}%  {fontes}")
    sem = [n for v, n in videos.items() if v not in {l[0] for l in linhas}]
    if sem:
        print("sem dados ainda:", ", ".join(sorted(sem)))


def status(plano_path: Path) -> None:
    feitos, _ = _registro(plano_path)
    if not feitos:
        print("nada publicado ainda")
        return
    ids = ",".join(v["video_id"] for v in feitos.values())
    itens = {i["id"]: i for i in _api(f"/videos?part=statistics,status&id={ids}").get("items") or []}
    for clipe_id, info in feitos.items():
        item = itens.get(info["video_id"], {})
        st = item.get("statistics") or {}
        views = int(st.get("viewCount") or 0)
        engaj = int(st.get("likeCount") or 0) + int(st.get("commentCount") or 0)
        taxa = f"{engaj / views:.1%}" if views else "-"
        print(
            f"{clipe_id:16} {views:>7} views  {st.get('likeCount', 0):>5} likes  "
            f"{st.get('commentCount', 0):>4} coment.  engaj. {taxa:>6}  "
            f"[{(item.get('status') or {}).get('privacyStatus', '?')}]  {info['url']}"
        )


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # console do Windows é cp1252
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login")
    sub.add_parser("canal")
    org = sub.add_parser("organizar")
    org.add_argument("--descricao", required=True)
    org.add_argument("--palavras", default="")
    org.add_argument("--idioma", default="en")
    pub = sub.add_parser("publicar")
    pub.add_argument("plano", type=Path)
    pub.add_argument("--so")
    pub.add_argument("--agora", action="store_true")
    pub.add_argument("--inicio", help="primeiro horário, ex.: 2026-12-08T19:00")
    pub.add_argument("--fuso", default="America/New_York")
    pub.add_argument("--a-cada", type=float, default=2.5, help="horas entre um post e o próximo")
    pub.add_argument("--janela", default="10-23", help="só agenda entre essas horas do --fuso (ex.: 10-23); 'off' desliga")
    fl = sub.add_parser("fila", help="sobe tudo que está pendente, intercalando campanhas, até o limite do dia")
    fl.add_argument("planos", type=Path, nargs="+")
    fl.add_argument("--max", type=int, default=10)
    fl.add_argument("--fuso", default="America/New_York")
    fl.add_argument("--a-cada", type=float, default=2.5)
    fl.add_argument("--janela", default="10-23")
    fl.add_argument("--com", help="só clipes cujo id contém isso (ex.: v2)")
    fl.add_argument("--max-24h", type=int, default=4, help="teto de envios nas últimas 24h, somando todas as campanhas")
    fl.add_argument("--dry-run", action="store_true", help="só mostra o que enviaria, sem chamar a API")
    an = sub.add_parser("analise", help="retenção e origem das views (feed de Shorts etc.)")
    an.add_argument("planos", type=Path, nargs="+")
    st = sub.add_parser("status")
    st.add_argument("plano", type=Path)
    args = parser.parse_args(argv)

    if args.cmd == "login":
        login()
    elif args.cmd == "canal":
        canal()
    elif args.cmd == "organizar":
        organizar(args.descricao, args.palavras, args.idioma)
    elif args.cmd == "publicar":
        janela = None if args.janela == "off" else tuple(int(h) for h in args.janela.split("-"))
        publicar(args.plano, args.so, args.agora, args.inicio, args.fuso, args.a_cada, janela)
    elif args.cmd == "fila":
        janela = None if args.janela == "off" else tuple(int(h) for h in args.janela.split("-"))
        fila(args.planos, args.max, args.fuso, args.a_cada, janela, args.com, args.dry_run, args.max_24h)
    elif args.cmd == "analise":
        analise(args.planos)
    elif args.cmd == "status":
        status(args.plano)
    return 0


if __name__ == "__main__":
    sys.exit(main())
