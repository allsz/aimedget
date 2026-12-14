"""
Dados de caminho do SVG (`d="..."`) para `QPainterPath`, para desenhar ícones de traço com QPainter e animar cada
peça (raios, gotas, guarda-chuva) por conta própria. Aceita M L H V C S Q T A Z, absolutos e relativos.
"""

from __future__ import annotations

import math
import re
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QPainterPath

_TOKEN = re.compile(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_ARGS = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7, "Z": 0}


def _tokens(d: str) -> list:
    out = []
    for tok in _TOKEN.findall(d):
        out.append(tok if tok.isalpha() else float(tok))
    return out


def _arc_to(path: QPainterPath, x0: float, y0: float, rx: float, ry: float, phi: float, large: bool, sweep: bool,
            x: float, y: float):
    """Arco elíptico do SVG (parametrização por pontas) com rotação zero, em `arcTo` do Qt."""
    if rx == 0 or ry == 0 or (x0 == x and y0 == y):
        path.lineTo(x, y)
        return
    rx, ry = abs(rx), abs(ry)
    dx, dy = (x0 - x) / 2.0, (y0 - y) / 2.0
    lam = (dx * dx) / (rx * rx) + (dy * dy) / (ry * ry)
    if lam > 1.0:
        k = math.sqrt(lam)
        rx, ry = rx * k, ry * k
    num = rx * rx * ry * ry - rx * rx * dy * dy - ry * ry * dx * dx
    den = rx * rx * dy * dy + ry * ry * dx * dx
    co = math.sqrt(max(0.0, num / den)) if den else 0.0
    if large == sweep:
        co = -co
    cxp, cyp = co * rx * dy / ry, -co * ry * dx / rx
    cx, cy = cxp + (x0 + x) / 2.0, cyp + (y0 + y) / 2.0
    t1 = math.atan2((dy - cyp) / ry, (dx - cxp) / rx)
    t2 = math.atan2((-dy - cyp) / ry, (-dx - cxp) / rx)
    dt = t2 - t1
    if sweep and dt < 0:
        dt += 2 * math.pi
    elif not sweep and dt > 0:
        dt -= 2 * math.pi
    # O SVG mede ângulos com y para baixo; o Qt, com y para cima (positivo = anti-horário na tela)
    path.arcTo(QRectF(cx - rx, cy - ry, 2 * rx, 2 * ry), -math.degrees(t1), -math.degrees(dt))


@lru_cache(maxsize=256)
def svg_path(d: str) -> QPainterPath:
    tokens = _tokens(d)
    path = QPainterPath()
    i, cmd = 0, None
    x = y = sx = sy = 0.0
    last_ctrl = None   # (x, y, comando) para S/T
    while i < len(tokens):
        tok = tokens[i]
        if isinstance(tok, str):
            cmd = tok
            i += 1
            if cmd in "Zz":
                path.closeSubpath()
                x, y = sx, sy
                last_ctrl = None
                continue
        if cmd is None:
            break
        up = cmd.upper()
        rel = cmd.islower()
        n = _ARGS[up]
        args = tokens[i:i + n]
        if len(args) < n or any(isinstance(a, str) for a in args):
            break
        i += n
        ox, oy = (x, y) if rel else (0.0, 0.0)
        if up == "M":
            x, y = args[0] + ox, args[1] + oy
            path.moveTo(x, y)
            sx, sy = x, y
            cmd = "l" if rel else "L"   # pares seguintes são linhas
            last_ctrl = None
        elif up == "L":
            x, y = args[0] + ox, args[1] + oy
            path.lineTo(x, y)
            last_ctrl = None
        elif up == "H":
            x = args[0] + ox
            path.lineTo(x, y)
            last_ctrl = None
        elif up == "V":
            y = args[0] + oy
            path.lineTo(x, y)
            last_ctrl = None
        elif up == "C":
            c1 = QPointF(args[0] + ox, args[1] + oy)
            c2 = QPointF(args[2] + ox, args[3] + oy)
            x, y = args[4] + ox, args[5] + oy
            path.cubicTo(c1, c2, QPointF(x, y))
            last_ctrl = (c2.x(), c2.y(), "C")
        elif up == "S":
            c1 = QPointF(2 * x - last_ctrl[0], 2 * y - last_ctrl[1]) if last_ctrl and last_ctrl[2] == "C" else QPointF(x, y)
            c2 = QPointF(args[0] + ox, args[1] + oy)
            x, y = args[2] + ox, args[3] + oy
            path.cubicTo(c1, c2, QPointF(x, y))
            last_ctrl = (c2.x(), c2.y(), "C")
        elif up == "Q":
            c = QPointF(args[0] + ox, args[1] + oy)
            x, y = args[2] + ox, args[3] + oy
            path.quadTo(c, QPointF(x, y))
            last_ctrl = (c.x(), c.y(), "Q")
        elif up == "T":
            c = QPointF(2 * x - last_ctrl[0], 2 * y - last_ctrl[1]) if last_ctrl and last_ctrl[2] == "Q" else QPointF(x, y)
            x, y = args[0] + ox, args[1] + oy
            path.quadTo(c, QPointF(x, y))
            last_ctrl = (c.x(), c.y(), "Q")
        elif up == "A":
            nx, ny = args[5] + ox, args[6] + oy
            _arc_to(path, x, y, args[0], args[1], args[2], bool(args[3]), bool(args[4]), nx, ny)
            x, y = nx, ny
            last_ctrl = None
    return path
