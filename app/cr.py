"""Envio automático do link do Short para a campanha do Content Rewards.

O Content Rewards só aceita o link até 30 min depois de o vídeo ficar público (Creator Terms §7.12)
e não tem API pública de envio. Aqui usamos a mesma API REST que o site usa, com a sessão do dono:
    POST /api/submission/submissions  {"campaignId": ..., "url": ...}
A sessão vem do cookie do navegador (o dono cola em .data/cr_cookie.txt no PC e manda com
`python -m app.vps enviar --sem-clipes`). O cookie de acesso dura pouco: num 401 o site roda a
server action `refreshSession`, que devolve cookies novos; fazemos o mesmo e guardamos o pote
renovado em cr_sessao.json. Nada aqui imprime cookie.

    python -m app.cr campanha <id>      # leitura pública: a campanha está aceitando envios?
    python -m app.cr acoes              # server actions que o site publica (diagnóstico)
    python -m app.cr sessao             # a sessão do .data/cr_cookie.txt ainda vale? (só leitura)
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ORIGEM = "https://contentrewards.com"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
CAMPANHA_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_CHUNK = re.compile(r"/c/_next/static/chunks/[A-Za-z0-9._~-]+\.js")
_ACAO = re.compile(r'createServerReference\)\("([0-9a-f]{40,42})",[^)]{0,160}?"(\w+)"\)')


def campanha_de(url: str | None) -> str | None:
    achado = CAMPANHA_ID.search(url or "")
    return achado.group(0) if achado else None


def pagina(campanha: str) -> str:
    return f"{ORIGEM}/c/campaigns/{campanha}"


@dataclass
class Resposta:
    status: int
    corpo: bytes
    cookies: list[str]
    bloqueado: bool = False

    def json(self) -> dict | None:
        try:
            return json.loads(self.corpo)
        except ValueError:
            return None


def _http(url: str, *, metodo: str = "GET", corpo: bytes | None = None, headers: dict | None = None,
          timeout: int = 30) -> Resposta:
    req = urllib.request.Request(url, data=corpo, method=metodo, headers={"user-agent": UA, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return Resposta(resp.status, resp.read(), resp.headers.get_all("set-cookie") or [],
                            bool(resp.headers.get("cf-mitigated")))
    except urllib.error.HTTPError as erro:
        return Resposta(erro.code, erro.read(), erro.headers.get_all("set-cookie") or [],
                        bool(erro.headers.get("cf-mitigated")))


# ---------- leitura pública ----------

def campanha_aberta(campanha: str) -> bool:
    """A campanha está ativa e com envios abertos? (API pública, sem login)"""
    resp = _http(f"{ORIGEM}/api/campaign/campaigns/{campanha}")
    dados = (resp.json() or {}).get("data")
    if not dados:
        raise RuntimeError(f"campanha {campanha}: HTTP {resp.status}, sem dados")
    return dados.get("status") == "active" and not dados.get("submissionsClosedAt")


def motivo_fora_da_fila(campanha: str) -> str | None:
    """Por que não vale postar para a campanha agora (None = pode postar). A fila posta antes de
    mandar o link, então campanha pausada/fechada, com pré-aprovação do rascunho ou que não paga YouTube
    não aproveita o post."""
    resp = _http(f"{ORIGEM}/api/campaign/campaigns/{campanha}")
    dados = (resp.json() or {}).get("data")
    if not dados:
        raise RuntimeError(f"campanha {campanha}: HTTP {resp.status}, sem dados")
    if dados.get("status") != "active":
        return f"campanha {dados.get('status') or 'inativa'}"
    if dados.get("submissionsClosedAt"):
        return "envios fechados"
    config = dados.get("configuration") or {}
    if (config.get("requirement") or {}).get("preApproval"):
        return "exige pré-aprovação do rascunho"
    plataformas = [m.get("platform") for m in config.get("payoutModel") or [] if isinstance(m, dict)]
    if plataformas and "youtube" not in plataformas:
        return "não paga YouTube (só " + ", ".join(plataformas) + ")"
    return None


_acoes: dict[str, str] = {}


def acoes(campanha: str, *, limite: int = 400) -> dict[str, str]:
    """Ids das server actions (mudam a cada deploy do site): procura pelo nome nos chunks de JS."""
    if _acoes:
        return _acoes
    resp = _http(pagina(campanha))
    if resp.status != 200:
        raise RuntimeError(f"Content Rewards fora do ar? página da campanha respondeu HTTP {resp.status}")
    fila = list(dict.fromkeys(_CHUNK.findall(resp.corpo.decode("utf-8", "replace"))))
    vistos: set[str] = set()
    while fila and len(vistos) < limite:
        caminho = fila.pop(0)
        if caminho in vistos:
            continue
        vistos.add(caminho)
        js = _http(ORIGEM + caminho).corpo.decode("utf-8", "replace")
        for ident, nome in _ACAO.findall(js):
            _acoes.setdefault(nome, ident)
        fila += [c for c in _CHUNK.findall(js) if c not in vistos]
    return _acoes


# ---------- sessão do dono ----------

def juntar_cookies(pote: str, novos: list[str]) -> str:
    """Aplica os Set-Cookie da resposta sobre o cabeçalho Cookie atual."""
    itens = {p.split("=", 1)[0].strip(): p.strip() for p in pote.split(";") if "=" in p}
    for linha in novos:
        par = linha.split(";", 1)[0].strip()
        if "=" in par:
            itens[par.split("=", 1)[0]] = par
    return "; ".join(itens.values())


class Sessao:
    """Cookie do dono (`base`, colado do navegador) + o pote renovado guardado em `arquivo`.
    Quando o dono manda um cookie novo, o pote antigo é descartado."""

    def __init__(self, base: str, arquivo: Path | None = None):
        self.base = base.strip()
        self.arquivo = arquivo
        self._marca = hashlib.sha256(self.base.encode()).hexdigest()[:16]
        self.pote = self.base
        if arquivo and arquivo.is_file():
            try:
                salvo = json.loads(arquivo.read_text(encoding="utf-8"))
                if salvo.get("base") == self._marca and salvo.get("pote"):
                    self.pote = salvo["pote"]
            except ValueError:
                pass

    def _guardar(self) -> None:
        if self.arquivo:
            self.arquivo.write_text(json.dumps({"base": self._marca, "pote": self.pote}), encoding="utf-8")

    def renovar(self, campanha: str) -> bool:
        ident = acoes(campanha).get("refreshSession")
        if not ident:
            raise RuntimeError("o site não publica mais a action refreshSession (Content Rewards mudou)")
        resp = _http(pagina(campanha), metodo="POST", corpo=b"[]", headers={
            "cookie": self.pote, "accept": "text/x-component", "content-type": "text/plain;charset=UTF-8",
            "next-action": ident, "origin": ORIGEM, "referer": pagina(campanha)})
        if not resp.cookies:
            return False
        self.pote = juntar_cookies(self.pote, resp.cookies)
        self._guardar()
        return True

    def rest(self, caminho: str, campanha: str, *, corpo: dict | None = None) -> Resposta:
        def vai() -> Resposta:
            return _http(ORIGEM + caminho, metodo="POST" if corpo is not None else "GET",
                         corpo=None if corpo is None else json.dumps(corpo).encode(), headers={
                             "cookie": self.pote, "accept": "application/json", "content-type": "application/json",
                             "origin": ORIGEM, "referer": pagina(campanha)})
        resp = vai()
        if resp.status == 401 and self.renovar(campanha):
            resp = vai()
        return resp


def checar(sessao: Sessao, campanha: str) -> str:
    """'ok' se a sessão abre a API de envio (só leitura); senão o motivo."""
    resp = sessao.rest("/api/submission/appeals/standing", campanha)
    if resp.bloqueado:
        return f"bloqueado pelo Cloudflare (HTTP {resp.status})"
    if resp.status in (401, 403):
        codigo = ((resp.json() or {}).get("error") or {}).get("code", "")
        return f"sessão recusada (HTTP {resp.status} {codigo})".strip()
    return "ok"  # sem parâmetros, uma sessão válida recebe 422 de validação


def enviar(sessao: Sessao, campanha: str, url: str) -> dict:
    """Manda o link. estado: enviado | duplicado | sessao | recusado | bloqueado."""
    resp = sessao.rest("/api/submission/submissions", campanha, corpo={"campaignId": campanha, "url": url})
    dados = resp.json()
    if resp.bloqueado or dados is None:
        return {"estado": "bloqueado", "erro": f"HTTP {resp.status}"}
    if dados.get("success"):
        envio = dados.get("data") or {}
        return {"estado": "enviado", "id": envio.get("id"), "revisao": envio.get("reviewStatus") or envio.get("status")}
    erro = dados.get("error") or {}
    codigo, mensagem = str(erro.get("code", "")), str(erro.get("message", ""))
    if "DUPLICATE" in codigo or re.search(r"already (been )?submitted", mensagem, re.I):
        return {"estado": "duplicado"}
    if resp.status == 401 or "AUTHORIZ" in codigo:
        return {"estado": "sessao", "erro": f"{codigo}: {mensagem}"[:300]}
    if re.search(r"not one of your linked", mensagem, re.I):
        # canal ainda não vinculado na Content Rewards: o dono pode vincular dentro do prazo, então tenta de novo
        return {"estado": "nao_vinculado", "erro": f"{codigo}: {mensagem}"[:300]}
    return {"estado": "recusado", "erro": f"HTTP {resp.status} {codigo}: {mensagem}"[:300]}


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print(__doc__)
        return 2
    cmd, resto = args[0], args[1:]
    exemplo = "4d2c7463-840f-4630-9dd7-5b1f9ad96723"  # qualquer campanha pública serve para achar os chunks
    if cmd == "campanha":
        print("aberta" if campanha_aberta(resto[0]) else "fechada")
    elif cmd == "acoes":
        nomes = sorted(acoes(resto[0] if resto else exemplo))
        print(f"{len(nomes)} actions; refreshSession {'presente' if 'refreshSession' in nomes else 'AUSENTE'}")
        print(", ".join(nomes))
    elif cmd == "sessao":
        cookie = Path(".data/cr_cookie.txt")
        if not cookie.is_file():
            raise SystemExit("falta .data/cr_cookie.txt (cookie do contentrewards.com copiado do navegador)")
        print(checar(Sessao(cookie.read_text(encoding="utf-8"), Path(".data/cr_sessao.json")), exemplo))
    elif cmd == "enviar":  # envio manual de um link (teste/emergência), com a sessão do PC
        cookie = Path(".data/cr_cookie.txt")
        sessao = Sessao(cookie.read_text(encoding="utf-8"), Path(".data/cr_sessao.json"))
        print(enviar(sessao, campanha_de(resto[0]) or resto[0], resto[1]))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
