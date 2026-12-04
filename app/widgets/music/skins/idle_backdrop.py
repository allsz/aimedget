"""
Fundo ocioso (sem mídia / sem capa) "Dot-Matrix Dual Aura" para as skins
Vinyl, Full Cover e Ripple do Music Widget.

Reage ao tema do app (Sistema, Claro, Escuro e OLED / True Dark) e à cor de
destaque via `live_hub_theme()`. Usa QPixmaps pré-renderizados em cache por
tema/acento para que a órbita lenta (~18 s a 20 FPS) custe quase zero CPU.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPixmap, QRadialGradient

from app.core.nothing_theme import live_hub_theme
from app.hub.theme import HubTheme
from app.widgets.music.skins.orb_magnet import PULL, SHRINK

# Parâmetros escolhidos no Music Idle Background Lab ("11 - Dot-Matrix Dual Aura")
ACCENT_TINT = 0.14
SOFTNESS = 0.60
BORDER_VISIBILITY = 0.36
ORBIT_SECONDS = 18.0
IDLE_DRIFT_FPS = 20
IDLE_DRIFT_INTERVAL = 1.0 / IDLE_DRIFT_FPS

_ORB_TEX_PX = 192
_DOT_TILE_PX = 24

# Ajustes refinados para Dark e OLED (Claro mantém os valores originais intactos)
_DARK_ORB_SIZE_RATIO = (220.0 * 0.9 * 2.0) / 860.0   # 220px no lab -> ~442px no canvas 960
_DARK_WARM_OPACITY = 0.24
_DARK_COOL_OPACITY = 0.22
_DARK_SOFTNESS = 0.50
_DARK_DOT_OPACITY = 0.10
_DARK_DOT_TILE_PX = 22
_DARK_BORDER_VISIBILITY = 0.30


@dataclass(frozen=True)
class IdleBackdropPalette:
    """Tokens derivados do HubTheme para o estado ocioso das skins de música."""
    is_dark: bool
    is_oled: bool
    base: QColor
    border: QColor
    text: QColor
    mute: QColor
    accent: QColor
    ink: QColor
    track_bg: QColor
    track_fill: QColor
    hover_bg: QColor
    dot_color: QColor
    ring_border: QColor
    ring_shade: QColor


def _qcolor(hex_str: str, alpha: int = 255) -> QColor:
    c = QColor(hex_str)
    c.setAlpha(max(0, min(255, alpha)))
    return c


@lru_cache(maxsize=16)
def idle_backdrop_palette(hub: HubTheme) -> IdleBackdropPalette:
    """Deriva os tokens do estado ocioso a partir de um HubTheme congelado."""
    is_dark = hub.is_dark
    is_oled = hub.mode in ("true_dark", "autumn_oled")
    base = _qcolor(hub.widget_bg)
    if is_dark:
        border_alpha = round((0.20 + 0.80 * _DARK_BORDER_VISIBILITY) * 255)
    else:
        border_alpha = round((0.35 + 0.65 * BORDER_VISIBILITY) * 255)
    border = _qcolor(hub.line, border_alpha)

    if is_dark:
        track_bg = QColor(255, 255, 255, 62)
        track_fill = QColor("#FFFFFF")
        hover_bg = QColor(255, 255, 255, 28)
        dot_color = QColor(255, 255, 255, round(_DARK_DOT_OPACITY * 255))
        ring_border = QColor(255, 255, 255, 255)
        ring_shade = QColor(0, 0, 0, 255)
    else:
        track_bg = QColor(31, 30, 29, 44)
        track_fill = _qcolor(hub.text)
        hover_bg = QColor(31, 30, 29, 22)
        dot_color = QColor(0, 0, 0, 20)
        ring_border = QColor(31, 30, 29, 255)
        ring_shade = QColor(31, 30, 29, 255)

    return IdleBackdropPalette(
        is_dark=is_dark,
        is_oled=is_oled,
        base=base,
        border=border,
        text=_qcolor(hub.text),
        mute=_qcolor(hub.mute),
        accent=_qcolor(hub.accent),
        ink=_qcolor(hub.ink),
        track_bg=track_bg,
        track_fill=track_fill,
        hover_bg=hover_bg,
        dot_color=dot_color,
        ring_border=ring_border,
        ring_shade=ring_shade,
    )


_preview_hub: HubTheme | None = None   # tema do Hub enquanto uma miniatura é desenhada (ver `still_preview`)


@contextmanager
def still_preview(hub: HubTheme):
    """Miniatura do Hub: o fundo ocioso segue `hub` (o tema do cartão) e fica sem os orbes, que são animados."""
    global _preview_hub
    saved, _preview_hub = _preview_hub, hub
    try:
        yield
    finally:
        _preview_hub = saved


def current_idle_hub() -> HubTheme:
    """HubTheme ativo (respeita Sistema / Claro / Escuro / OLED e cor de destaque)."""
    return _preview_hub or live_hub_theme()


def _make_orb_pixmap(center_color: QColor, softness: float = SOFTNESS) -> QPixmap:
    pm = QPixmap(_ORB_TEX_PX, _ORB_TEX_PX)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    r = _ORB_TEX_PX / 2.0
    grad = QRadialGradient(QPointF(r, r), r)
    grad.setColorAt(0.0, center_color)
    falloff = 0.35 + softness * 0.50
    mid = QColor(center_color)
    mid.setAlpha(round(center_color.alpha() * 0.28))
    grad.setColorAt(falloff, mid)
    fade = QColor(center_color)
    fade.setAlpha(0)
    grad.setColorAt(1.0, fade)
    p.fillRect(0, 0, _ORB_TEX_PX, _ORB_TEX_PX, grad)
    p.end()
    return pm


def _make_dot_tile(dot_color: QColor, tile_px: int = _DOT_TILE_PX) -> QPixmap:
    pm = QPixmap(tile_px, tile_px)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(dot_color)
    p.drawEllipse(QPointF(tile_px / 2.0, tile_px / 2.0), 1.35, 1.35)
    p.end()
    return pm


# Cache de texturas por (mode, accent_hex) para evitar alocar QPixmap por quadro
_texture_cache: dict[tuple[str, str, int], tuple[QPixmap, QPixmap, QPixmap]] = {}


def invalidate_idle_backdrop_cache() -> None:
    """Limpa o cache de texturas de fundo ocioso (usado em troca de tema/testes)."""
    _texture_cache.clear()


def _get_textures(hub: HubTheme, pal: IdleBackdropPalette, boost: int = 1) -> tuple[QPixmap, QPixmap, QPixmap]:
    """`boost=2`: orbes com o dobro da opacidade, para brilhar sob o mouse com um desenho só (ver `orb_magnet`)."""
    key = (hub.mode, hub.accent, boost)
    cached = _texture_cache.get(key)
    if cached is not None:
        return cached

    if pal.is_dark:
        warm_col = QColor(pal.accent)
        warm_col.setAlpha(round(_DARK_WARM_OPACITY * boost * 255))
        cool_col = QColor(110, 155, 235, round(_DARK_COOL_OPACITY * boost * 255))
        textures = (
            _make_orb_pixmap(warm_col, _DARK_SOFTNESS),
            _make_orb_pixmap(cool_col, _DARK_SOFTNESS),
            _make_dot_tile(pal.dot_color, _DARK_DOT_TILE_PX),
        )
    else:
        warm_alpha = min(0.45, ACCENT_TINT * 1.45 + 0.04)
        warm_col = QColor(pal.accent)
        warm_col.setAlpha(round(warm_alpha * boost * 255))
        cool_col = QColor(68, 96, 168, round((0.20 + ACCENT_TINT * 0.55) * boost * 255))
        textures = (
            _make_orb_pixmap(warm_col, 0.72),
            _make_orb_pixmap(cool_col, 0.72),
            _make_dot_tile(pal.dot_color, _DOT_TILE_PX),
        )
    if len(_texture_cache) >= 12:
        _texture_cache.clear()
    _texture_cache[key] = textures
    return textures


def render_idle_dot_dual_aura(
    painter: QPainter,
    card_rect: QRectF,
    phase_sec: float = 0.0,
    hub: HubTheme | None = None,
    animate: bool = True,
    magnet: tuple[float, float, float] | None = None,
    only: str | None = None,
) -> IdleBackdropPalette:
    """
    Desenha o fundo ocioso "Dot-Matrix Dual Aura" dentro de `card_rect` (já recortado).

    Camadas:
    1. Base neutra do `HubTheme` (`#FFFFFF` Light, `#202020` Dark, `#101012` OLED).
    2. Lavagem suave fixa nos cantos (quente no topo-direito, fria na base-esquerda).
    3. Dois orbes pré-renderizados (`QPixmap`) orbitando lentamente (18 s) quando `animate=True`.
    4. Grade sutil de micro-pontos (`QBrush` em ladrilho) sobre toda a superfície.

    `magnet` = (x, y, força 0-1) puxa os orbes para o mouse (ver `orb_magnet`).
    `only` desenha uma camada só: "back" (1 e 2), "orbs" (3) ou "front" (4); ver `idle_cache`.
    """
    resolved = hub or current_idle_hub()
    pal = idle_backdrop_palette(resolved)
    w, h = card_rect.width(), card_rect.height()
    x0, y0 = card_rect.x(), card_rect.y()

    # 1. Superfície base do app
    if only in (None, "back"):
        painter.fillRect(card_rect, pal.base)

    # 2. Lavagem atmosférica nos cantos (apenas Claro; Dark/OLED usam corner_wash = 0)
    if not pal.is_dark and only in (None, "back"):
        spread_r = max(w, h) * (0.38 + SOFTNESS * 0.32)

        warm_wash = QColor(pal.accent)
        warm_wash.setAlpha(round(ACCENT_TINT * 1.10 * 255))
        g_warm = QRadialGradient(QPointF(x0 + w * 0.82, y0 + h * 0.20), spread_r)
        g_warm.setColorAt(0.0, warm_wash)
        warm_clear = QColor(warm_wash)
        warm_clear.setAlpha(0)
        g_warm.setColorAt(1.0, warm_clear)
        painter.fillRect(card_rect, g_warm)

        cool_wash = QColor(68, 96, 168, round((0.18 + ACCENT_TINT * 0.45) * 255))
        g_cool = QRadialGradient(QPointF(x0 + w * 0.15, y0 + h * 0.88), spread_r)
        g_cool.setColorAt(0.0, cool_wash)
        cool_clear = QColor(cool_wash)
        cool_clear.setAlpha(0)
        g_cool.setColorAt(1.0, cool_clear)
        painter.fillRect(card_rect, g_cool)

    # 3. Orbes pré-renderizados com deriva orbital suave (Screen blend em Dark/OLED)
    warm_pm, cool_pm, dot_tile = _get_textures(resolved, pal, 2 if magnet else 1)
    if _preview_hub is None and only in (None, "orbs"):   # miniatura do Hub: sem orbes
        if pal.is_dark:
            orb_size = w * _DARK_ORB_SIZE_RATIO
            cool_size = orb_size
        else:
            orb_size = (140.0 + SOFTNESS * 110.0) * (w / 410.0)
            cool_size = orb_size * 0.95
        t = (phase_sec * (2.0 * math.pi / ORBIT_SECONDS)) if animate else 0.0

        painter.save()
        if pal.is_dark:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)

        mx, my, m = magnet or (0.0, 0.0, 0.0)
        if m > 0.0:
            painter.setOpacity(painter.opacity() * (1.0 + m) * 0.5)   # texturas em dobro: de 1x a 2x de brilho
        for pm, size, ox, oy in (
            (warm_pm, orb_size, math.cos(t) * 0.33, math.sin(t * 1.3) * 0.34),
            (cool_pm, cool_size, math.cos(t + math.pi) * 0.34, math.sin((t + math.pi) * 0.9) * 0.33),
        ):
            cx, cy = x0 + w * (0.50 + ox), y0 + h * (0.50 + oy)
            cx += (mx - cx) * PULL * m
            cy += (my - cy) * PULL * m
            size *= 1.0 - SHRINK * m
            painter.drawPixmap(
                QRectF(cx - size * 0.5, cy - size * 0.5, size, size), pm, QRectF(0, 0, pm.width(), pm.height())
            )
        painter.restore()

    # 4. Grade tátil de micro-pontos
    if only in (None, "front"):
        painter.save()
        if not pal.is_dark:
            painter.setOpacity(painter.opacity() * 0.78)
        painter.fillRect(card_rect, QBrush(dot_tile))
        painter.restore()

    return pal


def render_idle_card_border(
    painter: QPainter,
    card_rect: QRectF,
    radius: float,
    hub: HubTheme | None = None,
) -> None:
    """Desenha a borda fina do cartão ocioso usando `HubTheme.line`."""
    pal = idle_backdrop_palette(hub or current_idle_hub())
    painter.setPen(QPen(pal.border, 2.0))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(card_rect.adjusted(1.0, 1.0, -1.0, -1.0), radius - 1.0, radius - 1.0)


def draw_idle_vinyl_label(
    painter: QPainter,
    cover_rect: QRectF,
    hub: HubTheme | None = None,
) -> None:
    """Selo do disco de vinil quando não há capa: usa a cor de destaque do app (sem azul fixo)."""
    pal = idle_backdrop_palette(hub or current_idle_hub())
    center = cover_rect.center()
    r = cover_rect.width() / 2.0

    grad = QRadialGradient(QPointF(center.x() - r * 0.25, center.y() - r * 0.25), r * 1.15)
    grad.setColorAt(0.0, pal.accent.lighter(118))
    grad.setColorAt(0.65, pal.accent)
    grad.setColorAt(1.0, pal.accent.darker(135))

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(grad)
    painter.drawEllipse(cover_rect)

    # Anel sutil interno + furo do pino
    painter.setPen(QPen(QColor(255, 255, 255, 48), 2.0))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawEllipse(center, r * 0.62, r * 0.62)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(pal.base)
    painter.drawEllipse(center, r * 0.14, r * 0.14)
