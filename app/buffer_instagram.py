"""Teste de Reel no Buffer. Somente rascunho, sem data de envio."""
import json
from pathlib import Path
from app import buffer_rascunho as br

CANAIS = """query Canais($org: OrganizationId!) {
  channels(input: {organizationId: $org}) {
    id service type name isDisconnected isLocked allowedActions scopes
  }
}"""
POSTS = """query Reels($org: OrganizationId!, $canal: ChannelId!) {
  posts(first:100, input:{organizationId:$org,filter:{channelIds:[$canal],
    status:[draft,scheduled,sent,sending,needs_approval,error]}}) {
    pageInfo {hasNextPage}
    edges {node {id channelId status schedulingType dueAt sentAt text assets {id type status}
      metadata {... on InstagramPostMetadata {type shouldShareToFeed isAiGenerated}}}}
  }
}"""


def executar(c, pacote, legenda):
    def consulta(q, v):
        return br.bp._consultar(c["chave"], q, v)

    canais = consulta(CANAIS, {"org": c["org"]})["channels"]
    alvos = [x for x in canais if x["service"] == "instagram"
             and x["name"].lstrip("@").lower() == "garagemdaluzinha"]
    if len(alvos) != 1:
        raise RuntimeError("Confira o Instagram da Luzinha.")
    canal = alvos[0]
    if (canal["isDisconnected"] or canal["isLocked"] or "scheduleUpdates" not in canal["allowedActions"]
            or not {"instagram_business_content_publish", "instagram_content_publish"}.intersection(canal["scopes"])):
        raise RuntimeError("O canal não confirmou a permissão de publicação.")

    def posts():
        resp = consulta(POSTS, {"org": c["org"], "canal": canal["id"]})["posts"]
        if resp["pageInfo"]["hasNextPage"]:
            raise RuntimeError("Conferir o histórico completo antes de prosseguir.")
        return [x["node"] for x in resp["edges"]]

    reg = pacote / "instagram-buffer.json"
    lock = pacote / "instagram-em-andamento"
    atuais = posts()
    if reg.exists():
        salvo = json.loads(reg.read_text())
    else:
        if any(p["text"] == legenda for p in atuais):
            raise RuntimeError("Já existe um post com a mesma legenda.")
        with lock.open("x") as f:
            f.write("preparando")
        incerto = False
        try:
            video = br.subir(c, pacote / "youtube.mp4")
            dados = {"channelId": canal["id"], "text": legenda, "aiAssisted": True,
                     "saveToDraft": True, "needsApproval": False,
                     "mode": "addToQueue", "schedulingType": "automatic",
                     "assets": [{"video": {"id": video}}],
                     "metadata": {"instagram": {"type": "reel", "shouldShareToFeed": True, "isAiGenerated": True}}}
            lock.write_text(json.dumps({"video": video}))
            incerto = True
            resultado = consulta(br.CRIAR, {"input": dados})["createPost"]
            if resultado["__typename"] != "PostActionSuccess":
                incerto = False
                raise RuntimeError(resultado.get("message", "Rascunho recusado").replace(c["chave"], "***")[:180])
            salvo = {"video": video, "id": resultado["post"]["id"], "canal": canal["id"]}
            with reg.open("x") as f:
                json.dump(salvo, f)
            incerto = False
        finally:
            if not incerto:
                lock.unlink()
        atuais = posts()

    p = next((p for p in atuais if p["id"] == salvo["id"]), None)
    if not p or p["status"] != "draft" or p["dueAt"] or p["sentAt"]:
        raise RuntimeError("Rascunho sem data não confirmado. Não repetir o envio.")
    if (p["channelId"] != canal["id"] or p["text"] != legenda or p["schedulingType"] != "automatic"
            or p["metadata"]["type"] != "reel" or not p["metadata"]["isAiGenerated"]
            or [a["id"] for a in p["assets"]] != [salvo["video"]]):
        raise RuntimeError("Dados divergentes no Buffer. Confira o rascunho antes de prosseguir.")
    return p
