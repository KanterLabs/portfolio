#!/usr/bin/env python3
"""Build the site favicons from Zeus, the KanterLabs lop.

Uses the same full pet sprite sheet as build-rabbit-sprite.py (not committed,
an 8 x 11 grid of 192 x 208 cells) and takes his front-facing idle frame
(row 0, frame 0).

    python3 scripts/build-favicon.py <source.png>

Writes public/favicon.svg, public/favicon.ico (16, 32, 48, 256), and
public/apple-touch-icon.png (180, opaque: iOS rounds the corners itself).
The tile matches kanterlabs-icon-light in the KanterLabs/.github repo.
"""
import base64
import io
import sys
from pathlib import Path

from PIL import Image, ImageDraw

CELL_W, CELL_H = 192, 208
CREAM = (246, 241, 231, 255)
PUBLIC = Path(__file__).resolve().parent.parent / 'public'
# Zeus's height and feet position as a fraction of the tile.
ART_H, ART_BOTTOM = 0.86, 0.94


def zeus(sheet_path: str) -> Image.Image:
    frame = Image.open(sheet_path).convert('RGBA').crop((0, 0, CELL_W, CELL_H))
    px = frame.load()
    for y in range(frame.height):  # pull the magenta chroma-key fringe off the fur
        for x in range(frame.width):
            r, g, b, a = px[x, y]
            if a and r > g + 6 and b > g + 6:
                px[x, y] = (g + 4, g, g + 2, a)
    return frame.crop(frame.getchannel('A').point(lambda a: 255 if a > 8 else 0).getbbox())


def tile(art: Image.Image, size: int, rounded: bool) -> Image.Image:
    out = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    mask = Image.new('L', (size, size), 0)
    radius = round(size * 112 / 512) if rounded else 0
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius, fill=255)
    out.paste(Image.new('RGBA', (size, size), CREAM), (0, 0), mask)
    h = round(size * ART_H)
    w = round(h * art.width / art.height)
    scaled = art.resize((w, h), Image.LANCZOS)
    out.alpha_composite(scaled, ((size - w) // 2, round(size * ART_BOTTOM) - h))
    return out


def main(sheet_path: str) -> None:
    art = zeus(sheet_path)
    buf = io.BytesIO()
    art.save(buf, 'PNG', optimize=True)
    h = 512 * ART_H
    w = h * art.width / art.height
    (PUBLIC / 'favicon.svg').write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">\n'
        '  <rect width="512" height="512" rx="112" fill="#F6F1E7"/>\n'
        f'  <image x="{(512 - w) / 2:.1f}" y="{512 * ART_BOTTOM - h:.1f}" '
        f'width="{w:.1f}" height="{h:.1f}" '
        f'href="data:image/png;base64,{base64.b64encode(buf.getvalue()).decode()}"/>\n'
        '</svg>\n')
    big = tile(art, 256, rounded=True)
    big.save(PUBLIC / 'favicon.ico', sizes=[(16, 16), (32, 32), (48, 48), (256, 256)])
    tile(art, 180, rounded=False).convert('RGB').save(PUBLIC / 'apple-touch-icon.png', optimize=True)
    print('wrote favicon.svg, favicon.ico, apple-touch-icon.png')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
