import json

from app import achados


def test_so_ativos_do_mais_novo_ao_mais_velho_e_texto_escapado(tmp_path):
    arquivo = tmp_path / "carro.json"
    arquivo.write_text(json.dumps([
        {"n": 1, "nome": "Organizador", "preco": 19.21, "link": "https://s.shopee.com.br/a", "ativo": True},
        {"n": 2, "nome": "<b>Espelho</b>", "preco": 1234.5, "link": "https://s.shopee.com.br/b?x=1&y=2", "ativo": True},
        {"n": 3, "nome": "Ainda não", "preco": 10, "link": "https://s.shopee.com.br/c", "ativo": False},
    ]), encoding="utf-8")
    itens = achados.carregar(arquivo)
    assert [i["n"] for i in itens] == [2, 1]
    html = achados.pagina(itens)
    assert "Ainda não" not in html
    assert "&lt;b&gt;Espelho&lt;/b&gt;" in html and "<b>Espelho" not in html
    assert 'href="/ir/2" rel="nofollow sponsored noopener"' in html and "s.shopee" not in html
    assert "por volta de R$ 1.234,50" in html and "por volta de R$ 19,21" in html
    assert html.index('id="a2"') < html.index('id="a1"')


def test_imagem_so_aceita_nome_nn_jpg():
    assert achados.imagem("01.jpg") is not None
    for nome in ("../carro.json", "1.jpg", "01.png", "aa.jpg", "011.jpg"):
        assert achados.imagem(nome) is None


def test_dados_versionados_tem_foto_para_cada_achado():
    itens = json.loads((achados.PASTA / "carro.json").read_text(encoding="utf-8"))
    assert itens and all(achados.imagem(f"{i['n']:02d}.jpg") for i in itens)


ITENS = [{"n": 6, "nome": "Lixeira", "preco": 55.19, "link": "https://s.shopee.com.br/x", "ativo": True}]
NAVEGADOR = "Mozilla/5.0 (Linux; Android 14) Mobile Safari/537.36"


def test_botao_passa_pelo_contador_e_destino_so_de_achado_ativo():
    assert 'href="/ir/6"' in achados.pagina(ITENS)
    assert achados.destino(6, ITENS) == "https://s.shopee.com.br/x"
    assert achados.destino(7, ITENS) is None


def test_resumo_conta_visitas_e_cliques_e_ignora_robos(tmp_path):
    assert achados.registrar(tmp_path, "visita", NAVEGADOR)
    assert achados.registrar(tmp_path, "clique", NAVEGADOR, 6)
    assert achados.registrar(tmp_path, "clique", NAVEGADOR, 6)
    assert not achados.registrar(tmp_path, "clique", "Googlebot/2.1", 6)
    assert not achados.registrar(tmp_path, "visita", "")
    texto = achados.resumo(tmp_path)
    assert "total         1        2" in texto
    assert "#6: 2" in texto
    assert "achados" in achados.resumo(tmp_path / "vazio")


def test_dominio_publico_mostra_so_a_pagina_e_redireciona(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main

    monkeypatch.setattr(main, "data_dir", tmp_path)
    monkeypatch.setattr(achados, "carregar", lambda arquivo=None: ITENS)
    cliente = TestClient(main.app, follow_redirects=False)
    publico = {"host": "achadosluzinha.shulas.cloud", "user-agent": NAVEGADOR}
    raiz = cliente.get("/", headers=publico)
    assert raiz.status_code == 200 and "achadinho #6" in raiz.text
    ir = cliente.get("/ir/6", headers=publico)
    assert ir.status_code == 302 and ir.headers["location"] == "https://s.shopee.com.br/x"
    assert cliente.get("/ir/9", headers=publico).status_code == 404
    for rota in ("/achados/stats", "/youtube/status", "/health"):
        assert cliente.get(rota, headers=publico).status_code == 404
    assert "#6: 1" in achados.resumo(tmp_path)
