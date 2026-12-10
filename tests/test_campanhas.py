import json

import pytest

from app import campanhas
from app.campanhas import Campanha, _objetos, _payload, _txt


def _html(*objetos, proxima=None):
    """Página como o Next.js entrega: blocos RSC com o JSON escapado como string JS."""
    texto = "0:[" + ",".join(json.dumps(o) for o in objetos) + "]"
    if proxima:
        texto += f',{{"nextPageHref":"{proxima}"}}'
    meio = len(texto) // 2  # o payload vem quebrado em vários push
    partes = [texto[:meio], texto[meio:]]
    return "".join(f'<script>self.__next_f.push([1,{json.dumps(p)}])</script>' for p in partes)


def _bruta(id_, **campos):
    base = {
        "availableBudgetRaw": 1500, "id": id_, "title": "Show $$5", "brand": "Clip Ship", "category": "Music",
        "platforms": ["youtube", "tiktok"], "budgetTotalRaw": 3000, "creatorCountRaw": 3, "submissionCountRaw": 10,
        "ratePer1kLabel": "$$3.00", "payoutSortRaw": 3, "requiresApplication": False, "isVerified": True,
        "launchedAtMs": 1, "description": " ao vivo ",
    }
    return {**base, **campos}


@pytest.fixture(autouse=True)
def sem_espera(monkeypatch):
    monkeypatch.setattr(campanhas.time, "sleep", lambda _s: None)


def test_payload_junta_blocos_e_desescapa():
    texto = _payload(_html({"a": 'aspas " e \\ barra'}))
    assert '"a": "aspas \\" e \\\\ barra"' in texto


def test_objetos_acha_pela_chave_e_ignora_quebrados():
    texto = '{"availableBudgetRaw":1,"id":"x"} lixo {"availableBudgetRaw": quebrado {"outro":1}'
    assert _objetos(texto, "availableBudgetRaw") == [{"availableBudgetRaw": 1, "id": "x"}]


def test_txt_desfaz_cifrao_duplo():
    assert _txt("$$3.00/1k") == "$3.00/1k"
    assert _txt(None) == ""


def test_campanha_calcula_minimo_em_views():
    c = Campanha("id", "t", "m", "Music", ["youtube"], 100, 50, 0, 0, "", 0, False, True, 0, "")
    assert c.views_para_minimo is None
    assert c.livre_por_criador == 50  # 0 criadores não divide por zero
    c.yt_rate, c.yt_minimo = 2.0, 3.0
    assert c.views_para_minimo == 1500
    assert c.url.endswith("/c/campaigns/id")


def test_listar_segue_paginacao_e_marca_tipos(monkeypatch):
    paginas = {
        "/c/discover/clipping": _html(_bruta("a"), proxima="/c/discover/clipping?page=2"),
        "/c/discover/clipping?page=2": _html(_bruta("b", platforms=["tiktok"])),
        "/c/discover/ugc": _html(_bruta("a")),
        "/c/discover": _html(_bruta("c")),
    }
    pedidas = []

    def baixar(caminho):
        pedidas.append(caminho)
        return paginas[caminho]

    monkeypatch.setattr(campanhas, "_baixar", baixar)
    todas = campanhas.listar()
    assert sorted(todas) == ["a", "b", "c"]
    assert "/c/discover/clipping?page=2" in pedidas
    a = todas["a"]
    assert a.tipos == {"clipping", "ugc"} and todas["c"].tipos == set()
    assert a.titulo == "Show $5" and a.rate_label == "$3.00" and a.descricao == "ao vivo"
    assert a.orcamento_livre == 1500.0 and a.criadores == 3 and a.livre_por_criador == 500


def test_detalhar_pega_pagamento_do_youtube(monkeypatch):
    payouts = [
        {"maxPayoutCents": 1, "platform": "tiktok", "rateCents": 500, "minPayoutCents": 100},
        {"maxPayoutCents": 1, "platform": "youtube", "rateCents": 300, "minPayoutCents": 450},
    ]
    monkeypatch.setattr(campanhas, "_baixar", lambda _c: _html(*payouts))
    c = Campanha("id", "t", "m", "Music", ["youtube"], 1, 1, 1, 1, "", 0, False, True, 0, "")
    campanhas.detalhar(c)
    assert (c.yt_rate, c.yt_minimo, c.views_para_minimo) == (3.0, 4.5, 1500)


def test_main_filtra_ordena_e_lembra_vistas(monkeypatch, tmp_path, capsys):
    todas = {
        "barata": Campanha("barata", "B", "m", "Music", ["youtube"], 5000, 4000, 1, 0, "$1", 1, False, True, 0, ""),
        "cara": Campanha("cara", "C", "m", "Music Live", ["youtube"], 5000, 4000, 1, 0, "$3", 3, False, True, 0, ""),
        "pobre": Campanha("pobre", "P", "m", "Music", ["youtube"], 500, 100, 1, 0, "$9", 9, False, True, 0, ""),
        "tiktok": Campanha("tiktok", "T", "m", "Music", ["tiktok"], 5000, 4000, 1, 0, "$9", 9, False, True, 0, ""),
        "games": Campanha("games", "G", "m", "Gaming", ["youtube"], 5000, 4000, 1, 0, "$9", 9, False, True, 0, ""),
    }
    monkeypatch.setattr(campanhas, "listar", lambda: dict(todas))
    monkeypatch.setattr(campanhas, "detalhar", lambda _c: None)
    monkeypatch.setattr(campanhas, "VISTAS", tmp_path / "vistas.json")
    assert campanhas.main(["--json"]) == 0
    saida = json.loads(capsys.readouterr().out)
    assert [c["id"] for c in saida] == ["cara", "barata"]
    assert set(json.loads((tmp_path / "vistas.json").read_text(encoding="utf-8"))) == set(todas)
    campanhas.main(["--json", "--novas"])
    assert json.loads(capsys.readouterr().out) == []
