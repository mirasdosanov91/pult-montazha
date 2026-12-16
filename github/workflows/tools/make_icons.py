"""Рисует иконки пульта (золотой «плей» в кольце на чёрном) для главного экрана iPhone."""
from pathlib import Path

from PIL import Image, ImageDraw

WEB = Path(__file__).resolve().parent.parent / "web"


def icon(n: int) -> None:
    s = 4 * n
    im = Image.new("RGB", (s, s), (11, 9, 6))
    d = ImageDraw.Draw(im)
    c, r, t = s / 2, s * 0.34, s * 0.15
    d.ellipse([c - r, c - r, c + r, c + r], outline=(240, 176, 80), width=int(s * 0.05))
    d.polygon([(c - t * 0.8, c - t * 1.15), (c - t * 0.8, c + t * 1.15), (c + t * 1.25, c)], fill=(246, 201, 119))
    d.rectangle([c - t * 0.25, c + r + s * 0.05, c + t * 0.25, c + r + s * 0.11], fill=(240, 176, 80))
    im.resize((n, n), Image.LANCZOS).save(WEB / f"icon-{n}.png")


if __name__ == "__main__":
    for n in (180, 192, 512):
        icon(n)
