"""Consulta o Pinterest pelo Buffer. Sincronização explícita, sem publicar Pins."""
import getpass
import json
import sys
from pathlib import Path

import requests

DESTINO = Path(".data/buffer_pinterest.dpapi")
CHAVE = Path(".data/buffer_chave.dpapi")
DIAGNOSTICO = Path(".data/buffer_pinterest_status.json")
ORGS = "query { account { organizations { id } } }"
CANAIS = """
query Pinterest($org: OrganizationId!) {
  channels(input: {organizationId: $org}) {
    id service name displayName isLocked isDisconnected
    metadata { ... on PinterestMetadata { boards { serviceId name } } }
  }
}"""
DETALHE = """
query PastaPinterest($id: ChannelId!) {
  channel(input: {id: $id}) {
    metadata { ... on PinterestMetadata { boards { serviceId name } } }
  }
}"""
SINCRONIZAR = """
mutation SyncPinterest($id: ChannelId!) {
  refreshPinterestBoards(input: {channelId: $id}) {
    __typename
    ... on RefreshPinterestBoardsSuccess { boards { serviceId name } }
  }
}"""


class Diagnostico(RuntimeError):
    def __init__(self, codigo, mensagem, *, canal_vazio=None, luzinha=False):
        self.codigo = codigo
        self.canal_vazio = canal_vazio
        self.luzinha = luzinha
        super().__init__(mensagem)


def proteger(dados, destino):
    import win32crypt
    blob = win32crypt.CryptProtectData(json.dumps(dados).encode(), "Luzinha Buffer", None, None, None, 1)
    destino.parent.mkdir(exist_ok=True, parents=True)
    tmp = destino.with_suffix(".tmp")
    tmp.write_bytes(blob)
    tmp.replace(destino)


def chave_local():
    import win32crypt
    for arquivo in (CHAVE, DESTINO):
        if arquivo.is_file():
            dados = win32crypt.CryptUnprotectData(arquivo.read_bytes(), None, None, None, 1)[1]
            return json.loads(dados)["chave"]
    return ""


def _consultar(chave, query, variables):
    try:
        r = requests.post("https://api.buffer.com", headers={"Authorization": f"Bearer {chave}"},
                          json={"query": query, "variables": variables}, timeout=25,
                          allow_redirects=False)
        if r.status_code == 401:
            raise Diagnostico("chave_recusada", "O Buffer recusou a chave de API.")
        if r.status_code == 403:
            raise Diagnostico("sem_permissao", "O Buffer negou acesso a essa operação.")
        if r.status_code != 200:
            raise RuntimeError(f"Buffer respondeu HTTP {r.status_code}. Confira a conexão e a chave.")
        resp = r.json()
    except requests.RequestException:
        raise RuntimeError("Falha de rede ou resposta inesperada do Buffer.") from None
    if resp.get("errors") or not resp.get("data"):
        if query == SINCRONIZAR:
            raise Diagnostico("sync_recusada", "O Buffer recusou a sincronização. Confira se o acesso permite postar no canal.")
        raise RuntimeError("Consulta recusada. Confira as permissões de leitura da conta e dos canais.")
    return resp["data"]


def _sincronizar(chave, canal):
    resultado = _consultar(chave, SINCRONIZAR, {"id": canal["id"]}).get("refreshPinterestBoards") or {}
    tipo = resultado.get("__typename")
    if tipo == "ChannelRefreshRequired":
        raise Diagnostico("desconectado", f"Reconecte {canal['name']} em Buffer → Channels → Refresh Connection.")
    if tipo != "RefreshPinterestBoardsSuccess" or not isinstance(resultado.get("boards"), list):
        raise Diagnostico("sync_invalida", "O Buffer não confirmou a atualização das pastas do canal.")
    if not resultado["boards"]:
        raise Diagnostico("vazio_apos_sync", f"O Pinterest não retornou pastas para {canal['name']}. "
                          "Confira se criou a pasta nesse mesmo perfil.")
    return resultado["boards"]


def listar(chave, *, sincronizar_canal=None):
    orgs = _consultar(chave, ORGS, {})["account"]["organizations"]
    if not orgs:
        raise Diagnostico("sem_organizacao", "A chave não vê nenhuma organização. Confira a conta no Buffer.")
    problemas = []
    encontrou = False
    for org in orgs:
        for canal in _consultar(chave, CANAIS, {"org": org["id"]})["channels"]:
            if canal["service"].lower() != "pinterest":
                continue
            if sincronizar_canal is not None and canal["id"] != sincronizar_canal:
                continue
            perfil = canal["name"]
            if canal.get("isLocked"):
                problemas.append(Diagnostico("bloqueado", f"{perfil} está bloqueado no Buffer. Confira os canais ativos do plano."))
                continue
            if canal.get("isDisconnected"):
                problemas.append(Diagnostico("desconectado", f"Reconecte {perfil} em Buffer → Channels → Refresh Connection."))
                continue
            pastas = (canal.get("metadata") or {}).get("boards")
            if not pastas:
                detalhe = _consultar(chave, DETALHE, {"id": canal["id"]}).get("channel") or {}
                pastas = (detalhe.get("metadata") or {}).get("boards")
            if pastas == [] and sincronizar_canal is not None:
                pastas = _sincronizar(chave, canal)
            if not pastas:
                if pastas == []:
                    problemas.append(Diagnostico("sem_pastas",
                        f"O Buffer ainda não tem pastas de {perfil}. Sincronize para buscá-las no Pinterest.",
                        canal_vazio=canal["id"],
                        luzinha=perfil.lower().lstrip("@") in {"garagemdaluzinha", "garagemdaluzinhabr"}))
                else:
                    problemas.append(Diagnostico("sem_metadados",
                        f"O Buffer não devolveu os dados das pastas de {perfil}."))
                continue
            for pasta in pastas:
                encontrou = True
                yield {"org": org["id"], "canal": canal["id"], "nome": canal["name"],
                       "pasta": pasta["name"], "board_id": pasta["serviceId"]}
    if not encontrou:
        if problemas:
            raise problemas[0]
        raise Diagnostico("sem_pinterest", "A chave funciona, mas o Buffer não lista nenhum Pinterest. "
                          "Abra Channels → Connect Channel → Pinterest e escolha a Luzinha.")


def testar(chave, *, sincronizar=False):
    """Confere a conta sem abrir janelas. Só atualiza a lista vazia da Luzinha."""
    if not chave:
        raise Diagnostico("sem_chave", "Nenhuma chave do Buffer salva para este usuário do Windows.")
    try:
        return list(listar(chave))
    except Diagnostico as erro:
        if not sincronizar or not erro.canal_vazio or not erro.luzinha:
            raise
        canal = erro.canal_vazio
    pastas = list(listar(chave, sincronizar_canal=canal))
    confirmadas = list(listar(chave))
    ids = {(p["canal"], p["board_id"]) for p in confirmadas}
    if not all((p["canal"], p["board_id"]) in ids for p in pastas):
        raise Diagnostico("sync_pendente", "O Buffer ainda não confirmou as pastas na nova consulta.")
    return pastas


def conectar():
    if not sys.stdin.isatty():
        raise RuntimeError("Use o atalho em um terminal interativo do Windows.")
    print("Teste de leitura do Buffer. Nenhuma postagem será criada.")
    chave = getpass.getpass("Cole a chave do Buffer (oculta) e pressione Enter: ").strip()
    if not chave or not chave.isascii() or not chave.isprintable() or " " in chave:
        raise RuntimeError("Cole apenas a chave, sem espaços nem o prefixo Bearer.")
    pastas = list(listar(chave))
    if not pastas:
        raise RuntimeError("Nenhuma pasta encontrada. Confira o canal Pinterest no Buffer e crie uma pasta pública.")
    for i, item in enumerate(pastas, 1):
        print(f"{i}. {item['nome']} / {item['pasta']}")
    opcao = input("Número da pasta pública da Luzinha para salvar o acesso no Windows (Enter cancela): ").strip()
    if not opcao.isdecimal() or not 1 <= int(opcao) <= len(pastas):
        print("Cancelado. Nenhuma alteração.")
        return
    dados = dict(pastas[int(opcao) - 1], chave=chave)
    proteger(dados, DESTINO)
    CHAVE.unlink(missing_ok=True)
    print("Leitura confirmada. Acesso salvo para este usuário do Windows. Nada foi publicado.")


if __name__ == "__main__":
    try:
        if sys.argv[1:] in (["--testar"], ["--sincronizar"]):
            for pasta in testar(chave_local(), sincronizar=sys.argv[1] == "--sincronizar"):
                print(f"{pasta['nome']} / {pasta['pasta']}")
        elif len(sys.argv) == 1:
            conectar()
        else:
            sys.exit("Use --testar ou --sincronizar.")
    except (KeyboardInterrupt, EOFError):
        sys.exit("Cancelado.")
    except RuntimeError as e:
        sys.exit(str(e))
    except Exception:
        sys.exit("Falha ao acessar o Buffer ou a configuração local.")
