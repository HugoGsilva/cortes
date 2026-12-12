import io
import json
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import yt


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch, tmp_path):
    def proibido(*_args, **_kwargs):
        raise AssertionError("teste tentou acessar a rede")

    monkeypatch.setattr(urllib.request, "urlopen", proibido)
    monkeypatch.setattr(yt, "_acesso", lambda: "token-falso")
    monkeypatch.setattr(yt, "PAUSA", tmp_path / "dados" / "fila_pausa.json")


def _http(code, corpo):
    bruto = corpo if isinstance(corpo, bytes) else json.dumps(corpo).encode()
    return urllib.error.HTTPError("https://x", code, "erro", {}, io.BytesIO(bruto))


def _youtube(code, reason, message):
    return _http(code, {"error": {"code": code, "message": message, "errors": [{"reason": reason, "message": message}]}})


LIMITE = ("uploadLimitExceeded", "The user has exceeded the number of videos they may upload.")


def _plano(tmp_path, nome, ids, publicados=None, renderizados=None):
    saida = tmp_path / nome / "saida"
    saida.mkdir(parents=True)
    for clipe_id in ids if renderizados is None else renderizados:
        (saida / f"{clipe_id}.mp4").write_bytes(b"\0" * 10)
    if publicados is not None:
        (saida / "publicados.json").write_text(json.dumps(publicados), encoding="utf-8")
    caminho = tmp_path / f"{nome}.json"
    caminho.write_text(json.dumps({
        "saida_dir": str(saida),
        "hashtags": "#live",
        "clipes": [
            {"id": i, "fonte": "a.mp4", "inicio": 0, "fim": 10, "layout": "cheio", "texto": "oi", "titulo": f"t {i}"}
            for i in ids
        ],
    }), encoding="utf-8")
    return caminho


def _publicados(caminho):
    registro = Path(json.loads(caminho.read_text(encoding="utf-8"))["saida_dir"]) / "publicados.json"
    return json.loads(registro.read_text(encoding="utf-8")) if registro.is_file() else {}


@pytest.fixture
def uploads(monkeypatch):
    """Upload falso: devolve ids em sequência ou levanta o erro da vez."""
    feitos = []
    respostas = []

    def falso(video, snippet, status):
        if respostas:
            resposta = respostas.pop(0)
            if isinstance(resposta, BaseException):
                raise resposta
        feitos.append((video.stem, snippet, status))
        return f"vid{len(feitos)}"

    monkeypatch.setattr(yt, "_upload", falso)
    monkeypatch.setattr(yt, "_api", lambda *_a, **_k: {"items": [{"status": {"privacyStatus": "private"}}]})
    return feitos, respostas


# ---------- erros do Google ----------

def test_upload_limit_vem_com_reason_e_tipo_upload():
    erro = yt._erro_google(_youtube(400, *LIMITE))
    assert isinstance(erro, SystemExit)
    assert erro.status == 400 and erro.motivo == "uploadLimitExceeded"
    assert erro.tipo() == "upload"
    assert "(400, uploadLimitExceeded)" in str(erro)


def test_quota_exceeded_e_cota_nao_limite_do_canal():
    erro = yt._erro_google(_youtube(403, "quotaExceeded", "The request cannot be completed because you have exceeded your quota."))
    assert erro.tipo() == "cota"


def test_mensagem_antiga_sem_reason_ainda_e_limite_do_canal():
    erro = yt._erro_google(_http(400, {"error": {"message": LIMITE[1]}}))
    assert erro.motivo is None and erro.tipo() == "upload"


def test_token_vencido_e_outros_erros():
    token = yt._erro_google(_http(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}))
    assert token.tipo() == "token" and "expired" in str(token)
    assert yt._erro_google(_youtube(400, "invalidTitle", "bad title")).tipo() == "outro"
    assert yt._erro_google(_http(500, b"<html>oops</html>")).tipo() == "outro"
    # "limit" solto não é mais confundido com o limite diário (antes qualquer "limit" parava a fila).
    assert yt._erro_google(_youtube(403, "rateLimitExceeded", "rate limit")).tipo() == "outro"


def test_upload_real_converte_http_error(monkeypatch, tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")

    def recusa(req, timeout):
        raise _youtube(400, *LIMITE)

    monkeypatch.setattr(urllib.request, "urlopen", recusa)
    with pytest.raises(yt.ErroYouTube) as info:
        yt._upload(video, {"title": "t"}, {"privacyStatus": "private"})
    assert info.value.tipo() == "upload"


# ---------- pausa ----------

def test_pausa_dura_24h_e_some_quando_vence():
    agora = datetime(2026, 12, 10, 19, 0, 2, tzinfo=timezone.utc)
    ate = yt.pausar("limite", agora)
    assert ate == agora + timedelta(hours=24)
    assert json.loads(yt.PAUSA.read_text(encoding="utf-8"))["pausado_ate"] == "2026-12-11T19:00:02+00:00"
    assert yt.pausada_ate(agora + timedelta(hours=5)) == ate
    # Mesma hora da tarefa no dia seguinte, segundos antes do fim: já libera (folga).
    assert yt.pausada_ate(datetime(2026, 12, 11, 19, 0, 0, tzinfo=timezone.utc)) is None
    assert not yt.PAUSA.exists()


def test_pausa_estragada_nao_trava_a_fila():
    yt.PAUSA.parent.mkdir(parents=True)
    yt.PAUSA.write_text("{nada", encoding="utf-8")
    assert yt.pausada_ate() is None


# ---------- fila ----------

def test_fila_intercala_campanhas_e_pula_publicados(tmp_path):
    a = _plano(tmp_path, "a", ["a1", "a2", "a3"], publicados={"a1": {"video_id": "x", "url": "u", "publica_em": "2026-12-01T00:00:00+00:00"}})
    b = _plano(tmp_path, "b", ["b1", "b2"], renderizados=["b1"])
    ordem, _ = yt.montar_fila([a, b])
    assert [clipe.id for _, clipe, _, _ in ordem] == ["a2", "b1", "a3"]
    ordem, _ = yt.montar_fila([a, b], com="3")
    assert [clipe.id for _, clipe, _, _ in ordem] == ["a3"]


def test_ultimo_horario_ignora_estacionados(tmp_path):
    longe = (datetime.now(timezone.utc) + timedelta(days=3)).replace(microsecond=0)
    a = _plano(tmp_path, "a", ["a1", "a2"], publicados={
        "a1": {"video_id": "x", "url": "u", "publica_em": longe.isoformat()},
        "a0": {"video_id": "y", "url": "u", "publica_em": "2099-01-01T00:00:00+00:00", "estacionado": "2026-12-10T00:00:00Z"},
    })
    _, ultimo = yt.montar_fila([a])
    assert ultimo == longe


def test_fila_respeita_max_e_grava_enviado_em(tmp_path, uploads, capsys):
    feitos, _ = uploads
    a = _plano(tmp_path, "a", ["a1", "a2", "a3"], publicados={"velho": {"video_id": "v", "url": "u", "publica_em": "2026-12-01T00:00:00+00:00"}})
    yt.fila([a], maximo=2, fuso="America/New_York", a_cada=1.3, janela=(10, 23))
    assert [f[0] for f in feitos] == ["a1", "a2"]
    registro = _publicados(a)
    assert "enviado_em" not in registro["velho"]  # registros antigos continuam como estavam
    for clipe_id in ("a1", "a2"):
        info = registro[clipe_id]
        assert set(info) == {"video_id", "url", "publica_em", "enviado_em"}
        assert datetime.fromisoformat(info["enviado_em"]) <= datetime.now(timezone.utc)
        assert info["publica_em"].endswith("Z")  # agendado (privado com publishAt)
    assert "ok: 2 enviados, 1 na fila" in capsys.readouterr().out


def test_limite_do_canal_pausa_e_proximas_rodadas_saem_sem_tentar(tmp_path, uploads, capsys):
    feitos, respostas = uploads
    a = _plano(tmp_path, "a", ["a1", "a2", "a3"])
    respostas += [None, yt._erro_google(_youtube(400, *LIMITE))]
    yt.fila([a], maximo=4, fuso="America/New_York", a_cada=1.3, janela=(10, 23))
    saida = capsys.readouterr().out
    assert [f[0] for f in feitos] == ["a1"]
    assert "uploadLimitExceeded" in saida and "1 enviados, 2 na fila" in saida and "pausada até" in saida
    ate = yt.pausada_ate()
    assert ate is not None and ate > datetime.now(timezone.utc) + timedelta(hours=23)

    yt.fila([a], maximo=4, fuso="America/New_York", a_cada=1.3, janela=(10, 23))
    saida = capsys.readouterr().out.strip().splitlines()
    assert len(saida) == 1 and saida[0].startswith("= fila pausada até")
    assert [f[0] for f in feitos] == ["a1"]


def test_cota_da_api_para_sem_pausar(tmp_path, uploads, capsys):
    _, respostas = uploads
    a = _plano(tmp_path, "a", ["a1"])
    respostas.append(yt._erro_google(_youtube(403, "quotaExceeded", "quota")))
    yt.fila([a], maximo=4, fuso="America/New_York", a_cada=1.3, janela=None)
    assert "cota da API do PROJETO" in capsys.readouterr().out
    assert yt.pausada_ate() is None


def test_erro_desconhecido_para_a_fila_com_mensagem(tmp_path, uploads, capsys):
    _, respostas = uploads
    a = _plano(tmp_path, "a", ["a1", "a2"])
    respostas.append(yt._erro_google(_youtube(400, "invalidTitle", "bad title")))
    with pytest.raises(SystemExit):
        yt.fila([a], maximo=4, fuso="America/New_York", a_cada=1.3, janela=None)
    assert "erro inesperado do YouTube em a1" in capsys.readouterr().out
    assert yt.pausada_ate() is None
    assert _publicados(a) == {}


def test_dry_run_nao_chama_a_api_nem_com_pausa(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(yt, "_upload", lambda *a: (_ for _ in ()).throw(AssertionError("upload no dry-run")))
    monkeypatch.setattr(yt, "_api", lambda *a, **k: (_ for _ in ()).throw(AssertionError("api no dry-run")))
    a = _plano(tmp_path, "a", ["a1", "a2"])
    b = _plano(tmp_path, "b", ["b1"])
    yt.pausar("limite")
    assert yt.main(["fila", str(a), str(b), "--max", "2", "--a-cada", "1.3", "--dry-run"]) == 0
    saida = capsys.readouterr().out
    assert "pausada até" in saida and "3 na fila; 0/4 enviados nas últimas 24h; enviaria 2" in saida
    assert "a1" in saida and "b1" in saida and "a2" not in saida
    assert _publicados(a) == {}


# ---------- teto de 24h ----------

def _ha(horas):
    return (datetime.now(timezone.utc) - timedelta(hours=horas)).replace(microsecond=0).isoformat()


def _registro_enviado(horas):
    return {"video_id": "v", "url": "u", "publica_em": "2026-12-01T00:00:00+00:00", "enviado_em": _ha(horas)}


def test_contagem_24h_soma_campanhas_e_ignora_antigos(tmp_path):
    a = _plano(tmp_path, "a", ["a1"], publicados={
        "x": _registro_enviado(1), "y": _registro_enviado(25),
        "sem": {"video_id": "v", "url": "u", "publica_em": "2026-12-01T00:00:00+00:00"},
        "torto": {"video_id": "v", "url": "u", "publica_em": "2026-12-01T00:00:00+00:00", "enviado_em": "ontem"},
    })
    b = _plano(tmp_path, "b", ["b1"], publicados={"z": _registro_enviado(23)})
    assert len(yt.enviados_24h([a, b])) == 2


def test_rodada_envia_so_o_que_cabe_no_teto(tmp_path, uploads, capsys):
    feitos, _ = uploads
    a = _plano(tmp_path, "a", ["a1", "a2", "a3"], publicados={"x": _registro_enviado(2)})
    b = _plano(tmp_path, "b", ["b1"], publicados={"y": _registro_enviado(3)})
    yt.fila([a, b], maximo=4, fuso="America/New_York", a_cada=1.3, janela=None, max_24h=4)
    assert [f[0] for f in feitos] == ["a1", "b1"]
    assert "ok: 2 enviados" in capsys.readouterr().out
    # Os dois novos têm enviado_em: a próxima rodada já está no teto.
    yt.fila([a, b], maximo=4, fuso="America/New_York", a_cada=1.3, janela=None, max_24h=4)
    saida = capsys.readouterr().out.strip().splitlines()
    assert len(saida) == 1 and saida[0].startswith("= teto diário atingido (4/4 nas últimas 24h), próximo envio possível às ")
    assert len(feitos) == 2


def test_proxima_vaga_e_quando_o_mais_antigo_sai_da_janela():
    agora = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    recentes = [agora - timedelta(hours=h) for h in (20, 10, 5, 1)]
    folga = timedelta(minutes=10)
    assert yt._vaga_em(recentes, 4) == agora + timedelta(hours=4) - folga
    assert yt._vaga_em(recentes, 3) == agora + timedelta(hours=14) - folga  # precisa sair 2


def test_rodada_do_mesmo_horario_no_dia_seguinte_tem_vaga(tmp_path):
    # Ontem a rodada das 20:00 subiu às 20:00:08..20:00:23; hoje a das 20:00:02 já pode enviar.
    ontem = datetime(2026, 12, 11, 23, 0, tzinfo=timezone.utc)
    registro = {
        f"c{i}": {"video_id": "v", "url": "u", "publica_em": "2026-12-12T00:00:00+00:00",
                  "enviado_em": (ontem + timedelta(seconds=8 + 5 * i)).isoformat()}
        for i in range(4)
    }
    a = _plano(tmp_path, "a", ["a1"], publicados=registro)
    hoje = ontem + timedelta(days=1, seconds=2)
    assert yt.enviados_24h([a], agora=hoje) == []
    # Uma rodada intermediária (4h antes) continua barrada.
    assert len(yt.enviados_24h([a], agora=hoje - timedelta(hours=4))) == 4


def test_dry_run_mostra_teto_sem_enviar(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(yt, "_upload", lambda *a: (_ for _ in ()).throw(AssertionError("upload no dry-run")))
    a = _plano(tmp_path, "a", ["a1", "a2", "a3"], publicados={"x": _registro_enviado(2), "y": _registro_enviado(4)})
    yt.main(["fila", str(a), "--max", "4", "--max-24h", "3", "--dry-run"])
    saida = capsys.readouterr().out
    assert "2/3 enviados nas últimas 24h; enviaria 1" in saida and "a1" in saida and "a2" not in saida
    yt.main(["fila", str(a), "--max", "4", "--max-24h", "2", "--dry-run"])
    assert "(dry-run) = teto diário atingido (2/2" in capsys.readouterr().out
