"""
QrPosterOverlay — modal central contínuo (sem barra divisória) com fundo borrado real e QR Code 3D interativo
("Parallax Ticket", física de DesignBookmark: tilt 220/18, flip 170/15 com overshoot suave, lift 300/18 e brilho).

- Clicar no QR Code 3D vira a carta (Android ↔ iOS) e sincroniza o seletor segmentado; trocar no seletor vira a carta.
- Sem barra divisória vertical, sem ícone de seta em "Abrir no navegador" e sem rótulo "Esc" (Esc e clique fora
  continuam fechando suavemente).
- Fecha automaticamente se um celular for detectado na rede enquanto o modal está aberto.
"""

from __future__ import annotations

import math
import time
from typing import Optional

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPixmap,
    QRadialGradient,
    QTransform,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QGraphicsBlurEffect,
    QGraphicsOpacityEffect,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from app.core.frame_clock import FrameTimer
from app.core.i18n import t
from app.core.refresh_rate import FRAME_MS, refresh_interval_ms
from app.core.widget_animator import animations_enabled
from app.hub.components.expandable_button import _SpringValue, draw_close_icon
from app.hub.components.qr_code import encode_qr
from app.hub.components.tab_pill import ChipGroup
from app.hub.theme import HubTheme, THEME_LIGHT
from app.widgets.weather.motion import cubic_bezier

ANDROID_STORE_URL = "https://play.google.com/store/apps/details?id=org.kde.kdeconnect_tp"
IOS_STORE_URL = "https://apps.apple.com/app/kde-connect/id1580245991"

EASE_OUT = cubic_bezier(0.22, 1.0, 0.36, 1.0)
OVERLAY_DURATION_MS = 320
POSTER_W = 564
POSTER_H = 268
CARD_SIZE = 212
TILT_DEG = 14.0


def _blur_pixmap(src: QPixmap, radius: float = 16.0) -> QPixmap:
    if src.isNull() or src.width() <= 0 or src.height() <= 0:
        return src
    scene = QGraphicsScene()
    item = QGraphicsPixmapItem(src)
    effect = QGraphicsBlurEffect()
    effect.setBlurRadius(radius)
    effect.setBlurHints(QGraphicsBlurEffect.BlurHint.PerformanceHint)
    item.setGraphicsEffect(effect)
    scene.addItem(item)
    out = QPixmap(src.size())
    out.setDevicePixelRatio(src.devicePixelRatio())
    out.fill(Qt.GlobalColor.transparent)
    w = src.width() / src.devicePixelRatio()
    h = src.height() / src.devicePixelRatio()
    p = QPainter(out)
    scene.render(p, QRectF(0, 0, w, h), QRectF(0, 0, w, h))
    p.end()
    return out


def _render_qr_face_pixmap(url: str, tag: str, size_px: int = CARD_SIZE, dpr: float = 2.0) -> QPixmap:
    """Pré-renderiza uma face nítida do cartão QR (branco arredondado + matriz ISO/IEC 18004 + marca sutil)."""
    pix = QPixmap(int(size_px * dpr), int(size_px * dpr))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)

    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    rect = QRectF(1.0, 1.0, size_px - 2.0, size_px - 2.0)

    card_path = QPainterPath()
    card_path.addRoundedRect(rect, 18.0, 18.0)
    p.fillPath(card_path, QColor("#FFFFFF"))
    p.setPen(QColor(0, 0, 0, 18))
    p.drawPath(card_path)

    mat = encode_qr(url)
    n = len(mat)
    pad = 16.0
    bottom_extra = 8.0
    side = min(size_px - 2 * pad, size_px - 2 * pad - bottom_extra)
    cell = side / n
    ox = (size_px - cell * n) / 2.0
    oy = (size_px - bottom_extra - cell * n) / 2.0

    p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#141414"))
    for r, row in enumerate(mat):
        for c, on in enumerate(row):
            if on:
                p.drawRect(QRectF(ox + c * cell, oy + r * cell, cell + 0.18, cell + 0.18))

    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    font = QFont("Inter")
    font.setPixelSize(9)
    font.setWeight(QFont.Weight.DemiBold)
    p.setFont(font)
    p.setPen(QColor(20, 20, 20, 110))
    p.drawText(QRectF(0, size_px - 18, size_px - 12, 13), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, tag)
    p.end()
    return pix


class _ParallaxQrCard(QWidget):
    """Cartão QR 3D interativo (física exata do Parallax Ticket: tilt 220/18, flip 170/15, lift 300/18)."""

    platform_toggled = Signal(str)      # emitido ao clicar no próprio QR para virar Android ↔ iOS

    def __init__(self, platform: str = "android", parent=None):
        super().__init__(parent)
        self._platform = platform if platform in ("android", "ios") else "android"
        self.setFixedSize(236, 236)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._front_pix = _render_qr_face_pixmap(ANDROID_STORE_URL, "ANDROID")
        self._back_pix = _render_qr_face_pixmap(IOS_STORE_URL, "IOS")

        self._rx = _SpringValue(0.0, stiffness=220.0, damping=18.0, mass=1.0)
        self._ry = _SpringValue(0.0, stiffness=220.0, damping=18.0, mass=1.0)
        self._flip = _SpringValue(180.0 if self._platform == "ios" else 0.0, stiffness=170.0, damping=15.0, mass=1.0)
        self._glare = _SpringValue(0.28, stiffness=300.0, damping=26.0, mass=1.0)
        self._lift = _SpringValue(1.0, stiffness=300.0, damping=18.0, mass=1.0)

        self._hover = False
        self._nx = 0.0
        self._ny = 0.0
        self._clock = 0.0
        self._last_t = time.perf_counter()

        self._timer = FrameTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)

    def platform(self) -> str:
        return self._platform

    def flip_angle(self) -> float:
        return self._flip.value

    def set_platform(self, platform: str, animated: bool = True):
        if platform not in ("android", "ios") or platform == self._platform:
            return
        self._platform = platform
        target = 180.0 if platform == "ios" else 0.0
        if not animated or not animations_enabled():
            self._flip.snap(target)
            self._lift.snap(1.0)
            self.update()
            return
        self._flip.target = target
        self._lift.velocity += 1.45
        self._ensure_running()

    def _ensure_running(self):
        if not animations_enabled() or not self.isVisible():
            return
        if not self._timer.isActive():
            self._last_t = time.perf_counter()
            self._timer.setInterval(refresh_interval_ms(self) or FRAME_MS)
            self._timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._ensure_running()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position()
        self._nx = max(-1.0, min(1.0, (pos.x() / max(1.0, self.width())) * 2.0 - 1.0))
        self._ny = max(-1.0, min(1.0, (pos.y() / max(1.0, self.height())) * 2.0 - 1.0))
        self._hover = True
        self._ensure_running()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._lift.target = 0.96
            self._ensure_running()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._lift.target = 1.0
            if self.rect().contains(event.position().toPoint()):
                nxt = "ios" if self._platform == "android" else "android"
                self.set_platform(nxt, animated=True)
                self.platform_toggled.emit(nxt)
        super().mouseReleaseEvent(event)

    def _tick(self):
        if not animations_enabled():
            self._timer.stop()
            return
        now = time.perf_counter()
        dt = min(max(now - self._last_t, 0.001), 1.0 / 30.0)
        self._last_t = now
        self._clock += dt

        if self._hover:
            self._rx.target = -self._ny * TILT_DEG
            self._ry.target = self._nx * TILT_DEG
            self._glare.target = 1.0
        else:
            self._rx.target = math.sin(self._clock * 0.9) * 3.8
            self._ry.target = math.cos(self._clock * 0.7) * 6.5
            self._glare.target = 0.25

        for sp in (self._rx, self._ry, self._flip, self._glare, self._lift):
            sp.step(dt)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        cx, cy = self.width() / 2.0, self.height() / 2.0
        total_y = self._ry.value + self._flip.value
        showing_back = math.cos(math.radians(total_y)) < 0.0
        pix = self._back_pix if showing_back else self._front_pix

        # Projeção 3D real em perspectiva via QTransform
        t3d = QTransform()
        t3d.translate(cx, cy)
        t3d.scale(self._lift.value, self._lift.value)
        t3d.rotate(self._rx.value, Qt.Axis.XAxis)
        t3d.rotate(total_y, Qt.Axis.YAxis)
        if showing_back:
            t3d.scale(-1.0, 1.0)       # desespelha o verso do cartão QR
        t3d.translate(-CARD_SIZE / 2.0, -CARD_SIZE / 2.0)

        p.save()
        p.setTransform(t3d, combine=True)
        p.drawPixmap(0, 0, CARD_SIZE, CARD_SIZE, pix)

        # Brilho especular suave seguindo o ponteiro
        g_alpha = max(0.0, min(1.0, self._glare.value)) * 0.28
        if g_alpha > 0.01:
            gx = ((self._nx + 1.0) * 0.5 if self._hover else 0.5 + (self._ry.value / TILT_DEG) * 0.25) * CARD_SIZE
            gy = ((self._ny + 1.0) * 0.5 if self._hover else 0.3 - (self._rx.value / TILT_DEG) * 0.25) * CARD_SIZE
            grad = QRadialGradient(QPointF(gx, gy), CARD_SIZE * 0.62)
            c0 = QColor(255, 255, 255)
            c0.setAlphaF(g_alpha)
            grad.setColorAt(0.0, c0)
            grad.setColorAt(1.0, QColor(255, 255, 255, 0))
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(1, 1, CARD_SIZE - 2, CARD_SIZE - 2), 18.0, 18.0)
            p.setClipPath(clip)
            p.fillRect(QRectF(0, 0, CARD_SIZE, CARD_SIZE), grad)
        p.restore()
        p.end()


class _CornerCloseButton(QAbstractButton):
    def __init__(self, theme: HubTheme, parent=None):
        super().__init__(parent)
        self._theme = theme
        self._hovered = False
        self.setFixedSize(30, 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(t("battery_phone_close"))

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self.update()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self._hovered:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self._theme.panel2))
            p.drawEllipse(rect)
        fg = QColor(self._theme.text if self._hovered else self._theme.mute)
        draw_close_icon(p, rect.adjusted(7, 7, -7, -7), fg)
        p.end()


class _PlainLinkButton(QAbstractButton):
    """Link limpo de texto puro ('Abrir no navegador', sem ícone de seta)."""

    def __init__(self, text: str, theme: HubTheme, parent=None):
        super().__init__(parent)
        self._text = text
        self._theme = theme
        self._hovered = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(26)
        self._sync_size()

    def set_text(self, text: str):
        self._text = text
        self._sync_size()
        self.update()

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self.update()

    def _sync_size(self):
        self.setFixedWidth(self.fontMetrics().horizontalAdvance(self._text) + 8)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        font = self.font()
        font.setPixelSize(12.5)
        font.setWeight(font.Weight.Medium)
        p.setFont(font)
        p.setPen(QColor(self._theme.accent if self._hovered else self._theme.mute))
        p.drawText(QRectF(0, 0, self.width(), self.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._text)
        p.end()


class QrPosterOverlay(QWidget):
    """Overlay full-window borrado com modal contínuo (sem barra divisória) e QR Code 3D que gira no clique/toggle."""

    closed = Signal(bool)       # True = fechado automaticamente por detecção; False = fechado pelo usuário

    def __init__(self, host: QWidget, theme: HubTheme = THEME_LIGHT, platform: str = "android"):
        super().__init__(host)
        self._host = host
        self._theme = theme
        self._platform = platform if platform in ("android", "ios") else "android"
        self._blurred_bg: Optional[QPixmap] = None
        self._progress = 0.0
        self._opening = True
        self._auto_closed = False
        self._t0 = 0.0

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setGeometry(host.rect())
        host.installEventFilter(self)

        self._timer = FrameTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)

        self._build_poster()
        self._apply_theme()
        self._reposition_poster()

    def _build_poster(self):
        self.poster = QFrame(self)
        self.poster.setObjectName("SeamlessQrPoster")
        self._poster_fx = QGraphicsOpacityEffect(self.poster)
        self.poster.setGraphicsEffect(self._poster_fx)

        row = QHBoxLayout(self.poster)
        row.setContentsMargins(20, 16, 28, 16)
        row.setSpacing(12)

        # Esquerda: Cartão QR 3D Parallax Ticket (sem barra divisória!)
        self.qr_card = _ParallaxQrCard(platform=self._platform, parent=self.poster)
        self.qr_card.platform_toggled.connect(self._on_qr_clicked_flip)
        row.addWidget(self.qr_card, alignment=Qt.AlignmentFlag.AlignVCenter)

        # Direita: Coluna editorial limpa (sem divisor, sem seta no link, sem rótulo Esc)
        self._copy_bay = QWidget(self.poster)
        copy_lay = QVBoxLayout(self._copy_bay)
        copy_lay.setContentsMargins(4, 14, 0, 14)
        copy_lay.setSpacing(0)

        self._lbl_title = QLabel("KDE Connect")
        self._lbl_desc = QLabel(self._desc_text())
        self._lbl_desc.setWordWrap(True)

        head_wrap = QWidget(self._copy_bay)
        head_lay = QVBoxLayout(head_wrap)
        head_lay.setContentsMargins(0, 0, 28, 0)
        head_lay.setSpacing(6)
        head_lay.addWidget(self._lbl_title)
        head_lay.addWidget(self._lbl_desc)
        copy_lay.addWidget(head_wrap)

        copy_lay.addSpacing(20)

        self.seg_platform = ChipGroup(
            [("android", "Android"), ("ios", "iOS")],
            self.set_platform,
            self._theme,
            selected=self._platform,
            segmented=True,
        )
        copy_lay.addWidget(self.seg_platform)
        copy_lay.addStretch(1)

        self.btn_open_link = _PlainLinkButton(t("battery_phone_open_browser"), self._theme, self._copy_bay)
        self.btn_open_link.clicked.connect(self._open_store_link)
        copy_lay.addWidget(self.btn_open_link, alignment=Qt.AlignmentFlag.AlignLeft)

        row.addWidget(self._copy_bay, stretch=1)

        # Botão fechar fixo no canto superior direito do modal
        self.btn_close = _CornerCloseButton(self._theme, self.poster)
        self.btn_close.clicked.connect(lambda: self.dismiss(auto=False))

    def _desc_text(self) -> str:
        return t("battery_phone_poster_ios" if self._platform == "ios" else "battery_phone_poster_android")

    def _on_qr_clicked_flip(self, platform: str):
        self._platform = platform
        self.seg_platform.set_selected(platform, animated=self.isVisible())
        self._lbl_desc.setText(self._desc_text())

    def set_platform(self, platform: str):
        if platform not in ("android", "ios"):
            return
        self._platform = platform
        self.seg_platform.set_selected(platform, animated=self.isVisible())
        self.qr_card.set_platform(platform, animated=self.isVisible())
        self._lbl_desc.setText(self._desc_text())

    def _open_store_link(self):
        url = IOS_STORE_URL if self._platform == "ios" else ANDROID_STORE_URL
        QDesktopServices.openUrl(QUrl(url))

    def _apply_theme(self):
        th = self._theme
        self.poster.setStyleSheet(
            f"QFrame#SeamlessQrPoster {{ background-color: {th.panel}; border: 1px solid {th.line}; border-radius: 20px; }}"
        )
        self._lbl_title.setStyleSheet(f"font-size: 18px; font-weight: 600; color: {th.text}; background: transparent;")
        self._lbl_desc.setStyleSheet(f"font-size: 12.5px; color: {th.mute}; background: transparent;")
        self.seg_platform.set_theme(th)
        self.btn_open_link.set_theme(th)
        self.btn_close.set_theme(th)

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self._apply_theme()
        self.update()

    def _reposition_poster(self):
        w = min(POSTER_W, max(380, self.width() - 48))
        h = POSTER_H
        x = (self.width() - w) // 2
        y = (self.height() - h) // 2
        offset_y = int(round((1.0 - self._progress) * 14.0))
        self.poster.setGeometry(x, y + offset_y, w, h)
        self.btn_close.move(w - self.btn_close.width() - 14, 14)
        self.btn_close.raise_()

    def open_animated(self):
        self.hide()
        if self._host is not None and self._host.width() > 0 and self._host.height() > 0:
            self._blurred_bg = _blur_pixmap(self._host.grab(), radius=16.0)
        self.setGeometry(self._host.rect())
        self._opening = True
        self._auto_closed = False
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.PopupFocusReason)
        if not animations_enabled():
            self._progress = 1.0
            self._apply_progress()
            return
        self._progress = 0.0
        self._t0 = time.perf_counter()
        self._apply_progress()
        self._timer.setInterval(refresh_interval_ms(self) or FRAME_MS)
        self._timer.start()

    def dismiss(self, auto: bool = False):
        if not self.isVisible():
            return
        self._auto_closed = bool(auto)
        self._opening = False
        if not animations_enabled():
            self._finish_close()
            return
        self._t0 = time.perf_counter()
        if not self._timer.isActive():
            self._timer.setInterval(refresh_interval_ms(self) or FRAME_MS)
            self._timer.start()

    def is_animating(self) -> bool:
        return self._timer.isActive()

    def _tick(self):
        elapsed = (time.perf_counter() - self._t0) * 1000.0
        raw = min(1.0, elapsed / OVERLAY_DURATION_MS)
        eased = EASE_OUT(raw)
        self._progress = eased if self._opening else (1.0 - eased)
        self._apply_progress()
        if raw >= 1.0:
            self._timer.stop()
            if not self._opening:
                self._finish_close()

    def _apply_progress(self):
        p = max(0.0, min(1.0, self._progress))
        self._poster_fx.setOpacity(p)
        self._reposition_poster()
        self.update()

    def _finish_close(self):
        self._timer.stop()
        if self._host is not None:
            self._host.removeEventFilter(self)
        self.hide()
        self.closed.emit(self._auto_closed)
        self.deleteLater()

    def eventFilter(self, obj, event):
        if obj is self._host and event.type() == QEvent.Type.Resize:
            self.setGeometry(self._host.rect())
            self._reposition_poster()
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event):
        if not self.poster.geometry().contains(event.position().toPoint()):
            self.dismiss(auto=False)
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key.Key_Escape:
            self.dismiss(auto=False)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        alpha = max(0.0, min(1.0, self._progress))
        if self._blurred_bg is not None and not self._blurred_bg.isNull():
            p.setOpacity(alpha)
            p.drawPixmap(self.rect(), self._blurred_bg)
            p.setOpacity(1.0)
        dim = QColor(10, 10, 12) if self._theme.is_dark else QColor(28, 20, 12)
        dim.setAlphaF((0.56 if self._theme.is_dark else 0.42) * alpha)
        p.fillRect(self.rect(), dim)
        p.end()
