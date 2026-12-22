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
    assert "R$ 1.234,50" in html and "R$ 19,21" in html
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
    assert not achados.registrar(tmp_path, "visita", "WhatsApp/2.23")
    assert not achados.registrar(tmp_path, "visita", "")
    texto = achados.resumo(tmp_path)
    linha_total = next(l for l in texto.splitlines() if l.startswith("total")).split()
    assert linha_total[1:] == ["1", "0", "0", "2", "0"]
    assert "robôs ignorados: 3" in texto
    assert "cliques sem confirmação" in texto and "#6: 2" in texto
    assert "achados" in achados.resumo(tmp_path / "vazio")


def test_resumo_separa_pessoas_buscas_e_cliques_confirmados(tmp_path):
    sessao_a, sessao_b = "a" * 16, "b" * 16
    achados.registrar(tmp_path, "visita", NAVEGADOR, origem="perfil")
    achados.registrar(tmp_path, "pessoa", NAVEGADOR, origem="perfil", sessao=sessao_a)
    achados.registrar(tmp_path, "pessoa", NAVEGADOR, referer="m.youtube.com", sessao=sessao_b)
    achados.registrar(tmp_path, "busca", NAVEGADOR, 9, sessao=sessao_a)
    achados.registrar(tmp_path, "clique", NAVEGADOR, 9, sessao=sessao_a)
    achados.registrar(tmp_path, "clique", NAVEGADOR, 4)  # sem sessão: não confirmado
    texto = achados.resumo(tmp_path)
    linha_total = next(l for l in texto.splitlines() if l.startswith("total")).split()
    assert linha_total[1:] == ["1", "2", "1", "2", "1"]
    assert "pessoas que clicaram em algo: 1 de 2 (50%)" in texto
    assert "perfil: 1" in texto and "m.youtube.com: 1" in texto
    assert "buscas por número (placas do topo): #9: 1" in texto
    assert "cliques confirmados por achado: #9: 1" in texto
    assert "cliques sem confirmação" in texto and "#4: 1" in texto


def test_registro_guarda_app_aparelho_e_valida_campos(tmp_path):
    achados.registrar(tmp_path, "pessoa", NAVEGADOR, origem="Perfil<script>", referer="https://www.youtube.com/x",
                      sessao="nao-e-hex", requested_with="com.google.android.youtube")
    e = json.loads((tmp_path / achados.EVENTOS).read_text(encoding="utf-8"))
    assert e["app"] == "youtube" and e["disp"] == "celular" and e["ref"] == "youtube.com"
    assert "o" not in e and "s" not in e


def test_app_de_reconhece_apps_e_navegadores():
    assert achados.app_de("Mozilla/5.0 (iPhone) Instagram 300.0") == "instagram"
    assert achados.app_de("Mozilla/5.0 [FBAN/FBIOS;FBAV/400.0]") == "facebook"
    assert achados.app_de("Mozilla/5.0 (Linux; Android 14; wv) Chrome/120 Mobile") == "webview"
    assert achados.app_de("Mozilla/5.0 (Windows NT 10.0) Chrome/120 Safari/537.36") == "chrome"
    assert achados.app_de("Mozilla/5.0 (iPhone) Version/17 Mobile Safari/604.1") == "safari"
    assert achados.aparelho_de("Mozilla/5.0 (Windows NT 10.0) Chrome/120") == "computador"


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
    assert cliente.post("/achados/v?e=pessoa&s=" + "c" * 16 + "&o=perfil", headers=publico).status_code == 204
    assert cliente.post("/achados/v?e=busca&n=6&s=" + "c" * 16, headers=publico).status_code == 204
    assert cliente.post("/achados/v?e=outra", headers=publico).status_code == 204
    assert cliente.get("/ir/6?s=" + "c" * 16, headers=publico).status_code == 302
    texto = achados.resumo(tmp_path)
    assert "pessoas que clicaram em algo: 1 de 1 (100%)" in texto
    assert "cliques confirmados por achado: #6: 1" in texto and "buscas por número (placas do topo): #6: 1" in texto
    assert "perfil: 1" in texto
