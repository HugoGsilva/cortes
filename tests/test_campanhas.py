import json
import urllib.parse
import urllib.request

import pytest

from app import campanhas, cr
from app.campanhas import Campanha


def _item(id_, **campos):
    """Campanha como a API de descoberta entrega."""
    base = {
        "id": id_, "name": " Show ", "organizationName": "Clip Ship", "categories": [{"id": "music", "name": "Music"}],
        "platforms": ["youtube", "tiktok"], "budgetCents": 300000, "status": "active", "requiresApplication": False,
        "organizationVerified": True, "launchDate": "2026-12-01T00:00:00.000Z", "description": " ao vivo ",
        "payoutType": "cpm",
        "metrics": {"budgetSpentCents": 150000, "creatorCount": 3, "approvedSubmissionCount": 10},
        "payouts": [{"platform": "tiktok", "rateCents": 500, "minPayoutCents": 100},
                    {"platform": "youtube", "rateCents": 300, "minPayoutCents": 450}],
    }
    return {**base, **campos}


def _c(id_="id", **campos):
    return campanhas.de_item(_item(id_, **campos))


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def proibido(*_a, **_k):
        raise AssertionError("teste tentou acessar a rede")
    monkeypatch.setattr(urllib.request, "urlopen", proibido)
    monkeypatch.setattr(campanhas.time, "sleep", lambda _s: None)


def test_de_item_le_orcamento_e_pagamento_do_youtube():
    c = _c()
    assert c.titulo == "Show" and c.descricao == "ao vivo" and c.categorias == ["music"]
    assert c.orcamento_total == 3000 and c.orcamento_livre == 1500 and c.livre_por_criador == 500
    assert (c.yt_rate, c.yt_minimo, c.views_para_minimo) == (3.0, 4.5, 1500)
    assert c.apta and c.url.endswith("/c/campaigns/id")
    sem_yt = _c(payouts=[], metrics={})
    assert sem_yt.views_para_minimo is None and sem_yt.livre_por_criador == 3000  # 0 criadores não divide por zero
    assert _c(status="paused").bloqueios == ["campanha paused"]


def test_listar_segue_o_cursor(monkeypatch):
    paginas = {
        None: {"data": [_item("a"), _item("b")], "pagination": {"nextCursor": "c2"}},
        "c2": {"data": [_item("b"), _item("c")], "pagination": {"nextCursor": "c3"}},
        "c3": {"data": [_item("c")], "pagination": {"nextCursor": "c4"}},  # nada novo: para
    }
    pedidas = []

    def get(url):
        cursor = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("cursor", [None])[0]
        pedidas.append(cursor)
        return paginas[cursor]

    monkeypatch.setattr(campanhas, "_get", get)
    assert sorted(campanhas.listar()) == ["a", "b", "c"]
    assert pedidas == [None, "c2", "c3"]


ZACH = """THE SOUND REQUIRED
YouTube Shorts
Select "Moonshine" by Zach Top in the Shorts audio picker
YOU WON'T GET PAID IF You post stolen clips (ban), spam post, story boost, paid boost or use a dedicated account
Use the official sound on every post
HOW TO GET APPROVED 1. Wait until your video passes 2,000 views. 2. Screen record your video analytics"""


def test_brief_acha_bloqueios_e_avisos():
    bloqueios, avisos = campanhas.analisar_brief(ZACH)
    assert bloqueios == ["som pelo seletor de áudio do Shorts (a API não anexa)"]
    assert "brief cita conta dedicada: conferir se proíbe" in avisos
    assert "exige som oficial" in avisos
    assert "aprovação manual: mandar analytics depois de 2,000 views" in avisos
    assert campanhas.analisar_brief("Get paid! Italian audiences only.")[1] == ["público restrito (Italian audiences only)"]
    assert campanhas.analisar_brief("Clip the live performance, keep the live audio.") == ([], [])
    # Allen Stone: dizer que não exige conta dedicada não é aviso
    assert campanhas.analisar_brief("YouTube Shorts · No dedicated page required\n"
                                    "✖  No dedicated accounts required, post from your normal page") == ([], [])


def _detalhe(**cfg):
    return {"data": {"status": "active", "configuration": {
        "requirement": {"preApproval": False}, "content": {"guidelines": "read the google doc"},
        "referenceMaterial": [
            {"url": "https://docs.google.com/document/d/DOC1/edit?tab=t.0"},
            {"url": "https://drive.google.com/drive/folders/PASTA"},
        ], **cfg}}}


def test_detalhar_com_sessao_le_links_e_docs(monkeypatch):
    sessao = cr.Sessao("c=1")
    pedidos = []

    def rest(caminho, campanha, corpo=None):
        pedidos.append((caminho, campanha))
        return cr.Resposta(200, json.dumps(_detalhe()).encode(), [])

    monkeypatch.setattr(sessao, "rest", rest)
    lidos = []
    c = _c("x")
    campanhas.detalhar(c, sessao, ler=lambda doc: lidos.append(doc) or ZACH)
    assert pedidos == [("/api/campaign/campaigns/x", "x")]
    assert lidos == ["DOC1"]
    assert c.links[1] == "https://drive.google.com/drive/folders/PASTA"
    assert c.bloqueios == ["som pelo seletor de áudio do Shorts (a API não anexa)"] and not c.apta
    assert c.detalhada


def test_detalhar_marca_pre_aprovacao_e_fechada(monkeypatch):
    corpo = _detalhe(requirement={"preApproval": True})
    corpo["data"]["submissionsClosedAt"] = "2026-12-14T00:00:00Z"
    monkeypatch.setattr(campanhas, "_get", lambda url: corpo)
    c = _c("x")
    campanhas.detalhar(c, None, ler=lambda doc: "")
    assert c.bloqueios == ["envios fechados", "pré-aprovação do rascunho"]


def test_main_filtra_ordena_e_lembra_vistas(monkeypatch, tmp_path, capsys):
    todas = {
        "barata": _c("barata", payouts=[{"platform": "youtube", "rateCents": 100, "minPayoutCents": 100}]),
        "cara": _c("cara", name="Country live"),
        "pobre": _c("pobre", budgetCents=10000),
        "tiktok": _c("tiktok", platforms=["tiktok"]),
        "games": _c("games", categories=[{"id": "gaming"}]),
    }
    monkeypatch.setattr(campanhas, "listar", lambda: dict(todas))
    monkeypatch.setattr(campanhas, "VISTAS", tmp_path / "vistas.json")
    assert campanhas.main(["--json", "--sem-brief"]) == 0
    saida = json.loads(capsys.readouterr().out)
    assert [c["id"] for c in saida] == ["cara", "barata"]
    assert set(json.loads((tmp_path / "vistas.json").read_text(encoding="utf-8"))) == set(todas)
    campanhas.main(["--json", "--sem-brief", "--novas"])
    assert json.loads(capsys.readouterr().out) == []
    campanhas.main(["--json", "--sem-brief", "--busca", "country"])
    assert [c["id"] for c in json.loads(capsys.readouterr().out)] == ["cara"]


def test_main_aptas_esconde_bloqueadas(monkeypatch, tmp_path, capsys):
    boa, ruim = _c("boa"), _c("ruim")
    monkeypatch.setattr(campanhas, "listar", lambda: {"boa": boa, "ruim": ruim})
    monkeypatch.setattr(campanhas, "VISTAS", tmp_path / "vistas.json")
    monkeypatch.setattr(campanhas, "_sessao", lambda: None)

    def detalhar(c, sessao):
        if c.id == "ruim":
            c.bloqueios.append("pré-aprovação do rascunho")
    monkeypatch.setattr(campanhas, "detalhar", detalhar)
    campanhas.main(["--json", "--aptas"])
    assert [c["id"] for c in json.loads(capsys.readouterr().out)] == ["boa"]
