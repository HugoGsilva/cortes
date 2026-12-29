import pytest

from app import buffer_pinterest as bp


@pytest.fixture
def simular(monkeypatch):
    def configurar(canais, detalhe=None, orgs=True, sync=None):
        def consultar(chave, query, variables):
            if query == bp.ORGS:
                return {"account": {"organizations": [{"id": "org"}] if orgs else []}}
            if query == bp.CANAIS:
                assert variables == {"org": "org"}
                return {"channels": canais}
            if query == bp.SINCRONIZAR:
                assert sync is not None and variables == {"id": "canal"}
                return {"refreshPinterestBoards": sync}
            assert query == bp.DETALHE and variables == {"id": "canal"}
            return {"channel": detalhe}
        monkeypatch.setattr(bp, "_consultar", consultar)
    return configurar


CANAL = {"service": "pinterest", "name": "Luzinha", "id": "canal"}
METADATA = {"boards": [{"serviceId": "123", "name": "Viagem"}]}


@pytest.mark.parametrize("canais,detalhe,codigo", [
    ([], None, "sem_organizacao"),
    ([{"service": "youtube"}], None, "sem_pinterest"),
    ([dict(CANAL, isLocked=True)], None, "bloqueado"),
    ([dict(CANAL, isDisconnected=True)], None, "desconectado"),
    ([CANAL], None, "sem_metadados"),
    ([CANAL], {"metadata": {"boards": []}}, "sem_pastas"),
])
def test_distingue_causas(simular, canais, detalhe, codigo):
    simular(canais, detalhe, orgs=codigo != "sem_organizacao")
    with pytest.raises(bp.Diagnostico) as erro:
        list(bp.listar("chave-teste"))
    assert erro.value.codigo == codigo
    assert "chave-teste" not in str(erro.value)


def test_pasta_so_no_detalhe(simular):
    simular([dict(CANAL, metadata={"boards": []})], {"metadata": METADATA})
    assert list(bp.listar("teste"))[0]["board_id"] == "123"


def test_outro_canal_bloqueado_nao_impede_uso(simular):
    simular([dict(CANAL, isLocked=True), dict(CANAL, metadata=METADATA)])
    assert [p["pasta"] for p in bp.listar("teste")] == ["Viagem"]


def test_sincroniza_so_canal_vazio_selecionado(simular):
    vazio = {"metadata": {"boards": []}}
    simular([dict(CANAL, id="outro"), CANAL], vazio,
            sync=dict(METADATA, __typename="RefreshPinterestBoardsSuccess"))
    assert list(bp.listar("teste", sincronizar_canal="canal")) == [
        {"org": "org", "nome": "Luzinha", "canal": "canal", "pasta": "Viagem", "board_id": "123"}]


def test_nao_sincroniza_se_ja_houver_pastas(simular):
    simular([CANAL], {"metadata": METADATA})
    assert list(bp.listar("teste", sincronizar_canal="canal"))[0]["pasta"] == "Viagem"


@pytest.mark.parametrize("tipo,codigo", [
    ("RefreshPinterestBoardsSuccess", "vazio_apos_sync"),
    ("ChannelRefreshRequired", "desconectado"),
    ("InvalidInputError", "sync_invalida"),
])
def test_falhas_sync(simular, tipo, codigo):
    simular([CANAL], {"metadata": {"boards": []}}, sync={"__typename": tipo, "boards": []})
    with pytest.raises(bp.Diagnostico) as erro:
        list(bp.listar("teste", sincronizar_canal="canal"))
    assert erro.value.codigo == codigo


def test_erro_do_buffer_nao_expoe_segredos(monkeypatch):
    class Resposta:
        status_code = 200

        def json(self):
            return {"errors": [{"message": "chave-ficticia"}]}

    monkeypatch.setattr(bp.requests, "post", lambda *args, **kwargs: Resposta())
    with pytest.raises(bp.Diagnostico) as erro:
        bp._consultar("chave-ficticia", bp.SINCRONIZAR, {"id": "canal"})
    assert erro.value.codigo == "sync_recusada"
    assert "chave-ficticia" not in str(erro.value)


def test_diagnostico_sem_chave():
    with pytest.raises(bp.Diagnostico) as erro:
        bp.testar("")
    assert erro.value.codigo == "sem_chave"


def test_diagnostico_nao_atualiza_outro_perfil(simular):
    simular([CANAL], {"metadata": {"boards": []}})
    with pytest.raises(bp.Diagnostico) as erro:
        bp.testar("teste", sincronizar=True)
    assert erro.value.codigo == "sem_pastas"


def test_diagnostico_revalida_no_buffer(monkeypatch):
    consultas = []

    def listar(chave, *, sincronizar_canal=None):
        consultas.append(sincronizar_canal)
        if len(consultas) == 1:
            raise bp.Diagnostico("sem_pastas", "vazio", canal_vazio="canal", luzinha=True)
        yield {"canal": "canal", "board_id": "123"}

    monkeypatch.setattr(bp, "listar", listar)
    assert bp.testar("teste", sincronizar=True)[0]["board_id"] == "123"
    assert consultas == [None, "canal", None]
