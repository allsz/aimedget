"""
Opções dos temas com modos próprios, logo abaixo de Aparência. Outono: o modo (três círculos) e o fundo (duas meias
janelas). Sálvia: só o modo (claro e escuro).

Abertura "Pour" (420 ms, protótipo mockups/autumn-theme-options.html): a seção abre sem passar do ponto, os rótulos e
os círculos sobem 10 px aparecendo, o contorno de cada meia janela se desenha e a cor sobe do fundo dela. Fechar é o
mesmo relógio ao contrário, e dá para inverter no meio.

É uma CollapsibleSection com outro desenho: no lugar da foto do bloco inteiro, guarda uma foto de cada peça (rótulo,
círculo) e deixa as meias janelas se desenharem no ponto certo da animação.
"""

import time
from typing import Callable

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRegion
from PySide6.QtWidgets import QAbstractButton, QApplication, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from app.core.frame_clock import FrameTimer
from app.core.i18n import t
from app.core.refresh_rate import refresh_interval_ms
from app.hub.backdrop import FULL, NIGHT, ramp_for
from app.hub.components.collapsible_section import CollapsibleSection
from app.hub.components.dot_field import DotGrid, animations_enabled
from app.hub.components.tab_pill import Blend
from app.hub.components.theme_swatch import ThemeSwatchGroup
from app.hub.theme import AUTUMN_THEMES, LAVENDER_THEMES, SAGE_THEMES, HubTheme
from app.hub.ui_tokens import INFO_GAP, INLINE_GAP, ROWS_GAP, THUMB_GAP
from app.widgets.weather.motion import cubic_bezier

MODES = (("light", "gen_theme_light"), ("dark", "gen_theme_dark"), ("true_dark", "gen_autumn_oled"))
LIGHT_DARK = MODES[:2]   # Sálvia e Lavanda
BACKDROP_LABELS = ((FULL, "gen_autumn_full"), (NIGHT, "gen_autumn_night"))

RISE_PX = 10.0
LABEL_RISE_PX = 6.0
EASE_HEIGHT = cubic_bezier(0.3, 0.8, 0.3, 1.0)
EASE_OUT = cubic_bezier(0.22, 1.0, 0.36, 1.0)
EASE_DRAW = cubic_bezier(0.65, 0.0, 0.35, 1.0)

TITLE_CSS = "font-size: 13.5px; font-weight: 600;"


def part(clock: float, delay: float, length: float) -> float:
    """Progresso (0..1) de uma peça que começa em `delay` e dura `length` do relógio da seção."""
    return max(0.0, min(1.0, (clock - delay) / length))


class BackdropThumb(QAbstractButton):
    """Meia janela (aberta em cima) com uma amostra do fundo; os pontos também se abrem com o mouse."""

    W, H = 140, 92
    CANVAS = QSize(130, 86)
    INSET = 5          # da borda do contorno até a amostra
    RADIUS = 13.5
    CANVAS_RADIUS = 9.0
    LABEL_H = 24
    CELL = 7.0
    REACH = 46.0
    Y0 = 0.3           # a amostra mostra a rampa a partir daqui

    def __init__(self, backdrop: str, label: str, mode: str, theme: HubTheme, parent=None):
        super().__init__(parent)
        self.backdrop = backdrop
        self._theme = theme
        self._grid = DotGrid(self.CELL, self.REACH, self.Y0)
        self._grid.set_size(self.CANVAS)
        self._last = 0.0
        self._timer = FrameTimer(self)
        self._timer.timeout.connect(self._tick)
        self._sel = Blend(0.0, self.update, self)
        self._hover = Blend(0.0, self.update, self)
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setMouseTracking(True)
        self.setFixedSize(self.W, self.H + self.LABEL_H)
        self.set_mode(mode)
        self.set_label(label)

    def set_label(self, label: str):
        self.setText(label)
        self.setAccessibleName(label)
        self.update()

    def set_mode(self, mode: str):
        self._grid.set_ramp(ramp_for(AUTUMN_THEMES[mode].mode, self.backdrop))
        self.update()

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self.update()

    def set_selected(self, selected: bool, animated: bool = True):
        self.setChecked(selected)
        self._sel.set(1.0 if selected else 0.0, animated=animated)

    def is_animating(self) -> bool:
        return self._timer.isActive()

    # --- Mouse e teclado ---

    def enterEvent(self, event):
        super().enterEvent(event)
        self._hover.set(1.0)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._hover.set(0.0)
        self._point(None)

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        self._point(event.position())

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)

    def hideEvent(self, event):
        super().hideEvent(event)
        self._timer.stop()
        self._grid.pointer = None
        self._grid.active.clear()

    def _point(self, pos: QPointF | None):
        self._grid.pointer = None if pos is None else (pos.x() - self.INSET, pos.y())
        if not animations_enabled():
            self._grid.snap()
            self.update()
        elif not self._timer.isActive():
            self._last = time.perf_counter()
            self._timer.start(refresh_interval_ms(self))

    def _tick(self):
        now = time.perf_counter()
        dt = max(0.0, min(0.034, now - self._last))
        self._last = now
        if not self._grid.step(dt):
            self._timer.stop()
        self.update()

    # --- Desenho ---

    def sizeHint(self) -> QSize:
        return QSize(self.W, self.H + self.LABEL_H)

    def _outline(self) -> QPainterPath:
        x0, y0, x1, y1, r = 1.5, 0.0, self.W - 1.5, self.H - 1.5, self.RADIUS
        path = QPainterPath(QPointF(x0, y0))
        path.lineTo(x0, y1 - r)
        path.quadTo(x0, y1, x0 + r, y1)
        path.lineTo(x1 - r, y1)
        path.quadTo(x1, y1, x1, y1 - r)
        path.lineTo(x1, y0)
        return path

    def _sample(self, dpr: float) -> QPixmap:
        """A amostra do fundo, com os cantos de baixo redondos e o alto se desfazendo."""
        w, h = self.CANVAS.width(), self.CANVAS.height()
        pm = QPixmap(round(w * dpr), round(h * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._grid.paint(p, QRectF(0, 0, w, h), dpr)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(0, -40, w, h + 40), self.CANVAS_RADIUS, self.CANVAS_RADIUS)
        fade = QLinearGradient(0, 0, 0, h)
        fade.setColorAt(0.0, QColor(0, 0, 0, 0))
        fade.setColorAt(0.3, QColor(0, 0, 0, 255))
        mask = QPixmap(pm.size())
        mask.setDevicePixelRatio(dpr)
        mask.fill(Qt.GlobalColor.transparent)
        mp = QPainter(mask)
        mp.setRenderHint(QPainter.RenderHint.Antialiasing)
        mp.fillPath(shape, fade)
        mp.end()
        p.drawPixmap(0, 0, mask)
        p.end()
        return pm

    def label_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold if self.isChecked() else QFont.Weight.Normal)
        return font

    def draw(self, p: QPainter, dpr: float, outline: float = 1.0, pour: float = 1.0, label: float = 1.0):
        """Desenha a peça inteira; os três números (0..1) são o quanto cada parte já entrou."""
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.CANVAS.width(), self.CANVAS.height()
        if pour > 0.0:
            top = h * (1.0 - pour)
            p.drawPixmap(QRectF(self.INSET, top, w, h - top), self._sample(dpr),
                         QRectF(0, top * dpr, w * dpr, (h - top) * dpr))
        sel = max(0.0, min(1.0, self._sel.value))
        hover = max(0.0, min(1.0, max(self._hover.value, 1.0 if self.hasFocus() else 0.0)))
        mute, accent = QColor(self._theme.mute), QColor(self._theme.accent)
        mute.setAlphaF(0.5 + 0.4 * hover)
        color = QColor.fromRgbF(*(a + (b - a) * sel for a, b in zip(mute.getRgbF(), accent.getRgbF())))
        width = 1.2 + 1.2 * sel
        if outline > 0.0:
            path = self._outline()
            pen = QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap)
            if outline < 1.0:
                units = path.length() / width
                pen.setDashPattern([units, units])
                pen.setDashOffset(units * (1.0 - outline))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        if label > 0.0:
            ink = QColor(self._theme.text if self.isChecked() else self._theme.mute)
            ink.setAlphaF(label)
            p.setPen(ink)
            p.setFont(self.label_font())
            p.drawText(QRectF(0, self.H + LABEL_RISE_PX * (1.0 - label), self.W, self.LABEL_H),
                       int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom), self.text())
            if self.hasFocus():   # o foco do teclado não depende só do contorno
                tw = QFontMetrics(self.label_font()).horizontalAdvance(self.text())
                p.setPen(QPen(accent, 1.5))
                y = self.H + self.LABEL_H - 1.0
                p.drawLine(QPointF((self.W - tw) / 2.0, y), QPointF((self.W + tw) / 2.0, y))

    def paintEvent(self, _event):
        p = QPainter(self)
        self.draw(p, self.devicePixelRatioF())
        p.end()


class ThemeOptions(CollapsibleSection):
    """Opções de um tema com modos próprios. `on_backdrop` nulo: só a linha do modo."""

    def __init__(self, themes: dict[str, HubTheme], modes: tuple, mode: str, on_mode: Callable[[str], None],
                 theme: HubTheme, backdrop: str = "", on_backdrop: Callable[[str], None] | None = None,
                 opened: bool = False, parent=None):
        self._themes = themes
        self._modes = modes
        self.mirror = False   # fechando enquanto outra abre (ver ThemeOptionsStack)
        self._mode = mode
        self._backdrop = backdrop
        self._theme = theme
        self._on_mode = on_mode
        self._on_backdrop = on_backdrop
        self._parts: list[tuple[QWidget, QPixmap]] = []
        content = QWidget()
        col = QVBoxLayout(content)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(ROWS_GAP)

        self.t_mode, self.d_mode, self.t_backdrop = QLabel(), QLabel(), QLabel()
        for title in (self.t_mode, self.t_backdrop):
            title.setStyleSheet(TITLE_CSS)
        info = QVBoxLayout()
        info.setSpacing(INFO_GAP)
        info.addWidget(self.t_mode)
        info.addWidget(self.d_mode)
        row = QHBoxLayout()
        row.setSpacing(INLINE_GAP)
        row.addLayout(info, stretch=1)
        row.setAlignment(info, Qt.AlignmentFlag.AlignVCenter)
        self.mode_group = ThemeSwatchGroup([(themes[m].mode, t(key)) for m, key in modes], self._pick_mode,
                                           theme, selected=themes[mode].mode)
        row.addWidget(self.mode_group, alignment=Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(row)

        self.thumbs: dict[str, BackdropThumb] = {}
        if on_backdrop is not None:
            row_bg = QHBoxLayout()
            row_bg.setSpacing(THUMB_GAP)
            row_bg.addWidget(self.t_backdrop, stretch=1, alignment=Qt.AlignmentFlag.AlignVCenter)
            for key, label in BACKDROP_LABELS:
                thumb = BackdropThumb(key, t(label), mode, theme)
                thumb.clicked.connect(lambda _=False, k=key: self._pick_backdrop(k))
                self.thumbs[key] = thumb
                row_bg.addWidget(thumb)
            col.addLayout(row_bg)

        super().__init__(content, gap=ROWS_GAP, opened=opened, parent=parent)
        self._select(animated=False)
        self.retranslate_ui()
        self.set_theme(theme)

    # --- Escolhas ---

    def _pick_mode(self, mode_key: str):
        mode = next(m for m, _k in self._modes if self._themes[m].mode == mode_key)
        if mode == self._mode:
            return
        self._mode = mode
        self.mode_group.set_selected(mode_key)
        self._on_mode(mode)   # fotografa o Hub e troca as cores: o nome e as miniaturas mudam em set_theme, sob a foto

    def _pick_backdrop(self, backdrop: str):
        changed = backdrop != self._backdrop
        self._backdrop = backdrop
        self._select()
        if changed:
            self._on_backdrop(backdrop)

    def _select(self, animated: bool = True):
        for key, thumb in self.thumbs.items():
            thumb.set_selected(key == self._backdrop, animated=animated)

    # --- Idioma e tema ---

    def retranslate_ui(self):
        self.t_mode.setText(t("gen_autumn_mode"))
        self.t_backdrop.setText(t("gen_autumn_backdrop"))
        for mode, key in self._modes:
            self.mode_group.set_label(self._themes[mode].mode, t(key))
        for key, label in BACKDROP_LABELS:
            if key in self.thumbs:
                self.thumbs[key].set_label(t(label))
        self._sync_mode()

    def _sync_mode(self):
        self.d_mode.setText(t(dict(self._modes)[self._mode]))
        for thumb in self.thumbs.values():
            thumb.set_mode(self._mode)

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self.d_mode.setStyleSheet(f"color: {theme.mute}; font-size: 12.5px;")
        self.mode_group.set_theme(theme)
        for thumb in self.thumbs.values():
            thumb.set_theme(theme)
        self._sync_mode()
        if self.is_animating():   # as fotos em uso são do tema antigo
            self._shoot_parts()
            self._content.hide()

    # --- Movimento (Pour) ---

    def _curve(self, opened: bool) -> QEasingCurve.Type:
        return QEasingCurve.Type.Linear   # o relógio é linear; cada peça tem a sua curva

    def _height_fraction(self) -> float:
        return self._fraction_at(max(0.0, min(1.0, self._progress)))

    def _fraction_at(self, clock: float) -> float:
        return 1.0 - EASE_HEIGHT(1.0 - clock) if self.mirror else EASE_HEIGHT(clock)

    def _progress_at(self, fraction: float) -> float:
        """Inverter no meio: o ponto do relógio que dá a altura que está na tela (bisseção; a curva só cresce)."""
        lo, hi = 0.0, 1.0
        for _ in range(24):
            mid = (lo + hi) / 2.0
            lo, hi = (mid, hi) if self._fraction_at(mid) < fraction else (lo, mid)
        return hi

    def _take_snapshot(self):
        if self._snapshot is None:
            self._content.show()
            self._place_content()
            for _ in range(2):
                self._content.layout().activate()
                QApplication.sendPostedEvents(None, QEvent.Type.Resize)
                QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self._place_content()
            self._shoot_parts()
            self._snapshot = QPixmap(1, 1)   # marca "animando"; o desenho usa as peças
        self._content.hide()

    def _shoot_parts(self):
        """Foto sem fundo de cada rótulo e círculo (o fundo é o do cartão, que pode ser o degradê)."""
        self._parts = []
        dpr = self.devicePixelRatioF()
        dots = self.mode_group.buttons.values()
        last = (self.t_backdrop,) if self.thumbs else ()
        for w in (self.t_mode, self.d_mode, *dots, *last):
            pm = QPixmap(max(1, round(w.width() * dpr)), max(1, round(w.height() * dpr)))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            w.render(pm, QPoint(0, 0), QRegion(), QWidget.RenderFlag.DrawChildren)
            self._parts.append((w, pm))

    def _settle(self):
        super()._settle()
        self._parts = []

    def _spot(self, w: QWidget) -> QPointF:
        return QPointF(w.mapTo(self._content, QPoint(0, 0))) + QPointF(0, self._gap)

    def paintEvent(self, _event):
        if self._snapshot is None:
            return
        clock = max(0.0, min(1.0, self._progress))
        p = QPainter(self)
        for i, (w, pm) in enumerate(self._parts):
            k = EASE_OUT(part(clock, i * 0.04, 0.5))
            if k > 0.0:
                p.setOpacity(k)
                p.drawPixmap(self._spot(w) + QPointF(0, RISE_PX * (1.0 - k)), pm)
        p.setOpacity(1.0)
        dpr = self.devicePixelRatioF()
        for i, thumb in enumerate(self.thumbs.values()):
            p.save()
            p.translate(self._spot(thumb))
            thumb.draw(p, dpr, outline=EASE_DRAW(part(clock, 0.05 + i * 0.08, 0.5)),
                       pour=EASE_OUT(part(clock, 0.28 + i * 0.08, 0.64)),
                       label=EASE_OUT(part(clock, 0.3 + i * 0.08, 0.4)))
            p.restore()
        p.end()


class AutumnOptions(ThemeOptions):
    def __init__(self, mode: str, backdrop: str, on_mode: Callable[[str], None], on_backdrop: Callable[[str], None],
                 theme: HubTheme, opened: bool = False, parent=None):
        super().__init__(AUTUMN_THEMES, MODES, mode, on_mode, theme, backdrop, on_backdrop, opened, parent)


class SageOptions(ThemeOptions):
    def __init__(self, mode: str, on_mode: Callable[[str], None], theme: HubTheme, opened: bool = False, parent=None):
        super().__init__(SAGE_THEMES, LIGHT_DARK, mode, on_mode, theme, opened=opened, parent=parent)


class LavenderOptions(ThemeOptions):
    def __init__(self, mode: str, on_mode: Callable[[str], None], theme: HubTheme, opened: bool = False, parent=None):
        super().__init__(LAVENDER_THEMES, LIGHT_DARK, mode, on_mode, theme, opened=opened, parent=parent)


class ThemeOptionsStack(QWidget):
    """As opções de cada tema, uma aberta por vez. Ir de um tema com opções a outro fecha uma e abre a outra juntas: a
    que fecha usa a curva espelhada, e a altura total só cresce ou só diminui."""

    def __init__(self, sections: dict[str, ThemeOptions], parent=None):
        super().__init__(parent)
        self._sections = sections
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        for section in sections.values():
            col.addWidget(section)

    def set_open(self, key: str):
        for name, section in self._sections.items():
            opening = name == key
            section.mirror = not opening and key in self._sections
            section.set_open(opening)

    def retranslate_ui(self):
        for section in self._sections.values():
            section.retranslate_ui()

    def set_theme(self, theme: HubTheme):
        for section in self._sections.values():
            section.set_theme(theme)
