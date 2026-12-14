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
ARGS = shlex.split(os.environ.get("FILA_ARGS", "--max 4 --max-24h 4 --horarios 13:00,16:00,19:00,22:00"))
_rodando = threading.Lock()

# O que o PC pode mandar (PUT) e o que pode ser lido de volta (GET). Logins e o cliente do
# Google entram mas nunca saem.
_ENVIAVEL = re.compile(
    r"^(campanhas/[a-z0-9_-]+/saida/[A-Za-z0-9._-]+\.mp4"
    r"|campanhas/[a-z0-9_-]+/saida/publicados\.json"
    r"|contas/[a-z0-9_-]+\.json|youtube_local\.json|google_client\.json"
    r"|eventos\.jsonl|fila_pausa(_[a-z0-9_-]+)?\.json)$"
)
_LEGIVEL = re.compile(r"^(campanhas/[a-z0-9_-]+/saida/publicados\.json|eventos\.jsonl|fila\.log|fila_pausa(_[a-z0-9_-]+)?\.json)$")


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


def proxima_rodada(agora: datetime) -> datetime:
    agora = agora.astimezone(FUSO)
    for dia in range(2):
        for hora in sorted(HORAS):
            momento = (agora + timedelta(days=dia)).replace(hour=hora, minute=0, second=0, microsecond=0)
            if momento > agora:
                return momento
    raise ValueError("FILA_HORAS vazio")


def executar(*args: str, timeout: int = 3600) -> tuple[int, str]:
    """Roda `python -m app.yt ...` em outro processo (SystemExit e prints não derrubam o servidor)."""
    proc = subprocess.run(
        [sys.executable, "-m", "app.yt", *args], cwd=APP_DIR, capture_output=True, text=True,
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
