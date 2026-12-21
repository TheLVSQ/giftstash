"""Draw one gift tag as a PNG (300 dpi) that matches the printed tag sheet.

For label printers that only print from their own phone app. Same layout
numbers as the sheet (labels._tag_layout), drawn in whole pixels.

Fonts: the sheet uses Georgia; here we look for Georgia, then the same look
in fonts Linux and Windows usually have (Liberation Serif is installed in the
Docker image). With none of them, Pillow's built-in font still draws a
readable tag, just plainer.
"""
import io
import math
from functools import lru_cache
from pathlib import Path

import segno
from PIL import Image, ImageDraw, ImageFont

DPI = 300

_MAC = "/System/Library/Fonts/Supplemental/"
_LIB = ("/usr/share/fonts/truetype/liberation/", "/usr/share/fonts/truetype/liberation2/")
_DEJAVU = "/usr/share/fonts/truetype/dejavu/"
_WIN = "C:/Windows/Fonts/"
FONT_FILES = {
    "serif_bold_italic": [_MAC + "Georgia Bold Italic.ttf", _WIN + "georgiaz.ttf",
                          *(d + "LiberationSerif-BoldItalic.ttf" for d in _LIB), _DEJAVU + "DejaVuSerif-BoldItalic.ttf"],
    "serif_bold": [_MAC + "Georgia Bold.ttf", _WIN + "georgiab.ttf",
                   *(d + "LiberationSerif-Bold.ttf" for d in _LIB), _DEJAVU + "DejaVuSerif-Bold.ttf"],
    "serif_italic": [_MAC + "Georgia Italic.ttf", _WIN + "georgiai.ttf",
                     *(d + "LiberationSerif-Italic.ttf" for d in _LIB), _DEJAVU + "DejaVuSerif-Italic.ttf"],
    "sans_bold": ["/System/Library/Fonts/Supplemental/Arial Bold.ttf", _WIN + "arialbd.ttf",
                  *(d + "LiberationSans-Bold.ttf" for d in _LIB), _DEJAVU + "DejaVuSans-Bold.ttf"],
}


@lru_cache(maxsize=None)
def _font_file(style):
    return next((p for p in FONT_FILES[style] if Path(p).is_file()), None)


@lru_cache(maxsize=256)
def _font(style, px):
    """(font, stroke): a real bold font needs no stroke; the built-in fallback fakes bold with one."""
    px = max(6, int(px))
    path = _font_file(style)
    if path:
        return ImageFont.truetype(path, px), 0
    return ImageFont.load_default(size=px), (max(1, px // 18) if "bold" in style else 0)


def _flake(draw, cx, cy, size):
    """The sheet's six-armed snowflake (viewBox -12..12), centred on cx, cy."""
    k = size / 24
    width = max(1, round(1.6 * k))
    for a in range(0, 360, 60):
        t = math.radians(a)
        rot = lambda x, y: (cx + (x * math.cos(t) - y * math.sin(t)) * k, cy + (x * math.sin(t) + y * math.cos(t)) * k)
        draw.line([rot(0, 0), rot(0, -10.5)], fill=0, width=width)
        draw.line([rot(0, -6.2), rot(-3.2, -9.2)], fill=0, width=width)
        draw.line([rot(0, -6.2), rot(3.2, -9.2)], fill=0, width=width)


def _spaced(draw, x, baseline, text, font, stroke, spacing):
    """Draw letter-spaced text (the TO / FROM captions); returns its width."""
    start = x
    for ch in text:
        draw.text((x, baseline), ch, font=font, fill=0, anchor="ls", stroke_width=stroke, stroke_fill=0)
        x += font.getlength(ch) + 2 * stroke + spacing
    return x - spacing - start


def _spaced_len(text, font, stroke, spacing):
    return sum(font.getlength(ch) + 2 * stroke for ch in text) + spacing * (len(text) - 1)


def _dotted(draw, x0, x1, y, width):
    step = width * 3
    x = x0
    while x < x1:
        draw.rectangle([x, y, x + width - 1, y + width - 1], fill=0)
        x += step


def render_tag_png(tag, greeting, size, layout):
    ppu = DPI if size["unit"] == "in" else DPI / 25.4  # pixels per tag unit
    px = lambda v: v * ppu
    W, H = round(size["width"] * ppu), round(size["height"] * ppu)
    img = Image.new("L", (W, H), 255)
    draw = ImageDraw.Draw(img)

    # Double frame: a solid outer line and a thin inner one.
    pad, inner, base = px(layout["pad"]), px(layout["inner"]), px(layout["base"])
    line, hair = max(2, round(px(layout["line"]))), max(1, round(px(layout["hair"])))
    draw.rounded_rectangle([pad, pad, W - pad - 1, H - pad - 1], radius=base * 0.07, outline=0, width=line)
    i = pad + line + px(layout["inner"]) * 0.35
    draw.rounded_rectangle([i, i, W - i - 1, H - i - 1], radius=base * 0.045, outline=0, width=hair)

    # Content box, then the QR on the right (or along the bottom of a tall tag).
    left, top = pad + line + inner, pad + line + inner
    right, bottom = W - left, H - top
    qr_box, gap = px(layout["qr"]), px(layout["gap"])
    matrix = segno.make(tag["url"], error="m", micro=False).matrix
    n = len(matrix) + 4  # 2-module quiet zone, like the sheet
    m = max(1, int(qr_box // n))
    side = m * n
    if layout["portrait"]:
        qx, qy = (W - side) // 2, int(bottom - qr_box + (qr_box - side) / 2)
        words = (left, top, right, bottom - qr_box - gap)
    else:
        qx, qy = int(right - qr_box + (qr_box - side) / 2), int(top + (bottom - top - side) / 2)
        words = (left, top, right - qr_box - gap, bottom)
    for r, row in enumerate(matrix):
        for c, dark in enumerate(row):
            if dark:
                x, y = qx + (c + 2) * m, qy + (r + 2) * m
                draw.rectangle([x, y, x + m - 1, y + m - 1], fill=0)

    # Words: greeting, To, divider, From, stacked and centred like the sheet.
    wl, wt, wr, wb = words
    width = wr - wl
    cap_px = px(layout["caption_font"])
    cap_font, cap_stroke = _font("sans_bold", cap_px)
    cap_space = cap_px * 0.14
    row_gap, cap_gap, under = base * 0.035, cap_px * 0.6, base * 0.015

    def name_font(style, text, start_px, cap_text):
        room = width - _spaced_len(cap_text, cap_font, cap_stroke, cap_space) - cap_gap
        size_px = start_px
        while True:  # shrink until it fits, as the sheet does
            font, stroke = _font(style, size_px)
            if not text or font.getlength(text) + 2 * stroke <= room or size_px <= 6:
                return font, stroke, size_px
            size_px *= 0.94

    to_font, to_stroke, to_px = name_font("serif_bold_italic", tag["to"], px(tag["to_font"]), "TO")
    from_start = min(px(tag["from_font"]), to_px * 0.75)  # "To" stays the biggest name
    from_font, from_stroke, _ = name_font("serif_bold", tag["from"], from_start, "FROM")

    def row_height(font):
        ascent, descent = font.getmetrics()
        return ascent, ascent + descent

    g_px = px(layout["greeting_font"])
    g_font, _ = _font("serif_italic", g_px)
    blocks = []  # (kind, height)
    if greeting:
        blocks.append(("greeting", sum(g_font.getmetrics())))
    for kind, font in (("to", to_font), ("divider", None), ("from", from_font)):
        if kind == "divider":
            blocks.append((kind, px(layout["rule"])))
        else:
            asc, h = row_height(font)
            c_asc, c_h = row_height(cap_font)
            blocks.append((kind, max(asc, c_asc) + max(h - asc, c_h - c_asc) + under + hair))
    total = sum(h for _, h in blocks) + row_gap * (len(blocks) - 1)
    y = wt + max(0, (wb - wt - total) / 2)

    for kind, h in blocks:
        if kind == "greeting":
            flake = g_px * 0.9
            fgap = g_px * 0.45
            text = greeting
            while g_font.getlength(text) + 2 * (flake + fgap) > width and len(text) > 1:
                text = text[:-2] + "…"
            tw = g_font.getlength(text)
            x = wl + (width - tw - 2 * (flake + fgap)) / 2
            mid = y + h / 2
            _flake(draw, x + flake / 2, mid, flake)
            draw.text((x + flake + fgap, mid), text, font=g_font, fill=0, anchor="lm")
            _flake(draw, x + flake + fgap + tw + fgap + flake / 2, mid, flake)
        elif kind == "divider":
            mid = y + h / 2
            fs = px(layout["rule"])
            fgap = fs * 0.35
            cx = wl + width / 2
            draw.line([(wl, mid), (cx - fs / 2 - fgap, mid)], fill=0, width=hair)
            draw.line([(cx + fs / 2 + fgap, mid), (wr, mid)], fill=0, width=hair)
            _flake(draw, cx, mid, fs)
        else:
            font, stroke = (to_font, to_stroke) if kind == "to" else (from_font, from_stroke)
            text = tag[kind]
            cap = "TO" if kind == "to" else "FROM"
            baseline = y + max(font.getmetrics()[0], cap_font.getmetrics()[0])
            cw = _spaced(draw, wl, baseline, cap, cap_font, cap_stroke, cap_space)
            if text:
                draw.text((wl + cw + cap_gap + stroke, baseline), text, font=font, fill=0, anchor="ls",
                          stroke_width=stroke, stroke_fill=0)
            _dotted(draw, wl, wr, y + h - hair, hair)
        y += h + row_gap

    buf = io.BytesIO()
    img.save(buf, format="PNG", dpi=(DPI, DPI), optimize=True)
    return buf.getvalue()
