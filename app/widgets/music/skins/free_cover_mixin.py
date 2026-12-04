"""
Peças comuns de Ecos e Capa Completa no formato livre (free_layout.cover_layout): áreas de clique, título/artista, logo
e a fileira de baixo (anterior, barra, próxima, aleatório, repetir), todas no lugar animado da faixa atual.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen

from app.core.motion_curves import clamp, lerp
from app.core.typography import get_ui_font, set_text_opacity
from app.core.widget_animator import animations_enabled
from app.widgets.music.skins.free_layout import Layout, Placed, cover_layout
from app.widgets.music.skins.idle_backdrop import current_idle_hub, idle_backdrop_palette


class FreeCoverMixin:
    LAYOUT_SKIN = ""                      # "ripple" | "fullcover"
    FREE_SHAPE = True
    TITLE_WEIGHT = QFont.Weight.Bold
    TITLE_SPACING = 99.0
    TITLE_BOX_H = 46.0
    ARTIST_WEIGHT = QFont.Weight.DemiBold
    ARTIST_SPACING = 106.0
    ARTIST_BOX_H = 30.0
    ARTIST_ALPHA = 200
    BAR_TRACK_ALPHA = 76
    BAR_FILL = QColor("#FFFFFF")
    BAR_FILL_LIGHT = QColor("#1F1E1D")
    BAR_RADIUS = 1.6
    TICK = (3.2, 15.0, 4.6, 20.0)         # (largura, altura) parado e com hover/arraste
    BAR_HOVER_DURATION_S = 0.250           # Windows Fluent Crisp (250ms)
    BAR_HOVER_THICK_MULT = 3.0             # 2.0px -> 6.0px na escala padrão (3x a espessura em repouso)
    BAR_HOVER_TRACK_BOOST = 0.15

    # --- Animação da barra no hover ---

    def _bar_hover_wanted(self) -> float:
        return 1.0 if (getattr(self, "hovered_btn", None) == "bar" or getattr(self, "pressed_btn", None) == "bar") else 0.0

    def _bar_hover_tick(self, now: float) -> bool:
        """Avança a transição de espessura da barra (Windows Fluent Crisp, 250 ms)."""
        want = self._bar_hover_wanted()
        p = float(getattr(self, "_bar_hover_p", 0.0))
        target = float(getattr(self, "_bar_hover_target", 0.0))
        active = bool(getattr(self, "_bar_hover_active", False))

        if not animations_enabled() or not self.isVisible():
            self._bar_hover_p = want
            self._bar_hover_from = want
            self._bar_hover_target = want
            self._bar_hover_active = False
            return p != want

        if want != target:
            self._bar_hover_from = p
            self._bar_hover_target = want
            self._bar_hover_t0 = now
            self._bar_hover_active = True
            return True

        if not active:
            return False

        raw_t = clamp((now - float(getattr(self, "_bar_hover_t0", now))) / self.BAR_HOVER_DURATION_S)
        # 08 · Windows Fluent Crisp: entrada rápida (1 - (1 - t)^4.5), retorno suave (1 - (1 - t)^3.2)
        eased = 1.0 - (1.0 - raw_t) ** (4.5 if target > 0.5 else 3.2)
        self._bar_hover_p = lerp(float(getattr(self, "_bar_hover_from", 0.0)), target, eased)
        if raw_t >= 1.0:
            self._bar_hover_p = target
            self._bar_hover_active = False
        return True

    def _bar_hover_value(self) -> float:
        """Progresso visual atual (0.0 em repouso, 1.0 no hover), mantendo resposta instantânea sem animações."""
        want = self._bar_hover_wanted()
        if not animations_enabled() or not self.isVisible():
            self._bar_hover_p = want
            self._bar_hover_target = want
            self._bar_hover_active = False
            return want
        return float(getattr(self, "_bar_hover_p", want if not hasattr(self, "_bar_hover_target") else 0.0))

    # --- Layout ---

    def _layout(self) -> Layout:
        grip = self.get_resize_grip_rect().width() / max(float(self.scale), 0.01)   # a alça em unidades do desenho
        return cover_layout(float(self.canvas_w), float(self.canvas_h), self.LAYOUT_SKIN,
                            shuffle=self.can_shuffle, repeat=self.can_repeat, grip=grip)

    def _begin_layout_frame(self) -> Layout:
        """Uma vez por pintura: as peças andam para a faixa do formato atual (com animações, deslizando)."""
        lay = self._layout()
        self._layout_motion.frame(lay, animations_enabled() and self.isVisible())
        self._cur_layout = lay
        return lay

    def _pl(self, key: str) -> Placed:
        return self._layout_motion.place(key)

    def _update_hitboxes(self):
        lay = self._layout()
        s = self.scale

        def icon(key: str) -> QRectF:
            b = lay[key]
            return QRectF((b.x - 28) * s, (b.y - 28) * s, 56 * s, 56 * s) if b.show else QRectF()

        play = lay["play"]
        self.rect_main = QRectF((play.x - play.w) * s, (play.y - play.w) * s, 2 * play.w * s, 2 * play.w * s)
        self.rect_prev = icon("prev")
        self.rect_next = icon("next")
        self.rect_shuffle = icon("shuffle")
        self.rect_repeat = icon("repeat")
        bar = lay["bar"]
        self.rect_bar_hit = QRectF((bar.x - 4) * s, (bar.y - 24) * s, (bar.w + 8) * s, 48 * s)
        self._bar_span = (bar.x, bar.w)

    def _seek_to_x(self, x_widget: float):
        x0, w = getattr(self, "_bar_span", (136.0, 478.0))
        ratio = max(0.0, min(1.0, (x_widget / self.scale - x0) / w))
        self.current_time = ratio * self.duration

    # --- Pintura ---

    def _paint_logo(self, painter: QPainter, idle_pal):
        r = self._pl("logo")
        if not r.visible or not self._draws("front"):
            return
        _p, text_alpha, text_dy, show_cover, use_dark_ink = self._idle_wave_state()
        if text_alpha <= 0.004:
            return
        painter.save()
        painter.setOpacity(painter.opacity() * r.a * text_alpha)
        painter.translate(0.0, text_dy * 0.4)
        rect = QRectF(r.x, r.y, 44.0, 44.0)
        prov = self.provider
        if show_cover and prov == "generic" and getattr(self, "_idle_trans_active", False):
            prov = getattr(self, "_idle_exit_provider", "generic")
        if show_cover and prov in self.provider_renderers:
            self.provider_renderers[prov].render(painter, rect)
        else:
            wave_col = QColor(idle_pal.text) if (use_dark_ink and idle_pal is not None) else QColor(255, 255, 255, 245)
            self.soundwave.render(painter, rect, wave_col)
        painter.restore()

    def _draw_text_line(self, painter: QPainter, key: str, text: str, alpha: float, dy: float, weight, spacing: float,
                        box_h: float, color: QColor, upper: bool):
        r = self._pl(key)
        target = self._cur_layout[key]
        if not r.visible or alpha <= 0.004 or not self._draws(key):
            return
        font = get_ui_font(int(round(target.h)), weight)
        font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, spacing)
        f = r.h / target.h if target.h > 0 else 1.0   # entre faixas o texto cresce/encolhe junto com a peça
        painter.save()
        set_text_opacity(painter, alpha * r.a)
        painter.setFont(font)
        painter.setPen(color)
        painter.translate(r.x, r.y + dy)
        if abs(f - 1.0) > 0.002:
            painter.scale(f, f)
        width = max(10.0, r.w / f)
        elided = QFontMetrics(font).elidedText(text.upper() if upper else text, Qt.TextElideMode.ElideRight, int(width))
        painter.drawText(QRectF(0.0, -box_h / 2.0, width, box_h), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         elided)
        painter.restore()

    def _draw_title_line(self, painter: QPainter, text: str, alpha: float, dy: float):
        col = idle_backdrop_palette(current_idle_hub()).text if self._idle_light_mode() else QColor("#FFFFFF")
        self._draw_text_line(painter, "title", text, alpha, dy, self.TITLE_WEIGHT, self.TITLE_SPACING,
                             self.TITLE_BOX_H, col, upper=False)

    def _draw_artist_line(self, painter: QPainter, text: str, alpha: float, dy: float):
        col = (idle_backdrop_palette(current_idle_hub()).mute if self._idle_light_mode()
               else QColor(255, 255, 255, self.ARTIST_ALPHA))
        self._draw_text_line(painter, "artist", text, alpha, dy, self.ARTIST_WEIGHT, self.ARTIST_SPACING,
                             self.ARTIST_BOX_H, col, upper=True)

    def _play_center(self) -> tuple[QPointF, float]:
        """Centro e raio (no desenho) do botão redondo de play, no lugar animado."""
        r = self._pl("play")
        return QPointF(r.x, r.y), r.w

    def _draw_bottom_controls(self, painter: QPainter):
        _p, text_alpha, _tdy, _sc, light_idle = self._idle_wave_state()
        painter.save()
        if getattr(self, "_idle_trans_active", False):
            painter.setOpacity(painter.opacity() * (0.35 + 0.65 * text_alpha))
        prev, nxt, bar = self._pl("prev"), self._pl("next"), self._pl("bar")
        if self._draws("bar"):
            self._draw_bar(painter, bar, light_idle)
        if not self._draws("front"):
            painter.restore()
            return
        self._draw_skip_icon(painter, QPointF(prev.x, prev.y), is_next=False, hovered=(self.hovered_btn == "prev"))

        self._draw_skip_icon(painter, QPointF(nxt.x, nxt.y), is_next=True, hovered=(self.hovered_btn == "next"))
        for key, draw in (("shuffle", lambda c: self._draw_shuffle_icon(
                painter, c, hovered=(self.hovered_btn == "shuffle"), active=self.is_shuffle)),
                ("repeat", lambda c: self._draw_repeat_icon(
                painter, c, hovered=(self.hovered_btn == "repeat"), mode=self.repeat_mode))):
            r = self._pl(key)
            if not r.visible:
                continue
            painter.save()
            painter.setOpacity(painter.opacity() * r.a)
            draw(QPointF(r.x, r.y))
            painter.restore()
        painter.restore()

        self.paint_resize_grip(painter)

    def _draw_bar(self, painter: QPainter, bar: Placed, light_idle: bool):
        progress = self._shown_progress(self._live_progress())
        hover_p = self._bar_hover_value()
        bh_rest = self._cur_layout["bar"].h
        bh = bh_rest * (1.0 + (self.BAR_HOVER_THICK_MULT - 1.0) * hover_p)
        bar_r = lerp(self.BAR_RADIUS, bh / 2.0, hover_p)
        cy = bar.y
        if light_idle:
            track_alpha = min(255, 44 + int(round(40 * hover_p)))
            track_bg = QColor(31, 30, 29, track_alpha)
        else:
            track_alpha = min(255, self.BAR_TRACK_ALPHA + int(round(255 * self.BAR_HOVER_TRACK_BOOST * hover_p)))
            track_bg = QColor(255, 255, 255, track_alpha)
        track_fill = QColor(self.BAR_FILL_LIGHT) if light_idle else QColor(self.BAR_FILL)
        tick_col = QColor("#1F1E1D") if light_idle else QColor("#FFFFFF")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_bg)
        painter.drawRoundedRect(QRectF(bar.x, cy - bh / 2.0, bar.w, bh), bar_r, bar_r)
        fill_w = bar.w * progress
        painter.setBrush(track_fill)
        if fill_w > 0:
            painter.drawRoundedRect(QRectF(bar.x, cy - bh / 2.0, fill_w, bh), bar_r, bar_r)
        tick_x = bar.x + fill_w
        tw = lerp(self.TICK[0], self.TICK[2], hover_p)
        th = lerp(self.TICK[1], self.TICK[3], hover_p)
        painter.setBrush(tick_col)
        painter.drawRoundedRect(QRectF(tick_x - tw / 2.0, cy - th / 2.0, tw, th), tw / 2.0, tw / 2.0)

    def _draw_skip_icon(self, painter: QPainter, center: QPointF, is_next: bool, hovered: bool):
        painter.save()
        light_idle = self._idle_light_mode()
        if hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(31, 30, 29, 22) if light_idle else QColor(255, 255, 255, 28))
            painter.drawEllipse(center, 24.0, 24.0)
        fg_col = QColor(31, 30, 29, 240 if hovered else 195) if light_idle else QColor(255, 255, 255, 245 if hovered else 215)
        painter.setPen(QPen(fg_col, 2.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        cx, cy = center.x(), center.y()
        tri = QPainterPath()
        if not is_next:
            painter.drawLine(QPointF(cx - 9.0, cy - 10.0), QPointF(cx - 9.0, cy + 10.0))
            tri.moveTo(cx + 9.0, cy - 10.0)
            tri.lineTo(cx - 6.0, cy)
            tri.lineTo(cx + 9.0, cy + 10.0)
        else:
            tri.moveTo(cx - 9.0, cy - 10.0)
            tri.lineTo(cx + 6.0, cy)
            tri.lineTo(cx - 9.0, cy + 10.0)
        tri.closeSubpath()
        painter.drawPath(tri)
        if is_next:
            painter.drawLine(QPointF(cx + 9.0, cy - 10.0), QPointF(cx + 9.0, cy + 10.0))
        painter.restore()
