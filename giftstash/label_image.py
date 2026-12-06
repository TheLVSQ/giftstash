"""Draw one label as a PNG (300 dpi) that matches the printed sheet.

Some label printers only print from their own phone app, which can import a
picture. The QR is drawn module by module in whole pixels so it stays sharp.
"""
import io

import segno
from PIL import Image, ImageDraw, ImageFont

DPI = 300


def _font(px):
    return ImageFont.load_default(size=max(6, int(px)))


def _fit(text, px, max_w, bold=False):
    """Largest font up to `px` whose text fits in max_w pixels."""
    px = max(6, int(px))
    while True:
        font = _font(px)
        stroke = max(1, px // 16) if bold else 0
        if font.getlength(text) + 2 * stroke <= max_w or px <= 6:
            return font, stroke
        px = int(px * 0.92)


def render_png(label, size, layout):
    ppu = DPI if size["unit"] == "in" else DPI / 25.4  # pixels per label unit
    W, H = round(size["width"] * ppu), round(size["height"] * ppu)
    pad, qr_box = layout["pad"] * ppu, layout["qr"] * ppu
    img = Image.new("L", (W, H), 255)
    draw = ImageDraw.Draw(img)

    # QR: whole pixels per module, 2-module quiet zone, centred in its box.
    matrix = segno.make(label["url"], error="m", micro=False).matrix
    n = len(matrix) + 4
    m = max(1, int(qr_box // n))
    side = m * n
    if layout["portrait"]:
        x0, y0 = (W - side) // 2, int(pad + (qr_box - side) / 2)
    else:
        x0, y0 = int(pad + (qr_box - side) / 2), (H - side) // 2
    for r, row in enumerate(matrix):
        for c, dark in enumerate(row):
            if dark:
                x, y = x0 + (c + 2) * m, y0 + (r + 2) * m
                draw.rectangle([x, y, x + m - 1, y + m - 1], fill=0)

    # Text block: right of the QR (landscape) or under it (portrait).
    if layout["portrait"]:
        left, right, top, bottom = pad, W - pad, pad + qr_box + pad, H - pad
    else:
        left, right, top, bottom = 2 * pad + qr_box, W - pad, pad, H - pad
    width = max(1, right - left)
    items = []
    for text, kind in label["lines"]:
        target = (layout["code_font"] if kind == "code" else layout["small_font"]) * ppu
        font, stroke = _fit(text, target, width, bold=(kind == "code"))
        x0b, y0b, x1b, y1b = font.getbbox(text, stroke_width=stroke)
        items.append((text, font, stroke, y1b - y0b, y0b, font.getlength(text) + 2 * stroke))
    gap = layout["small_font"] * ppu * 0.4
    total = sum(i[3] for i in items) + gap * max(0, len(items) - 1)
    y = top + max(0, (bottom - top - total) / 2)
    for text, font, stroke, h, yoff, w in items:
        x = left + (width - w) / 2 if layout["portrait"] else left
        draw.text((x + stroke, y - yoff), text, font=font, fill=0, stroke_width=stroke, stroke_fill=0)
        y += h + gap

    buf = io.BytesIO()
    img.save(buf, format="PNG", dpi=(DPI, DPI), optimize=True)
    return buf.getvalue()
