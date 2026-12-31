"""Mantém a fila do Buffer da Luzinha cheia (Instagram e Pinterest), na ordem de .data/redes/lote4/ordem*.txt.

    python -m app.buffer_fila              # só mostra o que faria
    python -m app.buffer_fila --agendar    # agenda até encher (10 por canal no plano grátis)

Quem agenda é o servidor (fila_vps.run_buffer); os recibos de lá são a fonte da verdade. No PC o
--agendar é recusado, para os dois não marcarem o mesmo vídeo. Do PC: `python -m app.vps buffer`.
Pula o que já tem recibo, o que já está no Buffer e o que já saiu pela Meta.
"""
import argparse
import json
import os
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from app import buffer_instagram as bi
from app import buffer_rascunho as br
from app.meta_reels import _hash

LOTE = Path(".data/redes/lote4")
FINAIS = Path(".data/campanhas/carro/saida")  # os mesmos mp4 prontos que vão para o YouTube
CONEXAO = Path(".data/buffer.json")  # só no servidor; no PC a chave fica protegida pelo Windows (DPAPI)
RECIBOS = LOTE / "recibos.json"
FUSO = ZoneInfo("America/Sao_Paulo")
SITE = "https://achadosluzinha.shulas.cloud/"
HORAS = {"instagram": (time(12, 10), time(18, 10), time(21, 10)), "pinterest": (time(11, 20), time(17, 20), time(20, 20))}
AVISO = "Posso receber comissão pela compra."
MAXIMO = 10
CARENCIA = timedelta(minutes=10)  # antes disso, um envio sem resposta ainda pode aparecer no Buffer
FILA = """query Fila($org: OrganizationId!, $canal: ChannelId!, $depois: String) {
  posts(first: 100, after: $depois, input: {organizationId:$org,filter:{channelIds:[$canal],status:[draft,scheduled,sent,sending,needs_approval,error]}}) {
    pageInfo {hasNextPage endCursor}
    edges {node {id channelId status text dueAt error {message}}}
  }
}"""


def conexao() -> dict:
    return json.loads(CONEXAO.read_text(encoding="utf-8")) if CONEXAO.is_file() else br.conexao_local()


def _gravar(recibos: dict) -> None:
    tmp = RECIBOS.with_name(RECIBOS.name + ".tmp")
    tmp.write_text(json.dumps(recibos, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(RECIBOS)


def posts() -> dict:
    saida = {}
    for linha in (LOTE / "posts.txt").read_text(encoding="utf-8").splitlines():
        ident, ns, titulo, texto = linha.split("|")
        saida[ident] = {"n": [int(n) for n in ns.split(",")], "titulo": titulo, "texto": texto}
    return saida


def ordem() -> list[str]:
    ids = [i for arq in sorted(LOTE.glob("ordem*.txt")) for i in arq.read_text(encoding="utf-8").split()]
    return list(dict.fromkeys(ids))


def link(rede: str, ns: list[int]) -> str:
    return f"{SITE}?o={rede}" + (f"#a{ns[0]}" if len(ns) == 1 else "")


def legenda(rede: str, p: dict) -> str:
    ns, url = p["n"], link(rede, p["n"])
    quais = f"Achadinho nº {ns[0]}" if len(ns) == 1 else "Achadinhos nº " + ", ".join(map(str, ns[:-1])) + f" e {ns[-1]}"
    if rede == "pinterest":
        return f"{quais} aqui 👇\n{url}\n\n{p['texto']}\n\n#publi • {AVISO}"
    onde = f"{quais} da Garagem da Luzinha, " + ("link no perfil:" if rede == "instagram" else "veja aqui:")
    tags = "\n\n#achadinhos #carro #viagemdecarro #shopee" if rede == "instagram" else ""
    return f"{p['titulo']}\n\n{p['texto']}\n\n{onde}\n{url}\n\n#publi | {AVISO}{tags}"


def proxima(depois: datetime, horas) -> datetime:
    dia = depois.astimezone(FUSO).date()
    while True:
        for h in horas:
            q = datetime.combine(dia, h, FUSO)
            if q > depois:
                return q
        dia += timedelta(days=1)


def _listar(c, canal):
    posts, depois = [], None
    while True:
        dados = br.bp._consultar(c["chave"], FILA, {"org": c["org"], "canal": canal, "depois": depois})["posts"]
        posts += [e["node"] for e in dados["edges"]]
        if not dados["pageInfo"]["hasNextPage"]:
            return posts
        if dados["pageInfo"]["endCursor"] in (None, depois):
            raise RuntimeError("O Buffer não entregou a lista completa de posts.")
        depois = dados["pageInfo"]["endCursor"]


def _resolver(rede: str, feitos: dict, fila: list[dict], todos: dict) -> None:
    """Envio que ficou sem resposta: adota o post se o Buffer o criou, ou libera o vídeo se não criou."""
    for ident, r in [x for x in feitos.items() if x[1].get("estado") == "enviando"]:
        achados = [p for p in fila if p["text"] == legenda(rede, todos[ident])]
        if len(achados) > 1:
            raise RuntimeError(f"{rede}: {ident} aparece {len(achados)} vezes no Buffer. Conferir antes de continuar.")
        if achados:
            p = achados[0]
            feitos[ident] = {"estado": p["status"], "id": p["id"], "quando": p["dueAt"] or r["quando"]}
            print(f"  + {ident}: o Buffer já tinha criado, recibo recuperado")
        elif "em" in r and datetime.now(timezone.utc) - datetime.fromisoformat(r["em"]) < CARENCIA:
            raise RuntimeError(f"{rede}: {ident} foi enviado agora há pouco, sem resposta. Tentar de novo em 10 minutos.")
        else:
            del feitos[ident]
            print(f"  + {ident}: o Buffer não criou, volta para a fila")


def _canal(c, rede):
    achados = [x for x in br.bp._consultar(c["chave"], bi.CANAIS, {"org": c["org"]})["channels"]
               if x["service"] == rede and x["name"].lstrip("@").lower() == "garagemdaluzinha"]
    if len(achados) != 1 or achados[0]["isDisconnected"] or achados[0]["isLocked"]:
        raise RuntimeError(f"Confira o canal {rede} no Buffer.")
    if rede == "pinterest" and achados[0]["id"] != c["canal"]:
        raise RuntimeError("Canal do Pinterest diferente do vínculo salvo.")
    return achados[0]["id"]


def abastecer(rede: str, agendar: bool, inicio: datetime | None = None) -> None:
    c = conexao()
    canal = _canal(c, rede)
    recibos = json.loads(RECIBOS.read_text(encoding="utf-8")) if RECIBOS.exists() else {}
    feitos = recibos.setdefault(rede, {})
    fila, todos = _listar(c, canal), posts()
    _resolver(rede, feitos, fila, todos)
    if agendar:
        _gravar(recibos)
    marcados = [p for p in fila if p["status"] in ("scheduled", "sending")]
    ultimo = max([datetime.now(timezone.utc) + timedelta(minutes=20), *([inicio] if inicio else []),
                  *(datetime.fromisoformat(p["dueAt"].replace("Z", "+00:00")) for p in marcados if p["dueAt"])])
    vagas = MAXIMO - len(marcados)
    print(f"{rede}: {len(marcados)} agendados, {vagas} vagas")
    na_meta = {json.loads(a.read_text(encoding="utf-8"))["sha256"] for a in LOTE.parent.glob("*/meta-reels.json")}
    for ident in ordem():
        if vagas <= 0:
            break
        p, video = todos[ident], FINAIS / f"{ident}.mp4"
        texto = legenda(rede, p)
        if ident in feitos or not video.is_file():
            continue
        if any(x["text"] == texto for x in fila) or (rede == "instagram" and _hash(video) in na_meta):
            print(f"  = {ident}: já existe")
            continue
        quando = proxima(ultimo, HORAS[rede])
        print(f"  > {ident}  {quando:%d/%m %H:%M}")
        ultimo, vagas = quando, vagas - 1
        if not agendar:
            continue
        feitos[ident] = {"estado": "enviando", "quando": quando.isoformat(), "em": datetime.now(timezone.utc).isoformat()}
        _gravar(recibos)
        meta = ({"instagram": {"type": "reel", "shouldShareToFeed": True, "isAiGenerated": True}} if rede == "instagram" else
                {"pinterest": {"boardServiceId": c["board_id"], "title": p["titulo"], "url": link(rede, p["n"])}})
        ativo = br.subir(c, video)
        resp = br.bp._consultar(c["chave"], br.CRIAR, {"input": {
            "channelId": canal, "text": texto, "aiAssisted": True, "saveToDraft": False, "needsApproval": False,
            "mode": "customScheduled", "schedulingType": "automatic",
            "dueAt": quando.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "assets": [{"video": {"id": ativo}}], "metadata": meta}})["createPost"]
        if resp["__typename"] != "PostActionSuccess":
            del feitos[ident]
            _gravar(recibos)
            raise RuntimeError(f"Buffer recusou {ident}: " + resp.get("message", "").replace(c["chave"], "***")[:240])
        feitos[ident] = {"estado": resp["post"]["status"], "id": resp["post"]["id"], "quando": quando.isoformat()}
        _gravar(recibos)
    if agendar:  # confere no Buffer o que ficou marcado
        reais = {p["id"]: p for p in _listar(c, canal)}
        for ident, r in feitos.items():
            p = reais.get(r["id"])
            novo = p["status"] if p else "sumiu"  # apagado à mão no Buffer: não reenvia sozinho
            if novo != r["estado"] and novo in ("sumiu", "error"):
                print(f"  ! {ident}: {novo} no Buffer. {((p or {}).get('error') or {}).get('message') or ''}".rstrip())
            if novo == "scheduled" and datetime.fromisoformat(p["dueAt"].replace("Z", "+00:00")) != datetime.fromisoformat(r["quando"]):
                r["quando"] = p["dueAt"]  # horário mudado à mão no Buffer
            r["estado"] = novo
        _gravar(recibos)
        print(f"{rede}: {len(feitos)} conferidos no Buffer")


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--agendar", action="store_true")
    a.add_argument("--rede", choices=tuple(HORAS), action="append")
    a.add_argument("--inicio", type=lambda s: datetime.fromisoformat(s).replace(tzinfo=FUSO))
    o = a.parse_args()
    if o.agendar and not os.environ.get("DATA_DIR"):
        raise SystemExit("quem agenda é o servidor: use `python -m app.vps buffer --agendar`")
    for rede in o.rede or HORAS:
        try:
            abastecer(rede, o.agendar, o.inicio)
        except (RuntimeError, requests.RequestException) as e:  # uma rede com problema não para a outra
            print(f"{rede}: {e if isinstance(e, RuntimeError) else 'falha de rede no envio do vídeo'}")
