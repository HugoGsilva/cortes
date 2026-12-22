"""Página pública de achados do canal `carro` (o link do perfil do canal aponta para cá).

Os dados ficam em achados/carro.json (versionado) e as fotos em achados/img/NN.jpg.
No domínio próprio (HOSTS) a página é a raiz do site. Eventos vão para DATA_DIR/achados_eventos.jsonl,
sem IP nem cookie: hora, tipo, número, app/aparelho (pelo user-agent), origem e uma sessão aleatória
que só vive enquanto a página está aberta.
- visita: o servidor entregou o HTML (inclui robôs que não rodam JS);
- pessoa: o JS da página rodou (navegador de verdade) e avisou por beacon;
- busca: tocou numa placa #N do topo (qual número o vídeo fez a pessoa procurar);
- clique: passou por /ir/N; "confirmado" quando veio com a sessão do JS (gente, não pré-visualizador).
Robôs conhecidos são anotados com "robo": true e ficam fora das contas.
Só aparecem os achados com "ativo": true, do mais novo para o mais velho, para quem chega
do vídeo mais recente achar o produto no topo.
"""

from __future__ import annotations

import json
import re
import threading
from collections import Counter
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent / "achados"
HOSTS = {"achadosluzinha.shulas.cloud"}
EVENTOS = "achados_eventos.jsonl"
_ROBOS = ("bot", "crawl", "spider", "preview", "facebookexternalhit", "headless", "curl", "python", "wget",
          "whatsapp", "googleother", "lighthouse", "httpclient", "okhttp", "go-http", "axios", "scrapy")
_SESSAO = re.compile(r"[0-9a-f]{16}")
_ORIGEM = re.compile(r"[a-z0-9-]{1,20}")
_HOST = re.compile(r"(?:https?://)?([a-z0-9.-]{1,80})", re.I)
_LIMITE_ARQUIVO = 50_000_000  # rota pública: não deixa um abuso encher o disco
_trava = threading.Lock()


def carregar(arquivo: Path | None = None) -> list[dict]:
    arquivo = arquivo or PASTA / "carro.json"
    itens = json.loads(arquivo.read_text(encoding="utf-8"))
    return sorted((i for i in itens if i.get("ativo")), key=lambda i: i["n"], reverse=True)


CANAL = "https://www.youtube.com/channel/UCG7B5W81IyK0gUhQjSgCY7g"
_SHOPEE = 'rel="nofollow sponsored noopener" target="_blank"'
_SETA = ('<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path d="M5 12h13m-5-6 6 6-6 6" '
         'fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>')


def _preco(valor: float | None) -> str:
    if not valor:
        return ""
    return "R$ " + f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _card(item: dict, ordem: int) -> str:
    n = int(item["n"])
    nome = escape(item["nome"])
    frase = f'<p class="frase">{escape(item["frase"])}</p>' if item.get("frase") else ""
    preco = _preco(item.get("preco"))
    valor = f'<p class="preco"><small>preço aprox.</small>{escape(preco)}</p>' if preco else ""
    carga = "eager" if ordem < 2 else "lazy"
    return f"""
  <article class="card" id="a{n}">
    <a class="foto" href="/ir/{n}" {_SHOPEE} tabindex="-1" aria-hidden="true">
      <img src="/achados/img/{n:02d}.jpg" alt="" loading="{carga}" width="600" height="600">
    </a>
    <span class="placa" aria-label="achadinho #{n}"><span class="faixa">achadinho</span><b>#{n}</b></span>
    <div class="info">
      <h2>{nome}</h2>{frase}
      <div class="compra">{valor}
        <a class="botao" href="/ir/{n}" {_SHOPEE}>Ver na Shopee {_SETA}</a>
      </div>
    </div>
  </article>"""


def pagina(itens: list[dict]) -> str:
    cards = "".join(_card(i, k) for k, i in enumerate(itens)) or '<p class="vazio">Os achadinhos chegam já já.</p>'
    placas = "".join(
        f'<a class="mini" href="#a{n}">#{n}</a>' for n in sorted(int(i["n"]) for i in itens)
    )
    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Achadinhos da Luzinha</title>
<meta name="robots" content="noindex">
<meta name="theme-color" content="#1c1d22">
<meta property="og:title" content="Achadinhos da Luzinha">
<meta property="og:description" content="Os achadinhos de carro dos vídeos da Garagem da Luzinha, com link direto pra Shopee.">
<meta property="og:image" content="https://achadosluzinha.shulas.cloud/achados/img/00.jpg">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Saira+Condensed:wght@700;800&display=swap" rel="stylesheet">
<style>
  :root {{
    --grafite: #1c1d22; --rosa: #ff4f8b; --rosa-fundo: #d8326c; --azul: #1f4fa8;
    --placa: #fbfbf8; --chao: #eef0f3; --cinza: #5b5d66;
    --placa-fonte: "Saira Condensed", "Arial Narrow", system-ui, sans-serif;
  }}
  * {{ box-sizing: border-box; }}
  html {{ scroll-behavior: smooth; }}
  body {{ margin: 0; font: 16px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; background: var(--chao); color: var(--grafite); }}
  a:focus-visible {{ outline: 3px solid var(--rosa); outline-offset: 3px; }}

  .topo {{ background: radial-gradient(120% 90% at 50% 120%, rgba(255,79,139,.38), transparent 60%), var(--grafite);
          color: #fff; text-align: center; padding: 26px 20px 22px; }}
  .avatar {{ width: 88px; height: 88px; border-radius: 50%; border: 3px solid var(--rosa); display: block; margin: 0 auto 12px;
            box-shadow: 0 0 0 6px rgba(255,79,139,.18); background: var(--rosa); }}
  .topo h1 {{ margin: 0; font: 800 2.1rem/1 var(--placa-fonte); text-transform: uppercase; letter-spacing: .01em; }}
  .topo h1 span {{ color: var(--rosa); }}
  .topo p {{ margin: 10px auto 0; max-width: 30ch; color: #d4d5db; }}

  .numeros {{ position: sticky; top: 0; z-index: 5; display: flex; gap: 6px; overflow-x: auto; scrollbar-width: none;
             padding: 10px 12px; background: rgba(28,29,34,.96); backdrop-filter: blur(6px); }}
  .numeros::-webkit-scrollbar {{ display: none; }}
  .numeros-dentro {{ display: flex; gap: 6px; margin: 0 auto; }}
  .mini {{ flex: none; min-width: 40px; text-align: center; text-decoration: none; color: var(--grafite);
          background: linear-gradient(var(--azul) 0 7px, var(--placa) 7px); border: 2px solid #0e0f12; border-radius: 5px;
          font: 800 1.2rem/1 var(--placa-fonte); padding: 11px 5px 4px; }}
  .mini:active {{ transform: translateY(1px); }}

  main {{ max-width: 1040px; margin: 0 auto; padding: 18px 16px 8px; display: grid;
         grid-template-columns: repeat(auto-fill, minmax(min(100%, 310px), 1fr)); gap: 18px; }}
  .card {{ position: relative; background: #fff; border-radius: 20px; overflow: hidden; scroll-margin-top: 76px;
          box-shadow: 0 1px 2px rgba(28,29,34,.06), 0 6px 18px rgba(28,29,34,.08); }}
  .card:target {{ outline: 3px solid var(--rosa); outline-offset: 3px; animation: chegou 1s ease-out 1; }}
  @keyframes chegou {{ 0% {{ transform: scale(.97); }} 50% {{ transform: scale(1.01); }} 100% {{ transform: none; }} }}
  .foto img {{ display: block; width: 100%; height: auto; aspect-ratio: 1; object-fit: cover; background: #e3e5e9; }}

  .placa {{ position: absolute; top: 12px; left: 12px; background: var(--placa); border: 2px solid #0e0f12; border-radius: 7px;
           overflow: hidden; text-align: center; box-shadow: 0 3px 10px rgba(0,0,0,.25); pointer-events: none; }}
  .faixa {{ display: block; background: var(--azul); color: #fff; font: 700 .68rem/1 var(--placa-fonte);
           letter-spacing: .16em; text-transform: uppercase; padding: 4px 12px 3px; }}
  .placa b {{ display: block; font: 800 2.2rem/1 var(--placa-fonte); padding: 2px 14px 4px; }}

  .info {{ padding: 16px 18px 18px; }}
  h2 {{ margin: 0; font: 700 1.5rem/1.1 var(--placa-fonte); }}
  .frase {{ margin: 6px 0 0; color: var(--cinza); }}
  .compra {{ display: flex; align-items: center; gap: 14px; margin-top: 16px; }}
  .preco {{ margin: 0; font-weight: 800; font-size: 1.3rem; white-space: nowrap; line-height: 1.1; }}
  .preco small {{ display: block; font-size: .7rem; font-weight: 600; color: var(--cinza); text-transform: uppercase; letter-spacing: .06em; }}
  .botao {{ flex: 1; display: flex; align-items: center; justify-content: center; gap: 8px; min-height: 54px;
           background: var(--rosa); color: #fff; text-decoration: none; font-weight: 800; font-size: 1.08rem;
           border-radius: 14px; box-shadow: 0 4px 0 var(--rosa-fundo); transition: transform .08s, box-shadow .08s; }}
  .botao:active {{ transform: translateY(3px); box-shadow: 0 1px 0 var(--rosa-fundo); }}
  .botao svg {{ transition: transform .2s; }}
  .botao:hover svg {{ transform: translateX(3px); }}
  .vazio {{ text-align: center; color: var(--cinza); grid-column: 1 / -1; }}

  footer {{ max-width: 560px; margin: 0 auto; padding: 18px 20px 36px; font-size: .82rem; color: #6f717a; text-align: center; }}
  footer a {{ display: inline-block; margin-bottom: 14px; color: var(--grafite); font-weight: 700; }}
  @media (prefers-reduced-motion: reduce) {{
    html {{ scroll-behavior: auto; }}
    .card:target, .botao, .botao svg {{ animation: none; transition: none; }}
  }}
</style>
</head>
<body>
<header class="topo">
  <img class="avatar" src="/achados/img/00.jpg" alt="Luzinha" width="88" height="88">
  <h1>Achadinhos da <span>Luzinha</span></h1>
  <p>Viu no vídeo?<br>Toque no número do achadinho.</p>
</header>
<nav class="numeros" aria-label="Ir para o achadinho"><div class="numeros-dentro">{placas}</div></nav>
<main>{cards}
</main>
<script>{_JS}</script>
<footer>
  <a href="{CANAL}" target="_blank" rel="noopener">Achadinho novo todo dia no canal Garagem da Luzinha</a><br>
  Links de afiliado da Shopee: se você comprar por eles, o canal ganha uma pequena comissão, sem custo a mais para você.
  Preço e estoque podem mudar; confira na Shopee.
</footer>
</body>
</html>
"""


_JS = """
(function () {
  var b = new Uint8Array(8), s = "";
  (window.crypto || window.msCrypto).getRandomValues(b);
  for (var i = 0; i < b.length; i++) s += ("0" + b[i].toString(16)).slice(-2);
  var o = (new URLSearchParams(location.search).get("o") || "").toLowerCase().replace(/[^a-z0-9-]/g, "").slice(0, 20);
  var r = document.referrer ? document.referrer.split("/")[2] || "" : "";
  function avisa(extra) {
    var u = "/achados/v?s=" + s + "&o=" + o + "&r=" + encodeURIComponent(r) + extra;
    try { if (navigator.sendBeacon && navigator.sendBeacon(u)) return; } catch (e) {}
    try { fetch(u, {method: "POST", keepalive: true}); } catch (e) {}
  }
  avisa("&e=pessoa");
  document.querySelectorAll(".mini").forEach(function (a) {
    a.addEventListener("click", function () { avisa("&e=busca&n=" + a.getAttribute("href").replace(/\\D/g, "")); });
  });
  document.querySelectorAll('a[href^="/ir/"]').forEach(function (a) {
    a.addEventListener("click", function () {
      a.href = a.getAttribute("href").split("?")[0] + "?s=" + s + (o ? "&o=" + o : "");
    });
  });
})();
"""


def imagem(nome: str) -> Path | None:
    """Caminho da foto NN.jpg, ou None se o nome não for desse formato ou o arquivo não existir."""
    if len(nome) != 6 or not nome[:2].isdigit() or nome[2:] != ".jpg":
        return None
    caminho = PASTA / "img" / nome
    return caminho if caminho.is_file() else None


def destino(n: int, itens: list[dict] | None = None) -> str | None:
    """Link de afiliado do achado ativo número n."""
    for item in carregar() if itens is None else itens:
        if int(item["n"]) == n:
            return item["link"]
    return None


def app_de(user_agent: str, requested_with: str = "") -> str:
    """De qual app/navegador veio (pelo user-agent e X-Requested-With do WebView do Android)."""
    ua = (user_agent or "").lower()
    rw = (requested_with or "").lower()
    if "youtube" in rw or "youtube" in ua:
        return "youtube"
    for marca, nome in (("instagram", "instagram"), ("fban", "facebook"), ("fbav", "facebook"), ("fb_iab", "facebook"),
                        ("musical_ly", "tiktok"), ("bytedance", "tiktok"), ("tiktok", "tiktok"), ("pinterest", "pinterest"),
                        ("telegram", "telegram")):
        if marca in ua or marca in rw:
            return nome
    if "; wv)" in ua or rw:
        return "webview"
    for marca, nome in (("edg", "edge"), ("samsungbrowser", "samsung"), ("crios", "chrome"), ("chrome", "chrome"),
                        ("firefox", "firefox"), ("fxios", "firefox"), ("safari", "safari")):
        if marca in ua:
            return nome
    return "outro"


def aparelho_de(user_agent: str) -> str:
    ua = (user_agent or "").lower()
    return "celular" if any(m in ua for m in ("mobile", "android", "iphone", "ipad")) else "computador"


def host_de(url: str) -> str:
    """Só o domínio de um Referer/document.referrer ("" se vazio ou inválido)."""
    achou = _HOST.match((url or "").strip())
    host = achou.group(1).lower() if achou else ""
    return host[4:] if host.startswith("www.") else host


def eh_robo(user_agent: str) -> bool:
    return not user_agent or any(r in user_agent.lower() for r in _ROBOS)


def registrar(data_dir: Path, tipo: str, user_agent: str, n: int | None = None, *, origem: str = "",
              referer: str = "", sessao: str = "", requested_with: str = "") -> bool:
    """Anota um evento. Devolve False para robôs (que ficam anotados só para a contagem de robôs)."""
    robo = eh_robo(user_agent)
    linha: dict = {"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "tipo": tipo}
    if n is not None:
        linha["n"] = n
    if robo:
        linha["robo"] = True
    else:
        linha["app"] = app_de(user_agent, requested_with)
        linha["disp"] = aparelho_de(user_agent)
    origem = (origem or "").lower()
    if _ORIGEM.fullmatch(origem):
        linha["o"] = origem
    ref = host_de(referer)
    if ref and ref not in HOSTS:
        linha["ref"] = ref
    if _SESSAO.fullmatch(sessao or ""):
        linha["s"] = sessao
    arquivo = data_dir / EVENTOS
    with _trava:
        if arquivo.exists() and arquivo.stat().st_size > _LIMITE_ARQUIVO:
            return False
        with arquivo.open("a", encoding="utf-8") as f:
            f.write(json.dumps(linha) + "\n")
    return not robo


def _lista(contador: Counter, prefixo: str = "") -> str:
    return ", ".join(f"{prefixo}{k}: {v}" for k, v in contador.most_common()) or "-"


def resumo(data_dir: Path, dias: int = 7, agora: datetime | None = None) -> str:
    """Visitas, pessoas, buscas e cliques nos últimos `dias` dias (horário de Brasília), sem robôs."""
    arquivo = data_dir / EVENTOS
    agora = agora or datetime.now(timezone.utc)
    corte = agora - timedelta(days=dias)
    brt = timezone(timedelta(hours=-3))
    por_dia: dict[str, Counter] = {}
    robos = 0
    origem: Counter = Counter()
    apps: Counter = Counter()
    disp: Counter = Counter()
    buscas: Counter = Counter()
    cliques_n: Counter = Counter()
    confirmados_n: Counter = Counter()
    sessoes: set[str] = set()
    sessoes_clique: set[str] = set()
    if arquivo.exists():
        for linha in arquivo.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(linha)
                t = datetime.fromisoformat(e["t"])
            except (ValueError, KeyError, TypeError):
                continue
            if t < corte:
                continue
            if e.get("robo"):
                robos += 1
                continue
            dia = por_dia.setdefault(t.astimezone(brt).strftime("%d/%m"), Counter())
            tipo, s = e.get("tipo"), e.get("s")
            if tipo == "visita":
                dia["visitas"] += 1
            elif tipo == "pessoa":
                dia["pessoas"] += 1
                if s:
                    sessoes.add(s)
                origem[e.get("o") or e.get("ref") or "direto"] += 1
                apps[e.get("app", "?")] += 1
                disp[e.get("disp", "?")] += 1
            elif tipo == "busca":
                dia["buscas"] += 1
                buscas[e.get("n")] += 1
            elif tipo == "clique":
                dia["cliques"] += 1
                cliques_n[e.get("n")] += 1
                if s:
                    dia["confirmados"] += 1
                    confirmados_n[e.get("n")] += 1
                    sessoes_clique.add(s)
    cols = ("visitas", "pessoas", "buscas", "cliques", "confirmados")
    linhas = [f"achados: últimos {dias} dias (horário de Brasília)",
              "dia    " + "".join(f"{c:>12}" for c in cols)]
    total: Counter = Counter()
    for nome in sorted(por_dia, key=lambda d: d[3:] + d[:2]):
        total.update(por_dia[nome])
        linhas.append(f"{nome}  " + "".join(f"{por_dia[nome][c]:>12}" for c in cols))
    linhas.append("total  " + "".join(f"{total[c]:>12}" for c in cols))
    linhas.append("")
    linhas.append("visitas = HTML entregue; pessoas = navegador rodou a página; confirmados = clique de quem estava com a página aberta")
    linhas.append(f"robôs ignorados: {robos}")
    if sessoes:
        clicaram = len(sessoes_clique & sessoes)
        linhas.append(f"pessoas que clicaram em algo: {clicaram} de {len(sessoes)} ({clicaram / len(sessoes):.0%})")
    linhas.append(f"de onde vieram (pessoas): {_lista(origem)}")
    linhas.append(f"app (pessoas): {_lista(apps)}")
    linhas.append(f"aparelho (pessoas): {_lista(disp)}")
    linhas.append(f"buscas por número (placas do topo): {_lista(buscas, '#')}")
    linhas.append(f"cliques confirmados por achado: {_lista(confirmados_n, '#')}")
    sem = sum(cliques_n.values()) - sum(confirmados_n.values())
    if sem:
        linhas.append(f"cliques sem confirmação (pré-visualizador, link aberto direto ou anteriores a 22/12): {sem} — {_lista(cliques_n - confirmados_n, '#')}")
    return "\n".join(linhas) + "\n"
