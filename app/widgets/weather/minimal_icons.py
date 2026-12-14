"""
Ícones de traço da skin Mínima do Clima (caixa de 24, traço 1,6, pontas redondas), cada um com a sua vida pequena
(mockups/minimal-skins.html e, para a chuva, mockups/umbrella-rain-icon.html, estilo 03 "Gotas"):

- sol: os raios giram (24 s por volta);
- nuvem: deriva 1,2 px e volta (4 s);
- chuva: guarda-chuva balançando ±3° em volta de (12, 15) (3 s) e três gotas de contorno caindo na cúpula, cortadas
  por ela (1,25 s, curva cubic-bezier(.5,0,.9,.6), defasadas 0,42 do ciclo);
- neve: três flocos descem e somem (1,8 s);
- tempestade: o raio pisca (3,2 s);
- noite: lua parada.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen

from app.ui_components.svg_path import svg_path
from app.widgets.weather import motion as mo

BOX = 24.0
STROKE = 1.6

SUN, NIGHT, CLOUD, RAIN, SNOW, STORM = "sun", "night", "cloud", "rain", "snow", "storm"

# Ícone grande do cenário (conditions.Scene.icon) -> ícone mínimo
KIND_OF = {
    "sun": SUN, "moon": NIGHT, "partly": CLOUD, "partly_night": CLOUD, "cloud": CLOUD, "fog": CLOUD,
    "rain": RAIN, "bolt": STORM, "snow": SNOW,
}

SUN_RAYS = ("M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2"
            "M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41")
CLOUD_PATH = "M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z"
SNOW_CLOUD = "M4 14.9A7 7 0 1 1 15.71 8h1.79a4.5 4.5 0 0 1 2.5 8.24"
STORM_CLOUD = "M6 16.33A7 7 0 1 1 15.71 8h1.79a4.5 4.5 0 0 1 .5 8.97"
BOLT = "m13 12-3 5h4l-3 5"
MOON = "M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"
UMBRELLA = ("M20 15a8 8 0 0 0-16 0Z", "M12 15v4.6a1.7 1.7 0 0 0 3.4 0", "M12 5.6v1.4")
RAIN_CLIP = "M-4 -6H28V15H20A8 8 0 0 0 4 15H-4Z"   # tudo acima da cúpula: a gota some ao tocar nela
DROP_X = (7.6, 12.0, 16.4)
SNOW_DOTS = ((8.0, 17.0), (12.0, 19.0), (16.0, 17.0))

SUN_TURN = 24.0
CLOUD_DRIFT = (4.0, 1.2)
SWAY = (3.0, 3.0)            # período (s), amplitude (graus)
DROP_CYCLE = 1.25
DROP_STAGGER = 0.42
DROP_EASE = mo.cubic_bezier(0.5, 0.0, 0.9, 0.6)
SNOW_CYCLE = 1.8
FLASH_CYCLE = 3.2
STILL_T = 0.55               # sem animações do Windows: o instante parado (gotas e flocos à vista)


def drop_path(x: float, y: float) -> str:
    return f"M{x} {y}c-.75 1-1.3 1.75-1.3 2.35a1.3 1.3 0 0 0 2.6 0c0-.6-.55-1.35-1.3-2.35Z"


def kind_for(icon_key: str) -> str:
    return KIND_OF.get(icon_key, CLOUD)


def icon_speed(kind: str) -> float:
    """Pico de velocidade (unidades da caixa de 24 por segundo) do que anda no ícone; `inf` = pisca (raio)."""
    if kind == SUN:
        return 2.0 * math.pi * 10.0 / SUN_TURN
    if kind == CLOUD:
        return CLOUD_DRIFT[1] * math.pi / CLOUD_DRIFT[0]
    if kind == RAIN:
        return 10.5 / DROP_CYCLE * 1.8
    if kind == SNOW:
        return 4.0 / SNOW_CYCLE * 1.6
    if kind == STORM:
        return math.inf
    return 0.0


def _ping_pong(t: float, period: float) -> float:
    """0 -> 1 -> 0 por período, com ease-in-out em cada metade (keyframes 0%, 50%, 100% do CSS)."""
    ph = (t % period) / period
    return mo.EASE_IN_OUT(ph * 2.0) if ph < 0.5 else mo.EASE_IN_OUT((1.0 - ph) * 2.0)


def _flash(t: float) -> float:
    """Opacidade do raio: 0/70/100% = 1, 75% = .25, 80% = 1, 84% = .4 (linear)."""
    ph = (t % FLASH_CYCLE) / FLASH_CYCLE
    keys = ((0.0, 1.0), (0.70, 1.0), (0.75, 0.25), (0.80, 1.0), (0.84, 0.4), (1.0, 1.0))
    for (a, va), (b, vb) in zip(keys, keys[1:]):
        if ph <= b:
            return va + (vb - va) * ((ph - a) / (b - a) if b > a else 1.0)
    return 1.0


def paint_minimal_icon(p: QPainter, kind: str, rect: QRectF, color: QColor, t: float, animated: bool,
                       opacity: float = 1.0):
    """Desenha o ícone `kind` na caixa `rect` (quadrada), no instante `t` (s)."""
    if opacity <= 0.003:
        return
    if not animated:
        t = STILL_T
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(rect.topLeft())
    k = rect.width() / BOX
    p.scale(k, k)
    pen = QPen(color, STROKE)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setOpacity(p.opacity() * opacity)
    if kind == SUN:
        p.drawEllipse(QPointF(12.0, 12.0), 4.0, 4.0)
        p.save()
        p.translate(12.0, 12.0)
        p.rotate(360.0 * (t % SUN_TURN) / SUN_TURN)
        p.translate(-12.0, -12.0)
        p.drawPath(svg_path(SUN_RAYS))
        p.restore()
    elif kind == NIGHT:
        p.drawPath(svg_path(MOON))
    elif kind == CLOUD:
        p.save()
        p.translate(CLOUD_DRIFT[1] * _ping_pong(t, CLOUD_DRIFT[0]), 0.0)
        p.drawPath(svg_path(CLOUD_PATH))
        p.restore()
    elif kind == SNOW:
        p.drawPath(svg_path(SNOW_CLOUD))
        base = p.opacity()
        for i, (x, y) in enumerate(SNOW_DOTS):
            ph = ((t - i * 0.6) % SNOW_CYCLE) / SNOW_CYCLE
            dy = -1.0 + 4.0 * mo.EASE_IN_OUT(ph)
            a = mo.EASE_IN_OUT(ph / 0.4) if ph < 0.4 else 1.0 - mo.EASE_IN_OUT((ph - 0.4) / 0.6)
            p.setOpacity(base * a)
            p.drawPoint(QPointF(x, y + dy))
        p.setOpacity(base)
    elif kind == STORM:
        p.drawPath(svg_path(STORM_CLOUD))
        base = p.opacity()
        p.setOpacity(base * _flash(t))
        p.drawPath(svg_path(BOLT))
        p.setOpacity(base)
    else:
        _paint_umbrella(p, t)
    p.restore()


def _paint_umbrella(p: QPainter, t: float):
    # Gotas: não balançam com o guarda-chuva; somem ao tocar na cúpula (recorte)
    p.save()
    p.setClipPath(svg_path(RAIN_CLIP), Qt.ClipOperation.IntersectClip)
    base = p.opacity()
    for i, x in enumerate(DROP_X):
        ph = ((t / DROP_CYCLE) + i * DROP_STAGGER) % 1.0
        dy = -3.0 + 10.5 * DROP_EASE(ph)
        a = DROP_EASE(ph / 0.25) if ph < 0.25 else 1.0
        p.setOpacity(base * a)
        path = svg_path(drop_path(x, -0.5))
        p.drawPath(path.translated(0.0, dy))
    p.setOpacity(base)
    p.restore()
    # Guarda-chuva balançando em volta do pé da cúpula
    period, amp = SWAY
    ph = (t % period) / period
    angle = -amp + 2.0 * amp * (mo.EASE_IN_OUT(ph * 2.0) if ph < 0.5 else mo.EASE_IN_OUT((1.0 - ph) * 2.0))
    p.save()
    p.translate(12.0, 15.0)
    p.rotate(angle)
    p.translate(-12.0, -15.0)
    for d in UMBRELLA:
        p.drawPath(svg_path(d))
    p.restore()
