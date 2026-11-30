"""Custo de repintura do Music: a paleta converge (e a skin para de pedir quadros) e o disco do Vinil gira de um
raster em cache, sem redesenhar o SVG a cada quadro."""

import sys
import time
from unittest import mock

import pytest
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

from app.core.colorimetry import ThemePalette, get_default_palette, lerp_palette, palettes_are_close
from app.core.paths import get_vinyl_asset
from app.widgets.music.skins.vinyl_skin import DISC_SUPERSAMPLE, VinylMusicSkin

HZ = 144
DT = 1.0 / HZ


def _ensure_app():
    return QApplication.instance() or QApplication(sys.argv)


def _palette_from(base: ThemePalette, delta: int) -> ThemePalette:
    def shift(c: QColor, k: int) -> QColor:
        return QColor(max(0, min(255, c.red() + k)), max(0, min(255, c.green() - k)),
                      max(0, min(255, c.blue() + k)), c.alpha())
    return ThemePalette(*(shift(getattr(base, f), delta) for f in
                          ("stop0", "stop1", "stop2", "stop3", "glow", "bottom_shade")))


@pytest.mark.parametrize("delta", [3, 12, 28, 60])
def test_palette_lerp_converges_at_high_refresh_rate(delta):
    """Canais que sobem e que descem chegam ao alvo a 144 Hz (com truncamento, os que subiam travavam)."""
    _ensure_app()
    start = get_default_palette()
    target = _palette_from(start, delta)
    cur = start
    for frame in range(HZ * 3):
        if palettes_are_close(cur, target):
            break
        nxt = lerp_palette(cur, target, min(1.0, DT * 4.5))
        for f in ("stop0", "stop1", "stop2", "stop3", "glow", "bottom_shade"):
            a, b, n = getattr(cur, f), getattr(target, f), getattr(nxt, f)
            for ch in ("red", "green", "blue", "alpha"):
                lo, hi = sorted((getattr(a, ch)(), getattr(b, ch)()))
                assert lo <= getattr(n, ch)() <= hi   # nunca passa do alvo
        cur = nxt
    assert palettes_are_close(cur, target), f"paleta não convergiu em 3 s (delta {delta})"


def test_lerp_with_full_step_lands_on_target():
    a, b = QColor(10, 200, 30, 255), QColor(40, 100, 30, 90)
    from app.core.colorimetry import _lerp_color
    out = _lerp_color(a, b, 1.0)
    assert (out.red(), out.green(), out.blue(), out.alpha()) == (40, 100, 30, 90)
    same = _lerp_color(a, a, 0.3)
    assert same == a


def test_vinyl_stops_repainting_once_palette_settles():
    """Pausado, depois da transição de cor a skin não pede mais quadros (antes repintava em todo tick, para sempre)."""
    _ensure_app()
    skin = VinylMusicSkin(scale=0.5)
    skin.timer.stop()
    skin.is_playing = False
    skin.current_palette = get_default_palette()
    skin.target_palette = _palette_from(skin.current_palette, 20)
    calls = []
    with mock.patch.object(skin, "update", side_effect=lambda *a: calls.append(1)), \
            mock.patch.object(skin, "_idle_drift_tick", return_value=False):
        per_tick = []
        for _ in range(HZ * 3):
            skin.last_tick = time.perf_counter() - DT
            before = len(calls)
            skin._on_physics_tick()
            per_tick.append(len(calls) - before)
    assert sum(per_tick[:5]) == 5, "a transição de cor deve animar (não pular)"
    assert palettes_are_close(skin.current_palette, skin.target_palette)
    assert sum(per_tick[-HZ:]) == 0, "convergida a paleta, nenhum quadro a mais"
    skin.deleteLater()


class _CountingRenderer:
    """Embrulha o QSvgRenderer contando rasterizações (o cache da skin só usa `render`)."""

    def __init__(self, real: QSvgRenderer):
        self.real = real
        self.renders = 0

    def render(self, painter, rect):
        self.renders += 1
        self.real.render(painter, rect)


def test_vinyl_disc_spins_from_cached_raster():
    _ensure_app()
    skin = VinylMusicSkin(scale=0.5)
    skin.timer.stop()
    counting = _CountingRenderer(skin.svg_vinyl)
    skin.svg_vinyl = counting
    for angle in (0.0, 17.0, 93.5, 211.0, 359.0):
        skin.vinyl_angle = angle
        assert not skin.grab().isNull()
    assert counting.renders == 1, "o SVG do disco deve ser rasterizado uma vez, não a cada quadro"
    skin.deleteLater()


def test_rotated_disc_raster_matches_vector():
    """Girar o raster 2x do disco fica igual a girar o vetor (o que justificava redesenhar o SVG a cada quadro)."""
    _ensure_app()
    svg = QSvgRenderer(get_vinyl_asset("vinyl.svg"))
    side = 200
    px = int(side * DISC_SUPERSAMPLE)
    raster = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
    raster.fill(Qt.GlobalColor.transparent)
    p = QPainter(raster)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    svg.render(p, QRectF(0, 0, px, px))
    p.end()

    def frame(src):
        img = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(QColor(40, 44, 52))
        q = QPainter(img)
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        q.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        q.translate(side / 2, side / 2)
        q.rotate(37.0)
        r = QRectF(-side / 2, -side / 2, side, side)
        if src is None:
            svg.render(q, r)
        else:
            q.drawImage(r, src, QRectF(0, 0, src.width(), src.height()))
        q.end()
        return img

    vec, ras = frame(None), frame(raster)
    total = n = 0
    for y in range(0, side, 3):
        for x in range(0, side, 3):
            a, b = vec.pixelColor(x, y), ras.pixelColor(x, y)
            total += (abs(a.red() - b.red()) + abs(a.green() - b.green()) + abs(a.blue() - b.blue())) / 3
            n += 1
    assert total / n < 2.0
