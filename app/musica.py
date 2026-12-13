"""Modo música: corta trechos escolhidos de um show e monta clipes 1080x1920.

Mantém o áudio ao vivo (campanhas de música proíbem trilha por cima) e escreve
o texto obrigatório na tela. Os trechos vêm de um plano JSON, não de detecção
de silêncio: show ao vivo não tem pausa, então quem escolhe é gente ou análise.

Uso:
    python -m app.musica campanhas/mumford.json
    python -m app.musica campanhas/mumford.json --so 01,03
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 1080, 1920
FPS = 30
LAYOUTS = {"meme", "meme_escuro", "cheio"}

# Fontes do Windows por padrão; em Linux/Docker, aponte as variáveis de ambiente.
FONTE_TEXTO = os.environ.get("FONTE_TEXTO", "C:/Windows/Fonts/segoeuib.ttf")
FONTE_EMOJI = os.environ.get("FONTE_EMOJI", "C:/Windows/Fonts/seguiemj.ttf")


@dataclass(frozen=True)
class Clipe:
    id: str
    fonte: str
    inicio: float
    fim: float
    layout: str
    texto: str
    titulo: str
    foco_x: float = 0.5  # só no layout "cheio": 0 = esquerda, 1 = direita
    hashtags: str | None = None  # sobrescreve as do plano (ex.: pasta sem um dos artistas)
    descricao: str | None = None  # sobrescreve descricao_post do plano
    recorte: str | None = None  # "w:h:x:y" antes de tudo, p/ tirar faixa preta embutida na fonte
    texto_y: int = 420  # só no "cheio": altura (px de 1920) da 1ª linha; mude se cobrir rosto
    zoom: float = 0.0  # só no "cheio": punch-in de +zoom (ex.: 0.15) alternando a cada zoom_a_cada s
    zoom_a_cada: float = 1.6
    foco_y: float = 0.5  # para onde o zoom puxa na vertical (0 = topo)
    legendas: list | None = None  # [[ini, fim, "letra"], ...] em segundos relativos ao clipe
    legenda_y: int = 1300  # centro vertical da letra
    pronto: bool = False  # vídeo final já entregue pela campanha: só copia para a saída, sem renderizar

    def hashtags_de(self, plano: dict) -> str:
        return self.hashtags if self.hashtags is not None else plano.get("hashtags", "")

    def descricao_de(self, plano: dict) -> str:
        return self.descricao if self.descricao is not None else plano.get("descricao_post", "")

    @property
    def duracao(self) -> float:
        return round(self.fim - self.inicio, 3)


def carregar_plano(caminho: Path) -> tuple[dict, list[Clipe]]:
    plano = json.loads(caminho.read_text(encoding="utf-8"))
    minimo = float(plano.get("duracao_minima", 0))
    clipes = []
    for bruto in plano["clipes"]:
        clipe = Clipe(**bruto)
        if clipe.pronto:
            clipes.append(clipe)  # entregue pela campanha: texto, layout e duração vêm no próprio vídeo
            continue
        if clipe.layout not in LAYOUTS:
            raise ValueError(f"{clipe.id}: layout '{clipe.layout}' não existe ({', '.join(sorted(LAYOUTS))})")
        if clipe.duracao < minimo:
            raise ValueError(f"{clipe.id}: {clipe.duracao}s é menos que o mínimo da campanha ({minimo}s)")
        if not clipe.texto.strip():
            raise ValueError(f"{clipe.id}: sem texto na tela")
        clipes.append(clipe)
    return plano, clipes


# ---------- texto ----------

def _eh_emoji(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x1F000 <= cp <= 0x1FAFF
        or 0x2600 <= cp <= 0x27BF
        or cp in (0xFE0F, 0x200D)
        or unicodedata.category(ch) == "So"
    )


def _trechos(linha: str) -> list[tuple[str, bool]]:
    """Divide a linha em pedaços de texto comum e de emoji (cada um usa uma fonte)."""
    pedacos: list[tuple[str, bool]] = []
    for ch in linha:
        emoji = _eh_emoji(ch)
        if pedacos and pedacos[-1][1] == emoji:
            pedacos[-1] = (pedacos[-1][0] + ch, emoji)
        else:
            pedacos.append((ch, emoji))
    return pedacos


class Escritor:
    def __init__(self, tamanho: int):
        self.tamanho = tamanho
        self.texto = ImageFont.truetype(FONTE_TEXTO, tamanho)
        self.emoji = ImageFont.truetype(FONTE_EMOJI, tamanho)

    def largura(self, linha: str) -> float:
        return sum(
            (self.emoji if emoji else self.texto).getlength(pedaco) for pedaco, emoji in _trechos(linha)
        )

    def desenhar(self, draw: ImageDraw.ImageDraw, x: float, y: float, linha: str, cor: str, contorno: int = 0) -> None:
        # Texto e emoji na mesma linha de base; senão o emoji "flutua" acima das letras.
        base = y + self.texto.getmetrics()[0]
        for pedaco, emoji in _trechos(linha):
            if emoji:
                draw.text((x, base + self.tamanho * 0.1), pedaco, font=self.emoji, embedded_color=True, anchor="ls")
                x += self.emoji.getlength(pedaco)
            else:
                draw.text((x, base), pedaco, font=self.texto, fill=cor, anchor="ls",
                          stroke_width=contorno, stroke_fill="black")
                x += self.texto.getlength(pedaco)

    def quebrar(self, texto: str, largura_max: float) -> list[str]:
        linhas: list[str] = []
        for paragrafo in texto.split("\n"):
            atual = ""
            palavras: list[str] = []
            for palavra in paragrafo.split():
                # Emoji nunca fica sozinho na linha: gruda na palavra anterior.
                if palavras and all(_eh_emoji(ch) for ch in palavra):
                    palavras[-1] += " " + palavra
                else:
                    palavras.append(palavra)
            for palavra in palavras:
                tentativa = f"{atual} {palavra}".strip()
                if atual and self.largura(tentativa) > largura_max:
                    linhas.append(atual)
                    atual = palavra
                else:
                    atual = tentativa
            linhas.append(atual)
        return linhas


# ---------- layouts ----------

@dataclass(frozen=True)
class Quadro:
    camada: Path  # PNG 1080x1920
    video_y: int | None  # None = vídeo ocupa a tela toda (layout "cheio")


def _altura_video(largura: int, altura: int) -> int:
    return int(round(W * altura / largura / 2)) * 2


def montar_camada(clipe: Clipe, largura_fonte: int, altura_fonte: int, destino: Path) -> Quadro:
    if clipe.layout == "cheio":
        return Quadro(_camada_cheia(clipe.texto, destino, clipe.texto_y), None)
    escuro = clipe.layout == "meme_escuro"
    return _camada_meme(clipe.texto, _altura_video(largura_fonte, altura_fonte), escuro, destino)


def _camada_meme(texto: str, altura_video: int, escuro: bool, destino: Path) -> Quadro:
    fundo, cor = ("black", "white") if escuro else ("white", "black")
    escritor = Escritor(56)
    margem = 48
    linhas = escritor.quebrar(texto, W - 2 * margem)
    entrelinha = int(escritor.tamanho * 1.3)
    altura_texto = entrelinha * len(linhas)
    espaco = 44
    # O bloco texto+vídeo fica um pouco acima do centro: a base da tela é coberta pela UI do Shorts.
    bloco = altura_texto + espaco + altura_video
    topo = max(260, int(H * 0.46 - bloco / 2))
    img = Image.new("RGBA", (W, H), fundo)
    draw = ImageDraw.Draw(img)
    for i, linha in enumerate(linhas):
        x = (W - escritor.largura(linha)) / 2
        escritor.desenhar(draw, x, topo + i * entrelinha, linha, cor)
    video_y = topo + altura_texto + espaco
    # Recorte transparente onde o vídeo entra (o vídeo vai por baixo da camada).
    draw.rectangle([0, video_y, W, video_y + altura_video - 1], fill=(0, 0, 0, 0))
    img.save(destino)
    return Quadro(destino, video_y)


def _camada_cheia(texto: str, destino: Path, topo: int = 420) -> Path:
    escritor = Escritor(46)
    margem = 60
    linhas = escritor.quebrar(texto, W - 2 * margem - 48)
    entrelinha = int(escritor.tamanho * 1.45)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    for i, linha in enumerate(linhas):
        largura = escritor.largura(linha)
        x = (W - largura) / 2
        y = topo + i * entrelinha
        draw.rounded_rectangle(
            [x - 24, y - 8, x + largura + 24, y + escritor.tamanho * 1.25],
            radius=14,
            fill="white",
        )
        escritor.desenhar(draw, x, y, linha, "black")
    img.save(destino)
    return destino


def _legenda_png(texto: str, centro_y: int, destino: Path) -> Path:
    """Letra no estilo dos Shorts: grande, branca, contorno preto, centralizada."""
    escritor = Escritor(76)
    linhas = escritor.quebrar(texto, W - 160)
    entrelinha = int(escritor.tamanho * 1.2)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    topo = centro_y - entrelinha * len(linhas) / 2
    for i, linha in enumerate(linhas):
        x = (W - escritor.largura(linha)) / 2
        escritor.desenhar(draw, x, topo + i * entrelinha, linha, "white", contorno=7)
    img.save(destino)
    return destino


# ---------- ffmpeg ----------

def _sonda(caminho: Path) -> tuple[int, int]:
    proc = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "json", str(caminho),
        ],
        capture_output=True, text=True, timeout=60, check=True,
    )
    stream = json.loads(proc.stdout)["streams"][0]
    return int(stream["width"]), int(stream["height"])


def renderizar(clipe: Clipe, fonte: Path, saida: Path, tmp: Path) -> None:
    largura, altura = _sonda(fonte)
    quadro = montar_camada(clipe, largura, altura, tmp / f"{clipe.id}.png")
    pre = f"crop={clipe.recorte}," if clipe.recorte else ""
    if quadro.video_y is None:
        foco = min(max(clipe.foco_x, 0.0), 1.0)
        zoom = ""
        if clipe.zoom:
            # Punch-in: alterna entre normal e (1+zoom) a cada `zoom_a_cada` segundos.
            zoom = (
                f",scale=w='trunc({W}*(1+{clipe.zoom}*mod(floor(t/{clipe.zoom_a_cada}),2))/2)*2':h=-2"
                f":eval=frame:flags=bicubic,crop={W}:{H}:(iw-{W})/2:(ih-{H})*{clipe.foco_y}"
            )
        video = (
            f"[0:v]{pre}scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={W}:{H}:(iw-{W})*{foco}:(ih-{H})/2{zoom},setsar=1,fps={FPS}[v];"
            f"[v][1:v]overlay=0:0[out0]"
        )
    else:
        video = (
            f"[0:v]{pre}scale={W}:-2:flags=lanczos,setsar=1,fps={FPS}[v];"
            f"color=c=black:s={W}x{H}:r={FPS}[bg];"
            f"[bg][v]overlay=0:{quadro.video_y}:shortest=1[base];"
            f"[base][1:v]overlay=0:0[out0]"
        )
    entradas = []
    atual = "out0"
    for i, (ini, fim, texto) in enumerate(clipe.legendas or []):
        png = _legenda_png(texto, clipe.legenda_y, tmp / f"{clipe.id}_leg{i}.png")
        entradas += ["-loop", "1", "-i", str(png)]
        video += f";[{atual}][{i + 2}:v]overlay=0:0:enable='gte(t,{ini})*lt(t,{fim})'[leg{i}]"  # fim exclusivo: sem 2 letras no mesmo quadro
        atual = f"leg{i}"
    fade_out = max(clipe.duracao - 0.15, 0)
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{clipe.inicio}", "-t", f"{clipe.duracao}", "-i", str(fonte),
        "-loop", "1", "-i", str(quadro.camada),
        *entradas,
        "-filter_complex", video,
        "-map", f"[{atual}]", "-map", "0:a:0",
        # Só um fade curtinho pra não estalar no corte. O áudio ao vivo segue intacto.
        "-af", f"afade=t=in:d=0.08,afade=t=out:st={fade_out}:d=0.15",
        "-t", f"{clipe.duracao}",
        "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-profile:v", "high",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart",
        str(saida),
    ]
    subprocess.run(cmd, check=True, timeout=900)


def escrever_post(plano: dict, clipes: list[Clipe], destino: Path) -> None:
    blocos = ["# Textos de postagem\n"]
    for clipe in clipes:
        hashtags = clipe.hashtags_de(plano)
        descricao = clipe.descricao_de(plano)
        titulo = clipe.titulo
        if hashtags and len(f"{titulo} {hashtags}") <= 100:
            titulo = f"{titulo} {hashtags}"
        blocos.append(
            f"## {clipe.id}.mp4 ({clipe.duracao:.1f}s)\n\n"
            f"**Título:**\n```\n{titulo}\n```\n\n"
            f"**Descrição:**\n```\n{descricao}\n\n{hashtags}\n```\n"
        )
    destino.write_text("\n".join(blocos), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("plano", type=Path)
    parser.add_argument("--so", help="ids separados por vírgula (prefixo basta: 01,03)")
    args = parser.parse_args(argv)

    plano, clipes = carregar_plano(args.plano)
    if args.so:
        prefixos = [p.strip() for p in args.so.split(",") if p.strip()]
        clipes = [c for c in clipes if any(c.id.startswith(p) for p in prefixos)]
    fonte_dir = Path(plano["fonte_dir"])
    saida_dir = Path(plano["saida_dir"])
    saida_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        for clipe in clipes:
            saida = saida_dir / f"{clipe.id}.mp4"
            if clipe.pronto:
                print(f"> {saida.name}  (pronto da campanha, copiado)", flush=True)
                shutil.copyfile(fonte_dir / clipe.fonte, saida)
                continue
            print(f"> {saida.name}  ({clipe.inicio}s-{clipe.fim}s, {clipe.layout})", flush=True)
            renderizar(clipe, fonte_dir / clipe.fonte, saida, Path(tmp))
    escrever_post(plano, carregar_plano(args.plano)[1], saida_dir / "post.md")
    print(f"ok: {len(clipes)} clipe(s) em {saida_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
