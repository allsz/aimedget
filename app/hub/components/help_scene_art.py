"""
As cenas ilustradas dos balões do "?" (as mesmas da galeria aprovada, `mockups/help-popover-gallery.html`).

Cada função devolve uma `Scene` do kit (`help_scene_kit.py`): o desenho em SVG (palco de 380 x 156) e as trilhas.
Diferenças em relação à galeria, por causa do Qt:
- recortes usam máscara (o QtSvg não aplica clipPath; máscara e blur ele aplica);
- os números dos anéis e os rótulos são centrados pela caixa real das letras (QFontMetricsF.tightBoundingRect),
  não por um deslocamento aproximado;
- os cursores são desenhados aqui (o pacote de cursores do usuário não pode ir no app).
"""

from __future__ import annotations

import base64
import math
from functools import lru_cache
from typing import Callable, Dict

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QFont, QFontMetricsF, QImage

import os

from app.core.paths import get_base_dir
from app.hub.components.help_scene_kit import (
    Scene, appear, circumference as C, merge, press, pulse,
)

# --- texto centrado pela tinta -------------------------------------------------------------------------------------


def _font(size: float, weight: int) -> QFont:
    f = QFont("Inter")
    f.setFamilies(["Inter", "Segoe UI Variable", "Segoe UI"])
    f.setPixelSize(max(1, round(size)))
    f.setWeight(QFont.Weight(weight))
    return f


def ink_center(text: str, size: float, weight: int = 700) -> tuple[float, float]:
    """(x, y) do início da linha de base para que a TINTA do texto fique centrada em (0, 0)."""
    r = QFontMetricsF(_font(size, weight)).tightBoundingRect(text)
    return -(r.left() + r.width() / 2), -(r.top() + r.height() / 2)


def baseline_for_center(size: float, weight: int = 400, lowercase: bool = False) -> float:
    """Desce da linha do meio até a base: meia altura-x (só minúsculas) ou meia altura de maiúscula."""
    fm = QFontMetricsF(_font(size, weight))
    return (fm.xHeight() if lowercase else fm.capHeight()) / 2


def ctext(text: str, size: float, weight: int = 700, cls: str = "tx", k: str = "", extra: str = "") -> str:
    """Texto centrado (pela tinta) no ponto de origem da peça."""
    x, y = ink_center(text, size, weight)
    kk = f' data-k="{k}"' if k else ""
    return (f'<text{kk} x="{x:.2f}" y="{y:.2f}" class="{cls}" font-size="{size}" font-weight="{weight}" '
            f'{extra}>{text}</text>')


def resource_path(rel: str) -> str:
    return os.path.join(get_base_dir(), *rel.split("/"))


# --- imagens do app (lidas uma vez) --------------------------------------------------------------------------------


def _png_b64(img: QImage) -> str:
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return base64.b64encode(bytes(ba)).decode("ascii")


@lru_cache(maxsize=None)
def _image_b64(rel: str, w: int, h: int) -> str:
    img = QImage(resource_path(rel))
    if img.isNull():
        return ""
    img = img.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    return _png_b64(img)


@lru_cache(maxsize=None)
def _file_b64(rel: str) -> str:
    try:
        with open(resource_path(rel), "rb") as fh:
            return base64.b64encode(fh.read()).decode("ascii")
    except OSError:
        return ""


# --- peças ---------------------------------------------------------------------------------------------------------


def g(k: str, x: float, y: float, inner: str, extra: str = "") -> str:
    return f'<g data-k="{k}" data-x="{x}" data-y="{y}" transform="translate({x} {y})" {extra}>{inner}</g>'


def win(w: float, h: float, inner: str = "") -> str:
    return (f'<rect class="ln pn" width="{w}" height="{h}" rx="9"/><path class="ln" d="M0 16H{w}"/>'
            '<circle cx="10" cy="8" r="2" class="mu"/><circle cx="17" cy="8" r="2" class="mu"/>'
            f'<circle cx="24" cy="8" r="2" class="mu"/>{inner}')


def card(w: float, h: float, inner: str = "", rx: float = 12, k: str = "") -> str:
    kk = f' data-k="{k}"' if k else ""
    return f'<rect{kk} class="ln pn" width="{w}" height="{h}" rx="{rx}"/>{inner}'


def lines(x: float, y: float, a: float = 46, b: float = 30) -> str:
    return (f'<rect x="{x}" y="{y}" width="{a}" height="6" rx="3" class="mu" opacity=".55"/>'
            f'<rect x="{x}" y="{y + 12}" width="{b}" height="5" rx="2.5" class="mu" opacity=".35"/>')


def fox(s: float = 1) -> str:
    """Navegador estilizado (glifo genérico, não o logotipo)."""
    return (f'<g transform="scale({s})"><circle r="19" fill="#4A55C9"/>'
            '<path d="M-21 2C-22-14-10-22 2-21L-4-27 8-22C18-18 23-8 21 4 19 16 8 23-3 22-14 21-21 12-21 2ZM-12 2C-12 9-6 '
            '14 1 14 8 14 13 8 12 1 11-6 5-11-2-10-8-9-12-4-12 2Z" fill="#F2842C" fill-rule="evenodd"/>'
            '<path d="M-21 2-27-3-19-6Z" fill="#F2842C"/></g>')


def app_icon(x: float, y: float, s: float) -> str:
    data = _image_b64("assets/icons/aimedget_icon.png", round(s * 2), round(s * 2))
    if not data:
        return f'<rect x="{x}" y="{y}" width="{s}" height="{s}" rx="{s * .25}" class="ac"/>'
    return f'<image href="data:image/png;base64,{data}" x="{x}" y="{y}" width="{s}" height="{s}"/>'


def cross(r: float = 8) -> str:
    return f'<path d="M{-r} {-r}L{r} {r}M{r} {-r}L{-r} {r}" stroke="var(--red)" stroke-width="2.6" stroke-linecap="round"/>'


def packet() -> str:
    return '<rect x="-9" y="-9" width="18" height="18" rx="5" class="ac"/><path d="M-3-4.5 4.5 0-3 4.5Z" fill="var(--menu)"/>'


def clock(k: str) -> str:
    return (f'<circle r="11" class="pn" stroke="var(--mute)" stroke-width="1.4"/><g data-k="{k}"><path d="M0 0V-6.5" '
            'stroke="var(--text)" stroke-width="1.6" stroke-linecap="round"/></g><path d="M0 0H4" stroke="var(--text)" '
            'stroke-width="1.6" stroke-linecap="round"/>')


# cursores desenhados aqui (seta clara de contorno escuro e sombra curta, como os do Windows 11 claros)
_CURSOR_ARROW = "M0 0V15.6L3.8 11.9 6.3 17.5 8.9 16.4 6.5 10.9H11.6Z"
_CURSOR_RESIZE = "M-8.5 0-4.2-4.3V-1.7H4.2V-4.3L8.5 0 4.2 4.3V1.7H-4.2V4.3Z"
CURSOR_DEFS = '<filter id="curSh" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation=".9"/></filter>'


def cursor() -> str:
    return (f'<path d="{_CURSOR_ARROW}" transform="translate(.5 1.1)" fill="#000" opacity=".28" filter="url(#curSh)"/>'
            f'<path d="{_CURSOR_ARROW}" fill="#FFFFFF" stroke="#1B1B1B" stroke-width="1" stroke-linejoin="round"/>')


def cursor_resize() -> str:
    return (f'<g transform="rotate(45)"><path d="{_CURSOR_RESIZE}" transform="translate(.5 1.1)" fill="#000" '
            f'opacity=".28" filter="url(#curSh)"/><path d="{_CURSOR_RESIZE}" fill="#FFFFFF" stroke="#1B1B1B" '
            'stroke-width="1" stroke-linejoin="round"/></g>')


def monitor(w: float, h: float) -> str:
    return (f'<rect class="ln pn" width="{w}" height="{h}" rx="6"/>'
            f'<path class="ln" d="M{w / 2} {h}V{h + 9}M{w / 2 - 14} {h + 9}H{w / 2 + 14}"/>')


def phone() -> str:
    return '<rect class="ln pn" width="40" height="72" rx="8"/><path class="ln" d="M15 6H25"/>'


def router() -> str:
    return ('<rect class="ln pn" width="56" height="20" rx="5"/><path class="ln" d="M12 0V-12M44 0V-12"/>'
            '<circle cx="14" cy="10" r="2" class="ac"/><circle cx="22" cy="10" r="2" class="ac"/>'
            '<circle cx="30" cy="10" r="2" class="mu" opacity=".5"/>')


def cloud() -> str:
    return ('<path class="ln" stroke-dasharray="3 4" d="M8 30C1 30-2 21 4 17 3 9 12 4 18 9 21 1 34 0 37 9 45 8 49 17 '
            '45 22 49 28 44 31 40 30Z"/>')


def mouse_top(k: str) -> str:
    return ('<rect class="ln pn" width="26" height="40" rx="13"/><path class="ln" d="M13 0V14"/>'
            f'<rect data-k="{k}" data-x="11.5" data-y="5" transform="translate(11.5 5)" width="3" height="7" rx="1.5" class="ac"/>')


def ring(k: str, r: float = 14) -> str:
    c = C(r)
    return (f'<circle r="{r}" fill="none" stroke="var(--mute)" stroke-opacity=".3" stroke-width="4"/>'
            f'<circle data-k="{k}" r="{r}" fill="none" stroke="var(--accent)" stroke-width="4" stroke-linecap="round" '
            f'stroke-dasharray="{c}" stroke-dashoffset="{c}" transform="rotate(-90)"/>')


def key(label: str, w: float = 82) -> str:
    bx = baseline_for_center(11, 600)
    return (f'<rect class="ln pn" width="{w}" height="32" rx="7"/><path class="ln" d="M4 32H{w - 4}" stroke-width="2.4" '
            f'opacity=".5"/><text x="{w / 2}" y="{15 + bx:.2f}" text-anchor="middle" class="tx" font-size="11" '
            f'font-weight="600">{label}</text>')


# silhueta do controle: contorno traçado do desenho do usuário (simétrico), miolo liso, sem marca
DUALSENSE_PATH = (
    "M-31.0 -20.4 -32.0 -18.7 -33.6 -14.9 -34.6 -12.1 -36.0 -7.8 -37.6 -1.2 -38.7 5.7 -39.0 10.0 -39.0 12.6 -38.7 16.0 "
    "-38.3 18.5 -37.6 20.7 -36.7 22.5 -35.4 24.1 -34.5 24.7 -32.7 25.5 -31.2 25.8 -28.4 25.7 -27.8 25.5 -27.0 25.0 "
    "-26.4 24.3 -25.5 22.7 -23.9 19.2 -21.5 13.0 -20.6 11.4 -19.8 10.3 -18.6 9.4 -17.2 8.8 -16.2 8.6 16.2 8.6 17.2 8.8 "
    "17.9 9.0 19.2 9.8 19.8 10.3 20.6 11.4 21.5 13.0 23.9 19.2 25.5 22.7 26.4 24.3 27.2 25.2 28.2 25.6 29.4 25.8 31.2 "
    "25.8 32.7 25.5 33.9 25.0 35.1 24.3 36.3 23.1 36.7 22.5 37.6 20.7 38.3 18.5 38.7 16.0 39.0 12.6 39.0 10.0 38.7 5.7 "
    "38.0 0.8 37.3 -2.7 36.3 -6.6 35.4 -9.6 33.6 -14.9 32.0 -18.7 31.2 -20.1 29.3 -22.8 28.1 -24.0 26.8 -24.7 25.3 -25.2 "
    "23.6 -25.6 21.6 -25.8 20.0 -25.4 17.9 -24.0 16.4 -23.7 13.7 -23.7 9.0 -24.6 3.0 -25.0 -4.4 -25.0 -9.4 -24.5 -13.2 "
    "-23.8 -16.4 -23.7 -17.9 -24.0 -20.0 -25.4 -20.9 -25.7 -22.0 -25.8 -23.6 -25.6 -25.3 -25.2 -26.8 -24.7 -27.8 -24.2 "
    "-28.5 -23.7 -29.1 -23.1Z")


def dualsense() -> str:
    # escala aplicada nos pontos (o traço de 1 px fica fino de verdade, sem depender de vector-effect)
    pts = DUALSENSE_PATH[1:-1].split()
    scaled = " ".join(f"{float(v) * .85:.2f}" for v in pts)
    return (f'<path d="M{scaled}Z" fill="var(--panel)" stroke="var(--mute)" stroke-width="1" '
            'stroke-linejoin="round"/>')


def battery() -> str:
    return ('<rect x="-11" y="-7" width="19" height="14" rx="3.5" fill="var(--menu)" stroke="var(--accent)" '
            'stroke-width="1.6"/><rect x="-8" y="-4" width="10" height="8" rx="1.5" class="ac"/>'
            '<rect x="9.5" y="-3" width="2.5" height="6" rx="1" class="ac"/>')


def switch(k1: str, k2: str) -> str:
    return (f'<rect width="28" height="16" rx="8" fill="var(--mute)" opacity=".35"/><rect data-k="{k1}" width="28" '
            f'height="16" rx="8" class="ac" opacity="0"/><circle data-k="{k2}" data-x="8" data-y="8" '
            f'transform="translate(8 8)" r="6" fill="var(--menu)"/>')


# --- cenas ---------------------------------------------------------------------------------------------------------


def scene_music(lang: str) -> Scene:
    """Firefox → atraso → o widget salta."""
    return Scene(dur=4000, svg=f"""
    {g("browser", 28, 30, win(112, 84, f'<g transform="translate(56 50)">{fox(1)}</g>'))}
    <path class="ln" d="M150 72H228" stroke-dasharray="3 5"/>
    {g("clock", 189, 41.8, clock("hand"), 'opacity="0"')}
    {g("cross", 189, 100.1, cross())}
    {g("widget", 240, 30, card(112, 84, app_icon(10, 10, 30) + lines(48, 14) + '''
      <g transform="translate(22 60)"><circle r="11" class="ln"/><path data-k="gPlay" d="M-3-5 5 0-3 5Z" class="tx"/><path data-k="gPause" d="M-4-5H-1V5H-4ZM1-5H4V5H1Z" class="tx" opacity="0"/></g>
      <rect x="42" y="58" width="58" height="4" rx="2" class="mu" opacity=".3"/><rect data-k="bar" x="42" y="58" width="12" height="4" rx="2" class="ac"/>'''))}
    {g("packet", 150, 72, packet())}""", tracks=[
        ("packet", "x", [(0, 150), (700, 189, "out"), (2500, 189), (3050, 228, "out")]),
        ("packet", "o", [(0, 0), (150, 1), (3200, 1), (3450, 0)]),
        ("clock", "o", [(650, 0), (850, 1, "out"), (2450, 1), (2650, 0)]),
        ("hand", "r", [(650, 0), (2600, 720, "lin")]),
        *pulse("cross", 750, 5, 340),
        ("bar", "w", [(3050, 12), (3300, 54, "out")]),
        ("gPlay", "o", [(3050, 1), (3100, 0)]), ("gPause", "o", [(3050, 0), (3100, 1)]),
    ])


def scene_anchor(lang: str) -> Scene:
    """Ancorar: B encosta em A, a borda acende, a âncora do app aparece e balança de leve até assentar."""
    return Scene(dur=3800, defs=CURSOR_DEFS, svg=f"""
    {g("a", 70, 40, card(100, 72, lines(14, 16, 56, 36) + '<rect x="14" y="46" width="72" height="10" rx="5" class="mu" opacity=".2"/>'))}
    {g("glow", 170, 40, '<rect x="-2" y="4" width="4" height="64" rx="2" class="ac"/>', 'opacity="0"')}
    {g("b", 250, 52, card(90, 72, lines(14, 16, 50, 30) + '<circle cx="64" cy="50" r="10" class="ln"/>') + f'<g data-k="bCur" data-x="46" data-y="40" transform="translate(46 40)">{cursor()}</g>')}
    {g("link", 171, 76, '''<circle r="10" class="ac"/>
      <g data-k="anc" data-x="0" data-y="-4.4" transform="translate(0 -4.4)"><g transform="scale(.62) translate(-12 -5.6)" fill="none" stroke="var(--menu)" stroke-width="2.4" stroke-linecap="round">
        <circle cx="12" cy="5.6" r="2.2"/><path d="M12 7.8V19.8M8.6 10.8H15.4M4.76 15.21A7.4 5.8 0 0 0 19.24 15.21"/></g></g>''', 'opacity="0"')}""",
        tracks=[
            ("b", "x", [(300, 250), (1400, 182, "inout"), (1750, 172, "morph"), (2400, 172), (3300, 136, "inout")]),
            ("b", "y", [(300, 52), (1400, 40, "inout"), (2400, 40), (3300, 46, "inout")]),
            ("a", "x", [(2400, 70), (3300, 34, "inout")]), ("a", "y", [(2400, 40), (3300, 46, "inout")]),
            ("link", "x", [(2400, 171), (3300, 135, "inout")]), ("link", "y", [(2400, 76), (3300, 82, "inout")]),
            ("glow", "o", [(900, 0), (1300, 1, "out"), (1750, 1), (2000, 0)]),
            ("glow", "x", [(2400, 170), (3300, 134, "inout")]), ("glow", "y", [(2400, 40), (3300, 46, "inout")]),
            *appear("link", 1800),
            # ancorou: a âncora balança presa pela argola e assenta (SETTLE)
            ("anc", "r", [(1800, -14), (2450, 0, "settle")]),
            ("bCur", "o", [(1900, 1), (2200, 0)]),
        ])


def _soft_shadow(w: float, h: float, rx: float, dy: float, layers: int = 6, spread: float = 6, alpha: float = .5) -> str:
    """Sombra suave em camadas (um blur de filtro custaria ~5 ms por quadro no QtSvg)."""
    out = []
    for i in range(layers):
        e = spread * (i + 1) / layers
        out.append(f'<rect x="{-e:.2f}" y="{dy - e:.2f}" width="{w + 2 * e:.2f}" height="{h + 2 * e:.2f}" '
                   f'rx="{rx + e:.2f}" fill="#000" opacity="{alpha / layers:.3f}"/>')
    return "".join(out)


def scene_oem(lang: str) -> Scene:
    """Dois avisos: a tecla é a Keycap Digital; o aviso do Aimedget é a skin padrão, ligando e desligando como no app."""
    W = 130

    def state(t: float, on: bool):
        a, b, e = (0, 1, t + 300) if on else (1, 0, t + 300)
        bar = lambda v: (W - (36 if v else 60)) / 2  # noqa: E731  (barra: 36 desligada, 60 ligada)
        return [
            ("shk", "x", [(t, 1.25 * (1 - a)), (e, 1.25 * (1 - b), "out")]),
            ("shk", "y", [(t, -1.8 * (1 - a)), (e, -1.8 * (1 - b), "settle")]),
            ("legL", "attr:y2", [(t, 18.5 if a else 17.7), (e, 18.5 if b else 17.7, "out")]),
            ("legR", "attr:y2", [(t, 18.5 if a else 20.3), (e, 18.5 if b else 20.3, "out")]),
            ("barOff", "w", [(t, 60 if a else 36), (e, 60 if b else 36, "morph")]),
            ("barOff", "attr:x", [(t, bar(not a)), (e, bar(not b), "morph")]),
            ("barOn", "w", [(t, 60 if a else 36), (e, 60 if b else 36, "morph")]),
            ("barOn", "attr:x", [(t, bar(not a)), (e, bar(not b), "morph")]),
            ("barOn", "o", [(t, a), (e, b, "out")]),
        ]

    fundo = _image_b64("assets/themes/keylock/keycap-digital/fundo.png", 280, 104)
    led = _file_b64("assets/themes/keylock/keycap-digital/led-aceso.svg")
    kc_base = 25 + baseline_for_center(17, 400, lowercase=True)     # meio da face da tecla + meia altura-x
    osd_base = 22 + baseline_for_center(14, 400)
    keycap = (f'<image href="data:image/png;base64,{fundo}" width="140" height="52" mask="url(#kcMask)"/>'
              if fundo else '<rect width="140" height="52" rx="10" fill="#303033" stroke="#55555a"/>')
    led_img = (f'<image data-k="led" href="data:image/svg+xml;base64,{led}" x="-1.1" y="-3.2" width="22" height="22" '
               'opacity="0"/>' if led else '<circle data-k="led" cx="9.9" cy="7.8" r="3" fill="#ffa733" opacity="0"/>')
    return Scene(dur=4200, defs=(
        '<mask id="kcMask"><rect width="140" height="52" rx="10" fill="#fff"/></mask>'),
        svg=f"""
    {g("kc", 34, 82, f'''<g transform="scale(.8)">{_soft_shadow(140, 52, 10, 5)}{keycap}{led_img}
        <text x="70" y="{kc_base:.2f}" text-anchor="middle" font-size="17" fill="#8a8a90">caps lock</text>
        <text data-k="kcOn" x="70" y="{kc_base:.2f}" text-anchor="middle" font-size="17" fill="#f2f2f4" opacity="0">caps lock</text></g>''')}
    {g("osd", 212, 18, f'''<g transform="scale(.9)">
        <rect x=".5" y=".5" width="{W - 1}" height="49" rx="8" fill="var(--klbg)" stroke="var(--klbd)"/>
        <rect x="18.5" y="18.5" width="13" height="11" rx="2.3" fill="none" stroke="var(--kltx)" stroke-width="1.6"/>
        <circle cx="25" cy="24.2" r="1.3" fill="var(--kltx)"/>
        <g data-k="shk" data-x="1.25" data-y="-1.8" transform="translate(1.25 -1.8)" fill="none" stroke="var(--kltx)" stroke-width="1.6" stroke-linecap="round">
          <path d="M21.8 16.7A3.2 3.2 0 0 1 28.2 16.7"/><line data-k="legL" x1="21.8" y1="16.7" x2="21.8" y2="17.7"/><line data-k="legR" x1="28.2" y1="16.7" x2="28.2" y2="20.3"/></g>
        <text x="47" y="{osd_base:.2f}" font-size="14" fill="var(--kltx)">Caps Lock</text>
        <rect data-k="barOff" x="{(W - 36) / 2}" y="41" width="36" height="3" rx="1.5" fill="var(--kloff)"/>
        <rect data-k="barOn" x="{(W - 36) / 2}" y="41" width="36" height="3" rx="1.5" fill="var(--klon)" opacity="0"/></g>''', 'opacity="0"')}
    {g("oem", 222, 86, '<rect width="96" height="52" rx="9" fill="var(--mute)" fill-opacity=".22" stroke="var(--mute)" stroke-width="1.2"/>' + f'<text x="48" y="{26 + baseline_for_center(20, 700):.2f}" text-anchor="middle" class="tx" font-size="20" font-weight="700">A</text><path d="M38 40H58" stroke="var(--text)" stroke-width="2"/>', 'opacity="0"')}
    {g("dash", 222, 86, '<rect x="-5" y="-5" width="106" height="62" rx="12" fill="none" stroke="var(--red)" stroke-width="1.4" stroke-dasharray="4 4"/><g transform="translate(101 -5)"><circle r="8" fill="var(--red)"/><path d="M-3-3 3 3M3-3-3 3" stroke="#fff" stroke-width="1.6" stroke-linecap="round"/></g>', 'opacity="0"')}""",
        tracks=[
            *merge(press("kc", 400, 3), press("kc", 2700, 3)),
            ("led", "o", [(450, 0), (560, 1, "out"), (2750, 1), (2860, 0, "in")]),
            ("kcOn", "o", [(450, 0), (560, 1, "out"), (2750, 1), (2860, 0, "in")]),
            *appear("osd", 500, 280, "press"),
            *merge(state(620, True), state(2800, False)),
            ("oem", "o", [(700, 0), (850, 1, "out"), (1900, 1), (2250, .45, "inout")]),
            ("oem", "s", [(700, .6), (980, 1, "press")]),
            *appear("dash", 1900, 360, "morph"),
        ])


def scene_overflow(lang: str) -> Scene:
    """Baterias: desligado empurra para dentro; ligado cresce no monitor vizinho."""
    off, on = ("Off", "On") if lang == "en" else ("Desligado", "Ligado")
    return Scene(dur=4000, svg=f"""
    {g("m1", 26, 16, monitor(156, 96))}
    {g("m2", 198, 16, monitor(156, 96))}
    {g("edge", 180, 16, '<rect x="-1.5" y="6" width="3" height="84" rx="1.5" class="ac"/>', 'opacity="0"')}
    {g("stack", 112, 50, f'''<rect data-k="sr" class="ln pn" width="60" height="30" rx="9"/>
        <g transform="translate(17 15)">{ring("r1", 8)}</g><g transform="translate(43 15)">{ring("r2", 8)}</g>
        {g("i3", 71, 15, ring("r3", 8), 'opacity="0"')}{g("i4", 97, 15, ring("r4", 8), 'opacity="0"')}''')}
    {g("sw", 176, 128, switch("swOn", "knob"))}
    <text data-k="lblOff" x="168" y="{136 + baseline_for_center(11, 400):.2f}" text-anchor="end" class="txm" font-size="11">{off}</text>
    <text data-k="lblOn" x="212" y="{136 + baseline_for_center(11, 400):.2f}" class="txm" font-size="11" opacity=".35">{on}</text>""",
        tracks=[
            ("r1", "attr:stroke-dashoffset", [(0, C(8) * .3)]), ("r2", "attr:stroke-dashoffset", [(0, C(8) * .55)]),
            ("r3", "attr:stroke-dashoffset", [(0, C(8) * .2)]), ("r4", "attr:stroke-dashoffset", [(0, C(8) * .4)]),
            ("sr", "w", [(500, 60), (950, 86, "morph"), (2500, 86), (2950, 112, "morph")]),
            ("stack", "x", [(500, 112), (950, 86, "morph"), (2500, 86), (2950, 112, "morph")]),
            *appear("i3", 650),
            ("edge", "o", [(700, 0), (900, 1, "out"), (1300, 1), (1600, 0)]),
            ("swOn", "o", [(1900, 0), (2100, 1)]), ("knob", "x", [(1900, 8), (2150, 20, "press")]),
            ("lblOff", "o", [(1900, 1), (2100, .35)]), ("lblOn", "o", [(1900, .35), (2100, 1)]),
            *appear("i4", 2650),
        ])


def scene_sources(lang: str) -> Scene:
    """Fontes: Logitech na hora; DualSense só com um app usando o controle."""
    return Scene(dur=4000, svg=f"""
    {g("mouse", 57, 26, mouse_top("wheelM"))}
    <path class="ln" d="M98 46H152" stroke-dasharray="3 5"/>
    {g("ring1", 176, 46, ring("f1", 14) + ctext("78", 9, 700, k="t1", extra='opacity="0"'))}
    {g("pad", 70, 112, dualsense())}
    <path class="ln" d="M112 112H152" stroke-dasharray="3 5"/>
    {g("ring2", 176, 112, ring("f2", 14) + '<g data-k="q" data-x="0" data-y="0">' + ctext("?", 12, 700, cls="txm") + '</g>' + ctext("64", 9, 700, k="t2", extra='opacity="0"'))}
    {g("app", 236, 45, win(112, 68, '<g transform="translate(56 42)"><rect x="-14" y="-14" width="28" height="28" rx="8" class="ac"/><path d="M-4-7V7L7 0Z" fill="var(--menu)"/></g>'), 'opacity="0"')}""",
        tracks=[
            ("f1", "attr:stroke-dashoffset", [(300, C(14)), (900, C(14) * .22, "out")]),
            ("t1", "o", [(700, 0), (900, 1)]),
            *pulse("q", 900, 3, 300, .25),
            *appear("app", 1900, 320, "settle"),
            ("app", "x", [(1900, 254), (2240, 236, "settle")]),
            ("q", "o", [(2300, 1), (2400, 0)]),
            ("f2", "attr:stroke-dashoffset", [(2350, C(14)), (2950, C(14) * .36, "out")]),
            ("t2", "o", [(2750, 0), (2950, 1)]),
        ])


def scene_phone(lang: str) -> Scene:
    """Celular: a bateria sai da tela do celular, passa pelo roteador e vira o anel do Aimedget no PC."""
    return Scene(dur=3800, svg=f"""
    {g("pc", 26, 34, monitor(96, 66) + f'<g data-k="pcRing" data-x="48" data-y="33" transform="translate(48 33)" opacity="0">{ring("pf", 13)}{ctext("82", 9, 700)}</g>')}
    {g("router", 162, 104, router())}
    {g("ph", 312, 32, phone() + '<g transform="translate(20 38)"><rect x="-7" y="-12" width="14" height="24" rx="3" fill="none" stroke="var(--accent)" stroke-width="1.6"/><rect x="-3" y="-15" width="6" height="3" rx="1" class="ac"/><rect x="-4" y="-5" width="8" height="14" rx="1.5" class="ac"/></g>')}
    <path class="ln" d="M312 74C270 74 250 114 218 114M162 114C140 114 140 74 122 74" stroke-dasharray="3 5"/>
    {g("cloud", 166, 8, cloud())}
    {g("noCloud", 189.5, 26, '<path d="M-5-5 5 5M5-5-5 5" stroke="var(--red)" stroke-width="2.2" stroke-linecap="round"/>')}
    {g("pk", 332, 70, battery())}""",
        tracks=[
            *pulse("noCloud", 200, 2, 300, .2),
            ("pk", "x", [(300, 332), (600, 312, "out"), (1300, 190, "inout"), (2000, 122, "inout"), (2300, 74, "out")]),
            ("pk", "y", [(300, 70), (600, 74, "out"), (1300, 114, "inout"), (2000, 74, "inout"), (2300, 67, "out")]),
            ("pk", "o", [(300, 0), (450, 1), (2300, 1), (2450, 0)]),
            ("pk", "s", [(300, .6), (600, 1, "press"), (2300, 1), (2450, .5, "in")]),
            *appear("pcRing", 2300, 300, "press"),
            ("pf", "attr:stroke-dashoffset", [(2300, C(13)), (2900, C(13) * .18, "out")]),
        ])


def scene_cities(lang: str) -> Scene:
    """Cidades: a roda do mouse troca a cidade; com Ctrl, diária ↔ por hora.
    Seta escolhida no laboratório (`mockups/scroll-arrow-lab.html`): "05 Três chevrons", espessura 2, raio 16,
    abertura 110°, 360 ms; os chevrons correm em volta da roda e cada gesto os empurra."""
    R, SPAN, W, DUR, GEST = 16, 110, 2, 360, (500, 1600, 2850)
    CS = 2 + W * 1.4

    def out_e(u: float) -> float:
        u = max(0.0, min(1.0, u))
        return 1 - (1 - u) ** 3

    def push(t: float) -> float:
        return sum(1.2 * out_e((t - g0) / DUR) for g0 in GEST)

    def chev(k: int) -> str:
        return (f'<g data-k="ch{k}" data-x="0" data-y="0" opacity="0"><path d="M{CS:.2f} {-R - CS * .78:.2f}L0 {-R}'
                f'L{CS:.2f} {-R + CS * .78:.2f}" fill="none" stroke="var(--accent)" stroke-width="{W}" '
                'stroke-linecap="round" stroke-linejoin="round"/></g>')

    chev_tracks = []
    for k in range(3):
        rk, ok, prev = [], [], None
        for t in range(400, 3901, 20):
            f = ((push(t) + k / 3 + (t - 400) / 2600) % 1 + 1) % 1
            if prev is not None and f < prev:
                rk.append((t - .01, -SPAN / 2))
                ok.append((t - .01, 0))
                rk.append((t, SPAN / 2))
            rk.append((t, SPAN / 2 - SPAN * f))
            ok.append((t, math.sin(math.pi * f) * min(1.0, (t - 400) / 150)))
            prev = f
        chev_tracks += [(f"ch{k}", "r", rk, "lin"), (f"ch{k}", "o", ok, "lin")]

    names = ("São Paulo", "Lisbon" if lang == "en" else "Lisboa", "Tokyo" if lang == "en" else "Tóquio")
    days = (10, 14, 8, 12, 6)
    hours = ((16, 80), (40, 74), (64, 78), (88, 70), (112, 72), (134, 66))
    carousel = "".join(
        f'<text x="16" y="{30 + i * 44}" class="txm" font-size="11">{n}</text>'
        f'<text x="16" y="{52 + i * 44}" class="tx" font-size="20" font-weight="700">{d}°</text>'
        for i, (n, d) in enumerate(zip(names, (24, 17, 12))))
    inner = (f'<g mask="url(#cityMask)"><g data-k="carousel" data-x="0" data-y="0">{carousel}</g></g>'
             '<circle cx="122" cy="36" r="10" class="ac" opacity=".85"/>'
             '<g data-k="days">' + "".join(
                 f'<rect x="{16 + i * 25}" y="{88 - h}" width="12" height="{h}" rx="3" class="mu" opacity=".5"/>'
                 for i, h in enumerate(days)) + '</g>'
             '<g data-k="hours" opacity="0"><path class="ln" d="M' + " ".join(f"{x} {y}" for x, y in hours) + '"/>'
             + "".join(f'<circle cx="{x}" cy="{y}" r="2.4" class="ac"/>' for x, y in hours) + '</g>')
    return Scene(dur=4000, defs='<mask id="cityMask"><rect x="0" y="12" width="150" height="44" fill="#fff"/></mask>',
                 svg=f"""
    {g("card", 96, 22, card(150, 104, inner))}
    {g("ctrl", 22, 58, key("Ctrl", 58), 'opacity="0"')}
    <g transform="translate(272 92)">
      <path class="ln pn" d="M0 0H64C70 0 72-8 68-16 62-28 46-32 30-30 16-28 6-20 2-10 0-5-2 0 0 0Z"/><path class="ln" d="M5-4H62" opacity=".3"/>
      {g("wheelR", 11, -23, '<circle r="4.6" class="ac"/><path d="M0-4.6V-1.6M0 4.6V1.6" stroke="var(--menu)" stroke-width="1.4" stroke-linecap="round"/>')}
      <g transform="translate(11 -23)">{chev(0)}{chev(1)}{chev(2)}</g>
    </g>""",
        tracks=[
            *chev_tracks,
            ("wheelR", "r", [(500, 0), (860, -120, "out"), (1600, -120), (1960, -240, "out"), (2850, -240),
                             (3210, -360, "out")]),
            ("carousel", "y", [(640, 0), (1060, -44, "slide"), (1740, -44), (2160, -88, "slide")]),
            *appear("ctrl", 2450, 260, "settle"),
            *press("ctrl", 2780, 3),
            ("days", "o", [(3000, 1), (3200, 0)]), ("hours", "o", [(3050, 0), (3300, 1)]),
        ])


def scene_layout(lang: str) -> Scene:
    """Formato automático: largo = linha, alto = coluna, o resto = grade."""
    def tile(k, x, y, c):
        return g(k, x, y, '<rect width="46" height="30" rx="6" fill="var(--mute)" fill-opacity=".14"/>'
                 f'<path d="M7 22 15 15 22 19 30 10 39 14" fill="none" stroke="{c}" stroke-width="1.6" '
                 'stroke-linecap="round" stroke-linejoin="round"/>')
    S = [{"c": (100, 53, 180, 50), "t": ((10, 10), (67, 10), (124, 10))},
         {"c": (157, 15, 66, 126), "t": ((10, 10), (10, 48), (10, 86))},
         {"c": (129, 34, 122, 88), "t": ((10, 10), (66, 10), (10, 48))}]
    T = (600, 1700, 2800)

    def kf(f: Callable):
        return [(T[0], f(S[0])), (T[0] + 600, f(S[1]), "morph"), (T[1], f(S[1])), (T[1] + 600, f(S[2]), "morph")]

    tracks = [
        ("card", "x", kf(lambda s: s["c"][0])), ("card", "y", kf(lambda s: s["c"][1])),
        ("cr", "w", kf(lambda s: s["c"][2])), ("cr", "h", kf(lambda s: s["c"][3])),
        ("cur", "x", kf(lambda s: s["c"][0] + s["c"][2])), ("cur", "y", kf(lambda s: s["c"][1] + s["c"][3])),
    ]
    for i in range(3):
        tracks += [(f"t{i}", "x", kf(lambda s, i=i: s["t"][i][0])), (f"t{i}", "y", kf(lambda s, i=i: s["t"][i][1]))]
    tracks.append(("cur", "o", [(2600, 1), (3000, 0)]))
    return Scene(dur=3800, defs=CURSOR_DEFS, svg=f"""
      {g("card", 100, 53, '<rect data-k="cr" class="ln pn" width="180" height="50" rx="10"/>'
         + tile("t0", 10, 10, "var(--accent)") + tile("t1", 67, 10, "var(--text)") + tile("t2", 124, 10, "var(--mute)"))}
      {g("cur", 280, 103, cursor_resize())}""", tracks=tracks)


# o mapa da Localização: a seta do balão mostra o mesmo desenho (sem corte na rua)
MAP_ART = "mapArt"


def scene_location(lang: str) -> Scene:
    """Localização: um bairro genérico (quadras, avenidas, praças; sem água) e o pin âmbar que desce até ele."""
    minor = ("".join(f"M{x}-80V240" for x in (-40, 14, 62, 110, 196, 238, 330, 372, 418))
             + "".join(f"M-80 {y}H460" for y in (-6, 36, 120, 162, 204)))
    major = "M152-80V240M284-80V240M-80 78H460"
    return Scene(dur=2600, svg=f"""
      <rect x="-60" y="-60" width="500" height="276" fill="var(--stage)"/>
      <g id="{MAP_ART}" transform="rotate(-9 190 78) translate(-13 0)">
        <rect x="-40" y="-80" width="500" height="320" fill="var(--block)"/>
        <rect x="200" y="-4" width="34" height="38" rx="3" fill="#5BAA6A" fill-opacity=".28"/>
        <rect x="18" y="124" width="88" height="36" rx="3" fill="#5BAA6A" fill-opacity=".24"/>
        <path d="{minor}" stroke="var(--road)" stroke-width="3.2" fill="none"/>
        <path d="{major}" stroke="var(--road)" stroke-width="7" fill="none"/>
      </g>
    {g("shadow", 183.2, 79, '<ellipse rx="9" ry="3.2" fill="#000" opacity=".28"/>', 'opacity="0"')}
    {g("pin", 183.2, 79, '<path d="M0 0C-3-7-12-13-12-23A12 12 0 1 1 12-23C12-13 3-7 0 0Z" class="ac" stroke="var(--menu)" stroke-width="1.2"/><circle cy="-23" r="4.6" fill="var(--menu)"/>', 'opacity="0"')}""",
        tracks=[
            ("pin", "o", [(200, 0), (320, 1, "out")]),
            ("pin", "y", [(200, 11), (700, 79, "in"), (860, 71, "out"), (1020, 79, "in"), (1110, 77, "out"),
                          (1200, 79, "in")]),
            ("shadow", "o", [(200, 0), (700, 1, "in")]),
            ("shadow", "s", [(200, .3), (700, 1, "in"), (860, .8, "out"), (1020, 1, "in")]),
        ])


def scene_fps(lang: str) -> Scene:
    """FPS: o jogo vem para frente e a linha de FPS aparece sozinha."""
    return Scene(dur=3600, svg=f"""
    {g("mon", 40, 8, monitor(300, 126))}
    {g("game", 58, 22, win(170, 96, '<path d="M14 84 58 40 82 62 104 44 156 84Z" class="ac" opacity=".55"/><circle cx="136" cy="34" r="9" class="ac"/>'), 'opacity="0"')}
    {g("perf", 238, 22, '''<rect data-k="pr" class="ln pn" width="88" height="44" rx="10"/>
      <text x="10" y="17" class="txm" font-size="9">CPU</text><rect x="36" y="11" width="40" height="5" rx="2.5" class="mu" opacity=".3"/><rect x="36" y="11" width="22" height="5" rx="2.5" class="ac"/>
      <text x="10" y="33" class="txm" font-size="9">GPU</text><rect x="36" y="27" width="40" height="5" rx="2.5" class="mu" opacity=".3"/><rect x="36" y="27" width="31" height="5" rx="2.5" class="ac"/>
      <g data-k="fpsRow" opacity="0"><text x="10" y="56" class="txm" font-size="9">FPS</text><text data-k="fpsN" x="76" y="57" text-anchor="end" class="tx" font-size="13" font-weight="700">0</text></g>''')}""",
        tracks=[
            ("game", "o", [(300, 0), (600, 1, "out")]), ("game", "y", [(300, 58), (900, 22, "settle")]),
            ("pr", "h", [(1100, 44), (1450, 66, "morph")]),
            ("fpsRow", "o", [(1250, 0), (1500, 1, "out")]),
            ("fpsN", "num", [(1400, 0), (2400, 144, "out")]),
        ])


SCENES: Dict[str, Callable[[str], Scene]] = {
    "music": scene_music, "anchor": scene_anchor, "oem": scene_oem, "overflow": scene_overflow,
    "sources": scene_sources, "phone": scene_phone, "cities": scene_cities, "layout": scene_layout,
    "location": scene_location, "fps": scene_fps,
}


def build_scene(name: str, lang: str) -> Scene:
    return SCENES[name](lang)


# --- glifos do rodapé (pilha de apps), viewBox 18 x 18 -------------------------------------------------------------

_PAD = " ".join(f"{float(v) * .2:.2f}" for v in DUALSENSE_PATH[1:-1].split())
GLYPHS: Dict[str, str] = {
    "globe": '<circle cx="9" cy="9" r="7"/><path d="M2 9h14M9 2c2 2 3 4.5 3 7s-1 5-3 7c-2-2-3-4.5-3-7s1-5 3-7z"/>',
    "note": '<path d="M7 13V4l8-1.5v9"/><circle cx="5" cy="13" r="2"/><circle cx="13" cy="11.5" r="2"/>',
    "desk": '<rect x="2" y="3" width="14" height="10" rx="2"/><path d="M6.5 16h5M9 13v3"/>',
    "laptop": '<rect x="3.5" y="3.5" width="11" height="8" rx="1.5"/><path d="M1.5 14.5h15"/>',
    "gear": ('<circle cx="9" cy="9" r="2.5"/><path d="M9 1.8v2M9 14.2v2M1.8 9h2M14.2 9h2M3.9 3.9l1.4 1.4M12.7 12.7l1.4 '
             '1.4M3.9 14.1l1.4-1.4M12.7 5.3l1.4-1.4"/>'),
    "pad": f'<path transform="translate(9 9.4)" d="M{_PAD}Z"/>',
    "play": '<rect x="2" y="2" width="14" height="14" rx="4"/><path d="M7.5 6v6l4.5-3z"/>',
}


def glyph_svg(name: str, color: str) -> bytes:
    body = GLYPHS[name]
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 18 18" width="18" height="18"><g fill="none" '
            f'stroke="{color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">{body}</g></svg>'
            ).encode("utf-8")
