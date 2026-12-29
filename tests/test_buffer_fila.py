import json
from datetime import datetime, timezone

import pytest

from app import buffer_fila as bf
from app import fila_vps


@pytest.fixture
def buffer(tmp_path, monkeypatch):
    lote, finais = tmp_path / "lote4", tmp_path / "saida"
    lote.mkdir(), finais.mkdir()
    monkeypatch.setattr(bf, "LOTE", lote)
    monkeypatch.setattr(bf, "FINAIS", finais)
    monkeypatch.setattr(bf, "RECIBOS", lote / "recibos.json")
    monkeypatch.setattr(bf, "conexao", lambda: {"chave": "segredo", "org": "o", "canal": "pin", "board_id": "b"})
    ids = [f"v{i}" for i in range(14)]
    (lote / "posts.txt").write_text("".join(f"{i}|{n + 1}|Título {i}|Texto {i}\n" for n, i in enumerate(ids)), encoding="utf-8")
    (lote / "ordem1.txt").write_text(" ".join(ids), encoding="utf-8")
    for i in ids:
        (finais / f"{i}.mp4").write_bytes(i.encode())
    no_buffer = []

    def consultar(chave, query, v):
        if query == bf.bi.CANAIS:
            return {"channels": [{"id": c, "service": s, "name": "garagemdaluzinha", "isDisconnected": False, "isLocked": False}
                                 for c, s in (("ig", "instagram"), ("pin", "pinterest"))]}
        if query == bf.br.POSTS:
            return {"posts": {"pageInfo": {"hasNextPage": False},
                              "edges": [{"node": p} for p in no_buffer if p["channelId"] == v["canal"]]}}
        assert query == bf.br.CRIAR
        e = v["input"]
        no_buffer.append({"id": f"p{len(no_buffer)}", "channelId": e["channelId"], "status": "scheduled",
                          "text": e["text"], "dueAt": e["dueAt"], "metadata": e["metadata"]})
        return {"createPost": {"__typename": "PostActionSuccess", "post": no_buffer[-1]}}
    monkeypatch.setattr(bf.br.bp, "_consultar", consultar)
    monkeypatch.setattr(bf.br, "subir", lambda c, video: video.stem)
    return no_buffer


def recibos():
    return json.loads(bf.RECIBOS.read_text(encoding="utf-8"))


def test_simular_nao_agenda(buffer):
    bf.abastecer("instagram", False)
    assert buffer == [] and not bf.RECIBOS.exists()


def test_enche_e_completa_sem_repetir(buffer):
    bf.abastecer("instagram", True)
    assert len(buffer) == 10 and all(p["metadata"]["instagram"]["isAiGenerated"] for p in buffer)
    bf.abastecer("instagram", True)
    assert len(buffer) == 10
    for p in buffer[:6]:
        p["status"] = "sent"
    bf.abastecer("instagram", True)
    assert len(buffer) == 14 and len({p["text"] for p in buffer}) == 14
    horas = [datetime.fromisoformat(p["dueAt"].replace("Z", "+00:00")) for p in buffer]
    assert horas == sorted(set(horas)) and horas[0] > datetime.now(timezone.utc)


def test_apagado_no_buffer_nao_volta_nem_trava(buffer, capsys):
    bf.abastecer("pinterest", True)
    del buffer[0]
    bf.abastecer("pinterest", True)
    assert recibos()["pinterest"]["v0"]["estado"] == "sumiu" and "v0: sumiu" in capsys.readouterr().out
    assert len([p for p in buffer if "Texto v0\n" in p["text"]]) == 0 and len(buffer) == 10


def test_envio_sem_confirmacao_bloqueia(buffer):
    bf.RECIBOS.write_text(json.dumps({"instagram": {"v0": {"estado": "enviando", "quando": "2027-01-01T12:10:00-03:00"}}}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="sem confirmação"):
        bf.abastecer("instagram", True)


def test_chave_entra_mas_nao_sai(tmp_path):
    assert fila_vps.caminho_seguro(tmp_path, "buffer.json", escrita=True)
    assert fila_vps.caminho_seguro(tmp_path, "redes/lote4/recibos.json", escrita=False)
    for ruim in ("buffer.json", "redes/lote4/../../buffer.json"):
        with pytest.raises(ValueError):
            fila_vps.caminho_seguro(tmp_path, ruim, escrita=False)


def test_servidor_sem_chave_nao_roda(tmp_path):
    assert "sem chave" in fila_vps.buffer(tmp_path, agendar=True)
