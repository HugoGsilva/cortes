"""YouTube pela API, rodando local: login, organizar o canal e publicar clipes prontos.

Credenciais ficam em .data/ (fora do git) e nunca são impressas.

    python -m app.yt login --canal country      # abre o navegador, guarda o refresh token daquele canal
    python -m app.yt canal --canal country      # mostra o perfil do canal (sem --canal: o @sixgtacut)
    python -m app.yt banner --canal country banner.png
    python -m app.yt painel campanhas/*.json    # login, teto, fila, views e origem de cada canal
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
import os
import re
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
# Cada canal tem o próprio login. O canal antigo (@sixgtacut) continua no arquivo de sempre;
# os outros ficam em .data/contas/<canal>.json. Plano sem "canal" e registro sem "canal" são dele.
CANAL_PADRAO = "gta"
CONTA = DADOS / "youtube_local.json"  # refresh token do canal padrão
CONTAS = DADOS / "contas"
PAUSA = DADOS / "fila_pausa.json"  # {"pausado_ate": ...} depois que o canal bateu o limite diário
EVENTOS = DADOS / "eventos.jsonl"
# ID do YouTube esperado para cada canal: o login e a fila recusam qualquer outro
# (em 12/12 um login caiu no canal pessoal ao escolher a conta errada na tela do Google).
CANAIS = Path("canais.json")  # uma linha JSON por acontecimento da fila (lido pelo `painel`)
LOGIN_DIAS = 7
# Horários que gente lê (log, painel) saem no fuso do dono, inclusive no servidor, que roda em UTC.
FUSO_DONO = ZoneInfo(os.environ.get("FILA_FUSO", "America/Sao_Paulo"))  # app OAuth em modo de teste: o refresh token vence 7 dias depois do login
_canal = CANAL_PADRAO  # canal das chamadas à API (trocado por usar_canal)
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


# ---------- canais ----------

def usar_canal(nome: str) -> None:
    """Escolhe o canal das próximas chamadas (login, upload, consultas)."""
    global _canal
    if not re.fullmatch(r"[a-z0-9_-]{1,32}", nome or ""):
        raise SystemExit(f"nome de canal inválido: {nome!r} (use minúsculas, números, - ou _)")
    _canal = nome


def _arquivo_conta(canal: str | None = None) -> Path:
    canal = canal or _canal
    return CONTA if canal == CANAL_PADRAO else CONTAS / f"{canal}.json"


def canal_esperado(canal: str | None = None) -> dict | None:
    if not CANAIS.is_file():
        return None
    return json.loads(CANAIS.read_text(encoding="utf-8")).get(canal or _canal)


def conferir_login(canal: str | None = None) -> str | None:
    """Motivo para NÃO usar o login gravado do canal (None = ok): ele precisa ser do canal esperado."""
    esperado = canal_esperado(canal)
    arquivo = _arquivo_conta(canal)
    if not esperado or not arquivo.is_file():
        return None
    gravado = json.loads(arquivo.read_text(encoding="utf-8")).get("canal_id")
    if gravado and gravado != esperado["id"]:
        return (f"o login de '{canal or _canal}' é de outro canal do YouTube; o esperado é '{esperado['nome']}'. "
                f"Rode `python -m app.yt login --canal {canal or _canal}` e escolha '{esperado['nome']}'.")
    return None


def canal_do_plano(plano: dict) -> str:
    return plano.get("canal") or CANAL_PADRAO


def canal_do_registro(info: dict) -> str:
    return info.get("canal") or CANAL_PADRAO


def canais_com_login() -> list[str]:
    nomes = [CANAL_PADRAO] if CONTA.is_file() else []
    if CONTAS.is_dir():
        nomes += sorted(p.stem for p in CONTAS.glob("*.json"))
    return nomes


def _evento(tipo: str, **dados) -> None:
    """Acrescenta um acontecimento em .data/eventos.jsonl (nunca grava tokens)."""
    linha = {"em": datetime.now(timezone.utc).isoformat(timespec="seconds"), "canal": _canal, "tipo": tipo, **dados}
    EVENTOS.parent.mkdir(parents=True, exist_ok=True)
    with EVENTOS.open("a", encoding="utf-8") as arquivo:
        arquivo.write(json.dumps(linha, ensure_ascii=False) + "\n")


def eventos(canal: str | None = None, ultimos: int = 0) -> list[dict]:
    if not EVENTOS.is_file():
        return []
    lidos = []
    for linha in EVENTOS.read_text(encoding="utf-8").splitlines():
        try:
            item = json.loads(linha)
        except json.JSONDecodeError:
            continue
        if canal is None or item.get("canal") == canal:
            lidos.append(item)
    return lidos[-ultimos:] if ultimos else lidos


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
    _salvar_conta(token, novo_login=True)
    item = _mine("snippet")
    nome = item["snippet"]["title"]
    esperado = canal_esperado()
    if esperado and item["id"] != esperado["id"]:
        _arquivo_conta().unlink()
        raise SystemExit(f"login recusado: você escolheu '{nome}', mas '{_canal}' é o canal '{esperado['nome']}'. "
                         f"Rode o login de novo e escolha '{esperado['nome']}'.")
    # Login no canal errado (escolheu outra conta de marca na tela do Google) estragaria a fila.
    for outro in canais_com_login():
        if outro != _canal:
            dados = json.loads(_arquivo_conta(outro).read_text(encoding="utf-8"))
            if dados.get("canal_id") == item["id"]:
                _arquivo_conta().unlink()
                raise SystemExit(f"'{nome}' já está ligado ao canal '{outro}'. Rode o login de novo e escolha o canal certo.")
    conta = json.loads(_arquivo_conta().read_text(encoding="utf-8"))
    conta.update({"canal_id": item["id"], "canal_nome": nome})
    _arquivo_conta().write_text(json.dumps(conta), encoding="utf-8")
    _evento("login", canal_id=item["id"], canal_nome=nome)
    print(f"ok: '{_canal}' conectado ao canal do YouTube '{nome}'")


def _salvar_conta(token: dict, anterior: dict | None = None, novo_login: bool = False) -> dict:
    conta = dict(anterior or {})
    if token.get("refresh_token"):
        conta["refresh_token"] = token["refresh_token"]
    conta["access_token"] = token["access_token"]
    conta["expires_at"] = time.time() + int(token.get("expires_in") or 3600) - 60
    if novo_login:
        conta["login_em"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    destino = _arquivo_conta()
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(conta), encoding="utf-8")
    return conta


def _acesso() -> str:
    arquivo = _arquivo_conta()
    if not arquivo.is_file():
        raise ErroYouTube(f"canal '{_canal}' sem login: rode `python -m app.yt login --canal {_canal}`", motivo="invalid_grant")
    conta = json.loads(arquivo.read_text(encoding="utf-8"))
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


def banner(imagem: Path) -> None:
    """Sobe o banner (JPEG/PNG até 6 MB, ideal 2560x1440) e aplica no canal ativo."""
    tipo = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}.get(imagem.suffix.lower())
    if not tipo:
        raise SystemExit("o banner precisa ser .jpg ou .png")
    dados = imagem.read_bytes()
    if len(dados) > 6_000_000:
        raise SystemExit("o banner passa de 6 MB")
    limite = "cortesBanner"
    corpo = b"".join([
        f"--{limite}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{{}}\r\n".encode(),
        f"--{limite}\r\nContent-Type: {tipo}\r\n\r\n".encode(), dados, f"\r\n--{limite}--\r\n".encode(),
    ])
    req = urllib.request.Request(
        "https://www.googleapis.com/upload/youtube/v3/channelBanners/insert?uploadType=multipart",
        data=corpo, method="POST",
        headers={"Authorization": f"Bearer {_acesso()}", "Content-Type": f"multipart/related; boundary={limite}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            url = json.load(resp).get("url")
    except urllib.error.HTTPError as erro:
        raise _erro_google(erro) from erro
    if not url:
        raise SystemExit("YouTube não devolveu a URL do banner")
    item = _mine("brandingSettings")
    atual = (item.get("brandingSettings") or {}).get("channel") or {}
    novo = {k: atual[k] for k in _CAMPOS_CANAL if atual.get(k) not in (None, "")}
    _api("/channels?part=brandingSettings", metodo="PUT",
         corpo={"id": item["id"], "brandingSettings": {"channel": novo, "image": {"bannerExternalUrl": url}}})
    print(f"ok: banner aplicado no canal '{_canal}'")


# ---------- vídeos ----------

def _partes(extra: dict | None) -> list[str]:
    return ["snippet", "status", *(extra or {})]


def _upload(video: Path, snippet: dict, status: dict, extra: dict | None = None) -> str:
    corpo = json.dumps({"snippet": snippet, "status": status, **(extra or {})}).encode()
    inicio = urllib.request.Request(
        f"https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part={','.join(_partes(extra))}",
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
    usar_canal(canal_do_plano(plano))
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
    if plano.get("conteudo_sintetico"):  # vídeo realista feito por IA: o YouTube exige o selo
        status["containsSyntheticMedia"] = True
    if quando is None:
        status["privacyStatus"] = "public"
    else:
        status["privacyStatus"] = "private"
        status["publishAt"] = quando.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    # Campanha paga por view é promoção paga. Desde 16/11/2026 a API não presume nada se o campo
    # faltar, então sempre declaramos; um plano sem patrocínio pode pôr "promocao_paga": false.
    extra = {"paidProductPlacementDetails": {"hasPaidProductPlacement": bool(plano.get("promocao_paga", True))}}
    video = Path(plano["saida_dir"]) / f"{clipe.id}.mp4"
    print(f"> {clipe.id}: enviando ({video.stat().st_size // 1_000_000} MB)...", flush=True)
    video_id = _upload(video, snippet, status, extra)
    enviado_em = datetime.now(timezone.utc).isoformat(timespec="seconds")
    feitos[clipe.id] = {
        "video_id": video_id,
        "url": f"https://www.youtube.com/shorts/{video_id}",
        "publica_em": status.get("publishAt") or enviado_em,
        "enviado_em": enviado_em,  # hora real do upload (mede a janela de 24h do limite do canal)
        "canal": _canal,
    }
    caminho.write_text(json.dumps(feitos, indent=2), encoding="utf-8")
    _evento("envio", campanha=Path(plano["saida_dir"]).parent.name, clipe=clipe.id, video_id=video_id,
            publica_em=feitos[clipe.id]["publica_em"])
    real = (_api(f"/videos?part=status&id={video_id}").get("items") or [{}])[0].get("status", {})
    aviso = ""
    if quando is None and real.get("privacyStatus") != "public":
        aviso = "  << ATENÇÃO: pedi público e voltou privado (projeto sem auditoria?)"
    print(f"  {feitos[clipe.id]['url']}  [{real.get('privacyStatus')}, publica {feitos[clipe.id]['publica_em']}]{aviso}", flush=True)


def _quando_iso(texto: str) -> datetime:
    return datetime.fromisoformat(texto.replace("Z", "+00:00"))


def _arquivo_pausa(canal: str | None = None) -> Path:
    canal = canal or _canal
    return PAUSA if canal == CANAL_PADRAO else PAUSA.with_name(f"fila_pausa_{canal}.json")


def pausada_ate(agora: datetime | None = None, canal: str | None = None) -> datetime | None:
    """Até quando o canal está pausado (None = livre). Pausa vencida é apagada."""
    arquivo = _arquivo_pausa(canal)
    if not arquivo.is_file():
        return None
    agora = agora or datetime.now(timezone.utc)
    try:
        ate = _quando_iso(json.loads(arquivo.read_text(encoding="utf-8"))["pausado_ate"])
    except (ValueError, KeyError, TypeError):
        return None  # arquivo estragado não pode travar a fila para sempre
    if agora + FOLGA_PAUSA >= ate:
        arquivo.unlink(missing_ok=True)
        return None
    return ate


def pausar(motivo: str, agora: datetime | None = None, canal: str | None = None) -> datetime:
    agora = agora or datetime.now(timezone.utc)
    ate = agora + timedelta(hours=PAUSA_HORAS)
    arquivo = _arquivo_pausa(canal)
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    arquivo.write_text(json.dumps({
        "pausado_ate": ate.isoformat(timespec="seconds"),
        "desde": agora.isoformat(timespec="seconds"),
        "motivo": motivo,
    }, indent=2), encoding="utf-8")
    return ate


def _local(quando: datetime) -> str:
    return quando.astimezone(FUSO_DONO).strftime("%d/%m/%Y %H:%M")


def _do_canal(info: dict, canal: str | None) -> bool:
    return canal is None or canal_do_registro(info) == canal


_situacao: dict[str, str | None] = {}  # campanha_id -> motivo (cache da execução)
FORA_DA_FILA: dict[str, str] = {}  # campanha (pasta) -> motivo, preenchido por montar_fila


def fora_da_fila(plano: dict) -> str | None:
    """Motivo para não postar os clipes do plano agora (campanha pausada, fechada ou com
    pré-aprovação). Sem url de campanha ou com o site fora do ar, posta como antes."""
    from app import cr
    campanha = cr.campanha_de(plano.get("url"))
    if not campanha:
        return None
    if campanha not in _situacao:
        try:
            _situacao[campanha] = cr.motivo_fora_da_fila(campanha)
        except Exception:  # site fora do ar: não trava a fila
            return None
    return _situacao[campanha]


def montar_fila(
    planos: list[Path], com: str | None = None, canal: str | None = None, historico: list[Path] | None = None,
) -> tuple[list, datetime]:
    """Pendentes já renderizados de todos os planos, intercalados (um de cada campanha
    por vez), e o horário do último post já agendado no canal. O último horário olha os registros
    de `historico` (padrão: os próprios planos), porque uma campanha que mudou de canal guarda
    posts antigos do canal anterior."""
    carregados = []
    ultimo = datetime.now(timezone.utc)
    for p in historico if historico is not None else planos:
        feitos, _ = _registro(p)
        for info in feitos.values():
            if "estacionado" not in info and _do_canal(info, canal):  # estacionado não ocupa horário
                ultimo = max(ultimo, _quando_iso(info["publica_em"]))
    for p in planos:
        plano, clipes = carregar_plano(p)
        feitos, caminho = _registro(p)
        # Só entra na fila o que já foi renderizado.
        pendentes = [
            c for c in clipes
            if c.id not in feitos and (Path(plano["saida_dir"]) / f"{c.id}.mp4").is_file() and (not com or com in c.id)
        ]
        if pendentes:
            motivo = fora_da_fila(plano)
            if motivo:  # os clipes ficam guardados e voltam sozinhos quando a campanha liberar
                FORA_DA_FILA[Path(plano["saida_dir"]).parent.name] = f"{motivo} ({len(pendentes)} parados)"
                continue
            carregados.append((plano, pendentes, feitos, caminho))
    # Intercala: um de cada campanha por vez, na ordem dos planos.
    ordem = []
    while any(pend for _, pend, _, _ in carregados):
        for plano, pend, feitos, caminho in carregados:
            if pend:
                ordem.append((plano, pend.pop(0), feitos, caminho))
    return ordem, ultimo


def enviados_24h(planos: list[Path], agora: datetime | None = None, canal: str | None = None) -> list[datetime]:
    """Horários de upload (`enviado_em`) das últimas 24h somando todas as campanhas do canal
    (canal=None soma todos). Registros antigos, sem `enviado_em`, não contam."""
    agora = agora or datetime.now(timezone.utc)
    recentes = []
    for p in planos:
        feitos, _ = _registro(p)
        for info in feitos.values():
            if not _do_canal(info, canal):
                continue
            try:
                quando = _quando_iso(info["enviado_em"])
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
            if quando.tzinfo is not None and agora - JANELA_TETO < quando <= agora:
                recentes.append(quando)
    return sorted(recentes)


PRAZO_ENVIO = timedelta(minutes=30)  # o Content Rewards só aceita o link até 30 min depois de o vídeo ir ao ar


def ler_horarios(texto: str | None) -> list[tuple[int, int]] | None:
    """"13:00,16:30" ou "13,16" -> [(13, 0), (16, 30)]; vazio/None/"off" -> None."""
    if not texto or texto == "off":
        return None
    horarios = []
    for parte in texto.split(","):
        h, _, m = parte.strip().partition(":")
        hora, minuto = int(h), int(m or 0)
        if not (0 <= hora < 24 and 0 <= minuto < 60):
            raise ValueError(f"horário inválido: {parte!r}")
        horarios.append((hora, minuto))
    return sorted(set(horarios)) or None


def proximo_horario(depois: datetime, horarios: list[tuple[int, int]]) -> datetime:
    """Primeiro horário fixo (no fuso do dono) estritamente depois de `depois`."""
    local = depois.astimezone(FUSO_DONO)
    for dia in range(3):
        data = (local + timedelta(days=dia)).date()
        for hora, minuto in horarios:
            momento = datetime(data.year, data.month, data.day, hora, minuto, tzinfo=FUSO_DONO)
            if momento > depois:
                return momento
    raise ValueError("lista de horários vazia")


def _ler_dados(nome: str) -> dict:
    """Arquivos que o envio automático do servidor grava em .data (cr_envios.json, cr_estado.json)."""
    arquivo = EVENTOS.parent / nome
    try:
        return json.loads(arquivo.read_text(encoding="utf-8")) if arquivo.is_file() else {}
    except ValueError:
        return {}


def agenda_envio(planos: list[Path], agora: datetime | None = None, horas: int = 30) -> list[dict]:
    """Vídeos que ainda dá para mandar à campanha: no ar há menos de 30 min ou agendados para as
    próximas `horas`. Ordenados pela hora em que vão ao ar."""
    agora = agora or datetime.now(timezone.utc)
    envios_auto = _ler_dados("cr_envios.json")
    itens = []
    for p in planos:
        plano, _ = carregar_plano(p)
        if not plano.get("url"):
            continue  # sem campanha (ex.: canal de afiliado): não há o que mandar
        feitos, _ = _registro(p)
        for clipe_id, info in feitos.items():
            if "estacionado" in info:
                continue
            try:
                publica = _quando_iso(info["publica_em"])
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
            if agora - PRAZO_ENVIO < publica <= agora + timedelta(hours=horas):
                auto = envios_auto.get(info.get("video_id"), {}).get("estado")
                itens.append({"publica": publica, "canal": canal_do_registro(info), "campanha": Path(p).stem,
                              "clipe": clipe_id, "url": info["url"], "campanha_url": plano.get("url", ""),
                              "agora": publica <= agora, "auto": auto})
    return sorted(itens, key=lambda i: (i["publica"], i["canal"]))


def _vaga_em(recentes: list[datetime], teto: int) -> datetime:
    """Quando sai da janela de 24h o envio que libera a próxima vaga."""
    return recentes[len(recentes) - teto] + JANELA_TETO


def planos_por_canal(planos: list[Path]) -> dict[str, list[Path]]:
    grupos: dict[str, list[Path]] = {}
    for p in planos:
        plano, _ = carregar_plano(p)
        grupos.setdefault(canal_do_plano(plano), []).append(p)
    return grupos


class CotaEsgotada(Exception):
    """A cota é do projeto Google Cloud, não do canal: os outros canais também param."""


def fila(
    planos: list[Path], maximo: int, fuso: str, a_cada: float, janela: tuple[int, int] | None,
    com: str | None = None, dry_run: bool = False, max_24h: int = 4,
    horarios: list[tuple[int, int]] | None = None,
) -> None:
    """Sobe o que estiver pendente, canal por canal (o `canal` de cada plano), intercalando as
    campanhas do canal, até o YouTube recusar, bater `maximo` na rodada ou `max_24h` envios do
    canal nas últimas 24h. Cada post vai para o próximo horário livre depois do último já agendado
    naquele canal. Feito para rodar várias vezes ao dia: depois de um uploadLimitExceeded, o canal
    fica 24h sem tentar. Erro num canal não impede os outros; no fim, o primeiro erro é relançado.
    `dry_run` só mostra o que enviaria. Com `horarios` (horas fixas no fuso do dono), cada post vai
    para o próximo desses horários em vez de `a_cada`/`janela`: é quando o dono manda os links."""
    grupos = planos_por_canal(planos)
    erros: list[BaseException] = []
    for nome, do_canal in grupos.items():
        usar_canal(nome)
        if len(grupos) > 1:
            print(f"== canal {nome}")
        try:
            _fila_canal(do_canal, maximo, fuso, a_cada, janela, com, dry_run, max_24h, historico=planos,
                        horarios=horarios)
        except CotaEsgotada:
            break
        except SystemExit as erro:
            erros.append(erro)
    if erros:
        raise erros[0]


def _fila_canal(
    planos: list[Path], maximo: int, fuso: str, a_cada: float, janela: tuple[int, int] | None,
    com: str | None, dry_run: bool, max_24h: int, historico: list[Path] | None = None,
    horarios: list[tuple[int, int]] | None = None,
) -> None:
    # Teto e último horário contam os envios do canal em TODAS as campanhas (historico), não só
    # nas ligadas a ele agora: o kameron saiu do gta mas os envios dele lá continuam valendo.
    historico = historico if historico is not None else planos
    problema = conferir_login()
    if problema and not dry_run:
        print(f"! {problema} Nada enviado neste canal.")
        _evento("erro", erro="canal_errado", mensagem=problema[:300])
        raise ErroYouTube(problema, motivo="invalid_grant")
    pausa = pausada_ate()
    if pausa and not dry_run:
        print(f"= fila pausada até {_local(pausa)} (limite diário de uploads do canal); nada tentado. "
              f"Para forçar, apague {_arquivo_pausa()}.")
        _evento("pausado", ate=pausa.isoformat(timespec="seconds"))
        return
    recentes = enviados_24h(historico, canal=_canal)
    vagas = max(max_24h - len(recentes), 0)
    if not vagas:
        proxima = _vaga_em(recentes, max_24h)
        linha = (f"= teto diário atingido ({len(recentes)}/{max_24h} nas últimas 24h), "
                 f"próximo envio possível às {proxima.astimezone(FUSO_DONO):%H:%M (%d/%m)}")
        if not dry_run:
            print(linha)
            _evento("teto", enviados_24h=len(recentes), max_24h=max_24h, proxima=proxima.isoformat(timespec="seconds"))
            return
        print(f"(dry-run) {linha}: uma rodada de verdade não enviaria nada agora")
    FORA_DA_FILA.clear()
    ordem, ultimo = montar_fila(planos, com, canal=_canal, historico=historico)
    for nome, motivo in FORA_DA_FILA.items():
        print(f"= {nome} fora da fila: {motivo}")
    if not ordem:
        print("fila vazia: nada pendente")
        if not dry_run:
            _evento("vazia")
        return
    if horarios:
        janela = None
        quando = proximo_horario(max(ultimo, datetime.now(timezone.utc) + timedelta(minutes=30)), horarios)
    else:
        quando = max(ultimo + timedelta(hours=a_cada), datetime.now(timezone.utc) + timedelta(minutes=30))

    def seguinte(q: datetime) -> datetime:
        return proximo_horario(q, horarios) if horarios else q + timedelta(hours=a_cada)
    if dry_run:
        if pausa:
            print(f"(dry-run) a fila está pausada até {_local(pausa)}: uma rodada de verdade não enviaria nada agora")
        limite = min(maximo, vagas or max_24h)  # sem vaga, mostra o que iria quando o teto liberar
        print(f"(dry-run) {len(ordem)} na fila; {len(recentes)}/{max_24h} enviados nas últimas 24h; "
              f"enviaria {min(limite, len(ordem))} (--max {maximo}, --max-24h {max_24h}), sem chamar a API:")
        for plano, clipe, _, _ in ordem[:limite]:
            quando = _na_janela(quando, janela, fuso)
            video = Path(plano["saida_dir"]) / f"{clipe.id}.mp4"
            mostra = FUSO_DONO if horarios else ZoneInfo(fuso)
            print(f"  {Path(plano['saida_dir']).parent.name:10} {clipe.id:28} publica {quando.astimezone(mostra):%d/%m %H:%M} "
                  f"{mostra.key}  ({video.stat().st_size // 1_000_000} MB)")
            quando = seguinte(quando)
        return
    enviados = 0
    for plano, clipe, feitos, caminho in ordem[:min(maximo, vagas)]:
        quando = _na_janela(quando, janela, fuso)
        try:
            _enviar(plano, clipe, quando, feitos, caminho)
        except ErroYouTube as erro:
            resto = f"{enviados} enviados, {len(ordem) - enviados} na fila"
            tipo = erro.tipo()
            # Quantos o canal aceitou nas 24h antes de recusar: é a medida do limite real dele.
            aceitos = len(recentes) + enviados
            _evento("erro", erro=tipo, clipe=clipe.id, aceitos_24h=aceitos, mensagem=str(erro)[:300])
            if tipo == "upload":
                ate = pausar(f"{erro}")
                print(f"! limite diário de uploads do CANAL (uploadLimitExceeded, não é cota da API) "
                      f"depois de {aceitos} envios em 24h: {erro}. {resto}. Canal pausado até {_local(ate)}.")
                return
            if tipo == "cota":
                print(f"! cota da API do PROJETO Google Cloud esgotada (quotaExceeded): {erro}. "
                      f"{resto}. Renova à meia-noite do Pacífico. Nenhum canal tenta mais nesta rodada.")
                raise CotaEsgotada from erro
            if tipo == "token":
                print(f"! login do Google vencido ou revogado: {erro}. {resto}. "
                      f"Rode `python -m app.yt login --canal {_canal}`.")
                raise
            print(f"! erro inesperado do YouTube em {clipe.id}: {erro}. {resto}. Parando.")
            raise
        enviados += 1
        quando = seguinte(quando)
    print(f"ok: {enviados} enviados, {len(ordem) - enviados} na fila")
    _evento("rodada", enviados=enviados, na_fila=len(ordem) - enviados, enviados_24h=len(recentes) + enviados, max_24h=max_24h)


def _relatorio(**params) -> list[list]:
    url = ANALYTICS + "?" + urllib.parse.urlencode({"ids": "channel==MINE", **params})
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {_acesso()}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.load(resp).get("rows") or []
    except urllib.error.HTTPError as erro:
        raise SystemExit(f"{_erro_google(erro)}  (rode `python -m app.yt login` de novo e ative a YouTube Analytics API no projeto)") from erro


def _videos_por_canal(planos: list[Path], estacionados: bool = False) -> dict[str, dict[str, str]]:
    """{canal: {video_id: "campanha/clipe"}} a partir dos publicados.json."""
    grupos: dict[str, dict[str, str]] = {}
    for p in planos:
        feitos, _ = _registro(p)
        for clipe_id, info in feitos.items():
            if estacionados or "estacionado" not in info:
                grupos.setdefault(canal_do_registro(info), {})[info["video_id"]] = f"{p.stem}/{clipe_id}"
    return grupos


def analise(planos: list[Path]) -> None:
    """Retenção e origem das views de cada vídeo público (dados do Analytics têm ~2 dias de atraso)."""
    hoje = datetime.now(timezone.utc).date().isoformat()
    base = {"startDate": "2026-01-01", "endDate": hoje}
    for nome, videos in _videos_por_canal(planos).items():
        usar_canal(nome)
        print(f"== canal {nome}")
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


def _estatisticas(ids: list[str]) -> dict[str, dict]:
    itens = {}
    for i in range(0, len(ids), 50):
        for item in _api("/videos?part=statistics,status&id=" + ",".join(ids[i:i + 50])).get("items") or []:
            itens[item["id"]] = item
    return itens


def status(plano_path: Path) -> None:
    feitos, _ = _registro(plano_path)
    if not feitos:
        print("nada publicado ainda")
        return
    itens = {}
    for nome in sorted({canal_do_registro(info) for info in feitos.values()}):
        usar_canal(nome)
        itens.update(_estatisticas([v["video_id"] for v in feitos.values() if canal_do_registro(v) == nome]))
    for clipe_id, info in feitos.items():
        item = itens.get(info["video_id"], {})
        st = item.get("statistics") or {}
        views = int(st.get("viewCount") or 0)
        engaj = int(st.get("likeCount") or 0) + int(st.get("commentCount") or 0)
        taxa = f"{engaj / views:.1%}" if views else "-"
        print(
            f"{clipe_id:16} {views:>7} views  {st.get('likeCount', 0):>5} likes  "
            f"{st.get('commentCount', 0):>4} coment.  engaj. {taxa:>6}  "
            f"[{(item.get('status') or {}).get('privacyStatus', '?')}]  {canal_do_registro(info)}  {info['url']}"
        )


# ---------- painel ----------

MIN_ENVIO = 1000  # o Content Rewards só aceita o link depois que o vídeo passa disso


def prontos_para_enviar(stats: dict[str, dict], ids: dict[str, str], minimo: int = MIN_ENVIO) -> list[tuple[int, str, str]]:
    """Vídeos públicos com views suficientes para mandar à campanha: (views, clipe, url), do maior para o menor."""
    prontos = []
    for vid, item in stats.items():
        views = int((item.get("statistics") or {}).get("viewCount") or 0)
        if views >= minimo and (item.get("status") or {}).get("privacyStatus") == "public":
            prontos.append((views, ids.get(vid, vid), f"https://www.youtube.com/shorts/{vid}"))
    return sorted(prontos, reverse=True)


def _login_info(nome: str, agora: datetime) -> str:
    arquivo = _arquivo_conta(nome)
    if not arquivo.is_file():
        return f"SEM LOGIN (rode `python -m app.yt login --canal {nome}`)"
    problema = conferir_login(nome)
    if problema:
        return f"CANAL ERRADO  << {problema}"
    conta = json.loads(arquivo.read_text(encoding="utf-8"))
    titulo = f"'{conta['canal_nome']}', " if conta.get("canal_nome") else ""
    if not conta.get("login_em"):
        return f"{titulo}data do login desconhecida (refaça o login para o painel acompanhar)"
    vence = _quando_iso(conta["login_em"]) + timedelta(days=LOGIN_DIAS)
    dias = (vence - agora).total_seconds() / 86400
    alerta = "  << RENOVAR" if dias < 1.5 else ""
    estado = f"vence ~{_local(vence)} (faltam {dias:.1f} dias){alerta}" if dias > 0 else "VENCIDO  << RENOVAR"
    return f"{titulo}login {_local(_quando_iso(conta['login_em']))}, {estado}"


def painel(planos: list[Path], max_24h: int = 4, com_api: bool = True, agora: datetime | None = None) -> None:
    """Visão de cada canal para acompanhar a escala: login, teto, pausa, fila, últimos eventos,
    views e de onde elas vêm. Feito para ser lido por gente e pelo Claude em cada sessão."""
    agora = agora or datetime.now(timezone.utc)
    grupos = planos_por_canal(planos)
    videos = _videos_por_canal(planos)
    nomes = list(dict.fromkeys([*grupos, *videos, *canais_com_login()]))
    print(f"painel {_local(agora)}  (teto considerado: {max_24h}/24h por canal)")
    agenda = agenda_envio(planos, agora)
    cr = _ler_dados("cr_estado.json")
    if not cr:
        auto = "DESLIGADO (falta o cookie: .data/cr_cookie.txt + `python -m app.vps enviar --sem-clipes`)"
    elif cr.get("sessao") == "ok":
        auto = f"ligado, sessão ok (conferida {_local(_quando_iso(cr['em']))})"
    else:
        auto = (f"PARADO << sessão vencida ({cr.get('detalhe', '')}): cole cookie novo em .data/cr_cookie.txt "
                f"e mande com `python -m app.vps enviar --sem-clipes`")
    print(f"\nenvio automático à campanha: {auto}")
    print(f">> MANDAR NA CONTENT REWARDS (até {int(PRAZO_ENVIO.total_seconds() // 60)} min depois de ir ao ar): "
          f"{len(agenda) or 'nada nas próximas horas'}")
    for item in agenda:
        prazo = (item["publica"] + PRAZO_ENVIO).astimezone(FUSO_DONO)
        if item["auto"] in ("enviado", "duplicado"):
            marca = "ok (automático)"
        elif item["agora"]:
            marca = f"AGORA, até {prazo:%H:%M}"
        else:
            marca = _local(item["publica"])
        extra = f"  [{item['auto']}]" if item["auto"] and item["auto"] not in ("enviado", "duplicado") else ""
        print(f"   {marca:18} {item['canal']:8} {item['campanha']:11} {item['clipe']:30} {item['url']}{extra}")
    for nome in nomes:
        usar_canal(nome)
        do_canal = grupos.get(nome, [])
        print(f"\n== canal {nome}: {_login_info(nome, agora)}")
        campanhas = ", ".join(p.stem for p in do_canal) or "nenhuma (não recebe posts)"
        print(f"   campanhas: {campanhas}")
        recentes = enviados_24h(planos, agora=agora, canal=nome)
        vaga = "livre agora" if len(recentes) < max_24h else f"próxima às {_vaga_em(recentes, max_24h).astimezone(FUSO_DONO):%H:%M (%d/%m)}"
        pausa = pausada_ate(agora, canal=nome)
        print(f"   teto: {len(recentes)}/{max_24h} nas últimas 24h, {vaga}; "
              f"pausa: {'até ' + _local(pausa) if pausa else 'não'}")
        if do_canal:
            FORA_DA_FILA.clear()
            ordem, ultimo = montar_fila(do_canal, canal=nome, historico=planos)
            por_campanha: dict[str, int] = {}
            for plano, _, _, _ in ordem:
                chave = Path(plano["saida_dir"]).parent.name
                por_campanha[chave] = por_campanha.get(chave, 0) + 1
            detalhe = ", ".join(f"{k} {v}" for k, v in por_campanha.items())
            print(f"   fila: {len(ordem)} renderizados pendentes ({detalhe or '-'}); último agendado {_local(ultimo)}")
            for chave, motivo in FORA_DA_FILA.items():
                print(f"   fora da fila: {chave}: {motivo}")
        ultimos = eventos(nome, ultimos=200)
        rodadas = [e for e in ultimos if e["tipo"] in ("rodada", "teto", "pausado", "vazia", "erro")]
        if rodadas:
            e = rodadas[-1]
            extra = ", ".join(f"{k}={v}" for k, v in e.items() if k not in ("em", "canal", "tipo", "mensagem"))
            print(f"   última rodada: {_local(_quando_iso(e['em']))} {e['tipo']} {extra}".rstrip())
        limites = [e for e in ultimos if e["tipo"] == "erro" and e.get("erro") == "upload"]
        if limites:
            print(f"   limite do canal já visto: recusou depois de {limites[-1].get('aceitos_24h')} envios em 24h "
                  f"({_local(_quando_iso(limites[-1]['em']))})")
        ids = videos.get(nome, {})
        if not com_api or not ids:
            continue
        try:
            stats = _estatisticas(list(ids))
        except SystemExit as erro:
            print(f"   API: {erro}")
            continue
        publicos = [(int((i.get("statistics") or {}).get("viewCount") or 0), ids[v]) for v, i in stats.items()
                    if (i.get("status") or {}).get("privacyStatus") == "public"]
        agendados = sum(1 for i in stats.values() if (i.get("status") or {}).get("publishAt"))
        publicos.sort(reverse=True)
        total = sum(v for v, _ in publicos)
        melhores = ", ".join(f"{n} {v}" for v, n in publicos[:3])
        print(f"   vídeos: {len(publicos)} públicos, {agendados} agendados; views {total}; "
              f"média {total / len(publicos) if publicos else 0:.1f}; melhores: {melhores or '-'}")
        prontos = prontos_para_enviar(stats, ids)
        if prontos:
            print(f"   >> PRONTOS PARA ENVIAR NA CAMPANHA (>= {MIN_ENVIO} views): {len(prontos)}")
            for views, clipe, url in prontos:
                print(f"      {clipe} {views}  {url}")
        try:
            inicio = (agora - timedelta(days=28)).date().isoformat()
            origem = _relatorio(startDate=inicio, endDate=agora.date().isoformat(), metrics="views",
                                dimensions="insightTrafficSourceType")
        except SystemExit as erro:
            print(f"   origem (28d): indisponível ({str(erro)[:120]})")
            continue
        soma = sum(v for _, v in origem) or 0
        shorts = sum(v for t, v in origem if t == "SHORTS")
        fontes = ", ".join(f"{t.lower()} {v}" for t, v in sorted(origem, key=lambda r: -r[1]))
        feed = f"{shorts / soma:.0%}" if soma else "-"
        print(f"   origem (28d, ~2 dias de atraso): feed de Shorts {feed}; {fontes or 'sem dados'}")


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # console do Windows é cp1252
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    def com_canal(nome: str, **kw):
        sp = sub.add_parser(nome, **kw)
        sp.add_argument("--canal", default=CANAL_PADRAO, help=f"qual canal (padrão: {CANAL_PADRAO}, o @sixgtacut)")
        return sp

    com_canal("login")
    com_canal("canal")
    ban = com_canal("banner", help="sobe e aplica o banner do canal (JPEG/PNG, 2560x1440)")
    ban.add_argument("imagem", type=Path)
    org = com_canal("organizar")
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
    fl.add_argument("--horarios", help="horas fixas no fuso do dono (ex.: 13:00,16:00,19:00,22:00); substitui --a-cada/--janela")
    fl.add_argument("--com", help="só clipes cujo id contém isso (ex.: v2)")
    fl.add_argument("--max-24h", type=int, default=4, help="teto de envios nas últimas 24h POR CANAL, somando as campanhas dele")
    fl.add_argument("--dry-run", action="store_true", help="só mostra o que enviaria, sem chamar a API")
    an = sub.add_parser("analise", help="retenção e origem das views (feed de Shorts etc.)")
    an.add_argument("planos", type=Path, nargs="+")
    st = sub.add_parser("status")
    st.add_argument("plano", type=Path)
    pn = sub.add_parser("painel", help="login, teto, pausa, fila, views e origem de cada canal")
    pn.add_argument("planos", type=Path, nargs="+")
    pn.add_argument("--max-24h", type=int, default=4)
    pn.add_argument("--sem-api", action="store_true", help="só o que está no disco, sem chamar o YouTube")
    args = parser.parse_args(argv)

    if getattr(args, "canal", None):
        usar_canal(args.canal)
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
        fila(args.planos, args.max, args.fuso, args.a_cada, janela, args.com, args.dry_run, args.max_24h,
             horarios=ler_horarios(args.horarios))
    elif args.cmd == "analise":
        analise(args.planos)
    elif args.cmd == "status":
        status(args.plano)
    elif args.cmd == "banner":
        banner(args.imagem)
    elif args.cmd == "painel":
        painel(args.planos, args.max_24h, com_api=not args.sem_api)
    return 0


if __name__ == "__main__":
    sys.exit(main())
