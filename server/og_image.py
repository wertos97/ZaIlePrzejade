"""PNG Open Graph previews for social embeds.

Social crawlers do not render SVG, so route previews are rasterised with
Pillow. Selawik (an open Segoe UI replacement) is bundled; the handler
falls back to the SVG renderer when Pillow or the fonts are missing.
"""

from __future__ import annotations

import io
import threading
from collections import OrderedDict
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

WIDTH = 1200
HEIGHT = 630

_ASSET_DIR = Path(__file__).resolve().parent / "assets"
_FONT_REGULAR = (
    _ASSET_DIR / "Selawik-Regular.ttf"
    if (_ASSET_DIR / "Selawik-Regular.ttf").exists()
    else _ASSET_DIR / "DejaVuSans.ttf"
)
_FONT_BOLD = (
    _ASSET_DIR / "Selawik-Bold.ttf"
    if (_ASSET_DIR / "Selawik-Bold.ttf").exists()
    else _ASSET_DIR / "DejaVuSans-Bold.ttf"
)

# The OG card is intentionally light: the route lives on the left, while the
# fare sits in a floating navy panel on the right. Keep these values in sync
# with previews/final-direction/render.py.
_BG = (245, 245, 245)
_NAVY = (26, 82, 118)
_BLUE = (40, 116, 166)
_SKY = (93, 173, 226)
_ICE = (232, 244, 253)
_WHITE = (255, 255, 255)
_INK = (51, 51, 51)
_RULE = (214, 230, 245)
_PANEL_BOTTOM = (18, 63, 94)
_BUS_BODY = (40, 116, 166)
_BUS_WINDOW = (174, 214, 241)
_BUS_WHEEL = (36, 31, 49)
_BUS_RED = (255, 85, 85)
_BUS_YELLOW = (255, 221, 85)

_PANEL = (712, 36, 1164, 594)
_STOP_A_CENTER = 203
_STOP_B_CENTER = 358
_NAME_X = 128
_NAME_MAX_WIDTH = 540

_SAMPLE_FROM = "Szpital Uniwersytecki / Instytut Pediatrii"
_SAMPLE_TO = "Kaszów Krzyżówka do Nowej Wsi Szlacheckiej"
_SAMPLE_PRICE = "19,50 zł"

# Native 1200x630 is enough for a social card; 2x supersampling costs ~60%
# more CPU on the single-core VPS without a visible gain at display size.
_SCALE = 1

_PNG_CACHE_MAX = 48
_png_cache: "OrderedDict[tuple, bytes]" = OrderedDict()
_cache_lock = threading.Lock()

_font_cache = {}
_font_lock = threading.Lock()
_render_lock = threading.Lock()
_base_image = None
_base_lock = threading.Lock()


def _get_font(size: int, bold: bool):
    key = (size, bold)
    with _font_lock:
        font = _font_cache.get(key)
        if font is None:
            path = _FONT_BOLD if bold else _FONT_REGULAR
            font = ImageFont.truetype(str(path), size)
            _font_cache[key] = font
        return font


def _scaled(value: float) -> int:
    return int(round(value * _SCALE))


def _text(draw, x: float, y: float, text: str, font, fill, anchor: str = "ls"):
    draw.text((_scaled(x), _scaled(y)), text, font=font, fill=fill, anchor=anchor)


def _fit_font(draw, text: str, bold: bool, max_width: float,
              start_size: int, min_size: int):
    for size in range(start_size, min_size - 1, -1):
        font = _get_font(size * _SCALE, bold)
        if draw.textlength(text, font=font) <= max_width * _SCALE:
            return font
    return _get_font(min_size * _SCALE, bold)


def _draw_logo(draw, x: float = 64, y: float = 552, scale: float = 0.9):
    def bx(value):
        return _scaled(x + value * scale)

    def by(value):
        return _scaled(y + value * scale)

    draw.rounded_rectangle(
        (bx(5), by(10), bx(60), by(45)),
        radius=_scaled(5 * scale), fill=_BUS_BODY)
    for left in (10, 26, 42):
        draw.rounded_rectangle(
            (bx(left), by(15), bx(left + 13), by(28)),
            radius=_scaled(2.1667 * scale), fill=_BUS_WINDOW)
    draw.ellipse((bx(10), by(37), bx(23), by(50)), fill=_BUS_WHEEL)
    draw.ellipse((bx(42), by(37), bx(55), by(50)), fill=_BUS_WHEEL)
    draw.ellipse((bx(6), by(32), bx(9), by(35)), fill=_BUS_RED)
    draw.ellipse((bx(56), by(32), bx(59), by(35)), fill=_BUS_YELLOW)


def _build_base_image():
    img = Image.new("RGB", (WIDTH * _SCALE, HEIGHT * _SCALE), _BG)
    x0, y0, x1, y1 = (_scaled(v) for v in _PANEL)

    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle(
        (_scaled(_PANEL[0] + 4), _scaled(_PANEL[1] + 14),
         _scaled(_PANEL[2] + 4), _scaled(_PANEL[3] + 14)),
        radius=_scaled(32), fill=(20, 45, 70, 55))
    shadow = shadow.filter(ImageFilter.GaussianBlur(_scaled(14)))
    img = Image.alpha_composite(img.convert("RGBA"), shadow)

    panel = Image.new("RGBA", img.size, (0, 0, 0, 0))
    pd = ImageDraw.Draw(panel)
    pd.rounded_rectangle((x0, y0, x1, y1), radius=_scaled(30), fill=_NAVY)
    for y in range(y0, y1 + 1):
        t = (y - y0) / max(1, y1 - y0)
        color = tuple(
            round(a + (b - a) * t) for a, b in zip(_NAVY, _PANEL_BOTTOM))
        pd.line((x0 + _scaled(2), y, x1 - _scaled(2), y), fill=color)
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (x0, y0, x1, y1), radius=_scaled(30), fill=255)
    panel.putalpha(mask)
    img = Image.alpha_composite(img, panel)
    draw = ImageDraw.Draw(img)

    _text(draw, 64, 80, "TARYFA ODLEGŁOŚCIOWA", _get_font(24, True), _NAVY)
    draw.line(
        (_scaled(64), _scaled(110), _scaled(672), _scaled(110)),
        fill=_RULE, width=_scaled(2))

    # A/B markers are fixed; the stop names are centred on them per render.
    draw.line(
        (_scaled(64), _scaled(_STOP_A_CENTER + 21),
         _scaled(64), _scaled(_STOP_B_CENTER - 21)),
        fill=_BLUE, width=_scaled(3))
    for label, center in (("A", _STOP_A_CENTER), ("B", _STOP_B_CENTER)):
        draw.ellipse(
            (_scaled(43), _scaled(center - 21),
             _scaled(85), _scaled(center + 21)), fill=_NAVY)
        _text(draw, 64, center + 6, label, _get_font(17, True), _WHITE,
              anchor="ms")

    draw.line(
        (_scaled(64), _scaled(520), _scaled(672), _scaled(520)),
        fill=_RULE, width=_scaled(2))
    _draw_logo(draw)
    _text(draw, 134, 587, "zaileprzeja.de", _get_font(30, True), _NAVY)

    _text(draw, 752, 160, "KRAKÓW", _get_font(32, True), _WHITE)
    draw.line(
        (_scaled(752), _scaled(190), _scaled(1124), _scaled(190)),
        fill=_SKY, width=_scaled(2))
    _text(draw, 752, 239, "NORMALNY", _get_font(26, True), _ICE)
    _text(draw, 752, 380, "CENA", _get_font(22, True), _ICE)

    return img


def _get_base_image():
    global _base_image
    with _base_lock:
        if _base_image is None:
            _base_image = _build_base_image()
        return _base_image.copy()


def _semantic_lines(name: str):
    if " / " in name:
        left, right = name.split(" / ", 1)
        return [left + " /", right]
    if " do " in name and len(name) > 30:
        left, right = name.split(" do ", 1)
        return [left, "do " + right]
    return None


def _greedy_lines(draw, name: str, font, max_width: float):
    lines = []
    current = ""
    for word in name.split():
        trial = f"{current} {word}".strip()
        if not current or draw.textlength(trial, font=font) <= max_width * _SCALE:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _truncate_to_width(draw, text: str, font, max_width: float) -> str:
    if draw.textlength(text, font=font) <= max_width * _SCALE:
        return text
    suffix = "..."
    while text and draw.textlength(text + suffix, font=font) > max_width * _SCALE:
        text = text[:-1].rstrip()
    return (text + suffix).strip()


def _name_lines(draw, name: str, max_width: float = _NAME_MAX_WIDTH):
    name = " ".join(str(name or "").split()) or "Przystanek"
    for size in range(40, 25, -1):
        font = _get_font(size * _SCALE, True)
        if draw.textlength(name, font=font) <= max_width * _SCALE:
            return [(name, font)]
        semantic = _semantic_lines(name)
        if (semantic and len(semantic) == 2
                and all(draw.textlength(line, font=font) <= max_width * _SCALE
                        for line in semantic)):
            return [(line, font) for line in semantic]
        greedy = _greedy_lines(draw, name, font, max_width)
        if (len(greedy) <= 2
                and all(draw.textlength(line, font=font) <= max_width * _SCALE
                        for line in greedy)):
            return [(line, font) for line in greedy]

    font = _get_font(26 * _SCALE, True)
    lines = _semantic_lines(name) or _greedy_lines(draw, name, font, max_width)
    lines = lines[:2]
    return [(_truncate_to_width(draw, line, font, max_width), font)
            for line in lines]


def _draw_stop(draw, name: str, center_y: float):
    lines = _name_lines(draw, name)
    font = lines[0][1]
    size = font.size
    line_height = max(1, round(size * 1.12))
    n = len(lines)
    base = center_y - (line_height * (n - 1)) / 2 + size * 0.26

    boxes = []
    for i, (line, _font) in enumerate(lines):
        boxes.append(draw.textbbox(
            (_scaled(_NAME_X), _scaled(base + i * line_height)),
            line, font=font, anchor="ls"))
    top = min(box[1] for box in boxes)
    bottom = max(box[3] for box in boxes)
    shift = _scaled(center_y) - (top + bottom) / 2

    for i, (line, _font) in enumerate(lines):
        draw.text(
            (_scaled(_NAME_X), _scaled(base + i * line_height) + shift),
            line, font=font, fill=_INK, anchor="ls")


def _draw_price(draw, cost_text: str):
    raw = " ".join(str(cost_text or "").split())
    if not raw:
        font = _fit_font(draw, "Sprawdź cenę", True, 340, 64, 40)
        _text(draw, 752, 515, "Sprawdź cenę", font, _WHITE)
        return

    parts = raw.rsplit(" ", 1)
    if len(parts) == 2 and parts[1] == "zł":
        number, currency = parts
    else:
        number, currency = raw, ""

    font = _fit_font(draw, number, True, 340, 128, 64)
    _text(draw, 752, 515, number, font, _WHITE)
    if currency:
        number_width = draw.textlength(number, font=font) / _SCALE
        currency_size = max(24, round(font.size * 0.27))
        _text(draw, 752 + number_width + 8, 515, currency,
              _get_font(currency_size, True), _ICE)


def _finish(img) -> bytes:
    if _SCALE != 1:
        img = img.resize((WIDTH, HEIGHT), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _render_card(from_name: str, to_name: str, cost_text: str) -> bytes:
    img = _get_base_image()
    draw = ImageDraw.Draw(img)
    _draw_stop(draw, from_name, _STOP_A_CENTER)
    _draw_stop(draw, to_name, _STOP_B_CENTER)
    _draw_price(draw, cost_text)
    return _finish(img)


def render_route_png(from_name: str, to_name: str, cost_text: str) -> bytes:
    """Render a route card. Results are cached in memory; the handler
    rate-limits this endpoint, so the cache only smooths repeated shares."""
    key = (from_name, to_name, cost_text)
    with _cache_lock:
        cached = _png_cache.get(key)
        if cached is not None:
            _png_cache.move_to_end(key)
            return cached

    with _render_lock:
        body = _render_card(from_name, to_name, cost_text)

    with _cache_lock:
        _png_cache[key] = body
        _png_cache.move_to_end(key)
        while len(_png_cache) > _PNG_CACHE_MAX:
            _png_cache.popitem(last=False)
    return body


def render_default_png() -> bytes:
    return _render_card(_SAMPLE_FROM, _SAMPLE_TO, _SAMPLE_PRICE)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Generate the static OG image")
    parser.add_argument("--default", metavar="PATH", required=True)
    args = parser.parse_args()
    with open(args.default, "wb") as fh:
        fh.write(render_default_png())
