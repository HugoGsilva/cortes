import json
from pathlib import Path

import pytest

from app import musica
from app.musica import Clipe, _altura_video, _eh_emoji, _trechos, carregar_plano, escrever_post


def _salvar(tmp_path, clipes, **extra):
    caminho = tmp_path / "plano.json"
    caminho.write_text(json.dumps({"clipes": clipes, **extra}), encoding="utf-8")
    return caminho


def _clipe(**campos):
    base = {"id": "01", "fonte": "a.mp4", "inicio": 1.0, "fim": 11.5, "layout": "meme", "texto": "olha isso", "titulo": "Ao vivo"}
    return {**base, **campos}


def test_plano_vira_clipes_com_padroes():
    plano, clipes = carregar_plano(Path("campanhas/mumford.json"))
    assert clipes and all(isinstance(c, Clipe) for c in clipes)
    assert len({c.id for c in clipes}) == len(clipes)
    assert all(c.layout in musica.LAYOUTS for c in clipes)


def test_planos_do_repo_carregam():
    for caminho in sorted(Path("campanhas").glob("*.json")):
        plano, clipes = carregar_plano(caminho)
        assert plano["saida_dir"] and clipes, caminho


def test_duracao_e_campos_opcionais(tmp_path):
    _, (clipe,) = carregar_plano(_salvar(tmp_path, [_clipe(zoom=0.15, legendas=[[0, 2, "la"]])]))
    assert clipe.duracao == 10.5
    assert clipe.zoom == 0.15 and clipe.legendas == [[0, 2, "la"]]
    assert clipe.texto_y == 420 and clipe.legenda_y == 1300 and clipe.recorte is None


@pytest.mark.parametrize(
    "campos, erro",
    [
        ({"layout": "quadrado"}, "layout"),
        ({"fim": 3.0}, "mínimo"),
        ({"texto": "   "}, "sem texto"),
    ],
)
def test_plano_invalido_e_recusado(tmp_path, campos, erro):
    with pytest.raises(ValueError, match=erro):
        carregar_plano(_salvar(tmp_path, [_clipe(**campos)], duracao_minima=5))


def test_campo_desconhecido_e_recusado(tmp_path):
    with pytest.raises(TypeError):
        carregar_plano(_salvar(tmp_path, [_clipe(cor="azul")]))


def test_hashtags_e_descricao_do_clipe_sobrescrevem_o_plano():
    plano = {"hashtags": "#a #b", "descricao_post": "geral"}
    padrao = Clipe(**_clipe())
    proprio = Clipe(**_clipe(hashtags="#c", descricao="só deste"))
    vazio = Clipe(**_clipe(hashtags=""))
    assert padrao.hashtags_de(plano) == "#a #b" and padrao.descricao_de(plano) == "geral"
    assert proprio.hashtags_de(plano) == "#c" and proprio.descricao_de(plano) == "só deste"
    assert vazio.hashtags_de(plano) == ""  # "" é escolha explícita, não cai no padrão


def test_emoji_separado_do_texto():
    assert _eh_emoji("🔥") and _eh_emoji("❤") and not _eh_emoji("a") and not _eh_emoji(" ")
    assert _trechos("vai 🔥🔥 sim") == [("vai ", False), ("🔥🔥", True), (" sim", False)]
    assert _trechos("") == []


def test_altura_do_video_par_e_proporcional():
    assert _altura_video(1920, 1080) == 608
    assert _altura_video(1080, 1920) == 1920
    assert _altura_video(1280, 720) % 2 == 0


def test_post_md_junta_hashtags_no_titulo_quando_cabe(tmp_path):
    plano = {"hashtags": "#live #music", "descricao_post": "Show inteiro no canal"}
    curto = Clipe(**_clipe(id="01", titulo="Voz absurda"))
    longo = Clipe(**_clipe(id="02", titulo="x" * 95))
    destino = tmp_path / "post.md"
    escrever_post(plano, [curto, longo], destino)
    texto = destino.read_text(encoding="utf-8")
    assert "## 01.mp4 (10.5s)" in texto
    assert "Voz absurda #live #music\n" in texto
    assert "x" * 95 + "\n" in texto and "x" * 95 + " #live" not in texto
    assert "Show inteiro no canal\n\n#live #music" in texto


@pytest.mark.skipif(not (Path(musica.FONTE_TEXTO).is_file() and Path(musica.FONTE_EMOJI).is_file()), reason="fontes ausentes")
def test_quebra_de_linha_nao_deixa_emoji_sozinho():
    escritor = musica.Escritor(56)
    linhas = escritor.quebrar("uma frase bem comprida para caber em pouca largura 🔥", 300)
    assert len(linhas) > 1
    assert all(linha.strip() != "🔥" for linha in linhas)
    assert all(escritor.largura(l) <= 300 or " " not in l.replace(" 🔥", "") for l in linhas)


def test_clipe_pronto_nao_exige_texto_e_so_e_copiado(tmp_path):
    fonte = tmp_path / "fonte"; fonte.mkdir()
    (fonte / "pronto.mp4").write_bytes(b"video da campanha")
    plano = _salvar(tmp_path, [{"id": "p1", "fonte": "pronto.mp4", "inicio": 0, "fim": 0, "layout": "pronto",
                                "texto": "", "titulo": "t", "pronto": True}],
                    duracao_minima=15, fonte_dir=str(fonte), saida_dir=str(tmp_path / "saida"))
    _, (clipe,) = carregar_plano(plano)
    assert clipe.pronto
    assert musica.main([str(plano)]) == 0
    assert (tmp_path / "saida" / "p1.mp4").read_bytes() == b"video da campanha"
