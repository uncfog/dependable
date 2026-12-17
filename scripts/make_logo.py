"""Draw SchoolCord's logo files from the notebook mark (the "A: Logo sheet" board).

    pip install fonttools brotli pillow playwright   # dev only, not requirements.txt
    python scripts/make_logo.py

Writes into static/img/:
  logo-mark.svg        the notebook in its cream ring, for light grounds
  logo-mark-cream.svg  the same on a solid cream disc, for the navy front page
  logo.svg             mark + "SchoolCord" wordmark in navy (wordmark outlined
                       from Fraunces 600, so it needs no font to draw)
  logo-cream.svg       mark + wordmark in cream, for navy grounds
  app-icon.svg         the rounded-square app icon
  favicon.svg          the 16px mark: navy disc, cream notebook, green ribbon,
                       no face and no cord, which blur away at that size
  favicon.ico          16, 32 and 48px from favicon.svg (32 and 48 from the
                       full mark)
  apple-touch-icon.png, icon-192.png, icon-512.png, icon-maskable-512.png
  logo.png             the mark at 256px, for email headers and link previews
"""
from pathlib import Path
import io
import os

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

ROOT = Path(__file__).resolve().parent.parent
IMG = ROOT / "static" / "img"
FONT = ROOT / "static" / "fonts" / "fraunces-latin-400-600-normal.woff2"

NAVY, CREAM, GREEN = "#12203A", "#FBFAF6", "#1B6B4F"

NOTEBOOK = (
    '<rect x="13" y="10" width="22" height="27" rx="5" fill="{book}"/>'
    '<path d="M18.5 14v19" stroke="{cord}" stroke-width="2.4" stroke-linecap="round" stroke-dasharray="0.1 4.2"/>'
    '<circle cx="25" cy="22" r="1.9" fill="{face}"/><circle cx="31" cy="22" r="1.9" fill="{face}"/>'
    '<path d="M24.5 28c2 2.4 5.6 2.4 7 0" stroke="{face}" stroke-width="2" stroke-linecap="round" fill="none"/>'
    '<path d="M29 6h6v11l-3-2.4L29 17z" fill="{ribbon}"/>'
)


def mark(on_navy=False):
    ring = (f'<circle cx="24" cy="24" r="24" fill="{CREAM}"/>' if on_navy else
            f'<circle cx="24" cy="24" r="23.4" fill="{CREAM}" stroke="{NAVY}" stroke-width="1.2"/>')
    return ring + NOTEBOOK.format(book=NAVY, cord=GREEN, face=CREAM, ribbon=GREEN)


APP_ICON = (
    f'<rect width="48" height="48" rx="11" fill="{NAVY}"/>'
    f'<rect x="14" y="9" width="20" height="26" rx="4.5" fill="{CREAM}"/>'
    f'<path d="M18.5 13v18" stroke="{GREEN}" stroke-width="2.2" stroke-linecap="round" stroke-dasharray="0.1 4"/>'
    f'<circle cx="25" cy="20" r="1.7" fill="{NAVY}"/><circle cx="30" cy="20" r="1.7" fill="{NAVY}"/>'
    f'<path d="M24.5 26c1.8 2.2 5 2.2 6.2 0" stroke="{NAVY}" stroke-width="1.8" stroke-linecap="round" fill="none"/>'
    f'<path d="M28.5 5.5h5.5v10l-2.75-2.2L28.5 15.5z" fill="{GREEN}"/>'
)
TINY = (
    f'<circle cx="24" cy="24" r="24" fill="{NAVY}"/>'
    f'<rect x="13" y="10" width="22" height="27" rx="5" fill="{CREAM}"/>'
    f'<path d="M29 6h6v11l-3-2.4L29 17z" fill="{GREEN}"/>'
)


def svg(body, w=48, h=48, label="SchoolCord"):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:g} {h:g}" '
            f'width="{w:g}" height="{h:g}" role="img" aria-label="{label}">'
            f'<title>{label}</title>{body}</svg>\n')


def wordmark(text="SchoolCord", size=30.0, tracking=-0.01):
    """The word as one outlined path, baseline at y=0, and its width."""
    font = TTFont(io.BytesIO(FONT.read_bytes()))
    axes = {a.axisTag: a for a in font["fvar"].axes}
    pins = {"wght": 600}
    if "opsz" in axes:
        pins["opsz"] = max(axes["opsz"].minValue, min(axes["opsz"].maxValue, 36))
    for tag, axis in axes.items():
        pins.setdefault(tag, axis.defaultValue)
    font = instantiateVariableFont(font, pins)
    upm = font["head"].unitsPerEm
    scale = size / upm
    cmap, glyphs, hmtx = font.getBestCmap(), font.getGlyphSet(), font["hmtx"]
    pen = SVGPathPen(glyphs)
    x = 0.0
    for ch in text:
        name = cmap[ord(ch)]
        glyphs[name].draw(TransformPen(pen, (scale, 0, 0, -scale, x, 0)))
        x += hmtx[name][0] * scale + tracking * size
    return pen.getCommands(), x - tracking * size


def lockup(colour, on_navy):
    path, width = wordmark()
    gap, h = 12, 48
    w = 48 + gap + width
    body = (mark(on_navy) +
            f'<path transform="translate({48 + gap} 34.5)" fill="{colour}" d="{path}"/>')
    return svg(body, round(w, 1), h)


def png(svg_text, size, pad=0.0, ground=None):
    from playwright.sync_api import sync_playwright
    inner = size * (1 - 2 * pad)
    sized = svg_text.replace("<svg ", "<svg style='width:100%;height:100%' ", 1)
    html = (f'<html><body style="margin:0;background:{ground or "transparent"};'
            f'width:{size}px;height:{size}px;display:grid;place-items:center">'
            f'<div style="width:{inner}px;height:{inner}px">'
            f'{sized}</div></body></html>')
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM") or None)
        page = browser.new_page(viewport={"width": size, "height": size})
        page.set_content(html)
        data = page.screenshot(omit_background=ground is None)
        browser.close()
    return data


def main():
    files = {
        "logo-mark.svg": svg(mark()),
        "logo-mark-cream.svg": svg(mark(on_navy=True)),
        "logo.svg": lockup(NAVY, on_navy=False),
        "logo-cream.svg": lockup(CREAM, on_navy=True),
        "app-icon.svg": svg(APP_ICON),
        "favicon.svg": svg(TINY),
    }
    for name, text in files.items():
        (IMG / name).write_text(text)

    (IMG / "apple-touch-icon.png").write_bytes(png(files["app-icon.svg"], 180))
    (IMG / "icon-192.png").write_bytes(png(files["app-icon.svg"], 192))
    (IMG / "icon-512.png").write_bytes(png(files["app-icon.svg"], 512))
    # Maskable: the launcher crops to a circle inside the middle 80%, so the
    # notebook sits on a full navy square with room around it.
    full = svg(f'<rect width="48" height="48" fill="{NAVY}"/>' + APP_ICON.split("/>", 1)[1])
    (IMG / "icon-maskable-512.png").write_bytes(png(full, 512, pad=0.12, ground=NAVY))
    (IMG / "logo.png").write_bytes(png(files["logo-mark.svg"], 256))

    from PIL import Image
    big = Image.open(io.BytesIO(png(files["logo-mark.svg"], 48))).convert("RGBA")
    tiny16 = Image.open(io.BytesIO(png(files["favicon.svg"], 16))).convert("RGBA")
    big32 = Image.open(io.BytesIO(png(files["logo-mark.svg"], 32))).convert("RGBA")
    # Pillow writes one entry per size, taking each from the image of that size.
    big.save(IMG / "favicon.ico", format="ICO", sizes=[(16, 16), (32, 32), (48, 48)],
             append_images=[tiny16, big32])
    print("wrote", ", ".join([*files, "favicon.ico", "PNG icons"]))


if __name__ == "__main__":
    main()
