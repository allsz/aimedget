"""
Cartão "Bateria do celular" na página Battery do Hub.

Fluxo completo sem caixas aninhadas e com zero emojis:
- Desligado: sem botão `+` e sem painel abaixo.
- Ligado sem celular: botão `+` expandido à esquerda do toggle ("Adicione o telefone") pulsando a cor de destaque;
  nenhum cartão abaixo.
- Clique no `+`: abre o `QrPosterOverlay` (modal contínuo borrado com QR Code 3D Parallax Ticket que gira Android/iOS).
  - Se o celular for detectado com o modal aberto, o modal fecha sozinho e o botão "Parear" pulsa na cor de destaque.
  - Se o usuário fechar o modal sem parear, surge na linha abaixo "Procurando…" alinhado ao anel de carregamento
    sob o toggle; após 60 s (com detecção passiva sempre ativa), vira "Não encontrei!" e o anel vira ícone de atualizar.
- Pareado / Carregando / Longe (`_MorphPhoneBadge` persistente por dispositivo):
  - `found`: ícone do celular na cor de destaque + botão "Parear" pulsando.
  - `paired`: o ícone do celular se transforma num meio-anel aberto (~235°) na cor de destaque com o celular ao centro
    e a porcentagem no vão inferior; à direita fica apenas o `Unlink` expansível.
  - `charging`: bolinha pulsando na cor de destaque à esquerda do número (igual ao Battery Widget) + pulso suave no arco.
  - `away`: o meio-anel recolhe de volta para o ícone discreto do celular + "Aguardando na rede".
"""

from __future__ import annotations

import math
import time
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from app.core.clock_animation import ClockAnimation
from app.core.frame_clock import FrameTimer
from app.core.i18n import t
from app.core.refresh_rate import FRAME_MS, refresh_interval_ms
from app.core.widget_animator import animations_enabled
from app.hub.components.chips import chip, chip_row
from app.hub.components.expandable_button import (
    ExpandableIconButton,
    draw_bin_icon,
    draw_plus_icon,
    draw_unlink_icon,
)
from app.hub.components.fold import Fold
from app.hub.components.help_badge import HelpBadge
from app.hub.components.phone_row_fx import PhoneRowFxOverlay, ease_out_back, lerp
from app.hub.components.pill_switch import PillSwitch
from app.hub.components.qr_poster_overlay import ANDROID_STORE_URL, IOS_STORE_URL, QrPosterOverlay
from app.hub.components.tab_pill import Blend
from app.hub.theme import HubTheme, THEME_LIGHT
from app.hub.ui_tokens import BADGE_GAP, CARD_MARGINS, INFO_GAP, INLINE_GAP, ROWS_GAP, STACK_GAP
from app.services.battery.kdeconnect import PhonePeer

FOLD_DURATION_MS = 320
SEARCH_TIMEOUT_MS = 60_000      # 60 s de busca ativa antes de virar "Não encontrei!" (escuta passiva continua)
CHARGE_PULSE_S = 1.8            # mesmo período da bolinha do Battery Widget (card_painter.py)
ARC_SPAN_DEG = 235.0            # arco aberto embaixo estilo One UI (de ~207.5° até -27.5°)
ARC_START_DEG = 207.5


class _SearchMorphButton(QAbstractButton):
    """Anel de carregamento girando que se transforma suavemente em ícone de atualizar (`↻`) no timeout."""

    def __init__(self, theme: HubTheme = THEME_LIGHT, parent=None):
        super().__init__(parent)
        self._theme = theme
        self._retry = False
        self._hovered = False
        self._angle = 0.0
        self._last_t = time.perf_counter()
        self.setFixedSize(28, 28)

        self._morph = Blend(0.0, self.update, self)    # 0.0 = spinner, 1.0 = refresh
        self._timer = FrameTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)

    def is_retry_mode(self) -> bool:
        return self._retry

    def set_retry_mode(self, retry: bool, animated: Optional[bool] = None):
        retry = bool(retry)
        self._retry = retry
        self.setCursor(Qt.CursorShape.PointingHandCursor if retry else Qt.CursorShape.ArrowCursor)
        self.setEnabled(retry)
        anim = (self.isVisible() and animations_enabled()) if animated is None else (animated and animations_enabled())
        self._morph.set(1.0 if retry else 0.0, animated=anim)
        self._sync_spin_timer()
        self.update()

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self.update()

    def set_pop_progress(self, progress: float):
        self._pop_progress = max(0.0, min(1.0, float(progress)))
        self.update()

    def _sync_spin_timer(self):
        should_spin = (not self._retry) and self.isVisible() and animations_enabled()
        if should_spin and not self._timer.isActive():
            self._last_t = time.perf_counter()
            self._timer.setInterval(refresh_interval_ms(self) or FRAME_MS)
            self._timer.start()
        elif not should_spin and self._timer.isActive():
            self._timer.stop()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_fx_overlay") and self._fx_overlay is not None:
            self._fx_overlay.sync_geometry()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_spin_timer()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def _tick(self):
        now = time.perf_counter()
        dt = min(max(now - self._last_t, 0.001), 0.05)
        self._last_t = now
        self._angle = (self._angle + dt * 360.0) % 360.0
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        th = self._theme
        m = max(0.0, min(1.0, float(self._morph.value)))
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        cx, cy = rect.center().x(), rect.center().y()

        # Fundo circular suave no modo atualizar
        if m > 0.05:
            bg = QColor(th.accent)
            bg.setAlphaF((0.92 if self._hovered else 0.14) * m)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawEllipse(rect)

        # 1) Anel de carregamento girando (desaparece quando m -> 1)
        if m < 0.98:
            p.save()
            p.setOpacity(1.0 - m)
            p.translate(cx, cy)
            p.scale(1.0 - 0.35 * m, 1.0 - 0.35 * m)
            r = 8.2
            track = QColor(th.accent)
            track.setAlphaF(0.22)
            p.setPen(QPen(track, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(-r, -r, 2 * r, 2 * r))
            p.rotate(self._angle)
            p.setPen(QPen(QColor(th.accent), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(-r, -r, 2 * r, 2 * r), 90 * 16, -95 * 16)
            p.restore()

        # 2) Ícone vetorial de atualizar (aparece girando quando m -> 1)
        if m > 0.02:
            p.save()
            p.setOpacity(m)
            p.translate(cx, cy)
            rot = -75.0 * (1.0 - m) - (25.0 if self._hovered else 0.0)
            p.rotate(rot)
            s = 0.65 + 0.35 * m
            p.scale(s, s)
            fg = QColor(th.ink if self._hovered else th.accent)
            pen = QPen(fg, 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            r = 6.2
            p.drawArc(QRectF(-r, -r, 2 * r, 2 * r), 40 * 16, -295 * 16)
            # Ponta da seta no topo direito
            p.drawLine(QPointF(r * 0.72, -r * 0.72), QPointF(r * 0.72, -r * 0.12))
            p.drawLine(QPointF(r * 0.72, -r * 0.72), QPointF(r * 0.14, -r * 0.72))
            p.restore()
        p.end()


class _PulsingPairButton(QAbstractButton):
    """Botão 'Parear' que pulsa suavemente na cor de destaque quando o celular é detectado."""

    def __init__(self, text: str, theme: HubTheme, parent=None):
        super().__init__(parent)
        self._text = text
        self._theme = theme
        self._hovered = False
        self._pressed = False
        self._pop_progress = 1.0
        self._t0 = time.perf_counter()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(30)
        self._font = QFont(self.font())
        self._font.setPixelSize(12.5)
        self._font.setWeight(QFont.Weight.DemiBold)
        self._sync_width()

        self._timer = FrameTimer(self)
        self._timer.timeout.connect(self.update)

    def set_text(self, text: str):
        self._text = text
        self._sync_width()
        self.update()

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self.update()

    def set_pop_progress(self, progress: float):
        self._pop_progress = max(0.0, min(1.0, float(progress)))
        self.update()

    def _sync_width(self):
        fm = QFontMetricsF(self._font)
        self.setFixedWidth(int(round(fm.horizontalAdvance(self._text) + 28.0)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_fx_overlay") and self._fx_overlay is not None:
            self._fx_overlay.sync_geometry()

    def showEvent(self, event):
        super().showEvent(event)
        if animations_enabled() and not self._timer.isActive():
            self._t0 = time.perf_counter()
            self._timer.setInterval(refresh_interval_ms(self) or FRAME_MS)
            self._timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        th = self._theme
        rect = QRectF(self.rect()).adjusted(2.0, 2.0, -2.0, -2.0)
        if self._pop_progress < 0.999:
            op = min(1.0, self._pop_progress * 1.6)
            sc = lerp(0.72, 1.0, ease_out_back(self._pop_progress))
            p.setOpacity(op)
            cx, cy = rect.center().x(), rect.center().y()
            p.translate(cx, cy)
            p.scale(sc, sc)
            p.translate(-cx, -cy)
        if self._pressed and animations_enabled():
            cx, cy = rect.center().x(), rect.center().y()
            p.translate(cx, cy)
            p.scale(0.96, 0.96)
            p.translate(-cx, -cy)

        pulse = 0.5 - 0.5 * math.cos(2.0 * math.pi * (((time.perf_counter() - self._t0) % CHARGE_PULSE_S) / CHARGE_PULSE_S)) if animations_enabled() else 0.0
        # Anel de pulso suave em volta da pílula
        if animations_enabled() and not self._hovered:
            halo = QColor(th.accent)
            halo.setAlphaF(0.38 * (1.0 - pulse))
            p.setPen(QPen(halo, 1.5 + 1.5 * pulse))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(rect.adjusted(-1.5 * pulse, -1.5 * pulse, 1.5 * pulse, 1.5 * pulse),
                              rect.height() / 2.0 + 1.5, rect.height() / 2.0 + 1.5)

        bg = QColor(th.accent_hover if self._hovered else th.accent)
        if not self._hovered and animations_enabled():
            bg.setAlphaF(0.86 + 0.14 * (1.0 - pulse))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(rect, rect.height() / 2.0, rect.height() / 2.0)

        p.setFont(self._font)
        p.setPen(QColor(th.ink) if th.pill else QColor("#FFFFFF"))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._text)
        p.end()


class _MorphPhoneBadge(QWidget):
    """Identidade única de 52×52 que transita suavemente entre:
    - `found`: quadrado arredondado suave + silhueta do celular na cor de destaque;
    - `paired` / `charging`: meio-anel aberto (~235°) na cor de destaque + celular central + porcentagem no vão
      inferior (+ bolinha pulsando à esquerda do número igual ao Battery Widget quando carregando);
    - `away`: recolhe o meio-anel de volta para o ícone discreto do celular.
    """

    def __init__(self, theme: HubTheme = THEME_LIGHT, parent=None):
        super().__init__(parent)
        self._theme = theme
        self._mode = "found"      # "found", "paired", "charging", "away"
        self._percent = 0.0
        self._t0 = time.perf_counter()
        self.setFixedSize(52, 52)

        self._ring_morph = Blend(0.0, self.update, self)   # 0 = phone well, 1 = half-ring
        self._pct_anim = Blend(0.0, self.update, self)
        self._charge_dot = Blend(0.0, self.update, self)   # 0 = oculta, 1 = bolinha à esquerda do número

        self._pulse_timer = FrameTimer(self)
        self._pulse_timer.timeout.connect(self.update)

    def mode(self) -> str:
        return self._mode

    def ring_morph_value(self) -> float:
        return float(self._ring_morph.value)

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self.update()

    def set_pop_progress(self, progress: float):
        self._pop_progress = max(0.0, min(1.0, float(progress)))
        self.update()

    def set_state(self, mode: str, percent: Optional[float] = None, animated: Optional[bool] = None):
        self._mode = mode
        if percent is not None:
            self._percent = max(0.0, min(100.0, float(percent)))
        anim = (self.isVisible() and animations_enabled()) if animated is None else (animated and animations_enabled())
        in_ring = mode in ("paired", "charging", "reading")
        self._ring_morph.set(1.0 if in_ring else 0.0, animated=anim)
        self._pct_anim.set(self._percent if mode in ("paired", "charging") else 0.0, animated=anim)
        self._charge_dot.set(1.0 if mode == "charging" else 0.0, animated=anim)
        self._sync_pulse_timer()
        self.update()

    def _sync_pulse_timer(self):
        need_pulse = (self._mode == "charging") and self.isVisible() and animations_enabled()
        if need_pulse and not self._pulse_timer.isActive():
            self._t0 = time.perf_counter()
            self._pulse_timer.setInterval(refresh_interval_ms(self) or FRAME_MS)
            self._pulse_timer.start()
        elif not need_pulse and self._pulse_timer.isActive():
            self._pulse_timer.stop()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_fx_overlay") and self._fx_overlay is not None:
            self._fx_overlay.sync_geometry()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_pulse_timer()

    def hideEvent(self, event):
        self._pulse_timer.stop()
        super().hideEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        th = self._theme
        m = max(0.0, min(1.0, float(self._ring_morph.value)))
        ch = max(0.0, min(1.0, float(self._charge_dot.value)))
        cx, cy = self.width() / 2.0, self.height() / 2.0

        now = time.perf_counter() - self._t0
        pulse = (0.5 - 0.5 * math.cos(2.0 * math.pi * ((now % CHARGE_PULSE_S) / CHARGE_PULSE_S))) if (self._mode == "charging" and animations_enabled()) else 0.0

        # 1) Fundo do ícone (quadrado arredondado suave em `found` e `away`; dissolve ao virar meio-anel)
        if m < 0.99:
            well_s = 38.0 + 8.0 * m
            well_r = 11.0 + 12.0 * m
            if self._mode == "away":
                w_bg = QColor(th.panel2)
            else:
                w_bg = QColor(th.accent)
                w_bg.setAlphaF(0.14 if th.is_dark else 0.12)
            w_bg.setAlphaF(w_bg.alphaF() * (1.0 - m))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(w_bg)
            p.drawRoundedRect(QRectF(cx - well_s / 2.0, cy - well_s / 2.0, well_s, well_s), well_r, well_r)

        # 2) Meio-anel aberto (~235°) na cor de destaque do app
        if m > 0.01:
            p.save()
            p.setOpacity(m)
            arc_r = 19.5 * (0.80 + 0.20 * m)
            arc_rect = QRectF(cx - arc_r, cy - arc_r - 1.0, arc_r * 2.0, arc_r * 2.0)

            track = QColor(th.panel2)
            p.setPen(QPen(track, 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(arc_rect, int(round(ARC_START_DEG * 16)), int(round(-ARC_SPAN_DEG * 16)))

            fill_span = ARC_SPAN_DEG * max(0.0, min(1.0, float(self._pct_anim.value) / 100.0))
            if fill_span > 0.5:
                arc_color = QColor(th.accent)
                if self._mode == "charging" and animations_enabled():
                    arc_color.setAlphaF(1.0 - 0.28 * pulse)
                p.setPen(QPen(arc_color, 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawArc(arc_rect, int(round(ARC_START_DEG * 16)), int(round(-fill_span * 16)))
            p.restore()

        # 3) Silhueta vetorial do celular (centralizada; alinha no centro do arco em -1.0 px ao entrar no meio-anel)
        p.save()
        p.translate(cx, cy - 1.0 * m)
        icon_scale = 1.0 - 0.12 * m
        p.scale(icon_scale, icon_scale)
        if self._mode == "away":
            fg = QColor(th.mute)
        elif m > 0.5:
            fg = QColor(th.text)
        else:
            fg = QColor(th.accent)
        pen = QPen(fg, 1.85, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(-5.8, -9.2, 11.6, 18.4), 2.8, 2.8)
        p.drawLine(QPointF(-1.4, 6.0), QPointF(1.4, 6.0))
        p.restore()

        # 4) Porcentagem no vão inferior do meio-anel + bolinha pulsando à esquerda do número quando carregando!
        if m > 0.05:
            p.save()
            p.setOpacity(m)
            font = QFont(self.font())
            font.setPixelSize(11)
            font.setWeight(QFont.Weight.Bold)
            p.setFont(font)
            num_txt = "—" if self._mode == "reading" else str(int(round(self._percent)))
            fm = QFontMetricsF(font)
            txt_w = fm.horizontalAdvance(num_txt)
            dot_d = 5.0
            dot_slot = (dot_d + 3.0) * ch        # espaço suave para a bolinha à esquerda do número
            total_w = dot_slot + txt_w
            x0 = cx - total_w / 2.0
            baseline_y = self.height() - 2.0 + (1.0 - m) * 5.0

            if ch > 0.01:
                # Fórmula idêntica à bolinha do Battery Widget (card_painter.py)
                k = (1.0 - 0.3 * pulse) * (0.35 + 0.65 * ch)
                rr = (dot_d / 2.0) * k
                dc = QColor(th.accent)
                dc.setAlphaF((1.0 - 0.6 * pulse) * ch)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(dc)
                p.drawEllipse(QPointF(x0 + (dot_d / 2.0) * ch, baseline_y - 4.0), rr, rr)

            p.setPen(QColor(th.accent if self._mode == "charging" else th.text))
            p.drawText(QRectF(x0 + dot_slot, baseline_y - 11.5, txt_w + 2.0, 12.0),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, num_txt)
            p.restore()

        p.end()


class _BinExpandableButton(ExpandableIconButton):
    """Botão expansível de lixeira (01 Minimal Taper) com tampa animável, chomp e Staggered Spring Pop."""

    def __init__(self, label: str, theme: HubTheme, height_px: int = 30, parent=None):
        self._lid_angle = 0.0
        self._chomp_sx = 1.0
        self._chomp_sy = 1.0
        self._pop_progress = 1.0
        super().__init__(
            self._paint_bin,
            label,
            theme,
            height_px=height_px,
            danger=True,
            soft_fill=True,
            parent=parent,
        )

    def _paint_bin(self, p: QPainter, rect: QRectF, color: QColor):
        draw_bin_icon(p, rect, color, lid_angle_deg=self._lid_angle)

    def _sync_width(self):
        before = self.width()
        super()._sync_width()
        # A linha se reorganiza no mesmo quadro: senão a borda direita anda e volta enquanto a largura muda
        parent = self.parentWidget()
        if self.width() != before and parent is not None and parent.layout() is not None:
            parent.layout().activate()

    def set_lid_angle(self, deg: float):
        self._lid_angle = float(deg)
        self.update()

    def set_chomp_scale(self, sx: float, sy: float):
        self._chomp_sx = float(sx)
        self._chomp_sy = float(sy)
        self.update()

    def set_pop_progress(self, progress: float):
        self._pop_progress = max(0.0, min(1.0, float(progress)))
        self.update()

    def paintEvent(self, event):
        if self._pop_progress >= 0.999 and abs(self._chomp_sx - 1.0) < 0.001 and abs(self._chomp_sy - 1.0) < 0.001:
            super().paintEvent(event)
            return
        # Renderiza em pixmap temporário para aplicar escala/opacidade limpa (pop ou chomp) sem artefatos
        pix = QPixmap(self.size() * self.devicePixelRatioF())
        pix.setDevicePixelRatio(self.devicePixelRatioF())
        pix.fill(Qt.GlobalColor.transparent)
        old_pop = self._pop_progress
        old_sx, old_sy = self._chomp_sx, self._chomp_sy
        self._pop_progress = 1.0
        self._chomp_sx = 1.0
        self._chomp_sy = 1.0
        try:
            self.render(pix)
        finally:
            self._pop_progress = old_pop
            self._chomp_sx = old_sx
            self._chomp_sy = old_sy

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        sx, sy = self._chomp_sx, self._chomp_sy
        if self._pop_progress < 0.999:
            p.setOpacity(min(1.0, self._pop_progress * 1.6))
            pop_sc = lerp(0.72, 1.0, ease_out_back(self._pop_progress))
            sx *= pop_sc
            sy *= pop_sc
        p.translate(cx, cy)
        p.scale(sx, sy)
        p.drawPixmap(QPointF(-cx, -cy), pix)
        p.end()


PAIR_OUT_MS = 160   # o "Parear" some quando o celular é removido


class _DeviceRow(QFrame):
    """Linha persistente de um celular: mantém o `_MorphPhoneBadge` vivo entre Found → Paired → Charging → Away."""

    def __init__(self, device_id: str, phone_service, theme: HubTheme,
                 fx_overlay: Optional[PhoneRowFxOverlay] = None, parent=None):
        super().__init__(parent)
        self.device_id = device_id
        self.phone_service = phone_service
        self._theme = theme
        self._fx_overlay = fx_overlay
        self._peer: Optional[PhonePeer] = None
        self._unpairing = False
        self._removing = False
        self._pop_t0 = 0.0
        self._pop_timer = FrameTimer(self)
        self._pop_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._pop_timer.timeout.connect(self._tick_pop)

        self.setStyleSheet("background: transparent; border: none;")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 4, 2, 2)
        lay.setSpacing(12)

        self.badge = _MorphPhoneBadge(theme, self)
        lay.addWidget(self.badge, alignment=Qt.AlignmentFlag.AlignVCenter)

        self._text_wrap = QWidget(self)
        self._text_wrap.setStyleSheet("background: transparent;")
        col = QVBoxLayout(self._text_wrap)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(INFO_GAP)
        self._lbl_name = QLabel("")
        self._lbl_sub = QLabel("")
        col.addWidget(self._lbl_name)
        col.addWidget(self._lbl_sub)
        lay.addWidget(self._text_wrap, stretch=1)

        # Controles da direita direto no layout (sem QWidget wrapper que gera retângulo de fundo ou atraso de layout!)
        self._actions_lay = QHBoxLayout()
        self._actions_lay.setContentsMargins(0, 0, 0, 0)
        self._actions_lay.setSpacing(8)

        self.btn_pair = _PulsingPairButton(t("battery_phone_pair"), theme, self)
        self.btn_pair.clicked.connect(lambda: self.phone_service.request_pair(self.device_id))

        self.btn_accept = chip(t("battery_phone_accept"), lambda: self.phone_service.accept_pair(self.device_id), primary=True)
        self.btn_cancel = chip(t("battery_phone_cancel"), lambda: self.phone_service.cancel_pair(self.device_id))

        self.btn_unpair = ExpandableIconButton(
            draw_unlink_icon,
            t("battery_phone_unpair"),
            theme,
            height_px=30,
            danger=False,
            soft_fill=True,
            right_aligned_slot=True,
            parent=self,
        )
        self.btn_unpair.clicked.connect(self._on_unpair_clicked)

        self.btn_remove = _BinExpandableButton(
            t("battery_phone_remove"),
            theme,
            height_px=30,
            parent=self,
        )
        self.btn_remove.clicked.connect(self._on_remove_clicked)

        self._actions_lay.addWidget(self.btn_pair, alignment=Qt.AlignmentFlag.AlignVCenter)
        self._actions_lay.addWidget(self.btn_accept, alignment=Qt.AlignmentFlag.AlignVCenter)
        self._actions_lay.addWidget(self.btn_cancel, alignment=Qt.AlignmentFlag.AlignVCenter)
        self._actions_lay.addWidget(self.btn_unpair, alignment=Qt.AlignmentFlag.AlignVCenter)
        self._actions_lay.addWidget(self.btn_remove, alignment=Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(self._actions_lay)

        self._apply_text_style()

    def _on_unpair_clicked(self):
        if self._unpairing or self._removing:
            return
        use_fx = (
            self._fx_overlay is not None
            and self.isVisible()
            and self.btn_unpair.isVisible()
            and animations_enabled()
        )
        if not use_fx:
            self.phone_service.unpair(self.device_id)
            return

        self._unpairing = True
        pill_rect = self.btn_unpair.visible_pill_rect().toAlignedRect()
        pix = self.btn_unpair.grab(pill_rect)
        origin_pt = self.btn_unpair.mapTo(self._fx_overlay.parentWidget(), pill_rect.topLeft())
        self.btn_unpair.setVisible(False)
        # Dispara unpair imediato para o badge iniciar o morph de volta em sincronia com o trapdoor
        self.phone_service.unpair(self.device_id)
        self._fx_overlay.play_trapdoor_hinge(
            pix,
            QPointF(origin_pt),
            on_done=self._on_trapdoor_finished,
            duration_ms=560,
        )

    def _on_trapdoor_finished(self):
        self._unpairing = False
        if self._peer is None or self._peer.paired or self._removing:
            return
        show_unpaired = self._peer.pairing_state == "none"
        self.btn_pair.setVisible(show_unpaired)
        self.btn_remove.setVisible(show_unpaired)
        if show_unpaired and animations_enabled() and self.isVisible():
            self._start_staggered_pop()
        else:
            self.btn_pair.set_pop_progress(1.0)
            self.btn_remove.set_pop_progress(1.0)

    def _start_staggered_pop(self):
        self._pop_t0 = time.perf_counter()
        self.btn_pair.set_pop_progress(0.0)
        self.btn_remove.set_pop_progress(0.0)
        self._pop_timer.setInterval(refresh_interval_ms(self) or FRAME_MS)
        self._pop_timer.start()

    def _tick_pop(self):
        t = min(1.0, (time.perf_counter() - self._pop_t0) / 0.37)
        t1 = min(1.0, t / 0.78)
        t2 = max(0.0, min(1.0, (t - 0.22) / 0.78))
        self.btn_pair.set_pop_progress(t1)
        self.btn_remove.set_pop_progress(t2)
        if t >= 1.0:
            self._pop_timer.stop()

    def _on_remove_clicked(self):
        if self._removing:
            return
        use_fx = (
            self._fx_overlay is not None
            and self.isVisible()
            and self.btn_remove.isVisible()
            and animations_enabled()
        )
        if not use_fx:
            self.phone_service.remove_device(self.device_id)
            return

        self._removing = True
        self.btn_pair.setEnabled(False)
        self.btn_remove.setEnabled(False)
        # A linha encolhe pela direita: a lixeira recolhida termina encostada na mesma borda direita de agora
        self.btn_remove.set_expanded(False)

        host = self._fx_overlay.parentWidget()
        badge_pix = self.badge.grab()
        text_pix = self._text_wrap.grab()

        b_pos = self.badge.mapTo(host, QPointF(0.0, 0.0).toPoint())
        t_pos = self._text_wrap.mapTo(host, QPointF(0.0, 0.0).toPoint())
        bin_pos = self.btn_remove.mapTo(host, QPointF(0.0, 0.0).toPoint())

        badge_rect = QRectF(b_pos.x(), b_pos.y(), float(self.badge.width()), float(self.badge.height()))
        text_rect = QRectF(t_pos.x(), t_pos.y(), float(self._text_wrap.width()), float(self._text_wrap.height()))
        bin_center = QPointF(
            bin_pos.x() + self.btn_remove.width() - self.btn_remove.height() / 2.0,
            bin_pos.y() + self.btn_remove.height() / 2.0,
        )

        # O overlay assume o badge e o texto: os originais somem mas guardam o lugar. Sem isso a lixeira fica sozinha
        # na linha, vai para o meio do cartão e a linha perde altura.
        for w in (self.badge, self._text_wrap):
            policy = w.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            w.setSizePolicy(policy)
            w.setVisible(False)
        self._pop_timer.stop()
        self.btn_remove.set_pop_progress(1.0)
        self._pair_out = ClockAnimation(self)
        self._pair_out.setDuration(PAIR_OUT_MS)
        self._pair_out.setStartValue(1.0)
        self._pair_out.setEndValue(0.0)
        self._pair_out.valueChanged.connect(lambda v: self.btn_pair.set_pop_progress(float(v)))
        self._pair_out.start()

        self._fx_overlay.play_orb_morph_and_drop(
            badge_pix=badge_pix,
            text_pix=text_pix,
            text_rect=text_rect,
            badge_rect=badge_rect,
            bin_center=bin_center,
            theme=self._theme,
            on_lid_angle=self.btn_remove.set_lid_angle,
            on_chomp=self.btn_remove.set_chomp_scale,
            on_done=lambda: self.phone_service.remove_device(self.device_id),
            duration_ms=1280,
        )

    def _apply_text_style(self):
        self._lbl_name.setStyleSheet(f"font-size: 13.5px; font-weight: 600; color: {self._theme.text}; background: transparent;")
        self._lbl_sub.setStyleSheet(f"font-size: 12px; color: {self._theme.mute}; background: transparent;")

    def update_peer(self, peer: PhonePeer, animated: bool):
        self._peer = peer
        if self._removing:
            return
        if peer.paired:
            self._lbl_name.setText(peer.name)
            if peer.connected and peer.percent is not None:
                mode = "charging" if peer.charging else "paired"
                self.badge.set_state(mode, percent=peer.percent, animated=animated)
                self._lbl_sub.setText(t("battery_phone_charging" if peer.charging else "battery_phone_connected"))
            elif peer.connected:
                self.badge.set_state("reading", animated=animated)
                self._lbl_sub.setText(t("battery_phone_reading"))
            else:
                self.badge.set_state("away", animated=animated)
                self._lbl_sub.setText(t("battery_phone_waiting"))
            self.btn_pair.setVisible(False)
            self.btn_accept.setVisible(False)
            self.btn_cancel.setVisible(False)
            self.btn_remove.setVisible(False)
            self.btn_unpair.setVisible(not self._unpairing)
        else:
            self.badge.set_state("found", animated=animated)
            if peer.pairing_state == "outgoing":
                self._lbl_name.setText(t("battery_phone_confirm_out", name=peer.name))
                self._lbl_sub.setText(t("battery_phone_code", code=peer.verification_code) if peer.verification_code else "")
            elif peer.pairing_state == "incoming":
                self._lbl_name.setText(t("battery_phone_confirm_in", name=peer.name))
                self._lbl_sub.setText(t("battery_phone_code", code=peer.verification_code) if peer.verification_code else "")
            else:
                self._lbl_name.setText(peer.name)
                self._lbl_sub.setText(t("battery_phone_ready"))
            # Se o Double Trapdoor Hinge ainda está caindo, segura Parear + Lixeira até o fim para o Staggered Spring Pop
            if self._unpairing:
                self.btn_pair.setVisible(False)
                self.btn_remove.setVisible(False)
            else:
                self.btn_pair.setVisible(peer.pairing_state == "none")
                self.btn_remove.setVisible(peer.pairing_state == "none")
            self.btn_accept.setVisible(peer.pairing_state == "incoming")
            self.btn_cancel.setVisible(peer.pairing_state in ("incoming", "outgoing"))
            self.btn_unpair.setVisible(False)

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self._apply_text_style()
        self.badge.set_theme(theme)
        self.btn_pair.set_theme(theme)
        self.btn_unpair.set_theme(theme)
        self.btn_remove.set_theme(theme)

    def retranslate(self):
        self.btn_pair.set_text(t("battery_phone_pair"))
        self.btn_accept.setText(t("battery_phone_accept"))
        self.btn_cancel.setText(t("battery_phone_cancel"))
        self.btn_unpair.set_label(t("battery_phone_unpair"))
        self.btn_remove.set_label(t("battery_phone_remove"))
        if self._peer is not None:
            self.update_peer(self._peer, animated=False)


class PhoneBatteryCard(QFrame):
    """Cartão modular de bateria do celular na página Battery do Hub."""

    def __init__(self, controller, theme: HubTheme = THEME_LIGHT, parent=None,
                 search_timeout_ms: int = SEARCH_TIMEOUT_MS):
        super().__init__(parent)
        self.controller = controller
        self.phone_service = controller.phone_service
        self._theme = theme
        self._search_timeout_ms = int(search_timeout_ms)
        self._peers: list[PhonePeer] = []
        self._rows: dict[str, _DeviceRow] = {}
        self._qr_overlay: Optional[QrPosterOverlay] = None
        self._search_phase = "idle"      # "idle" | "searching" | "not_found"

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._on_search_timeout)

        self.setProperty("class", "HubCard")
        self._build_ui()
        self._fx_overlay = PhoneRowFxOverlay(self)

        self.controller.phone_enabled_changed.connect(self._on_enabled_changed)
        self.phone_service.peers_changed.connect(self._on_peers_changed)

        self._peers = self.phone_service.peers()
        enabled = self.controller.is_phone_battery_enabled()
        self._sync_switch(enabled, animated=False)
        self._sync_all(animated=False)

    def search_phase(self) -> str:
        return self._search_phase

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(*CARD_MARGINS)
        root.setSpacing(0)

        # Cabeçalho: "Bateria do celular" + "?" / "Carga em tempo real na rede local." | [+] + [Switch]
        head = QHBoxLayout()
        head.setSpacing(INLINE_GAP)

        info = QVBoxLayout()
        info.setSpacing(INFO_GAP)
        title_row = QHBoxLayout()
        title_row.setSpacing(BADGE_GAP)
        self._lbl_title = QLabel(t("battery_phone_title"))
        self._lbl_title.setStyleSheet("font-size: 13.5px; font-weight: 600;")
        self.help_badge = HelpBadge(t("battery_phone_help"), self._theme, self, key="battery_phone_help")
        title_row.addWidget(self._lbl_title)
        title_row.addWidget(self.help_badge, alignment=Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch()

        self._lbl_sub = QLabel(t("battery_phone_sub"))
        self._lbl_sub.setWordWrap(True)
        self._lbl_sub.setStyleSheet(f"color: {self._theme.mute}; font-size: 12.5px;")
        info.addLayout(title_row)
        info.addWidget(self._lbl_sub)

        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(10)

        self.btn_add_phone = ExpandableIconButton(
            draw_plus_icon,
            t("battery_phone_add_cta"),
            self._theme,
            height_px=30,
            soft_fill=True,
            parent=self,
        )
        self.btn_add_phone.clicked.connect(lambda: self.open_qr_overlay("android"))

        self.sw_enabled = PillSwitch(checked=False, theme=self._theme, parent=self)
        self.sw_enabled.toggled.connect(self._on_switch_toggled)

        controls.addWidget(self.btn_add_phone, alignment=Qt.AlignmentFlag.AlignVCenter)
        controls.addWidget(self.sw_enabled, alignment=Qt.AlignmentFlag.AlignVCenter)

        head.addLayout(info, stretch=1)
        head.addLayout(controls)
        root.addLayout(head)

        # Corpo abaixo do cabeçalho (SÓ abre quando há busca pós-modal OU celular detectado/pareado!)
        self._body = QWidget(self)
        self._body.setStyleSheet("background: transparent; border: none;")
        body_lay = QVBoxLayout(self._body)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(ROWS_GAP)

        self._div = QFrame(self._body)
        self._div.setProperty("class", "Divider")
        self._div.setFixedHeight(1)
        body_lay.addWidget(self._div)

        # Linha de busca / timeout (mesma linha: "Procurando…" / "Não encontrei!" à esquerda + anel/refresh à direita!)
        self._search_row = QWidget(self._body)
        self._search_row.setStyleSheet("background: transparent; border: none;")
        sr_lay = QHBoxLayout(self._search_row)
        sr_lay.setContentsMargins(2, 0, 6, 0)
        sr_lay.setSpacing(INLINE_GAP)
        self._lbl_search = QLabel(t("battery_phone_searching"))
        self.search_morph_btn = _SearchMorphButton(self._theme, self._search_row)
        self.search_morph_btn.clicked.connect(self.retry_search)
        sr_lay.addWidget(self._lbl_search, alignment=Qt.AlignmentFlag.AlignVCenter)
        sr_lay.addStretch()
        sr_lay.addWidget(self.search_morph_btn, alignment=Qt.AlignmentFlag.AlignVCenter)
        body_lay.addWidget(self._search_row)

        # Lista persistente de celulares
        self._peers_box = QWidget(self._body)
        self._peers_box.setStyleSheet("background: transparent; border: none;")
        self._peers_lay = QVBoxLayout(self._peers_box)
        self._peers_lay.setContentsMargins(0, 0, 0, 0)
        self._peers_lay.setSpacing(STACK_GAP)
        body_lay.addWidget(self._peers_box)

        self.body_fold = Fold(self._body, gap=ROWS_GAP, parent=self)
        self.body_fold.setStyleSheet("background: transparent; border: none;")
        self.body_fold.set_open(False)
        root.addWidget(self.body_fold)
        self._style_search_label()

    # --- Controle do toggle e da busca de 60 s ---

    def _on_switch_toggled(self, checked: bool):
        self.controller.set_phone_battery_enabled(checked)
        if not checked:
            self._stop_search()
            if self._qr_overlay is not None:
                self._qr_overlay.dismiss(auto=True)
        self._sync_all(animated=self.isVisible())

    def _on_enabled_changed(self, enabled: bool):
        self._sync_switch(enabled, animated=self.isVisible())
        if not enabled:
            self._stop_search()
        self._sync_all(animated=self.isVisible())

    def _sync_switch(self, enabled: bool, animated: bool):
        if self.sw_enabled.isChecked() != enabled:
            self.sw_enabled.blockSignals(True)
            self.sw_enabled.set_checked(enabled, animated=animated)
            self.sw_enabled.blockSignals(False)

    def _start_search(self):
        self._search_phase = "searching"
        self._search_timer.start(self._search_timeout_ms)
        self.phone_service.broadcast_now()
        self._sync_all(animated=self.isVisible())

    def _stop_search(self):
        self._search_timer.stop()
        self._search_phase = "idle"

    def _on_search_timeout(self):
        if self._peers or not self.controller.is_phone_battery_enabled():
            return
        self._search_phase = "not_found"
        self._sync_all(animated=self.isVisible())

    def retry_search(self):
        """Chamado ao clicar no ícone de atualizar após 'Não encontrei!'."""
        if not self.controller.is_phone_battery_enabled():
            return
        if hasattr(self.phone_service, "clear_ignored"):
            self.phone_service.clear_ignored()
        self._start_search()

    # --- Modal 3D QR + fechamento automático ao detectar ---

    def open_qr_overlay(self, platform: str = "android") -> QrPosterOverlay:
        if hasattr(self.phone_service, "clear_ignored"):
            self.phone_service.clear_ignored()
        if self._qr_overlay is not None:
            self._qr_overlay.set_platform(platform)
            self._qr_overlay.raise_()
            return self._qr_overlay
        host = self.window() or self
        self._overlay_known_ids = {p.device_id for p in self._peers}
        overlay = QrPosterOverlay(host, theme=self._theme, platform=platform)
        overlay.closed.connect(self._on_overlay_closed)
        self._qr_overlay = overlay
        self.phone_service.broadcast_now()
        overlay.open_animated()
        return overlay

    def _on_overlay_closed(self, auto_closed: bool):
        self._qr_overlay = None
        self._overlay_known_ids = set()
        if not auto_closed and self.controller.is_phone_battery_enabled() and not self._peers:
            # Usuário fechou o modal sem parear: começa a busca ativa de 60 s na linha abaixo
            self._start_search()

    def _on_peers_changed(self, peers: list[PhonePeer]):
        self._peers = list(peers)
        if self._peers:
            self._stop_search()
            if self._qr_overlay is not None:
                # Só fecha o modal automaticamente se um NOVO celular (ausente ao abrir o modal) for detectado!
                known = getattr(self, "_overlay_known_ids", set())
                new_ids = {p.device_id for p in self._peers} - known
                if new_ids:
                    self._qr_overlay.dismiss(auto=True)
        self._sync_all(animated=self.isVisible())

    # --- Sincronização de layout sem cortes ---

    def _style_search_label(self):
        th = self._theme
        if self._search_phase == "not_found":
            color = "#F87171" if th.is_dark else "#C24136"
            self._lbl_search.setText(t("battery_phone_not_found"))
        else:
            color = th.accent
            self._lbl_search.setText(t("battery_phone_searching"))
        self._lbl_search.setStyleSheet(f"font-size: 12.5px; font-weight: 500; color: {color}; background: transparent;")

    def _sync_all(self, animated: bool):
        enabled = self.controller.is_phone_battery_enabled()
        has_peers = bool(self._peers)

        # Botão + à esquerda do toggle: omitido quando desligado; expandido e pulsando quando ligado sem celular
        # (antes de fechar o modal para busca); compacto (expande no hover) nos demais estados.
        self.btn_add_phone.setVisible(enabled)
        invite_cta = enabled and (not has_peers) and (self._search_phase == "idle")
        self.btn_add_phone.set_pinned_expanded(invite_cta, animated=animated)
        self.btn_add_phone.set_pulsing(invite_cta)

        # Atualiza linhas persistentes por device_id (preserva a animação de morph do meio-anel!)
        active_ids = [p.device_id for p in self._peers]
        for old_id in list(self._rows):
            if old_id not in active_ids:
                w = self._rows.pop(old_id)
                self._peers_lay.removeWidget(w)
                w.hide()
                w.deleteLater()

        for peer in self._peers:
            row = self._rows.get(peer.device_id)
            if row is None:
                row = _DeviceRow(peer.device_id, self.phone_service, self._theme, self._fx_overlay, self._peers_box)
                self._rows[peer.device_id] = row
                self._peers_lay.addWidget(row)
                row.update_peer(peer, animated=False)
            else:
                row.update_peer(peer, animated=animated)

        show_search = enabled and (not has_peers) and (self._search_phase in ("searching", "not_found"))
        self._search_row.setVisible(show_search)
        if show_search:
            self._style_search_label()
            self.search_morph_btn.set_retry_mode(self._search_phase == "not_found", animated=animated)

        self._peers_box.setVisible(enabled and has_peers)

        # Cartão abaixo SÓ abre quando há busca pós-modal ou celular detectado/pareado (zero cartão abaixo no convite!)
        body_open = enabled and (has_peers or show_search)
        self.body_fold.set_open(body_open, duration_ms=FOLD_DURATION_MS if animated else 0)

    # --- Tema, idioma e visibilidade ---

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_fx_overlay") and self._fx_overlay is not None:
            self._fx_overlay.sync_geometry()

    def showEvent(self, event):
        super().showEvent(event)
        enabled = self.controller.is_phone_battery_enabled()
        self._sync_switch(enabled, animated=False)
        self._sync_all(animated=False)
        if enabled:
            self.phone_service.broadcast_if_needed()

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self._lbl_sub.setStyleSheet(f"color: {theme.mute}; font-size: 12.5px;")
        self.help_badge.set_theme(theme)
        self.btn_add_phone.set_theme(theme)
        self.sw_enabled.set_theme(theme)
        self.search_morph_btn.set_theme(theme)
        self._style_search_label()
        for row in self._rows.values():
            row.set_theme(theme)
        if self._qr_overlay is not None:
            self._qr_overlay.set_theme(theme)

    def retranslate_ui(self):
        self._lbl_title.setText(t("battery_phone_title"))
        self._lbl_sub.setText(t("battery_phone_sub"))
        self.help_badge.set_text(t("battery_phone_help"))
        self.btn_add_phone.set_label(t("battery_phone_add_cta"))
        self._style_search_label()
        for row in self._rows.values():
            row.retranslate()
