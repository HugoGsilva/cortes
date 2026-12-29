"""Rascunho de vídeo no Buffer. Nenhum caminho de publicação ou agendamento."""
import base64
import json
from pathlib import Path

import requests

from app import buffer_pinterest as bp

POSTS = """query Verificar($org: OrganizationId!, $canal: ChannelId!) {
  posts(first: 100, input: {organizationId:$org,filter:{channelIds:[$canal],status:[draft,scheduled,sent,sending,needs_approval,error]}}) {
    pageInfo {hasNextPage}
    edges {node { id channelId status text dueAt sentAt assets {id type}
       metadata {... on PinterestPostMetadata {title url board {name serviceId}}}
    }}
  }
}"""
CRIAR = """
mutation Rascunho($input: CreatePostInput!) {
  createPost(input: $input) {
    __typename
    ... on PostActionSuccess { post { id status } }
    ... on MutationError { message }
  }
}"""


def conexao_local():
    import win32crypt
    blob = win32crypt.CryptUnprotectData(bp.DESTINO.read_bytes(), None, None, None, 1)[1]
    return json.loads(blob)


def listar_posts(c):
    dados = bp._consultar(c["chave"], POSTS, {"org": c["org"], "canal": c["canal"]})["posts"]
    if dados["pageInfo"]["hasNextPage"]:
        raise RuntimeError("Histórico incompleto. Confira as páginas restantes antes de enviar.")
    return [e["node"] for e in dados["edges"]]


def subir(c, arquivo):
    total = arquivo.stat().st_size
    if not 0 < total <= 100 * 1024 * 1024:
        raise ValueError("O upload em uma requisição aceita vídeos de até 100 MB.")
    meta = {"filename": arquivo.name, "organizationId": c["org"]}
    headers = {
        "Authorization": "Bearer " + c["chave"],
        "Tus-Resumable": "1.0.0",
        "Content-Type": "application/offset+octet-stream",
        "Upload-Length": str(total),
        "Upload-Metadata": ",".join(k + " " + base64.b64encode(v.encode()).decode() for k, v in meta.items()),
    }
    with arquivo.open("rb") as f:
        r = requests.post("https://uploads.buffer.com/uploads", headers=headers, data=f,
                          timeout=(10, 100), allow_redirects=False)
    if r.status_code == 403:
        raise RuntimeError("Upload negado pelo Buffer. Confira a permissão assets:write.")
    if r.status_code != 201:
        raise RuntimeError(f"Upload não confirmado pelo Buffer (HTTP {r.status_code}).")
    a = r.json()
    if a.get("status") != "ready" or a.get("type") != "video" or a.get("size", total) != total:
        raise RuntimeError("O Buffer não confirmou o vídeo completo.")
    return a["id"]


def conferir(c, pin, post_id, video_id):
    post = next((p for p in listar_posts(c) if p["id"] == post_id), None)
    if not post or post["status"] != "draft" or post["sentAt"] or post["dueAt"]:
        raise RuntimeError("Rascunho sem agendamento ainda não confirmado. Não repetir o envio.")
    meta = post["metadata"]
    if (post["channelId"] != c["canal"] or post["text"] != pin["description"]
            or meta["title"] != pin["title"] or meta["url"] != pin["link"]
            or meta["board"]["serviceId"] != c["board_id"]
            or [a["id"] for a in post["assets"]] != [video_id]):
        raise RuntimeError("Confira os dados do rascunho no Buffer. Não repetir o envio.")
    return post


def rascunho(pacote: Path, c: dict, *, pasta: str):
    pin = json.loads((pacote / "pinterest.json").read_text(encoding="utf-8"))["pin"]
    registro = pacote / "pin-buffer.json"
    trava = pacote / "pin-em-andamento"
    if c["pasta"] != pasta or not any(
        all(c[k] == item[k] for k in ("org", "canal", "nome", "pasta", "board_id"))
        for item in bp.listar(c["chave"])
    ):
        raise RuntimeError("Canal ou pasta divergente do vínculo salvo.")
    if registro.exists():
        salvo = json.loads(registro.read_text(encoding="utf-8"))
        return conferir(c, pin, salvo["id"], salvo["video"])
    with trava.open("x", encoding="utf-8") as f:
        f.write("Buffer - verificando")
    incerto = False
    try:
        if any((pacote / nome).exists() for nome in ("pin-manual.json", "pin-standard.json", "pin-buffer.json")):
            raise RuntimeError("Já existe um Pin registrado.")
        for post in listar_posts(c):
            if post["text"] == pin["description"] or (post.get("metadata") or {}).get("title") == pin["title"]:
                raise RuntimeError("Já existe um post correspondente no Buffer.")
        video = subir(c, pacote / "pinterest.mp4")
        dados = {
            "channelId": c["canal"], "text": pin["description"],
            # O schema exige mode mesmo em rascunhos. saveToDraft impede o agendamento.
            "saveToDraft": True, "needsApproval": False, "mode": "addToQueue",
            "schedulingType": "automatic", "aiAssisted": True,
            "assets": [{"video": {"id": video}}],
            "metadata": {"pinterest": {"boardServiceId": c["board_id"], "title": pin["title"], "url": pin["link"]}},
        }
        trava.write_text(json.dumps({"buffer_video": video}), encoding="utf-8")
        incerto = True
        resposta = bp._consultar(c["chave"], CRIAR, {"input": dados})["createPost"]
        if resposta["__typename"] != "PostActionSuccess":
            incerto = False
            motivo = resposta.get("message", "").replace(c["chave"], "***")[:250]
            raise RuntimeError(f"Buffer recusou o rascunho ({resposta['__typename']}). {motivo}")
        post = resposta["post"]
        with registro.open("x", encoding="utf-8") as f:
            json.dump({"id": post["id"], "video": video, "board_id": c["board_id"]}, f)
        incerto = False
        if post["status"] != "draft":
            raise RuntimeError("O Buffer retornou um estado inesperado. Verifique o canal.")
        return conferir(c, pin, post["id"], video)
    finally:
        if not incerto:
            trava.unlink()
