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
        if query == bf.FILA:  # páginas de 4, para exercitar a paginação
            meus, i = [p for p in no_buffer if p["channelId"] == v["canal"]], int(v["depois"] or 0)
            return {"posts": {"pageInfo": {"hasNextPage": i + 4 < len(meus), "endCursor": str(i + 4)},
                              "edges": [{"node": p} for p in meus[i:i + 4]]}}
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


def _cai_a_rede(monkeypatch, criou: bool):
    """A primeira criação falha: com criou=True o Buffer guarda o post e só a resposta se perde."""
    real, caiu = bf.br.bp._consultar, []

    def consultar(chave, query, v):
        if query != bf.br.CRIAR or caiu:
            return real(chave, query, v)
        caiu.append(1)
        if criou:
            real(chave, query, v)
        raise RuntimeError("Falha de rede")
    monkeypatch.setattr(bf.br.bp, "_consultar", consultar)


@pytest.mark.parametrize("criou", [True, False])
def test_envio_sem_resposta_se_resolve_sem_repetir(buffer, monkeypatch, criou):
    _cai_a_rede(monkeypatch, criou)
    with pytest.raises(RuntimeError, match="Falha de rede"):
        bf.abastecer("pinterest", True)
    assert recibos()["pinterest"]["v0"]["estado"] == "enviando" and len(buffer) == criou
    if not criou:  # logo em seguida ainda não dá para ter certeza
        with pytest.raises(RuntimeError, match="agora há pouco"):
            bf.abastecer("pinterest", True)
        monkeypatch.setattr(bf, "CARENCIA", bf.timedelta(0))
    bf.abastecer("pinterest", True)
    assert len(buffer) == 10 and len({p["text"] for p in buffer}) == 10
    assert {r["estado"] for r in recibos()["pinterest"].values()} == {"scheduled"}
    assert recibos()["pinterest"]["v0"]["id"] == "p0"


def test_simular_nao_grava_a_recuperacao(buffer):
    antes = json.dumps({"instagram": {"v0": {"estado": "enviando", "quando": "2027-01-01T12:10:00-03:00"}}})
    bf.RECIBOS.write_text(antes, encoding="utf-8")
    bf.abastecer("instagram", False)
    assert bf.RECIBOS.read_text(encoding="utf-8") == antes and buffer == []


def test_erro_de_publicacao_aparece_com_o_motivo(buffer, capsys):
    bf.abastecer("instagram", True)
    buffer[0].update(status="error", error={"message": "token vencido"})
    bf.abastecer("instagram", True)
    assert "v0: error no Buffer. token vencido" in capsys.readouterr().out


def test_chave_entra_mas_nao_sai(tmp_path):
    assert fila_vps.caminho_seguro(tmp_path, "buffer.json", escrita=True)
    assert fila_vps.caminho_seguro(tmp_path, "redes/lote4/recibos.json", escrita=False)
    for ruim in ("buffer.json", "redes/lote4/../../buffer.json"):
        with pytest.raises(ValueError):
            fila_vps.caminho_seguro(tmp_path, ruim, escrita=False)


def test_servidor_sem_chave_nao_roda(tmp_path):
    assert "sem chave" in fila_vps.buffer(tmp_path, agendar=True)
