import json
from datetime import datetime, timezone

import pytest

from app import meta_reels as meta


@pytest.fixture
def dados(tmp_path):
    pacote = tmp_path / "33-cortina-medidas"
    pacote.mkdir()
    video = pacote / "guia.mp4"
    video.write_bytes(b"guia")
    return dict(pacote=pacote, video=video, produto=5,
                horario=datetime.fromisoformat("2026-12-28T18:10:00-03:00"),
                legendas={r: meta.link_achado(5, r) + "\n#publi" for r in meta.PERFIS},
                perfis=dict(meta.PERFIS))


def test_agenda_com_fuso_e_sem_reenvio(dados):
    meta.registrar_programacao(**dados)
    pacote = dados["pacote"]
    agenda = json.loads((pacote / meta.ARQUIVO).read_text(encoding="utf-8"))
    assert datetime.fromisoformat(agenda["utc"]) == datetime(2026,12,28,21,10,tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="registrado"):
        meta.registrar_programacao(**dados)
    outro = pacote.parent / "copia"
    outro.mkdir()
    arquivo = outro / "copia.mp4"
    arquivo.write_bytes(b"guia")
    with pytest.raises(ValueError, match="outro pacote"):
        meta.conferir_disponivel(outro, arquivo)


@pytest.mark.parametrize("campo", ["horario", "perfis", "legendas", "video"])
def test_agenda_invalida(dados, campo):
    if campo == "horario":
        dados[campo] = datetime(2026,12,28)
    elif campo == "perfis":
        dados[campo]["instagram"] = "outra"
    elif campo == "legendas":
        dados[campo]["instagram"] = dados[campo]["facebook"]
    else:
        dados[campo] = dados["pacote"].parent / "fora.mp4"
    with pytest.raises(ValueError):
        meta.registrar_programacao(**dados)
    assert not (dados["pacote"] / meta.ARQUIVO).exists()


def test_publicacoes_independentes(dados):
    meta.registrar_programacao(**dados)
    p = dados["pacote"]
    fb = "https://www.facebook.com/reel/123/"
    with pytest.raises(ValueError):
        meta.registrar_publicado(p, "instagram", meta.PERFIS["instagram"], fb)
    with pytest.raises(ValueError):
        meta.registrar_publicado(p, "facebook", "pessoal", fb)
    meta.registrar_publicado(p, "facebook", meta.PERFIS["facebook"], fb+"?tracking=privado")
    assert json.loads((p/"meta-facebook-publicado.json").read_text(encoding="utf-8"))["url"] == fb
    assert not (p/"meta-instagram-publicado.json").exists()
    with pytest.raises(FileExistsError):
        meta.registrar_publicado(p, "facebook", meta.PERFIS["facebook"], fb)
