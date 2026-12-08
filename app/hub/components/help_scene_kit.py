"""
Kit de cenas dos balões do "?" (protótipo aprovado: `mockups/help-popover-gallery.html`).

Uma cena é um desenho SVG em traço fino (as "peças") e uma lista de TRILHAS que movem as peças no tempo:

    trilha = (peça, propriedade, [(ms, valor, curva?), ...], curva_padrão?)

- peça: o `data-k` de um elemento do SVG (vários elementos podem ter o mesmo `data-k`: todos se movem juntos).
- propriedades: x, y, s (escala), r (giro), y+ (soma ao y, usada pelo verbo "press"), o (opacidade), w/h (largura e
  altura de um retângulo), num (texto numérico) e attr:<nome> (qualquer atributo numérico).
- curvas: lin, out, in, inout, step e as molas do projeto (morph 320/20, slide 420/34, press 520/20, settle 380/30),
  amostradas do mesmo modelo de `Spring` (massa 1, Euler semi-implícito, 4 subpassos).

Peças que escalam giram/escalam em volta do PRÓPRIO centro (igual ao `getBBox` do protótipo).

As cores vêm do tema do Hub: o SVG usa `var(--accent)`, `var(--mute)`... e a cena troca pelas cores do tema antes de
desenhar. Cada quadro aplica as trilhas na árvore do SVG e o `QSvgRenderer` desenha o resultado (vetorial: nítido em
qualquer escala de tela). Parada, a cena não gasta quadro nenhum.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QByteArray, QRectF
from PySide6.QtGui import QColor, QPainter
from PySide6.QtSvg import QSvgRenderer

STAGE_W = 380.0
STAGE_H = 156.0

# --- molas do projeto, amostradas a 240 Hz (o mesmo da galeria) ---------------------------------------------------


def _spring_samples(k: float, c: float) -> List[float]:
    x, v, dt, out = 0.0, 0.0, 1.0 / 240.0, [0.0]
    for i in range(2000):
        for _ in range(4):
            a = -k * (x - 1.0) - c * v
            v += a * dt / 4.0
            x += v * dt / 4.0
        out.append(x)
        if i > 30 and abs(x - 1.0) < 0.001 and abs(v) < 0.01:
            break
    out.append(1.0)
    return out


def _sampler(arr: Sequence[float]) -> Callable[[float], float]:
    n = len(arr) - 1

    def f(u: float) -> float:
        u = 0.0 if u < 0 else 1.0 if u > 1 else u
        pos = u * n
        i = int(pos)
        if i >= n:
            return arr[n]
        return arr[i] + (arr[i + 1] - arr[i]) * (pos - i)
    return f


MORPH = (320, 20)
SLIDE = (420, 34)
PRESS = (520, 20)
SETTLE = (380, 30)


def _inout(u: float) -> float:
    return 4 * u * u * u if u < 0.5 else 1 - (-2 * u + 2) ** 3 / 2


EASES: Dict[str, Callable[[float], float]] = {
    "lin": lambda u: u,
    "out": lambda u: 1 - (1 - u) ** 3,
    "in": lambda u: u * u * u,
    "inout": _inout,
    "step": lambda u: 0.0 if u < 1 else 1.0,
    "morph": _sampler(_spring_samples(*MORPH)),
    "slide": _sampler(_spring_samples(*SLIDE)),
    "press": _sampler(_spring_samples(*PRESS)),
    "settle": _sampler(_spring_samples(*SETTLE)),
}

Key = Tuple  # (ms, valor) ou (ms, valor, curva)
Track = Tuple  # (peça, propriedade, [Key...]) ou (..., curva_padrão)


def value_at(keys: Sequence[Key], t: float, default: Optional[str] = None) -> float:
    """Valor da trilha no instante t: antes da 1ª chave vale a 1ª; depois da última, a última."""
    if t <= keys[0][0]:
        return keys[0][1]
    for i in range(1, len(keys)):
        t1, v1 = keys[i][0], keys[i][1]
        if t <= t1:
            t0, v0 = keys[i - 1][0], keys[i - 1][1]
            ease = keys[i][2] if len(keys[i]) > 2 else (default or "inout")
            u = 1.0 if t1 == t0 else (t - t0) / (t1 - t0)
            return v0 + (v1 - v0) * EASES[ease](u)
    return keys[-1][1]


# --- verbos: atalhos que geram trilhas ----------------------------------------------------------------------------


def appear(k: str, t: float, d: float = 260, ease: str = "press") -> List[Track]:
    """Surge: aparece rápido e cresce de 60% a 100% numa mola."""
    return [(k, "o", [(t, 0), (t + d * 0.5, 1, "out")]), (k, "s", [(t, 0.6), (t + d, 1, ease)])]


def vanish(k: str, t: float, d: float = 220) -> List[Track]:
    return [(k, "o", [(t, 1), (t + d, 0, "in")])]


def pulse(k: str, t: float, n: int = 3, gap: float = 300, amp: float = 0.15) -> List[Track]:
    keys: list = [(t, 1)]
    for i in range(n):
        keys += [(t + i * gap + gap * 0.5, 1 + amp, "out"), (t + (i + 1) * gap, 1, "inout")]
    return [(k, "s", keys)]


def press(k: str, t: float, dy: float = 3) -> List[Track]:
    """Apertar: afunda dy e volta na mola SETTLE."""
    return [(k, "y+", [(t, 0), (t + 90, dy, "out"), (t + 260, 0, "settle")])]


def merge(*lists: Sequence[Track]) -> List[Track]:
    """Junta as chaves de trilhas da MESMA peça e propriedade (uma trilha só por propriedade)."""
    out: Dict[Tuple[str, str], list] = {}
    for lst in lists:
        for tr in lst:
            out.setdefault((tr[0], tr[1]), []).extend(tr[2])
    return [(k, p, keys) for (k, p), keys in out.items()]


@dataclass
class Scene:
    svg: str                       # conteúdo do <svg viewBox="0 0 380 156"> (sem a tag raiz)
    tracks: List[Track]
    dur: float                     # ms de uma passada
    defs: str = ""                 # <defs> extras (máscaras, filtros)
    extra_css: str = ""


# --- cores --------------------------------------------------------------------------------------------------------


def mix(a: str, b: str, f: float) -> str:
    """Mistura de cores como o `color-mix(in srgb, a f, b)` da galeria (f = parte de a)."""
    ca, cb = QColor(a), QColor(b)
    r = round(ca.red() * f + cb.red() * (1 - f))
    g = round(ca.green() * f + cb.green() * (1 - f))
    bl = round(ca.blue() * f + cb.blue() * (1 - f))
    return f"#{r:02X}{g:02X}{bl:02X}"


def palette(theme) -> Dict[str, str]:
    """As variáveis da galeria a partir do tema do Hub."""
    light = not theme.is_dark
    p = {
        "bg": theme.bg, "panel": theme.panel, "panel2": theme.panel2, "line": theme.line, "text": theme.text,
        "body": theme.body, "mute": theme.mute, "accent": theme.accent, "stage": theme.stage_bg,
        "menu": theme.menu_bg, "red": "#E5484D", "green": "#2F9E63",
        # aviso de Caps Lock na skin padrão (app/widgets/keylock_osd/skin.py)
        "klbg": "#F3F3F3" if light else "#1E1E1E", "klbd": "#D6D6D6" if light else "#373737",
        "kltx": "#1B1B1B" if light else "#FFFFFF", "kloff": "#C4D0D9" if light else "#29414D",
        "klon": "#0078D4" if light else "#4CC2FF",
    }
    p["road"] = theme.panel if light else mix(theme.mute, theme.stage_bg, 0.30)
    p["block"] = mix(theme.mute, theme.stage_bg, 0.09) if light else theme.stage_bg
    return p


_VAR = re.compile(r"var\(--([a-z0-9]+)\)")
FONT_STACK = "'Inter', 'Segoe UI Variable', 'Segoe UI'"


def _css(p: Dict[str, str]) -> str:
    return (f".ln{{stroke:{p['mute']};stroke-width:1.4;fill:none;stroke-linecap:round;stroke-linejoin:round}}"
            f".pn{{fill:{p['panel']}}}.ac{{fill:{p['accent']}}}.acs{{stroke:{p['accent']}}}.mu{{fill:{p['mute']}}}"
            f".tx{{fill:{p['text']}}}.txm{{fill:{p['mute']}}}")


# --- o tocador ----------------------------------------------------------------------------------------------------


@dataclass
class _PieceState:
    el: ET.Element
    x: float
    y: float
    dy: float = 0.0
    s: float = 1.0
    r: float = 0.0
    tf: bool = False


def _fmt(v: float) -> str:
    return f"{v:.3f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))


class ScenePlayer:
    """Uma cena pronta para desenhar: `render(painter, rect, t)` desenha o quadro do instante t (ms)."""

    def __init__(self, scene: Scene, theme):
        self.scene = scene
        self.dur = scene.dur
        self._theme = theme
        self._tracks = [list(tr) for tr in scene.tracks]
        self._last_t: Optional[float] = None
        self._renderer = QSvgRenderer()
        self._build(theme)

    # árvore do SVG com as cores do tema; pivôs no centro das peças que escalam/giram
    def _build(self, theme):
        p = palette(theme)
        body = _VAR.sub(lambda m: p.get(m.group(1), "#FF00FF"), self.scene.svg)
        defs = _VAR.sub(lambda m: p.get(m.group(1), "#FF00FF"), self.scene.defs)
        css = _css(p) + _VAR.sub(lambda m: p.get(m.group(1), "#FF00FF"), self.scene.extra_css)
        src = (f'<svg viewBox="0 0 {_fmt(STAGE_W)} {_fmt(STAGE_H)}" width="{_fmt(STAGE_W)}" height="{_fmt(STAGE_H)}" '
               f'font-family="{FONT_STACK}"><style>{css}</style>'
               f'<defs>{defs}</defs>{body}</svg>')
        self._root = ET.fromstring(src)
        self._by_key: Dict[str, List[ET.Element]] = {}
        for el in self._root.iter():
            k = el.get("data-k")
            if k:
                self._by_key.setdefault(k, []).append(el)
        self._center_pivots()
        self._last_t = None

    def set_theme(self, theme):
        self._theme = theme
        self._tracks = [list(tr) for tr in self.scene.tracks]
        self._build(theme)

    def pieces(self) -> set:
        return set(self._by_key)

    def _center_pivots(self):
        scaled = {tr[0] for tr in self._tracks if tr[1] == "s"}
        if not scaled:
            return
        inners = {}
        for k in scaled:
            els = self._by_key.get(k)
            if not els:
                continue
            g = els[0]
            inner = ET.Element("g", {"id": f"__pv_{k}"})
            for ch in list(g):
                g.remove(ch)
                inner.append(ch)
            g.append(inner)
            inners[k] = (g, inner)
        r = QSvgRenderer(QByteArray(self._serialize()))
        for k, (g, inner) in inners.items():
            b = r.boundsOnElement(f"__pv_{k}")
            cx, cy = b.x() + b.width() / 2, b.y() + b.height() / 2
            inner.set("transform", f"translate({_fmt(-cx)} {_fmt(-cy)})")
            g.set("data-x", _fmt(float(g.get("data-x", 0)) + cx))
            g.set("data-y", _fmt(float(g.get("data-y", 0)) + cy))
            # trilhas de x/y dessa peça passam a mirar o centro
            for tr in self._tracks:
                if tr[0] == k and tr[1] in ("x", "y"):
                    off = cx if tr[1] == "x" else cy
                    tr[2] = [(kk[0], kk[1] + off) + tuple(kk[2:]) for kk in tr[2]]

    def _serialize(self) -> bytes:
        data = ET.tostring(self._root, encoding="unicode")
        return data.replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1).encode("utf-8")

    def apply(self, t: float):
        """Põe a árvore no quadro do instante t."""
        states: Dict[int, _PieceState] = {}
        for tr in self._tracks:
            k, prop, keys = tr[0], tr[1], tr[2]
            default = tr[3] if len(tr) > 3 else None
            v = value_at(keys, t, default)
            for el in self._by_key.get(k, ()):
                if prop in ("x", "y", "s", "r", "y+"):
                    st = states.get(id(el))
                    if st is None:
                        st = states[id(el)] = _PieceState(el, float(el.get("data-x", 0) or 0),
                                                          float(el.get("data-y", 0) or 0))
                    if prop == "y+":
                        st.dy += v
                    else:
                        setattr(st, prop, v)
                    st.tf = True
                elif prop == "o":
                    el.set("opacity", f"{max(0.0, min(1.0, v)):.3f}")
                elif prop == "w":
                    el.set("width", f"{max(0.0, v):.2f}")
                elif prop == "h":
                    el.set("height", f"{max(0.0, v):.2f}")
                elif prop == "num":
                    el.text = str(int(round(v)))
                elif prop.startswith("attr:"):
                    el.set(prop[5:], f"{v:.2f}")
        for st in states.values():
            st.el.set("transform", f"translate({st.x:.2f} {st.y + st.dy:.2f}) rotate({st.r:.1f}) scale({st.s:.3f})")

    def svg_bytes(self, t: float) -> bytes:
        self.apply(t)
        return self._serialize()

    def render(self, painter: QPainter, rect: QRectF, t: float):
        t = max(0.0, min(self.dur, t))
        if t != self._last_t:
            self._renderer.load(QByteArray(self.svg_bytes(t)))
            self._last_t = t
        self._renderer.render(painter, rect)


def circumference(r: float) -> float:
    return round(2 * math.pi * r, 1)
