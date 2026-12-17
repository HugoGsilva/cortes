import json
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest

from app import cr, fila_vps

CAMP = "4d2c7463-840f-4630-9dd7-5b1f9ad96723"


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def proibido(*_a, **_k):
        raise AssertionError("teste tentou acessar a rede")
    monkeypatch.setattr(urllib.request, "urlopen", proibido)
    monkeypatch.setattr(cr, "_acoes", {"refreshSession": "ab" * 20})


def test_campanha_de_url():
    assert cr.campanha_de(f"https://contentrewards.com/c/campaigns/{CAMP}") == CAMP
    assert cr.campanha_de("https://x.com") is None and cr.campanha_de(None) is None


def test_juntar_cookies_troca_so_os_que_vieram():
    pote = "__Host-cr-session=velho; __Host-cr-access=a1; outro=x"
    novo = cr.juntar_cookies(pote, ["__Host-cr-access=a2; Path=/; HttpOnly", "extra=1; Secure"])
    assert novo == "__Host-cr-session=velho; __Host-cr-access=a2; outro=x; extra=1"


def _resposta(status, corpo=None, cookies=None):
    return cr.Resposta(status, json.dumps(corpo).encode() if corpo is not None else b"", cookies or [])


def test_401_renova_a_sessao_guarda_o_pote_e_repete(monkeypatch, tmp_path):
    chamadas = []

    def http(url, *, metodo="GET", corpo=None, headers=None, timeout=30):
        chamadas.append((metodo, url, headers.get("cookie"), headers.get("next-action")))
        if headers.get("next-action"):
            return _resposta(200, None, ["acesso=novo; Path=/"])
        if "acesso=novo" in headers["cookie"]:
            return _resposta(200, {"success": True, "data": {"id": "s1", "reviewStatus": "pending"}})
        return _resposta(401, {"success": False, "error": {"code": "UNAUTHORIZED"}})

    monkeypatch.setattr(cr, "_http", http)
    arquivo = tmp_path / "cr_sessao.json"
    sessao = cr.Sessao("sessao=s; acesso=velho\n", arquivo)
    res = cr.enviar(sessao, CAMP, "https://www.youtube.com/shorts/abc")
    assert res == {"estado": "enviado", "id": "s1", "revisao": "pending"}
    assert [c[0] for c in chamadas] == ["POST", "POST", "POST"] and chamadas[1][3] == "ab" * 20
    # o pote renovado é reaproveitado depois; cookie novo do dono descarta o pote antigo
    assert "acesso=novo" in cr.Sessao("sessao=s; acesso=velho", arquivo).pote
    assert cr.Sessao("sessao=OUTRA", arquivo).pote == "sessao=OUTRA"
    assert "s=" not in arquivo.read_text(encoding="utf-8").split('"pote"')[0]  # só um hash do cookie base


@pytest.mark.parametrize("status,corpo,estado", [
    (409, {"success": False, "error": {"code": "DUPLICATE_SUBMISSION", "message": "x"}}, "duplicado"),
    (400, {"success": False, "error": {"code": "X", "message": "This post has already been submitted"}}, "duplicado"),
    (401, {"success": False, "error": {"code": "UNAUTHORIZED", "message": "login"}}, "sessao"),
    (400, {"success": False, "error": {"code": "POST_TOO_OLD", "message": "30 min"}}, "recusado"),
    (422, {"success": False, "error": {"code": "VALIDATION_ERROR",
                                       "message": "The post's author is not one of your linked social media accounts"}},
     "nao_vinculado"),
    (403, None, "bloqueado"),
])
def test_resultados_do_envio(monkeypatch, status, corpo, estado):
    monkeypatch.setattr(cr, "_http", lambda *a, **k: _resposta(status, corpo))
    sessao = cr.Sessao("c=1")
    monkeypatch.setattr(sessao, "renovar", lambda campanha: False)
    assert cr.enviar(sessao, CAMP, "u")["estado"] == estado


@pytest.mark.parametrize("dados,motivo", [
    ({"status": "active", "configuration": {"requirement": {"preApproval": False}}}, None),
    ({"status": "paused"}, "campanha paused"),
    ({"status": "active", "submissionsClosedAt": "2026-12-14T00:00:00Z"}, "envios fechados"),
    ({"status": "active", "configuration": {"requirement": {"preApproval": True}}}, "exige pré-aprovação do rascunho"),
    ({"status": "active", "configuration": {"payoutModel": [{"platform": "tiktok"}, {"platform": "instagram"}]}},
     "não paga YouTube (só tiktok, instagram)"),
    ({"status": "active", "configuration": {"payoutModel": [{"platform": "tiktok"}, {"platform": "youtube"}]}}, None),
])
def test_motivo_fora_da_fila(monkeypatch, dados, motivo):
    monkeypatch.setattr(cr, "_http", lambda *a, **k: _resposta(200, {"data": dados}))
    assert cr.motivo_fora_da_fila(CAMP) == motivo


# ---------- passada do servidor ----------

class CrFalso:
    Sessao = cr.Sessao

    def __init__(self, respostas=None, aberta=True, checagem="ok"):
        self.respostas = list(respostas or [])
        self.enviados = []
        self.aberta = aberta
        self.checagem = checagem

    def campanha_aberta(self, campanha):
        return self.aberta

    def enviar(self, sessao, campanha, url):
        self.enviados.append((campanha, url))
        return self.respostas.pop(0) if self.respostas else {"estado": "enviado", "id": "s"}

    def checar(self, sessao, campanha):
        return self.checagem


@pytest.fixture
def servidor(tmp_path, monkeypatch):
    app_dir = tmp_path / "app"
    (app_dir / "campanhas").mkdir(parents=True)
    (app_dir / "campanhas" / "colorblind.json").write_text(json.dumps({
        "canal": "vocal", "saida_dir": ".data/campanhas/colorblind/saida",
        "url": f"https://contentrewards.com/c/campaigns/{CAMP}", "clipes": []}), encoding="utf-8")
    monkeypatch.setattr(fila_vps, "APP_DIR", app_dir)
    data = tmp_path / "data"
    saida = data / "fila" / "campanhas" / "colorblind" / "saida"
    saida.mkdir(parents=True)
    return data, saida


AGORA = datetime(2026, 12, 14, 16, 5, tzinfo=timezone.utc)


def _publicados(saida, **minutos):
    saida.joinpath("publicados.json").write_text(json.dumps({
        clipe: {"video_id": f"v-{clipe}", "url": f"https://www.youtube.com/shorts/v-{clipe}", "canal": "vocal",
                "publica_em": (AGORA + timedelta(minutes=m)).isoformat()}
        for clipe, m in minutos.items()}), encoding="utf-8")


def test_sem_cookie_nao_faz_nada(servidor):
    data, saida = servidor
    _publicados(saida, a=-5)
    falso = CrFalso()
    assert fila_vps.passada_envios(data, AGORA, publico=lambda v: True, cr=falso) == []
    assert falso.enviados == []


def test_envia_so_o_que_acabou_de_ir_ao_ar_e_uma_vez(servidor):
    data, saida = servidor
    (data / "fila" / "cr_cookie.txt").write_text("c=1", encoding="utf-8")
    _publicados(saida, velho=-40, agora=-5, futuro=30, privado=-2)
    falso = CrFalso()
    linhas = fila_vps.passada_envios(data, AGORA, publico=lambda v: v != "v-privado", cr=falso)
    assert falso.enviados == [(CAMP, "https://www.youtube.com/shorts/v-agora")]
    assert linhas == ["> campanha colorblind: agora enviado"]
    envios = json.loads((data / "fila" / "cr_envios.json").read_text(encoding="utf-8"))
    assert envios["v-agora"]["estado"] == "enviado"
    estado = json.loads((data / "fila" / "cr_estado.json").read_text(encoding="utf-8"))
    assert estado["sessao"] == "ok"
    # próxima passada: o enviado não repete; o privado virou público e vai
    fila_vps.passada_envios(data, AGORA + timedelta(minutes=2), publico=lambda v: True, cr=falso)
    assert [u for _, u in falso.enviados] == ["https://www.youtube.com/shorts/v-agora", "https://www.youtube.com/shorts/v-privado"]


def test_sessao_vencida_para_e_espera_cookie_novo(servidor):
    data, saida = servidor
    cookie = data / "fila" / "cr_cookie.txt"
    cookie.write_text("c=1", encoding="utf-8")
    _publicados(saida, a=-5, b=-4)
    falso = CrFalso(respostas=[{"estado": "sessao", "erro": "UNAUTHORIZED"}])
    fila_vps.passada_envios(data, AGORA, publico=lambda v: True, cr=falso)
    assert len(falso.enviados) == 1  # parou no primeiro
    linhas = fila_vps.passada_envios(data, AGORA + timedelta(minutes=1), publico=lambda v: True, cr=falso)
    assert len(falso.enviados) == 1 and "sessão do Content Rewards vencida" in linhas[0]


def test_campanha_fechada_nao_envia(servidor):
    data, saida = servidor
    (data / "fila" / "cr_cookie.txt").write_text("c=1", encoding="utf-8")
    _publicados(saida, a=-5)
    falso = CrFalso(aberta=False)
    linhas = fila_vps.passada_envios(data, AGORA, publico=lambda v: True, cr=falso)
    assert falso.enviados == [] and "fechada" in linhas[0]


def test_cookie_entra_mas_nao_sai(tmp_path):
    assert fila_vps.caminho_seguro(tmp_path, "cr_cookie.txt", escrita=True)
    with pytest.raises(ValueError):
        fila_vps.caminho_seguro(tmp_path, "cr_cookie.txt", escrita=False)
    with pytest.raises(ValueError):
        fila_vps.caminho_seguro(tmp_path, "cr_sessao.json", escrita=False)
    assert fila_vps.caminho_seguro(tmp_path, "cr_envios.json", escrita=False)


def test_canal_nao_vinculado_tenta_de_novo_na_proxima_passada(servidor):
    data, saida = servidor
    (data / "fila" / "cr_cookie.txt").write_text("c=1", encoding="utf-8")
    _publicados(saida, a=-5)
    falso = CrFalso(respostas=[{"estado": "nao_vinculado", "erro": "not one of your linked"}])
    fila_vps.passada_envios(data, AGORA, publico=lambda v: True, cr=falso)
    fila_vps.passada_envios(data, AGORA + timedelta(minutes=2), publico=lambda v: True, cr=falso)
    assert len(falso.enviados) == 2
    envios = json.loads((data / "fila" / "cr_envios.json").read_text(encoding="utf-8"))
    assert envios["v-a"]["estado"] == "enviado"
