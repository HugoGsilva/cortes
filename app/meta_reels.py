"""Registros locais das confirmações vistas no Business Suite. Não envia posts."""
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

PERFIS = {"facebook": "Garagem da Luzinha", "instagram": "garagemdaluzinha"}
ARQUIVO = "meta-reels.json"


def link_achado(produto: int, rede: str) -> str:
    if rede not in PERFIS or type(produto) is not int or produto < 1:
        raise ValueError("Destino ou achado inválido.")
    return f"https://achadosluzinha.shulas.cloud/?o={rede}#a{produto}"


def _hash(video: Path):
    with video.open("rb") as arquivo:
        return hashlib.file_digest(arquivo, "sha256").hexdigest()


def conferir_disponivel(pacote: Path, video: Path) -> str:
    """Usar antes de abrir o compositor. Em caso de conflito, conferir a fila."""
    if video.parent.resolve() != pacote.resolve() or video.is_symlink() or video.suffix.lower() != ".mp4":
        raise ValueError("Use um MP4 do próprio pacote.")
    if (pacote / ARQUIVO).exists():
        raise ValueError("Pacote já registrado na Meta. Verifique a fila antes de reenviar.")
    digest = _hash(video)
    for reg in pacote.parent.glob("*/" + ARQUIVO):
        if json.loads(reg.read_text(encoding="utf-8"))["sha256"] == digest:
            raise ValueError("Este vídeo já foi registrado em outro pacote da Meta.")
    return digest


def registrar_programacao(pacote: Path, video: Path, produto: int, horario: datetime,
                          legendas: dict[str, str], *, perfis: dict[str, str]):
    """Após conferir as duas linhas em Programados, guardar o recibo sem sobrescrever."""
    if perfis != PERFIS or legendas.keys() != PERFIS.keys() or horario.utcoffset() is None:
        raise ValueError("Confira os perfis, as legendas e o fuso.")
    digest = conferir_disponivel(pacote, video)
    redes = {}
    for rede, nome in perfis.items():
        link = link_achado(produto, rede)
        if link not in legendas[rede].splitlines() or "#publi" not in legendas[rede].split():
            raise ValueError("Confira o link e a divulgação da comissão.")
        redes[rede] = {"perfil": nome, "legenda": legendas[rede], "link": link}
    dados = {"video": video.name, "sha256": digest, "produto": produto,
             "programado_para": horario.isoformat(),
             "utc": horario.astimezone(timezone.utc).isoformat(),
             "conferido_em": datetime.now(timezone.utc).isoformat(), "redes": redes}
    with (pacote / ARQUIVO).open("x", encoding="utf-8") as arq:
        json.dump(dados, arq, indent=2, ensure_ascii=False)
        arq.write("\n")


def registrar_publicado(pacote: Path, rede: str, perfil: str, url: str):
    """Conferir cada publicação em separado. Salvar apenas o link público sem rastreadores."""
    dados = json.loads((pacote / ARQUIVO).read_text(encoding="utf-8"))
    if rede not in PERFIS or perfil != PERFIS[rede] or perfil != dados["redes"][rede]["perfil"]:
        raise ValueError("Perfil divergente.")
    partes = urlsplit(url)
    dominio = f"{rede}.com"
    if (partes.scheme != "https" or partes.netloc not in {dominio, "www." + dominio}
            or not re.fullmatch(r"/(?:reel|reels)/[a-zA-Z0-9_-]+/?", partes.path)):
        raise ValueError("Esperado um link público do Reel da rede selecionada.")
    recibo = {"perfil": perfil, "sha256": dados["sha256"],
              "url": partes._replace(query="", fragment="").geturl(),
              "conferido_em": datetime.now(timezone.utc).isoformat()}
    with (pacote / f"meta-{rede}-publicado.json").open("x", encoding="utf-8") as arq:
        json.dump(recibo, arq, indent=2, ensure_ascii=False)
        arq.write("\n")
