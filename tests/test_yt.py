import io
import json
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import yt

_ACESSO_REAL = yt._acesso  # guardado antes do fixture trocar por um token falso


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch, tmp_path):
    def proibido(*_args, **_kwargs):
        raise AssertionError("teste tentou acessar a rede")

    monkeypatch.setattr(urllib.request, "urlopen", proibido)
    monkeypatch.setattr(yt, "_acesso", lambda: "token-falso")
    monkeypatch.setattr(yt, "PAUSA", tmp_path / "dados" / "fila_pausa.json")
    monkeypatch.setattr(yt, "CONTA", tmp_path / "dados" / "youtube_local.json")
    monkeypatch.setattr(yt, "CONTAS", tmp_path / "dados" / "contas")
    monkeypatch.setattr(yt, "EVENTOS", tmp_path / "dados" / "eventos.jsonl")
    monkeypatch.setattr(yt, "CANAIS", tmp_path / "canais.json")
    monkeypatch.setattr(yt, "_canal", yt.CANAL_PADRAO)


def _http(code, corpo):
    bruto = corpo if isinstance(corpo, bytes) else json.dumps(corpo).encode()
    return urllib.error.HTTPError("https://x", code, "erro", {}, io.BytesIO(bruto))


def _youtube(code, reason, message):
    return _http(code, {"error": {"code": code, "message": message, "errors": [{"reason": reason, "message": message}]}})


LIMITE = ("uploadLimitExceeded", "The user has exceeded the number of videos they may upload.")


def _plano(tmp_path, nome, ids, publicados=None, renderizados=None, canal=None):
    saida = tmp_path / nome / "saida"
    saida.mkdir(parents=True)
    for clipe_id in ids if renderizados is None else renderizados:
        (saida / f"{clipe_id}.mp4").write_bytes(b"\0" * 10)
    if publicados is not None:
        (saida / "publicados.json").write_text(json.dumps(publicados), encoding="utf-8")
    caminho = tmp_path / f"{nome}.json"
    caminho.write_text(json.dumps({
        **({"canal": canal} if canal else {}),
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

    def falso(video, snippet, status, extra=None):
        if respostas:
            resposta = respostas.pop(0)
            if isinstance(resposta, BaseException):
                raise resposta
        feitos.append((video.stem, snippet, status, extra))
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


def test_campanha_indisponivel_sai_da_fila_e_volta_quando_liberar(tmp_path, monkeypatch):
    from app import cr
    a = _plano(tmp_path, "a", ["a1", "a2"])
    b = _plano(tmp_path, "b", ["b1"])
    plano = json.loads(b.read_text(encoding="utf-8"))
    b.write_text(json.dumps({**plano, "url": "https://contentrewards.com/c/campaigns/4d2c7463-840f-4630-9dd7-5b1f9ad96723"}),
                 encoding="utf-8")
    monkeypatch.setattr(yt, "_situacao", {})
    monkeypatch.setattr(yt, "FORA_DA_FILA", {})
    monkeypatch.setattr(cr, "motivo_fora_da_fila", lambda campanha: "campanha paused")
    ordem, _ = yt.montar_fila([a, b])
    assert [clipe.id for _, clipe, _, _ in ordem] == ["a1", "a2"]
    assert yt.FORA_DA_FILA == {"b": "campanha paused (1 parados)"}

    monkeypatch.setattr(yt, "_situacao", {})  # nova rodada, campanha reaberta
    monkeypatch.setattr(cr, "motivo_fora_da_fila", lambda campanha: None)
    ordem, _ = yt.montar_fila([a, b])
    assert [clipe.id for _, clipe, _, _ in ordem] == ["a1", "b1", "a2"]


def test_site_fora_do_ar_nao_trava_a_fila(tmp_path, monkeypatch):
    from app import cr
    b = _plano(tmp_path, "b", ["b1"])
    plano = json.loads(b.read_text(encoding="utf-8"))
    b.write_text(json.dumps({**plano, "url": "https://contentrewards.com/c/campaigns/4d2c7463-840f-4630-9dd7-5b1f9ad96723"}),
                 encoding="utf-8")
    monkeypatch.setattr(yt, "_situacao", {})

    def fora(campanha):
        raise RuntimeError("HTTP 503")
    monkeypatch.setattr(cr, "motivo_fora_da_fila", fora)
    ordem, _ = yt.montar_fila([b])
    assert [clipe.id for _, clipe, _, _ in ordem] == ["b1"]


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
        assert set(info) == {"video_id", "url", "publica_em", "enviado_em", "canal"}
        assert info["canal"] == yt.CANAL_PADRAO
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
    assert "uploadLimitExceeded" in saida and "1 enviados, 2 na fila" in saida and "Canal pausado até" in saida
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


# ---------- vários canais ----------

def _fila(planos, **kw):
    yt.fila(planos, maximo=kw.pop("maximo", 4), fuso="America/New_York", a_cada=1.3, janela=None, **kw)


def test_nome_de_canal_e_arquivos_por_canal(tmp_path):
    assert yt._arquivo_conta(yt.CANAL_PADRAO) == yt.CONTA
    assert yt._arquivo_conta("country") == yt.CONTAS / "country.json"
    assert yt._arquivo_pausa("country").name == "fila_pausa_country.json"
    with pytest.raises(SystemExit):
        yt.usar_canal("../fora")


def test_cada_canal_tem_o_proprio_teto_e_registro(tmp_path, uploads, capsys):
    feitos, _ = uploads
    # Envios recentes do canal antigo (registro sem "canal") não ocupam o teto do canal novo.
    antigos = {f"v{i}": _registro_enviado(1) for i in range(4)}
    a = _plano(tmp_path, "a", ["a1", "a2"], publicados=antigos, canal="country")
    b = _plano(tmp_path, "b", ["b1", "b2"], canal="vocal")
    _fila([a, b], max_24h=1)
    assert [f[0] for f in feitos] == ["a1", "b1"]
    assert _publicados(a)["a1"]["canal"] == "country" and _publicados(b)["b1"]["canal"] == "vocal"
    saida = capsys.readouterr().out
    assert "== canal country" in saida and "== canal vocal" in saida
    assert len(yt.enviados_24h([a], canal="country")) == 1 and len(yt.enviados_24h([a], canal="gta")) == 4
    tipos = [(e["canal"], e["tipo"]) for e in yt.eventos()]
    assert ("country", "envio") in tipos and ("vocal", "rodada") in tipos


def test_limite_de_um_canal_pausa_so_ele(tmp_path, uploads, capsys):
    feitos, respostas = uploads
    a = _plano(tmp_path, "a", ["a1", "a2"], canal="country")
    b = _plano(tmp_path, "b", ["b1"], canal="vocal")
    respostas += [None, yt._erro_google(_youtube(400, *LIMITE))]
    _fila([a, b])
    assert [f[0] for f in feitos] == ["a1", "b1"]
    assert yt.pausada_ate(canal="country") is not None and yt.pausada_ate(canal="vocal") is None
    erro = [e for e in yt.eventos("country") if e["tipo"] == "erro"][0]
    assert erro["erro"] == "upload" and erro["aceitos_24h"] == 1
    assert "depois de 1 envios em 24h" in capsys.readouterr().out


def test_cota_do_projeto_para_todos_os_canais(tmp_path, uploads):
    feitos, respostas = uploads
    a = _plano(tmp_path, "a", ["a1"], canal="country")
    b = _plano(tmp_path, "b", ["b1"], canal="vocal")
    respostas.append(yt._erro_google(_youtube(403, "quotaExceeded", "quota")))
    _fila([a, b])
    assert feitos == []


def test_login_vencido_num_canal_nao_impede_os_outros(tmp_path, uploads, capsys):
    feitos, respostas = uploads
    a = _plano(tmp_path, "a", ["a1"], canal="country")
    b = _plano(tmp_path, "b", ["b1"], canal="vocal")
    respostas.append(yt._erro_google(_http(400, {"error": "invalid_grant", "error_description": "expired"})))
    with pytest.raises(yt.ErroYouTube):
        _fila([a, b])
    assert [f[0] for f in feitos] == ["b1"]
    assert "login --canal country" in capsys.readouterr().out


def test_canal_sem_login_vira_erro_de_token():
    yt.usar_canal("novo")
    with pytest.raises(yt.ErroYouTube) as info:
        _ACESSO_REAL()
    assert info.value.tipo() == "token" and "login --canal novo" in str(info.value)


def test_painel_sem_api_mostra_cada_canal(tmp_path, capsys):
    agora = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    yt.CONTAS.mkdir(parents=True)
    (yt.CONTAS / "country.json").write_text(json.dumps({
        "refresh_token": "x", "canal_nome": "Front Row Country",
        "login_em": (agora - timedelta(days=6, hours=12)).isoformat(),
    }), encoding="utf-8")
    recente = {"x": {"video_id": "v", "url": "u", "publica_em": "2026-12-18T15:00:00+00:00",
                     "enviado_em": (agora - timedelta(hours=2)).isoformat(), "canal": "country"}}
    a = _plano(tmp_path, "a", ["a1", "a2"], publicados=recente, canal="country")
    b = _plano(tmp_path, "b", ["b1"], canal="vocal")
    yt.painel([a, b], max_24h=4, com_api=False, agora=agora)
    saida = capsys.readouterr().out
    assert "== canal country: 'Front Row Country'" in saida and "RENOVAR" in saida
    assert "teto: 1/4 nas últimas 24h, livre agora" in saida
    assert "fila: 2 renderizados pendentes (a 2)" in saida
    assert "== canal vocal: SEM LOGIN (rode `python -m app.yt login --canal vocal`)" in saida


# ---------- promoção paga ----------

def test_envio_declara_promocao_paga_por_padrao_e_o_plano_pode_desligar(tmp_path, uploads):
    feitos, _ = uploads
    a = _plano(tmp_path, "a", ["a1"])
    _fila([a])
    assert feitos[-1][3] == {"paidProductPlacementDetails": {"hasPaidProductPlacement": True}}
    dados = json.loads(a.read_text(encoding="utf-8"))
    dados["promocao_paga"] = False
    b = tmp_path / "b.json"
    saida = tmp_path / "b" / "saida"; saida.mkdir(parents=True); (saida / "b1.mp4").write_bytes(b"x")
    dados.update(saida_dir=str(saida), clipes=[{**dados["clipes"][0], "id": "b1"}])
    b.write_text(json.dumps(dados), encoding="utf-8")
    _fila([b])
    assert feitos[-1][3]["paidProductPlacementDetails"]["hasPaidProductPlacement"] is False


def test_plano_de_video_de_ia_declara_conteudo_sintetico(tmp_path, uploads):
    feitos, _ = uploads
    a = _plano(tmp_path, "a", ["a1"])
    _fila([a])
    assert "containsSyntheticMedia" not in feitos[-1][2]
    dados = json.loads(a.read_text(encoding="utf-8"))
    dados["conteudo_sintetico"] = True
    b = tmp_path / "b.json"
    saida = tmp_path / "b" / "saida"; saida.mkdir(parents=True); (saida / "b1.mp4").write_bytes(b"x")
    dados.update(saida_dir=str(saida), clipes=[{**dados["clipes"][0], "id": "b1"}])
    b.write_text(json.dumps(dados), encoding="utf-8")
    _fila([b])
    assert feitos[-1][2]["containsSyntheticMedia"] is True


def test_upload_real_pede_a_parte_de_promocao(monkeypatch, tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    pedidos = []

    def captura(req, timeout):
        pedidos.append(req)
        raise _youtube(400, *LIMITE)

    monkeypatch.setattr(urllib.request, "urlopen", captura)
    with pytest.raises(yt.ErroYouTube):
        yt._upload(video, {"title": "t"}, {"privacyStatus": "private"}, {"paidProductPlacementDetails": {"hasPaidProductPlacement": True}})
    assert "part=snippet,status,paidProductPlacementDetails" in pedidos[0].full_url
    assert json.loads(pedidos[0].data)["paidProductPlacementDetails"] == {"hasPaidProductPlacement": True}


def test_envios_antigos_de_campanha_que_mudou_de_canal_ainda_contam(tmp_path, uploads):
    feitos, _ = uploads
    longe = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0)
    # kameron subiu 3 no gta (registro sem "canal") e agora pertence ao country.
    antigos = {f"k{i}": {**_registro_enviado(2), "publica_em": longe.isoformat()} for i in range(3)}
    k = _plano(tmp_path, "k", ["k9"], publicados=antigos, canal="country")
    o = _plano(tmp_path, "o", ["o1", "o2"], canal=yt.CANAL_PADRAO)
    _fila([k, o], max_24h=4)
    enviados_gta = [f[0] for f in feitos if f[0].startswith("o")]
    assert enviados_gta == ["o1"]  # só 1 vaga: 3 dos 4 já foram usados pelo kameron no gta
    publica = datetime.fromisoformat(_publicados(o)["o1"]["publica_em"].replace("Z", "+00:00"))
    assert publica > longe  # agenda depois do último post já marcado no canal


# ---------- canal esperado ----------

def test_canais_do_repo_tem_id_e_nome():
    dados = json.loads(Path("canais.json").read_text(encoding="utf-8"))
    assert {"gta", "country", "vocal"} <= set(dados)
    assert all(v["id"].startswith("UC") and v["nome"] for v in dados.values())


def test_fila_nao_envia_se_o_login_for_de_outro_canal(tmp_path, uploads, capsys):
    feitos, _ = uploads
    yt.CANAIS.write_text(json.dumps({"country": {"id": "UCcerto", "nome": "Front Row Country"},
                                     "vocal": {"id": "UCvocal", "nome": "Live Vocal Moments"}}), encoding="utf-8")
    yt.CONTAS.mkdir(parents=True)
    (yt.CONTAS / "country.json").write_text(json.dumps({"refresh_token": "x", "canal_id": "UCpessoal"}), encoding="utf-8")
    (yt.CONTAS / "vocal.json").write_text(json.dumps({"refresh_token": "x", "canal_id": "UCvocal"}), encoding="utf-8")
    a = _plano(tmp_path, "a", ["a1"], canal="country")
    b = _plano(tmp_path, "b", ["b1"], canal="vocal")
    with pytest.raises(yt.ErroYouTube):
        _fila([a, b])
    assert [f[0] for f in feitos] == ["b1"]
    assert "escolha 'Front Row Country'" in capsys.readouterr().out
    assert yt.conferir_login("vocal") is None
    yt.painel([a, b], com_api=False)
    assert "CANAL ERRADO" in capsys.readouterr().out


def test_prontos_para_enviar_so_publicos_acima_de_1k():
    def item(views, privacidade="public"):
        return {"statistics": {"viewCount": str(views)}, "status": {"privacyStatus": privacidade}}
    stats = {"a1": item(999), "b2": item(1000), "c3": item(5400), "d4": item(8000, "private"), "e5": {}}
    ids = {"a1": "allen/01", "b2": "connor/02", "c3": "kameron/03", "d4": "allen/04"}
    assert yt.prontos_para_enviar(stats, ids) == [
        (5400, "kameron/03", "https://www.youtube.com/shorts/c3"),
        (1000, "connor/02", "https://www.youtube.com/shorts/b2"),
    ]


# ---------- horários fixos de envio ----------

def test_ler_horarios():
    assert yt.ler_horarios("19:00, 13,16:30") == [(13, 0), (16, 30), (19, 0)]
    assert yt.ler_horarios(None) is None and yt.ler_horarios("off") is None
    with pytest.raises(ValueError):
        yt.ler_horarios("25:00")


def test_proximo_horario_no_fuso_do_dono():
    h = [(13, 0), (16, 0), (19, 0), (22, 0)]
    f = yt.FUSO_DONO
    assert yt.proximo_horario(datetime(2026, 12, 14, 6, 0, tzinfo=f), h) == datetime(2026, 12, 14, 13, 0, tzinfo=f)
    assert yt.proximo_horario(datetime(2026, 12, 14, 13, 0, tzinfo=f), h) == datetime(2026, 12, 14, 16, 0, tzinfo=f)
    assert yt.proximo_horario(datetime(2026, 12, 14, 22, 0, tzinfo=f), h) == datetime(2026, 12, 15, 13, 0, tzinfo=f)
    # entrada em UTC: 01:00Z de 15/12 = 22:00 de 14/12 em Brasília
    assert yt.proximo_horario(datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc), h) == datetime(2026, 12, 15, 13, 0, tzinfo=f)


def test_fila_com_horarios_publica_nos_horarios_e_depois_do_ultimo(tmp_path, uploads):
    feitos, _ = uploads
    agora = datetime.now(timezone.utc)
    ultimo = yt.proximo_horario(agora + timedelta(hours=1), [(16, 0)])  # um post já agendado num desses horários
    a = _plano(tmp_path, "a", ["a1", "a2", "a3"], publicados={"a0": {
        "video_id": "x", "url": "u", "publica_em": ultimo.astimezone(timezone.utc).isoformat()}})
    horarios = [(13, 0), (16, 0), (19, 0), (22, 0)]
    yt.fila([a], maximo=3, fuso="America/New_York", a_cada=1.3, janela=(10, 23), max_24h=10, horarios=horarios)
    publica = [datetime.fromisoformat(f[2]["publishAt"].replace("Z", "+00:00")) for f in feitos]
    assert publica[0] == yt.proximo_horario(ultimo, horarios)
    assert publica[1] == yt.proximo_horario(publica[0], horarios)
    assert publica[2] == yt.proximo_horario(publica[1], horarios)
    for p in publica:
        local = p.astimezone(yt.FUSO_DONO)
        assert (local.hour, local.minute) in horarios


def test_agenda_mostra_o_que_ainda_da_para_mandar(tmp_path, capsys):
    agora = datetime(2026, 12, 14, 16, 10, tzinfo=timezone.utc)
    def reg(minutos, **extra):
        return {"video_id": "v", "url": f"u{minutos}", "publica_em": (agora + timedelta(minutes=minutos)).isoformat(),
                "canal": "vocal", **extra}
    a = _plano(tmp_path, "a", [], publicados={
        "perdido": reg(-31), "agora": reg(-10), "depois": reg(170), "longe": reg(60 * 40), "parado": reg(5, estacionado="x"),
    }, canal="vocal")
    sem_campanha = yt.agenda_envio([a], agora)  # plano sem url (ex.: afiliado): nada a mandar
    assert sem_campanha == []
    a.write_text(json.dumps({**json.loads(a.read_text(encoding="utf-8")), "url": "https://contentrewards.com/c/campaigns/x"}),
                 encoding="utf-8")
    agenda = yt.agenda_envio([a], agora)
    assert [(i["clipe"], i["agora"]) for i in agenda] == [("agora", True), ("depois", False)]
    yt.painel([a], com_api=False, agora=agora)
    saida = capsys.readouterr().out
    assert "MANDAR NA CONTENT REWARDS" in saida and "AGORA, até 13:30" in saida and "u170" in saida
