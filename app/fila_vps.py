"""Fila de Shorts das campanhas rodando no servidor (antes era a tarefa `cortes-fila` do Windows).

O código é o mesmo `python -m app.yt`; aqui só se decide quando rodar e onde ficam os arquivos.
Tudo fica em DATA_DIR/fila, que o entrypoint expõe como /app/.data (o caminho que os planos usam):
clipes prontos, publicados.json, logins dos canais, eventos e pausas. O PC renderiza e manda os
clipes e os logins com `python -m app.vps enviar`; o servidor só posta.

A fila começa desligada: liga com POST /fila/ativa depois de conferir o dry-run, para nunca
postar em dobro com o PC.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

APP_DIR = Path(__file__).resolve().parent.parent
HORAS = [int(h) for h in os.environ.get("FILA_HORAS", "6,12,16,20").split(",") if h.strip()]
FUSO = ZoneInfo(os.environ.get("FILA_FUSO", "America/Sao_Paulo"))
# Publica só nos horários em que o dono manda os links (o Content Rewards aceita até 30 min depois).
ARGS = shlex.split(os.environ.get("FILA_ARGS", "--max 6 --max-24h 6 --horarios 01:00,10:00,13:00,16:00,19:00,22:00"))
_rodando = threading.Lock()

# O que o PC pode mandar (PUT) e o que pode ser lido de volta (GET). Logins e o cliente do
# Google entram mas nunca saem.
_ENVIAVEL = re.compile(
    r"^(campanhas/[a-z0-9_-]+/saida/[A-Za-z0-9._-]+\.mp4"
    r"|campanhas/[a-z0-9_-]+/saida/publicados\.json"
    r"|contas/[a-z0-9_-]+\.json|youtube_local\.json|google_client\.json"
    r"|eventos\.jsonl|fila_pausa(_[a-z0-9_-]+)?\.json|cr_cookie\.txt"
    r"|buffer\.json|redes/lote4/(posts\.txt|ordem\d+\.txt|recibos\.json))$"
)
_LEGIVEL = re.compile(r"^(campanhas/[a-z0-9_-]+/saida/publicados\.json|eventos\.jsonl|fila\.log|fila_pausa(_[a-z0-9_-]+)?\.json"
                      r"|cr_envios\.json|cr_estado\.json|redes/lote4/(posts\.txt|ordem\d+\.txt|recibos\.json))$")


def pasta(data_dir: Path) -> Path:
    destino = data_dir / "fila"
    destino.mkdir(parents=True, exist_ok=True)
    return destino


def caminho_seguro(data_dir: Path, relativo: str, *, escrita: bool) -> Path:
    regra = _ENVIAVEL if escrita else _LEGIVEL
    if not regra.fullmatch(relativo or ""):
        raise ValueError(f"caminho não permitido: {relativo!r}")
    return pasta(data_dir) / relativo


def gravar(data_dir: Path, relativo: str, pedacos) -> int:
    """Grava em arquivo temporário e troca no fim: um envio cortado não deixa clipe pela metade."""
    destino = caminho_seguro(data_dir, relativo, escrita=True)
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_name(destino.name + ".parcial")
    total = 0
    with tmp.open("wb") as arquivo:
        for pedaco in pedacos:
            arquivo.write(pedaco)
            total += len(pedaco)
    tmp.replace(destino)
    return total


def lista(data_dir: Path) -> dict:
    """Clipes e arquivos de estado que já estão no servidor (nome -> bytes)."""
    raiz = pasta(data_dir)
    itens = {}
    for arquivo in raiz.rglob("*"):
        if arquivo.is_file() and not arquivo.name.endswith(".parcial"):
            relativo = arquivo.relative_to(raiz).as_posix()
            if _ENVIAVEL.fullmatch(relativo) or _LEGIVEL.fullmatch(relativo):
                itens[relativo] = arquivo.stat().st_size
    return itens


def planos() -> list[str]:
    return sorted(p.relative_to(APP_DIR).as_posix() for p in (APP_DIR / "campanhas").glob("*.json"))


def _arquivo_ativa(data_dir: Path) -> Path:
    return pasta(data_dir) / "fila_ativa.json"


def ativa(data_dir: Path) -> bool:
    arquivo = _arquivo_ativa(data_dir)
    return arquivo.is_file() and bool(json.loads(arquivo.read_text(encoding="utf-8")).get("ativa"))


def definir_ativa(data_dir: Path, valor: bool) -> None:
    _arquivo_ativa(data_dir).write_text(
        json.dumps({"ativa": valor, "desde": datetime.now(FUSO).isoformat(timespec="seconds")}), encoding="utf-8"
    )


def proxima_rodada(agora: datetime, horas: list[int] | None = None) -> datetime:
    agora = agora.astimezone(FUSO)
    for dia in range(2):
        for hora in sorted(horas or HORAS):
            momento = (agora + timedelta(days=dia)).replace(hour=hora, minute=0, second=0, microsecond=0)
            if momento > agora:
                return momento
    raise ValueError("FILA_HORAS vazio")


def executar(*args: str, timeout: int = 3600, modulo: str = "app.yt") -> tuple[int, str]:
    """Roda `python -m app.yt ...` em outro processo (SystemExit e prints não derrubam o servidor)."""
    proc = subprocess.run(
        [sys.executable, "-m", modulo, *args], cwd=APP_DIR, capture_output=True, text=True,
        timeout=timeout, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def rodada(data_dir: Path, *, dry_run: bool = False) -> str:
    if not _rodando.acquire(blocking=False):
        return "= já tem uma rodada em andamento"
    try:
        codigo, saida = executar("fila", *planos(), *ARGS, *(["--dry-run"] if dry_run else []))
    finally:
        _rodando.release()
    if not dry_run:
        with (pasta(data_dir) / "fila.log").open("a", encoding="utf-8") as log:
            log.write(f"===== {datetime.now(FUSO):%d/%m/%Y %H:%M:%S} (servidor, saída {codigo})\n{saida}\n")
    return saida


def painel(com_api: bool = True) -> str:
    return executar("painel", *planos(), *_args_teto(), *([] if com_api else ["--sem-api"]), timeout=300)[1]


def _args_teto() -> list[str]:
    """O painel só entende o --max-24h dos argumentos da fila."""
    if "--max-24h" in ARGS:
        i = ARGS.index("--max-24h")
        return ARGS[i:i + 2]
    return []


def run_forever(data_dir: Path) -> None:
    while True:
        alvo = proxima_rodada(datetime.now(FUSO))
        while (falta := (alvo - datetime.now(FUSO)).total_seconds()) > 0:
            time.sleep(min(falta, 60))
        if ativa(data_dir):
            try:
                rodada(data_dir)
            except Exception as erro:  # a fila nunca pode matar a thread do agendador
                with (pasta(data_dir) / "fila.log").open("a", encoding="utf-8") as log:
                    log.write(f"===== {datetime.now(FUSO):%d/%m/%Y %H:%M:%S} erro no servidor: {erro!r}\n")
        time.sleep(1)


# ---------- Instagram e Pinterest da Luzinha, pelo Buffer ----------

BUFFER_HORAS = [int(h) for h in os.environ.get("BUFFER_HORAS", "9,15,22").split(",") if h.strip()]
_buffer = threading.Lock()


def buffer(data_dir: Path, *, agendar: bool = False) -> str:
    if not (pasta(data_dir) / "buffer.json").is_file():
        return "= Buffer sem chave no servidor"
    if not _buffer.acquire(blocking=False):
        return "= já tem um reabastecimento em andamento"
    try:
        codigo, saida = executar(*(["--agendar"] if agendar else []), modulo="app.buffer_fila", timeout=1800)
    finally:
        _buffer.release()
    if agendar:
        with (pasta(data_dir) / "fila.log").open("a", encoding="utf-8") as log:
            log.write(f"===== {datetime.now(FUSO):%d/%m/%Y %H:%M:%S} (buffer, saída {codigo})\n{saida}\n")
    return saida


def run_buffer(data_dir: Path) -> None:
    """Completa os 10 agendados de cada canal algumas vezes por dia, depois dos horários de post."""
    while True:
        alvo = proxima_rodada(datetime.now(FUSO), BUFFER_HORAS)
        while (falta := (alvo - datetime.now(FUSO)).total_seconds()) > 0:
            time.sleep(min(falta, 60))
        try:
            if (pasta(data_dir) / "buffer.json").is_file():
                buffer(data_dir, agendar=True)
        except Exception as erro:  # nunca derruba a thread
            with (pasta(data_dir) / "fila.log").open("a", encoding="utf-8") as log:
                log.write(f"===== {datetime.now(FUSO):%d/%m/%Y %H:%M:%S} erro no buffer: {type(erro).__name__}\n")
        time.sleep(1)


# ---------- envio automático do link para a campanha (Content Rewards) ----------

ENVIO_A_CADA = int(os.environ.get("CR_A_CADA", "90"))  # segundos entre passadas
PRAZO_CR = timedelta(minutes=28)  # o site aceita até 30 min depois de o vídeo ficar público; 2 de folga
CHECAR_SESSAO = timedelta(hours=3)


def _ler_json(arquivo: Path, padrao):
    try:
        return json.loads(arquivo.read_text(encoding="utf-8")) if arquivo.is_file() else padrao
    except ValueError:
        return padrao  # o app.yt pode estar no meio de uma gravação; tenta na próxima passada


def _gravar_json(arquivo: Path, dados) -> None:
    tmp = arquivo.with_name(arquivo.name + ".tmp")
    tmp.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(arquivo)


def _evento_cr(data_dir: Path, **dados) -> None:
    from datetime import timezone
    linha = {"em": datetime.now(timezone.utc).isoformat(timespec="seconds"), "tipo": "cr", **dados}
    with (pasta(data_dir) / "eventos.jsonl").open("a", encoding="utf-8") as arquivo:
        arquivo.write(json.dumps(linha, ensure_ascii=False) + "\n")


def video_publico(video_id: str) -> bool:
    """oEmbed só responde para vídeo público (ou não listado, que não usamos): sem login nem cota."""
    import urllib.error
    import urllib.parse
    import urllib.request
    alvo = urllib.parse.quote(f"https://www.youtube.com/shorts/{video_id}", safe="")
    try:
        with urllib.request.urlopen(f"https://www.youtube.com/oembed?format=json&url={alvo}", timeout=20) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError):
        return False


def a_enviar(data_dir: Path, agora: datetime, envios: dict) -> list[dict]:
    """Vídeos que foram ao ar nos últimos 28 min e ainda não foram para a campanha."""
    itens = []
    for relativo in planos():
        plano = _ler_json(APP_DIR / relativo, {})
        from app.cr import campanha_de
        campanha = campanha_de(plano.get("url"))
        if not campanha:
            continue
        nome = Path(plano.get("saida_dir", "")).parent.name
        feitos = _ler_json(pasta(data_dir) / "campanhas" / nome / "saida" / "publicados.json", {})
        for clipe, info in feitos.items():
            if "estacionado" in info or not info.get("video_id"):
                continue
            try:
                publica = datetime.fromisoformat(str(info["publica_em"]).replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            feito = envios.get(info["video_id"], {})
            if feito.get("estado") in ("enviado", "duplicado", "recusado", "fechada"):
                continue
            if agora - PRAZO_CR <= publica <= agora:
                itens.append({"video_id": info["video_id"], "url": info["url"], "clipe": clipe, "campanha": nome,
                              "campanha_id": campanha, "canal": info.get("canal") or plano.get("canal") or "gta",
                              "publica_em": info["publica_em"]})
    return itens


def passada_envios(data_dir: Path, agora: datetime | None = None, *, publico=video_publico, cr=None) -> list[str]:
    """Uma passada: manda para a campanha o que acabou de ir ao ar. Devolve as linhas para o log."""
    if cr is None:
        from app import cr
    agora = agora or datetime.now(FUSO)
    raiz = pasta(data_dir)
    cookie = raiz / "cr_cookie.txt"
    if os.environ.get("CR_ENVIO", "on") == "off" or not cookie.is_file():
        return []
    envios = _ler_json(raiz / "cr_envios.json", {})
    estado = _ler_json(raiz / "cr_estado.json", {})
    sessao = cr.Sessao(cookie.read_text(encoding="utf-8"), raiz / "cr_sessao.json")
    linhas = []
    pendentes = a_enviar(data_dir, agora, envios)
    if estado.get("sessao", "ok") != "ok" and estado.get("cookie") == cookie.stat().st_mtime and pendentes:
        # sessão já recusada e o dono ainda não mandou cookie novo: não insiste, só avisa
        return [f"! {len(pendentes)} vídeo(s) no ar sem envio automático: sessão do Content Rewards vencida"]
    for item in pendentes:
        if not publico(item["video_id"]):
            continue  # o YouTube ainda não virou o agendado para público; tenta na próxima passada
        try:
            aberta = cr.campanha_aberta(item["campanha_id"])
            resultado = cr.enviar(sessao, item["campanha_id"], item["url"]) if aberta else {"estado": "fechada"}
        except Exception as erro:  # rede, site fora do ar: tenta de novo na próxima passada
            resultado = {"estado": "erro", "erro": repr(erro)[:300]}
        envios[item["video_id"]] = {**item, **resultado, "em": agora.isoformat(timespec="seconds")}
        _evento_cr(data_dir, canal=item["canal"], campanha=item["campanha"], clipe=item["clipe"],
                   estado=resultado["estado"], **({"erro": resultado["erro"]} if "erro" in resultado else {}))
        linhas.append(f"{'>' if resultado['estado'] in ('enviado', 'duplicado') else '!'} campanha {item['campanha']}: "
                      f"{item['clipe']} {resultado['estado']}{' ' + resultado['erro'] if 'erro' in resultado else ''}")
        if resultado["estado"] == "sessao":
            estado = {"sessao": "vencida", "em": agora.isoformat(timespec="seconds"), "cookie": cookie.stat().st_mtime}
            break
        if resultado["estado"] in ("enviado", "duplicado"):
            estado = {"sessao": "ok", "em": agora.isoformat(timespec="seconds"), "cookie": cookie.stat().st_mtime,
                      "ultimo_envio": agora.isoformat(timespec="seconds")}
    if not pendentes:
        visto = estado.get("em")
        if not visto or agora - datetime.fromisoformat(visto) > CHECAR_SESSAO or estado.get("cookie") != cookie.stat().st_mtime:
            exemplo = next(iter(_campanhas_ids()), None)
            if exemplo:
                try:
                    resposta = cr.checar(sessao, exemplo)
                except Exception as erro:
                    resposta = f"erro {erro!r}"[:200]
                estado = {**estado, "sessao": "ok" if resposta == "ok" else "vencida", "detalhe": resposta,
                          "em": agora.isoformat(timespec="seconds"), "cookie": cookie.stat().st_mtime}
                if resposta != "ok":
                    linhas.append(f"! sessão do Content Rewards: {resposta}")
    _gravar_json(raiz / "cr_envios.json", envios)
    _gravar_json(raiz / "cr_estado.json", estado)
    return linhas


def _campanhas_ids() -> list[str]:
    from app.cr import campanha_de
    ids = [campanha_de(_ler_json(APP_DIR / r, {}).get("url")) for r in planos()]
    return [i for i in ids if i]


def run_envios(data_dir: Path) -> None:
    while True:
        try:
            linhas = passada_envios(data_dir)
        except Exception as erro:  # nunca derruba a thread
            linhas = [f"! erro no envio automático: {erro!r}"]
        if linhas:
            with (pasta(data_dir) / "fila.log").open("a", encoding="utf-8") as log:
                log.write(f"===== {datetime.now(FUSO):%d/%m/%Y %H:%M:%S} (envio à campanha)\n" + "\n".join(linhas) + "\n")
        time.sleep(ENVIO_A_CADA)
