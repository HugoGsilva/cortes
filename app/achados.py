"""Página pública de achados do canal `carro` (o link do perfil do canal aponta para cá).

Os dados ficam em achados/carro.json (versionado) e as fotos em achados/img/NN.jpg.
Só aparecem os achados com "ativo": true, do mais novo para o mais velho, para quem chega
do vídeo mais recente achar o produto no topo.
"""

from __future__ import annotations

import json
from html import escape
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent / "achados"


def carregar(arquivo: Path | None = None) -> list[dict]:
    arquivo = arquivo or PASTA / "carro.json"
    itens = json.loads(arquivo.read_text(encoding="utf-8"))
    return sorted((i for i in itens if i.get("ativo")), key=lambda i: i["n"], reverse=True)


def _preco(valor: float | None) -> str:
    if not valor:
        return ""
    return "por volta de R$ " + f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _card(item: dict) -> str:
    n = int(item["n"])
    return f"""
  <article class="card" id="a{n}">
    <img src="/achados/img/{n:02d}.jpg" alt="{escape(item['nome'])}" loading="lazy" width="600" height="600">
    <div class="info">
      <span class="num">achadinho #{n}</span>
      <h2>{escape(item['nome'])}</h2>
      <p class="preco">{escape(_preco(item.get('preco')))}</p>
      <a class="botao" href="{escape(item['link'], quote=True)}" rel="nofollow sponsored noopener" target="_blank">Ver na Shopee</a>
    </div>
  </article>"""


def pagina(itens: list[dict]) -> str:
    cards = "".join(_card(i) for i in itens) or '<p class="vazio">Os achadinhos chegam já já.</p>'
    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Achadinhos da Garagem da Luzinha</title>
<meta name="robots" content="noindex">
<style>
  :root {{ --rosa: #ff4f8b; --tinta: #1e1f24; --fundo: #fff7fa; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: system-ui, -apple-system, "Segoe UI", sans-serif; background: var(--fundo); color: var(--tinta); }}
  header {{ padding: 28px 20px 12px; text-align: center; }}
  header h1 {{ margin: 0; font-size: 1.5rem; }}
  header p {{ margin: 6px 0 0; color: #5b5d66; }}
  main {{ max-width: 480px; margin: 0 auto; padding: 8px 16px 24px; display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; }}
  .card {{ background: #fff; border-radius: 18px; overflow: hidden; box-shadow: 0 2px 10px rgba(30,31,36,.08); }}
  .card img {{ display: block; width: 100%; height: auto; aspect-ratio: 1; object-fit: cover; background: #eee; }}
  .info {{ padding: 14px 16px 18px; }}
  .num {{ display: inline-block; background: var(--rosa); color: #fff; font-weight: 700; font-size: .85rem; padding: 3px 10px; border-radius: 999px; }}
  h2 {{ margin: 10px 0 4px; font-size: 1.15rem; }}
  .preco {{ margin: 0 0 14px; color: #5b5d66; }}
  .botao {{ display: block; text-align: center; background: var(--rosa); color: #fff; text-decoration: none; font-weight: 700; padding: 14px; border-radius: 12px; font-size: 1.05rem; }}
  .vazio {{ text-align: center; color: #5b5d66; }}
  footer {{ max-width: 480px; margin: 0 auto; padding: 0 20px 32px; font-size: .8rem; color: #7a7c85; text-align: center; }}
</style>
</head>
<body>
<header>
  <h1>Achadinhos da Luzinha</h1>
  <p>Ache o número que apareceu no vídeo.</p>
</header>
<main>{cards}
</main>
<footer>Links de afiliado da Shopee: se você comprar por eles, o canal ganha uma pequena comissão, sem custo a mais para você. Preço e estoque podem mudar; confira na Shopee.</footer>
</body>
</html>
"""


def imagem(nome: str) -> Path | None:
    """Caminho da foto NN.jpg, ou None se o nome não for desse formato ou o arquivo não existir."""
    if len(nome) != 6 or not nome[:2].isdigit() or nome[2:] != ".jpg":
        return None
    caminho = PASTA / "img" / nome
    return caminho if caminho.is_file() else None
