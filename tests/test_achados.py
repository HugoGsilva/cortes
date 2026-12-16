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
    assert 'href="https://s.shopee.com.br/b?x=1&amp;y=2" rel="nofollow sponsored noopener"' in html
    assert "por volta de R$ 1.234,50" in html and "por volta de R$ 19,21" in html
    assert html.index('id="a2"') < html.index('id="a1"')


def test_imagem_so_aceita_nome_nn_jpg():
    assert achados.imagem("01.jpg") is not None
    for nome in ("../carro.json", "1.jpg", "01.png", "aa.jpg", "011.jpg"):
        assert achados.imagem(nome) is None


def test_dados_versionados_tem_foto_para_cada_achado():
    itens = json.loads((achados.PASTA / "carro.json").read_text(encoding="utf-8"))
    assert itens and all(achados.imagem(f"{i['n']:02d}.jpg") for i in itens)
