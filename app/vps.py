"""Fala com a fila que roda no servidor (cortes.hugogsilva.dev) a partir do PC.

O servidor posta; o PC renderiza, faz o login semanal e guarda uma cópia (backup) do estado.
Configuração em .data/vps.json (fora do git): {"url": "https://cortes.hugogsilva.dev", "token": "..."}.

    python -m app.vps estado                 # fila ligada?, próxima rodada, planos
    python -m app.vps painel [--sem-api]     # o painel de sempre, calculado no servidor
    python -m app.vps enviar                 # clipes novos + logins (depois de renderizar ou do login semanal)
    python -m app.vps enviar --estado        # também publicados/eventos/pausas (só com a fila do servidor desligada)
    python -m app.vps baixar                 # traz publicados/eventos/log do servidor para .data (backup)
    python -m app.vps dry-run                # o que a próxima rodada faria
    python -m app.vps ativar | desativar
    python -m app.vps buffer [--agendar]     # Instagram/Pinterest: simula ou completa a fila do Buffer
    python -m app.vps buffer --configurar    # manda a chave do Buffer, os textos e a ordem (recibos só na 1ª vez)
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from app.musica import carregar_plano

DADOS = Path(".data")
CONFIG = DADOS / "vps.json"
LOGINS = ["youtube_local.json", "google_client.json", "cr_cookie.txt"]  # + contas/*.json; cr_cookie = sessão do Content Rewards


def _config() -> dict:
    if not CONFIG.is_file():
        raise SystemExit(f"falta {CONFIG} com url e token do servidor")
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def _pedir(metodo: str, rota: str, *, dados=None, tamanho: int | None = None, json_corpo: dict | None = None,
           timeout: int = 600) -> bytes:
    conf = _config()
    headers = {"Authorization": f"Bearer {conf['token']}"}
    if json_corpo is not None:
        dados = json.dumps(json_corpo).encode()
        headers["Content-Type"] = "application/json"
    if tamanho is not None:
        headers["Content-Length"] = str(tamanho)
        headers["Content-Type"] = "application/octet-stream"
    req = urllib.request.Request(conf["url"].rstrip("/") + rota, data=dados, method=metodo, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as erro:
        raise SystemExit(f"servidor recusou {metodo} {rota.split('?')[0]} ({erro.code}): {erro.read().decode('utf-8', 'replace')[:300]}") from erro


def _q(caminho: str) -> str:
    return urllib.parse.quote(caminho, safe="")


def remoto_de(plano: dict, nome: str) -> str:
    """Caminho no servidor de um arquivo da saída do plano (campanhas/<campanha>/saida/<nome>)."""
    return f"campanhas/{Path(plano['saida_dir']).parent.name}/saida/{nome}"


def _planos() -> list[Path]:
    return sorted(Path("campanhas").glob("*.json"))


PARTE = 8 * 1024 * 1024  # bem abaixo do que sobe em ~60 s (o proxy do Dokploy corta requisições mais longas)


def _subir(local: Path, remoto: str) -> None:
    tamanho = local.stat().st_size
    partes = max(1, -(-tamanho // PARTE))
    with local.open("rb") as arquivo:
        for i in range(partes):
            bloco = arquivo.read(PARTE)
            for tentativa in range(3):
                try:
                    _pedir("PUT", f"/fila/arquivo?caminho={_q(remoto)}&parte={i}&ultima={'true' if i == partes - 1 else 'false'}",
                           dados=bloco, tamanho=len(bloco), timeout=120)
                    break
                except (urllib.error.URLError, TimeoutError, ConnectionError) as erro:
                    if tentativa == 2:
                        raise SystemExit(f"falhou ao mandar {remoto} (parte {i + 1}/{partes}): {erro}") from erro


def estado() -> dict:
    return json.loads(_pedir("GET", "/fila/estado"))


def enviar(com_estado: bool = False, clipes: bool = True) -> None:
    if com_estado and estado()["ativa"]:
        raise SystemExit("a fila do servidor está LIGADA: mandar publicados/eventos agora apagaria o que ela registrou. "
                         "Desative antes (python -m app.vps desativar) ou mande sem --estado.")
    la = json.loads(_pedir("GET", "/fila/lista"))
    subidos = 0
    if clipes:
        for caminho in _planos():
            plano, lista_clipes = carregar_plano(caminho)
            saida = Path(plano["saida_dir"])
            registro = saida / "publicados.json"
            feitos = json.loads(registro.read_text(encoding="utf-8")) if registro.is_file() else {}
            for clipe in lista_clipes:
                if clipe.id in feitos:
                    continue  # já foi para o YouTube: o servidor não precisa do arquivo
                local = saida / f"{clipe.id}.mp4"
                remoto = remoto_de(plano, local.name)
                if local.is_file() and la.get(remoto) != local.stat().st_size:
                    print(f"> {remoto} ({local.stat().st_size // 1_000_000} MB)", flush=True)
                    _subir(local, remoto)
                    subidos += 1
    logins = [DADOS / n for n in LOGINS] + sorted((DADOS / "contas").glob("*.json"))
    for local in logins:
        if local.is_file():
            _subir(local, local.relative_to(DADOS).as_posix())
    print(f"ok: {subidos} clipe(s) enviados; {sum(p.is_file() for p in logins)} arquivo(s) de login atualizados")
    if com_estado:
        n = 0
        for caminho in _planos():
            plano, _ = carregar_plano(caminho)
            local = Path(plano["saida_dir"]) / "publicados.json"
            if local.is_file():
                _subir(local, remoto_de(plano, "publicados.json"))
                n += 1
        extras = [DADOS / "eventos.jsonl", *sorted(DADOS.glob("fila_pausa*.json"))]
        for local in extras:
            if local.is_file():
                _subir(local, local.name)
                n += 1
        print(f"ok: estado enviado ({n} arquivo(s))")


def baixar() -> None:
    """Cópia de segurança: o servidor é a fonte da verdade, o PC só espelha."""
    la = json.loads(_pedir("GET", "/fila/lista"))
    n = 0
    for caminho in _planos():
        plano, _ = carregar_plano(caminho)
        remoto = remoto_de(plano, "publicados.json")
        if remoto in la:
            destino = Path(plano["saida_dir"]) / "publicados.json"
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_bytes(_pedir("GET", f"/fila/arquivo?caminho={_q(remoto)}"))
            n += 1
    for nome in ["eventos.jsonl", "fila.log", "cr_envios.json", "cr_estado.json", "redes/lote4/recibos.json", *[k for k in la if k.startswith("fila_pausa")]]:
        if nome in la:
            destino = DADOS / ("fila_vps.log" if nome == "fila.log" else nome)
            destino.write_bytes(_pedir("GET", f"/fila/arquivo?caminho={_q(nome)}"))
            n += 1
    for pausa in DADOS.glob("fila_pausa*.json"):
        if pausa.name not in la:
            pausa.unlink()  # pausa que já venceu no servidor
    print(f"ok: {n} arquivo(s) copiados do servidor para {DADOS}")


def configurar_buffer() -> None:
    """A chave sai do cofre do Windows direto para o servidor (nunca é impressa) e não pode ser lida de volta."""
    from app import buffer_rascunho
    la = json.loads(_pedir("GET", "/fila/lista"))
    lote = DADOS / "redes" / "lote4"
    for local in [lote / "posts.txt", *sorted(lote.glob("ordem*.txt"))]:
        _subir(local, local.relative_to(DADOS).as_posix())
    recibos = "redes/lote4/recibos.json"
    if recibos not in la:  # depois da primeira vez, os recibos do servidor é que valem
        _subir(DADOS / recibos, recibos)
    corpo = json.dumps(buffer_rascunho.conexao_local()).encode()
    _pedir("PUT", "/fila/arquivo?caminho=buffer.json", dados=corpo, tamanho=len(corpo), timeout=120)
    print("ok: Buffer configurado no servidor")


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("estado")
    pn = sub.add_parser("painel")
    pn.add_argument("--sem-api", action="store_true")
    en = sub.add_parser("enviar")
    en.add_argument("--estado", action="store_true", help="também publicados/eventos/pausas (fila do servidor desligada)")
    en.add_argument("--sem-clipes", action="store_true")
    sub.add_parser("baixar")
    sub.add_parser("dry-run")
    sub.add_parser("ativar")
    ac = sub.add_parser("achados", help="visitas e cliques da página de achados")
    ac.add_argument("--dias", type=int, default=7)
    sub.add_parser("desativar")
    bu = sub.add_parser("buffer", help="fila do Instagram e do Pinterest da Luzinha")
    bu.add_argument("--agendar", action="store_true")
    bu.add_argument("--configurar", action="store_true")
    args = parser.parse_args(argv)

    if args.cmd == "estado":
        print(json.dumps(estado(), ensure_ascii=False, indent=2))
    elif args.cmd == "painel":
        print(_pedir("GET", f"/fila/painel?api={'false' if args.sem_api else 'true'}").decode("utf-8"))
    elif args.cmd == "enviar":
        enviar(com_estado=args.estado, clipes=not args.sem_clipes)
    elif args.cmd == "baixar":
        baixar()
    elif args.cmd == "dry-run":
        print(_pedir("POST", "/fila/rodada?dry_run=true", dados=b"").decode("utf-8"))
    elif args.cmd == "achados":
        print(_pedir("GET", f"/achados/stats?dias={args.dias}").decode("utf-8"), end="")
    elif args.cmd == "buffer":
        if args.configurar:
            configurar_buffer()
        print(_pedir("POST", f"/fila/buffer?agendar={'true' if args.agendar else 'false'}", dados=b"", timeout=1800).decode("utf-8"))
    elif args.cmd in ("ativar", "desativar"):
        print(json.loads(_pedir("POST", "/fila/ativa", json_corpo={"ativa": args.cmd == "ativar"})))
    return 0


if __name__ == "__main__":
    sys.exit(main())
