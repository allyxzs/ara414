#!/usr/bin/env python3
"""Gera assets/demo.gif e assets/print.png (820x460) com Pillow.

Desenha a estação do ARA 414 — Trilho: placa esmaltada, relógio, quadro
de partidas split-flap com as migrações da demo (pontualidade 66/100),
sinal luminoso e o trem cruzando os trilhos da plataforma. Determinístico:
mesmos dados do exemplo embutido em src/ara414.py.
"""

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

RAIZ = Path(__file__).resolve().parent.parent
LARGURA, ALTURA = 820, 460

PAREDE = (233, 223, 198)
JUNTA = (214, 200, 168)
VERDE = (29, 59, 42)
VERDE_CLARO = (39, 68, 52)
CREME = (244, 236, 216)
QUADRO = (20, 22, 26)
QUADRO_BORDA = (43, 47, 54)
AMBAR = (255, 181, 46)
TINTA = (38, 48, 42)
OK = (87, 196, 126)
INFO = (157, 180, 196)
ATRASO = (255, 181, 46)
DESVIO = (255, 106, 85)
MADEIRA = (138, 111, 77)
TRILHO = (60, 64, 67)
AMARELO_PLATAFORMA = (242, 194, 48)
CHAO = (110, 104, 98)

SERIF = "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf"
SERIF_B = "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"
SERIF_I = "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf"
MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
MONO_B = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"


def fonte(caminho, tamanho):
    return ImageFont.truetype(caminho, tamanho)


# (hora, destino, situação, cor) — valores reais da demo embutida
PARTIDAS = [
    ("00:01", "CRIA USUARIOS", "NO HORÁRIO", OK),
    ("00:02", "CRIA PEDIDOS", "OBSERVAÇÃO", INFO),
    ("00:03", "ADICIONA EMAIL", "OBSERVAÇÃO", INFO),
    ("00:05", "LIMPA SESSOES", "DESVIO", DESVIO),
    ("00:06", "CRIA INDICES", "ATRASADO", ATRASO),
]


def desenha(linhas_visiveis, trem_x, segundo, pisca):
    img = Image.new("RGB", (LARGURA, ALTURA), PAREDE)
    d = ImageDraw.Draw(img)
    # parede de tijolos aparentes
    for y in range(0, ALTURA, 34):
        d.line([(0, y), (LARGURA, y)], fill=JUNTA, width=2)
    for x in range(0, LARGURA, 72):
        d.line([(x, 0), (x, 414)], fill=JUNTA, width=1)

    # placa esmaltada
    d.rounded_rectangle([36, 18, 784, 84], 8, fill=VERDE,
                        outline=CREME, width=4)
    d.text((58, 30), "ARA 414 · TRILHO", font=fonte(SERIF_B, 34),
           fill=CREME)
    d.text((60, 63), "Nenhuma migração fora do trilho.",
           font=fonte(SERIF_I, 14), fill=(207, 224, 203))
    d.rounded_rectangle([640, 34, 766, 62], 4, outline=AMBAR, width=2)
    d.text((652, 41), "PLATAFORMA 414", font=fonte(MONO, 13), fill=AMBAR)

    # quadro de partidas split-flap
    d.rounded_rectangle([36, 100, 592, 318], 12, fill=QUADRO,
                        outline=QUADRO_BORDA, width=5)
    for (px, py) in [(50, 114), (578, 114), (50, 304), (578, 304)]:
        d.ellipse([px - 5, py - 5, px + 5, py + 5], fill=(150, 156, 163))
    d.text((314, 112), "PARTIDAS · MIGRAÇÕES", font=fonte(SERIF, 16),
           fill=CREME, anchor="ma")
    d.text((58, 140), "HORA", font=fonte(MONO, 11), fill=AMBAR)
    d.text((140, 140), "DESTINO", font=fonte(MONO, 11), fill=AMBAR)
    d.text((448, 140), "SITUAÇÃO", font=fonte(MONO, 11), fill=AMBAR)
    d.line([(54, 158), (574, 158)], fill=QUADRO_BORDA, width=2)
    for i, (hora, destino, situacao, cor) in enumerate(PARTIDAS):
        if i >= linhas_visiveis:
            break
        y = 168 + i * 29
        d.text((58, y), hora, font=fonte(MONO_B, 16), fill=AMBAR)
        # plaquetas do destino
        x = 140
        for letra in destino:
            d.rounded_rectangle([x, y - 1, x + 16, y + 21], 2,
                                fill=(38, 42, 49))
            d.line([(x, y + 10), (x + 16, y + 10)], fill=(24, 26, 31))
            d.text((x + 8, y + 10), letra, font=fonte(MONO_B, 13),
                   fill=(242, 234, 210), anchor="mm")
            x += 18
        cor_sit = cor
        if situacao == "DESVIO" and pisca:
            cor_sit = (120, 52, 44)
        d.text((448, y + 1), situacao, font=fonte(MONO_B, 13),
               fill=cor_sit)

    # relógio da estação
    cx, cy, r = 688, 168, 54
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(38, 48, 42))
    d.ellipse([cx - r + 8, cy - r + 8, cx + r - 8, cy + r - 8],
              fill=(255, 253, 244))
    for i in range(12):
        ang = math.radians(i * 30)
        r1 = r - 16 if i % 3 else r - 21
        d.line([(cx + r1 * math.sin(ang), cy - r1 * math.cos(ang)),
                (cx + (r - 11) * math.sin(ang),
                 cy - (r - 11) * math.cos(ang))],
               fill=TINTA, width=3 if i % 3 == 0 else 2)
    # 00:05 — a hora do desvio
    for angulo, comp, larg, cor in [(2.5, 26, 5, TINTA),
                                    (30, 38, 4, TINTA),
                                    (segundo * 6, 42, 2, (178, 58, 46))]:
        ang = math.radians(angulo)
        d.line([(cx, cy), (cx + comp * math.sin(ang),
                           cy - comp * math.cos(ang))],
               fill=cor, width=larg)
    d.ellipse([cx - 5, cy - 5, cx + 5, cy + 5], fill=(178, 58, 46))

    # pontualidade + sinal
    d.rounded_rectangle([612, 238, 764, 318], 8, fill=(255, 253, 244),
                        outline=TINTA, width=3)
    d.text((688, 248), "PONTUALIDADE", font=fonte(MONO, 11),
           fill=(107, 98, 80), anchor="ma")
    d.text((688, 262), "66/100", font=fonte(SERIF_B, 34), fill=TINTA,
           anchor="ma")
    d.text((688, 302), "2 desvios · 3 atrasos", font=fonte(SERIF_I, 12),
           fill=(107, 98, 80), anchor="ma")

    # trilhos e dormentes
    y_trilho = 382
    for x in range(8, LARGURA, 26):
        d.rectangle([x, y_trilho - 12, x + 7, y_trilho + 14], fill=MADEIRA)
    for dy in (-7, 7):
        d.line([(0, y_trilho + dy), (LARGURA, y_trilho + dy)],
               fill=TRILHO, width=3)

    # o trem (locomotiva + vagão de bilhetes)
    tx = trem_x
    ty = y_trilho - 14
    d.rounded_rectangle([tx, ty - 44, tx + 118, ty - 8], 7, fill=VERDE_CLARO)
    d.rectangle([tx + 84, ty - 66, tx + 116, ty - 40], fill=VERDE)
    d.rectangle([tx + 90, ty - 60, tx + 110, ty - 46], fill=(180, 205, 215))
    d.rectangle([tx + 10, ty - 58, tx + 22, ty - 44], fill=(38, 48, 42))
    d.rectangle([tx + 34, ty - 36, tx + 78, ty - 22], fill=AMBAR)
    d.text((tx + 56, ty - 29), "414", font=fonte(MONO_B, 13), fill=TINTA,
           anchor="mm")
    d.polygon([(tx + 118, ty - 30), (tx + 134, ty - 8), (tx + 118, ty - 8)],
              fill=(178, 58, 46))
    for wx in (tx + 22, tx + 56, tx + 98):
        d.ellipse([wx - 11, ty - 16, wx + 11, ty + 6], fill=(30, 32, 36))
        d.ellipse([wx - 4, ty - 9, wx + 4, ty - 1], fill=(150, 156, 163))
    # vagão
    vx = tx - 108
    d.rounded_rectangle([vx, ty - 40, vx + 96, ty - 8], 6,
                        fill=(253, 246, 223), outline=MADEIRA, width=2)
    d.line([(vx + 12, ty - 40), (vx + 12, ty - 8)], fill=(201, 181, 134),
           width=2)
    d.text((vx + 54, ty - 24), "BILHETES", font=fonte(MONO, 11),
           fill=(107, 98, 80), anchor="mm")
    for wx in (vx + 20, vx + 76):
        d.ellipse([wx - 11, ty - 16, wx + 11, ty + 6], fill=(30, 32, 36))
        d.ellipse([wx - 4, ty - 9, wx + 4, ty - 1], fill=(150, 156, 163))

    # borda da plataforma
    d.rectangle([0, 414, LARGURA, 423], fill=AMARELO_PLATAFORMA)
    d.rectangle([0, 423, LARGURA, ALTURA], fill=CHAO)
    d.text((410, 432), "o Trilho só lê o texto — nenhum SQL é executado",
           font=fonte(SERIF_I, 14), fill=(244, 236, 216), anchor="ma")
    return img


def main():
    assets = RAIZ / "assets"
    assets.mkdir(exist_ok=True)
    quadros = []
    total = 30
    for i in range(total):
        linhas = min(len(PARTIDAS), 1 + i // 3) if i < 15 else len(PARTIDAS)
        trem_x = -160 + int((LARGURA + 320) * i / (total - 1))
        quadros.append(desenha(linhas, trem_x, segundo=i * 2,
                               pisca=(i // 4) % 2 == 0))
    quadros[0].save(assets / "demo.gif", save_all=True,
                    append_images=quadros[1:], duration=110, loop=0)
    print_img = desenha(len(PARTIDAS), trem_x=430, segundo=18, pisca=False)
    print_img.save(assets / "print.png")
    print("demo.gif: %d quadros %dx%d" % (total, LARGURA, ALTURA))
    print("print.png: %dx%d" % (LARGURA, ALTURA))


if __name__ == "__main__":
    main()
