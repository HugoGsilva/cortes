"""Buscador de campanhas do Content Rewards.

Lista pela API JSON pública de descoberta (`/api/campaign/campaigns/discover`, 100 por página,
paginada por cursor: ~800 campanhas em ~8 chamadas), que já traz orçamento, criadores e o
pagamento por plataforma. Para as candidatas, abre o detalhe da campanha: com a sessão do dono
(.data/cr_cookie.txt, a mesma do envio automático) ele traz também as diretrizes e os links do
brief; os Google Docs do brief são lidos em texto para achar o que inviabiliza postar pela API.

Bloqueios (a campanha não serve para a nossa fila, que posta pela API do YouTube e só depois
manda o link): campanha pausada/fechada, pré-aprovação do rascunho, som que precisa ser
escolhido no seletor de áudio do Shorts. Avisos: conta dedicada citada no brief, aprovação por
analytics depois de N views, som oficial, público restrito, aplicação.

    python -m app.campanhas                          # música + YouTube, ranking, com brief
    python -m app.campanhas --busca "country|folk"   # filtra por texto no nome/descrição
    python -m app.campanhas --categoria all --min-orcamento 2000 --aptas
    python -m app.campanhas --novas                  # só as que não apareceram na última busca
    python -m app.campanhas --sem-brief              # rápido: não abre detalhe nem docs
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from app import cr

BASE = cr.ORIGEM
DISCOVER = "/api/campaign/campaigns/discover"
VISTAS = Path(".data/campanhas_vistas.json")
COOKIE = Path(".data/cr_cookie.txt")
SESSAO = Path(".data/cr_sessao.json")
_DOC = re.compile(r"docs\.google\.com/document/d/([\w-]+)")

# Texto do brief -> problema. Bloqueio: a fila não consegue cumprir. Aviso: conferir antes.
BLOQUEIOS_BRIEF = [
    (re.compile(r"audio picker|sound picker|shorts audio library|select .{0,80}in the shorts", re.I),
     "som pelo seletor de áudio do Shorts (a API não anexa)"),
]
AVISOS_BRIEF = [
    (re.compile(r"dedicated (account|page|channel)", re.I), "brief cita conta dedicada: conferir se proíbe"),
    (re.compile(r"official (sound|audio)", re.I), "exige som oficial"),
    (re.compile(r"\b(\w+) audiences? only", re.I), "público restrito"),
    (re.compile(r"draft (approval|review)|submit (a|your) draft", re.I), "brief fala em rascunho/aprovação prévia"),
]
_NAO_EXIGE = re.compile(r"\bno\b[^\n]*\b(required|needed)\b", re.I)  # "no dedicated page required"
_ANALYTICS = re.compile(r"analytics[\s\S]{0,80}?(\d[\d,.]*\s*k?)\s*views|(\d[\d,.]*\s*k?)\s*views[\s\S]{0,80}?analytics", re.I)


@dataclass
class Campanha:
    id: str
    titulo: str
    marca: str
    categorias: list[str]
    plataformas: list[str]
    orcamento_total: float
    orcamento_livre: float
    criadores: int
    envios: int
    precisa_aplicar: bool
    verificada: bool
    lancada: str
    descricao: str
    tipo_pagamento: str = "cpm"
    yt_rate: float | None = None  # US$ por 1k views no YouTube
    yt_minimo: float | None = None  # US$ mínimo por vídeo no YouTube
    bloqueios: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)  # material/brief (só com a sessão)
    detalhada: bool = False

    @property
    def url(self) -> str:
        return f"{BASE}/c/campaigns/{self.id}"

    @property
    def views_para_minimo(self) -> int | None:
        if not self.yt_rate or self.yt_minimo is None:
            return None
        return int(round(self.yt_minimo / self.yt_rate * 1000))

    @property
    def livre_por_criador(self) -> float:
        return self.orcamento_livre / max(self.criadores, 1)

    @property
    def apta(self) -> bool:
        return not self.bloqueios


def _get(url: str) -> dict:
    resp = cr._http(url)
    dados = resp.json()
    if dados is None:
        raise RuntimeError(f"{url}: HTTP {resp.status}, resposta não é JSON")
    return dados


def de_item(o: dict) -> Campanha:
    metricas = o.get("metrics") or {}
    yt = next((p for p in o.get("payouts") or [] if p.get("platform") == "youtube"), None)
    total = (o.get("budgetCents") or 0) / 100
    return Campanha(
        id=o["id"],
        titulo=(o.get("name") or "").strip(),
        marca=o.get("organizationName") or "",
        categorias=[c.get("id", "") for c in o.get("categories") or []],
        plataformas=list(o.get("platforms") or []),
        orcamento_total=total,
        orcamento_livre=max(total - (metricas.get("budgetSpentCents") or 0) / 100, 0),
        criadores=int(metricas.get("creatorCount") or 0),
        envios=int(metricas.get("approvedSubmissionCount") or 0),
        precisa_aplicar=bool(o.get("requiresApplication")),
        verificada=bool(o.get("organizationVerified")),
        lancada=o.get("launchDate") or "",
        descricao=(o.get("description") or "").strip(),
        tipo_pagamento=o.get("payoutType") or "cpm",
        yt_rate=yt["rateCents"] / 100 if yt and yt.get("rateCents") is not None else None,
        yt_minimo=(yt.get("minPayoutCents") or 0) / 100 if yt else None,
        bloqueios=[] if o.get("status", "active") == "active" else [f"campanha {o.get('status')}"],
    )


def listar(*, limite_paginas: int = 40) -> dict[str, Campanha]:
    campanhas: dict[str, Campanha] = {}
    cursor = None
    for _ in range(limite_paginas):
        url = f"{BASE}{DISCOVER}?limit=100" + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else "")
        dados = _get(url)
        novos = [o for o in dados.get("data") or [] if o.get("id") and o["id"] not in campanhas]
        for o in novos:
            campanhas[o["id"]] = de_item(o)
        cursor = (dados.get("pagination") or {}).get("nextCursor")
        if not cursor or not novos:
            break
        time.sleep(0.5)
    return campanhas


def ler_doc(doc_id: str) -> str:
    resp = cr._http(f"https://docs.google.com/document/d/{doc_id}/export?format=txt")
    return resp.corpo.decode("utf-8", "replace") if resp.status == 200 else ""


def analisar_brief(texto: str) -> tuple[list[str], list[str]]:
    bloqueios = [motivo for padrao, motivo in BLOQUEIOS_BRIEF if padrao.search(texto)]
    avisos = []
    for padrao, motivo in AVISOS_BRIEF:
        achado = next((m for m in padrao.finditer(texto) if not _NAO_EXIGE.search(
            texto[max(0, m.start() - 12): m.end() + 20])), None)
        if achado:
            avisos.append(f"{motivo} ({achado.group(0).strip()})" if motivo == "público restrito" else motivo)
    analytics = _ANALYTICS.search(texto)
    if analytics:
        avisos.append(f"aprovação manual: mandar analytics depois de {(analytics.group(1) or analytics.group(2)).strip()} views")
    return bloqueios, avisos


def detalhar(campanha: Campanha, sessao: cr.Sessao | None = None, *, ler=ler_doc) -> None:
    """Detalhe da campanha (com a sessão traz diretrizes e links) + leitura dos Google Docs do brief."""
    caminho = f"/api/campaign/campaigns/{campanha.id}"
    dados = (sessao.rest(caminho, campanha.id).json() if sessao else _get(BASE + caminho)) or {}
    d = dados.get("data") or {}
    if not d:
        raise RuntimeError(f"detalhe sem dados: {str(dados.get('error'))[:120]}")
    cfg = d.get("configuration") or {}
    req = cfg.get("requirement") or {}
    if d.get("status") and d["status"] != "active" and f"campanha {d['status']}" not in campanha.bloqueios:
        campanha.bloqueios.append(f"campanha {d['status']}")
    if d.get("submissionsClosedAt"):
        campanha.bloqueios.append("envios fechados")
    if req.get("preApproval"):
        campanha.bloqueios.append("pré-aprovação do rascunho")
    campanha.links = [m.get("url") for m in cfg.get("referenceMaterial") or [] if m.get("url")]
    textos = [(cfg.get("content") or {}).get("guidelines") or "", campanha.descricao]
    for doc_id in dict.fromkeys(m.group(1) for link in campanha.links for m in [_DOC.search(link)] if m):
        textos.append(ler(doc_id))
    bloqueios, avisos = analisar_brief("\n".join(textos))
    campanha.bloqueios += [b for b in bloqueios if b not in campanha.bloqueios]
    campanha.avisos += [a for a in avisos if a not in campanha.avisos]
    campanha.detalhada = True


def _sessao() -> cr.Sessao | None:
    return cr.Sessao(COOKIE.read_text(encoding="utf-8"), SESSAO) if COOKIE.is_file() else None


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--categoria", default="music", help="parte do id da categoria (music, gaming...), ou 'all'")
    parser.add_argument("--busca", help="regex no nome/descrição (ex.: 'country|folk')")
    parser.add_argument("--plataforma", default="youtube")
    parser.add_argument("--min-orcamento", type=float, default=500, help="US$ livre mínimo")
    parser.add_argument("--max", type=int, default=20, help="quantas detalhar e mostrar")
    parser.add_argument("--novas", action="store_true", help="só as que não apareceram na última busca")
    parser.add_argument("--aptas", action="store_true", help="esconde as que têm bloqueio")
    parser.add_argument("--sem-brief", action="store_true", help="não abre detalhe nem docs (rápido)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    todas = listar()
    vistas = json.loads(VISTAS.read_text(encoding="utf-8")) if VISTAS.is_file() else {}
    agora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    busca = re.compile(args.busca, re.I) if args.busca else None

    candidatas = [
        c for c in todas.values()
        if args.plataforma in c.plataformas
        and (args.categoria == "all" or any(args.categoria.lower() in k for k in c.categorias))
        and (not busca or busca.search(f"{c.titulo} {c.descricao}"))
        and c.orcamento_livre >= args.min_orcamento
        and (not args.novas or c.id not in vistas)
    ]
    # Ordem: quem paga mais por 1k no YouTube e ainda tem orçamento sobrando por criador.
    candidatas.sort(key=lambda c: (c.yt_rate or 0, c.livre_por_criador), reverse=True)
    candidatas = candidatas[: args.max]
    sessao = None if args.sem_brief else _sessao()
    if not args.sem_brief:
        if sessao is None:
            print("(sem .data/cr_cookie.txt: detalhe público, sem os links do brief)", file=sys.stderr)
        for c in candidatas:
            try:
                detalhar(c, sessao)
            except Exception as erro:  # página fora do ar não derruba a busca inteira
                c.avisos.append(f"detalhe falhou: {erro}"[:160])
            time.sleep(0.5)
    if args.aptas:
        candidatas = [c for c in candidatas if c.apta]

    for c in todas.values():
        vistas.setdefault(c.id, agora)
    VISTAS.parent.mkdir(exist_ok=True)
    VISTAS.write_text(json.dumps(vistas, indent=0), encoding="utf-8")

    if args.json:
        print(json.dumps([{**c.__dict__, "url": c.url, "views_para_minimo": c.views_para_minimo, "apta": c.apta}
                          for c in candidatas], ensure_ascii=False, indent=2))
        return 0

    print(f"{len(todas)} campanhas lidas, {len(candidatas)} passam no filtro\n")
    for i, c in enumerate(candidatas, 1):
        yt = (f"YT ${c.yt_rate:g}/1k, mín ${c.yt_minimo:g} = {c.views_para_minimo:,} views"
              if c.views_para_minimo is not None else f"YT {c.tipo_pagamento} (sem CPM)")
        flags = (" [aplicação]" if c.precisa_aplicar else "") + ("" if c.verificada else " [não verificada]")
        print(f"{i:>2}. {'X ' if c.bloqueios else ''}{c.titulo}  ({c.marca} · {', '.join(c.categorias) or '-'}){flags}\n"
              f"    {yt} · livre ${c.orcamento_livre:,.0f} de ${c.orcamento_total:,.0f} · "
              f"{c.criadores} criadores (${c.livre_por_criador:,.0f}/criador) · {c.envios} aprovados\n"
              f"    {c.url}")
        for b in c.bloqueios:
            print(f"    X {b}")
        for a in c.avisos:
            print(f"    ! {a}")
        for link in c.links:
            print(f"    > {link}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
