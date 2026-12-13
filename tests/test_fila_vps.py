from datetime import datetime

import pytest

from app import fila_vps, vps


def test_so_aceita_caminhos_da_fila(tmp_path):
    ok = ["campanhas/connor/saida/01-final-praia.mp4", "campanhas/connor/saida/publicados.json",
          "contas/country.json", "youtube_local.json", "google_client.json", "eventos.jsonl",
          "fila_pausa.json", "fila_pausa_vocal.json"]
    for caminho in ok:
        assert fila_vps.caminho_seguro(tmp_path, caminho, escrita=True).name
    ruins = ["../segredo", "campanhas/../../etc/passwd", "cortes.db", "youtube.json", "campanhas/a/fonte/x.mp4",
             "contas/../x.json", "/etc/passwd", ""]
    for caminho in ruins:
        with pytest.raises(ValueError):
            fila_vps.caminho_seguro(tmp_path, caminho, escrita=True)


def test_logins_entram_mas_nao_saem(tmp_path):
    for caminho in ["contas/country.json", "youtube_local.json", "google_client.json"]:
        with pytest.raises(ValueError):
            fila_vps.caminho_seguro(tmp_path, caminho, escrita=False)
    for caminho in ["eventos.jsonl", "fila.log", "campanhas/a/saida/publicados.json"]:
        assert fila_vps.caminho_seguro(tmp_path, caminho, escrita=False)


def test_gravar_e_listar(tmp_path):
    assert fila_vps.gravar(tmp_path, "campanhas/a/saida/c1.mp4", [b"ab", b"cd"]) == 4
    (tmp_path / "fila" / "campanhas" / "a" / "saida" / "c2.mp4.parcial").write_bytes(b"x")
    (tmp_path / "fila" / "lixo.txt").write_text("x")
    assert fila_vps.lista(tmp_path) == {"campanhas/a/saida/c1.mp4": 4}


def test_fila_comeca_desligada_e_liga(tmp_path):
    assert not fila_vps.ativa(tmp_path)
    fila_vps.definir_ativa(tmp_path, True)
    assert fila_vps.ativa(tmp_path)
    fila_vps.definir_ativa(tmp_path, False)
    assert not fila_vps.ativa(tmp_path)


def test_proxima_rodada_nos_horarios_de_brasilia():
    fuso = fila_vps.FUSO
    assert fila_vps.proxima_rodada(datetime(2026, 12, 12, 23, 0, tzinfo=fuso)) == datetime(2026, 12, 13, 6, 0, tzinfo=fuso)
    assert fila_vps.proxima_rodada(datetime(2026, 12, 13, 6, 0, tzinfo=fuso)) == datetime(2026, 12, 13, 12, 0, tzinfo=fuso)
    assert fila_vps.proxima_rodada(datetime(2026, 12, 13, 15, 59, tzinfo=fuso)) == datetime(2026, 12, 13, 16, 0, tzinfo=fuso)


def test_planos_do_servidor_sao_os_do_repo():
    planos = fila_vps.planos()
    assert "campanhas/onestate.json" in planos and planos == sorted(planos)


def test_caminho_remoto_do_pc_casa_com_o_do_servidor(tmp_path):
    plano = {"saida_dir": ".data/campanhas/connor/saida"}
    remoto = vps.remoto_de(plano, "01-final-praia.mp4")
    assert remoto == "campanhas/connor/saida/01-final-praia.mp4"
    assert fila_vps.caminho_seguro(tmp_path, remoto, escrita=True) == tmp_path / "fila" / remoto
