"""Buscador de campanhas do Content Rewards.

Lê as páginas públicas de descoberta (os dados vêm embutidos no HTML, sem login),
filtra por plataforma/categoria/orçamento e, para as candidatas, abre a página
da campanha para pegar o pagamento e o mínimo específicos do YouTube.

    python -m app.campanhas                       # música + YouTube, ranking
    python -m app.campanhas --categoria all --min-orcamento 2000
    python -m app.campanhas --novas               # só as que não apareceram na última busca

Cada página de descoberta entrega 100 campanhas.
Limite antigo resolvido: segue a paginação (?page=N) de clipping e UGC (~700 campanhas).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

BASE = "https://contentrewards.com"
PAGINAS = {"clipping": "/c/discover/clipping", "ugc": "/c/discover/ugc", "geral": "/c/discover"}
VISTAS = Path(".data/campanhas_vistas.json")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"

_PUSH = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)')


@dataclass
class Campanha:
    id: str
    titulo: str
    marca: str
    categoria: str
    plataformas: list[str]
    orcamento_total: float
    orcamento_livre: float
    criadores: int
    envios: int
    rate_label: str
    rate_ordem: float
    precisa_aplicar: bool
    verificada: bool
    lancada_ms: int
    descricao: str
    tipos: set[str] = field(default_factory=set)  # clipping / ugc, pela página onde apareceu
    yt_rate: float | None = None  # US$ por 1k views no YouTube
    yt_minimo: float | None = None  # US$ mínimo por vídeo no YouTube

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


def _baixar(caminho: str) -> str:
    req = urllib.request.Request(BASE + caminho, headers={"User-Agent": UA, "Accept-Language": "en-US,en"})
    with urllib.request.urlopen(req, timeout=40) as resp:
        return resp.read().decode("utf-8", "replace")


def _payload(html: str) -> str:
    """Junta os blocos RSC do Next.js (strings JS escapadas) num texto só."""
    return "".join(json.loads(f'"{m.group(1)}"') for m in _PUSH.finditer(html))


def _objetos(texto: str, chave: str) -> list[dict]:
    dec = json.JSONDecoder()
    achados = []
    for m in re.finditer(r'\{"' + re.escape(chave) + '":', texto):
        try:
            obj, _ = dec.raw_decode(texto, m.start())
        except json.JSONDecodeError:
            continue
        achados.append(obj)
    return achados


def _txt(valor: str | None) -> str:
    # O RSC escapa "$" como "$$" dentro das strings.
    return (valor or "").replace("$$", "$")


def _paginas(caminho: str):
    """Segue o nextPageHref (?page=N) até a última página."""
    while caminho:
        texto = _payload(_baixar(caminho))
        yield texto
        proxima = re.search(r'"nextPageHref":"([^"]*)"', texto)
        caminho = proxima.group(1) if proxima and proxima.group(1).startswith("/") else None
        if caminho:
            time.sleep(1)


def listar() -> dict[str, Campanha]:
    campanhas: dict[str, Campanha] = {}
    for tipo, caminho in PAGINAS.items():
        for o in (o for texto in _paginas(caminho) for o in _objetos(texto, "availableBudgetRaw")):
            if o["id"] not in campanhas:
                campanhas[o["id"]] = Campanha(
                    id=o["id"],
                    titulo=_txt(o.get("title")),
                    marca=_txt(o.get("brand")),
                    categoria=o.get("category") or "",
                    plataformas=list(o.get("platforms") or []),
                    orcamento_total=float(o.get("budgetTotalRaw") or 0),
                    orcamento_livre=float(o.get("availableBudgetRaw") or 0),
                    criadores=int(o.get("creatorCountRaw") or 0),
                    envios=int(o.get("submissionCountRaw") or 0),
                    rate_label=_txt(o.get("ratePer1kLabel")),
                    rate_ordem=float(o.get("payoutSortRaw") or 0),
                    precisa_aplicar=bool(o.get("requiresApplication")),
                    verificada=bool(o.get("isVerified")),
                    lancada_ms=int(o.get("launchedAtMs") or 0),
                    descricao=_txt(o.get("description")).strip(),
                )
            if tipo != "geral":
                campanhas[o["id"]].tipos.add(tipo)
        time.sleep(1)
    return campanhas


def detalhar(campanha: Campanha) -> None:
    texto = _payload(_baixar(f"/c/campaigns/{campanha.id}"))
    for p in _objetos(texto, "maxPayoutCents"):
        if p.get("platform") == "youtube" and p.get("rateCents") is not None:
            campanha.yt_rate = p["rateCents"] / 100
            campanha.yt_minimo = (p.get("minPayoutCents") or 0) / 100
            return


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--categoria", default="music", help="parte do nome da categoria, ou 'all'")
    parser.add_argument("--plataforma", default="youtube")
    parser.add_argument("--min-orcamento", type=float, default=1000, help="US$ livre mínimo")
    parser.add_argument("--max", type=int, default=20, help="quantas detalhar e mostrar")
    parser.add_argument("--novas", action="store_true", help="só as que não apareceram na última busca")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    todas = listar()
    vistas = json.loads(VISTAS.read_text(encoding="utf-8")) if VISTAS.is_file() else {}
    agora = datetime.now(timezone.utc).isoformat(timespec="seconds")

    candidatas = [
        c for c in todas.values()
        if args.plataforma in c.plataformas
        and (args.categoria == "all" or args.categoria.lower() in c.categoria.lower())
        and c.orcamento_livre >= args.min_orcamento
        and (not args.novas or c.id not in vistas)
    ]
    # Ordem: quem paga mais por 1k e ainda tem orçamento sobrando por criador.
    candidatas.sort(key=lambda c: (c.rate_ordem, c.livre_por_criador), reverse=True)
    candidatas = candidatas[: args.max]
    for c in candidatas:
        try:
            detalhar(c)
        except Exception as erro:  # página fora do ar não derruba a busca inteira
            print(f"! {c.id}: {erro}", file=sys.stderr)
        time.sleep(1)

    for c in todas.values():
        vistas.setdefault(c.id, agora)
    VISTAS.parent.mkdir(exist_ok=True)
    VISTAS.write_text(json.dumps(vistas, indent=0), encoding="utf-8")

    if args.json:
        print(json.dumps([{**c.__dict__, "tipos": sorted(c.tipos), "url": c.url, "views_para_minimo": c.views_para_minimo} for c in candidatas], ensure_ascii=False, indent=2))
        return 0

    print(f"{len(todas)} campanhas lidas, {len(candidatas)} passam no filtro\n")
    for i, c in enumerate(candidatas, 1):
        yt = f"YT ${c.yt_rate:g}/1k, mín ${c.yt_minimo:g} = {c.views_para_minimo:,} views" if c.views_para_minimo is not None else f"{c.rate_label}/1k (YT não detalhado)"
        tipo = "/".join(sorted(c.tipos)) or "?"
        flags = (" [aplicação]" if c.precisa_aplicar else "") + ("" if c.verificada else " [não verificada]")
        print(
            f"{i:>2}. {c.titulo}  ({c.marca} · {c.categoria} · {tipo}){flags}\n"
            f"    {yt} · livre ${c.orcamento_livre:,.0f} de ${c.orcamento_total:,.0f} · "
            f"{c.criadores} criadores (${c.livre_por_criador:,.0f}/criador)\n"
            f"    {c.url}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
