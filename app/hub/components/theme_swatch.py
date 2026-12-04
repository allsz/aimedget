"""
Seletor circular de modo de aparência (Claro, Escuro, OLED e Sistema) — estilo Fan & Bloom (280ms).

Cada opção é um círculo preenchido com a cor de fundo real do modo correspondente:
- Claro: THEME_LIGHT.bg
- Escuro: THEME_DARK.bg
- OLED: THEME_TRUE_DARK.bg
- Sistema: metade Claro (canto superior esquerdo) e metade Escuro (canto inferior direito) em diagonal 50/50.
- Outono (e os três modos dele): o pôr do sol em degradê, de cima para baixo.

Física Fan & Bloom (280ms):
- Círculos sobrepostos em pilha horizontal com recorte na cor do card.
- Hover eleva o círculo (-8px, escala 1.14×) e abre os vizinhos em leque radial (±11px, arco suave e rotação ±7°).
- Selecionar um modo aplica um pop elástico no próprio círculo mantendo a ordem fixa das opções.
"""

from dataclasses import dataclass
import time
from typing import Callable, Iterable, Tuple

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QAbstractButton, QWidget

from app.hub.components.dot_field import surface_color
from app.hub.components.tab_pill import Blend
from app.hub.theme import HubTheme, THEME_DARK, THEME_LIGHT, THEME_TRUE_DARK


# --- Física de mola (Fan & Bloom @ 280ms) ---------------------------------------------------------

DURATION_MS = 280.0
SPEED_SCALE = 320.0 / DURATION_MS   # ~1.143× sobre a referência de 320ms

K_SLIDE, C_SLIDE = 250.0, 20.0
K_LIFT, C_LIFT = 300.0, 18.0
K_POP, C_POP = 480.0, 16.0

SLOT_GAP = 31.0
LIFT_Y = -8.0
LEAN_AMP = 11.0
ROT_AMP = 7.0
SCALE_HOVER = 1.14
SCALE_PRESS = 0.94


# Degradês (posição, cor) dos círculos do Outono, da Sálvia e dos modos da Lavanda, do alto para a base
GRADIENT_FILLS = {
    "autumn": ((0.0, "#24160F"), (0.30, "#5D2E1C"), (0.55, "#A45631"), (0.78, "#D38D5C"), (1.0, "#EAC08C")),
    "autumn_light": ((0.20, "#FFF8EC"), (0.60, "#F3D6AE"), (1.0, "#D99B68")),
    "autumn_dark": ((0.10, "#24160F"), (0.40, "#5D2E1C"), (0.70, "#A45631"), (1.0, "#EAC08C")),
    "autumn_oled": ((0.35, "#000000"), (0.60, "#24160F"), (1.0, "#A45631")),
    "sage": ((0.0, "#F2F4F2"), (0.45, "#B9C6B7"), (1.0, "#576E54")),
    "sage_light": ((0.30, "#F2F4F2"), (1.0, "#B9C6B7")),
    "sage_dark": ((0.25, "#172016"), (1.0, "#576E54")),
    "lavender_light": ((0.30, "#FFFFFF"), (1.0, "#CFBDF2")),
    "lavender_dark": ((0.25, "#1D1624"), (1.0, "#5F3F86")),
}


@dataclass
class _Spring:
    x: float
    t: float
    k: float
    c: float
    v: float = 0.0

    def step(self, dt: float) -> None:
        a = -self.k * (self.x - self.t) - self.c * self.v
        self.v += a * dt
        self.x += self.v * dt

    def snap(self, val: float) -> None:
        self.x = val
        self.t = val
        self.v = 0.0

    def settled(self) -> bool:
        return abs(self.x - self.t) < 0.015 and abs(self.v) < 0.05


class ThemeSwatchButton(QAbstractButton):
    """Botão circular que mostra a cor real do modo de aparência."""

    HIT_SIZE = 40
    CUTOUT_DIAMETER = 34.0
    SWATCH_DIAMETER = 26.0
    RING_WIDTH = 2.0
    RING_GAP = 2.0

    hoveredChanged = Signal(bool)

    def __init__(self, mode: str, label: str, theme: HubTheme = THEME_LIGHT, parent=None):
        super().__init__(parent)
        self._mode = mode
        self._theme = theme
        self._selected = False
        self._pressed = False
        self._render_scale = 1.0
        self._render_rot = 0.0
        self._sel_blend = Blend(0.0, self.update, self)
        self._hover_blend = Blend(0.0, self.update, self)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFixedSize(self.HIT_SIZE, self.HIT_SIZE)
        self.setProperty("selected", "false")
        self.set_label(label)

    @property
    def mode(self) -> str:
        return self._mode

    def set_label(self, label: str):
        self.setToolTip(label)
        self.setAccessibleName(label)

    def set_selected(self, selected: bool, animated: bool = True):
        self._selected = bool(selected)
        self.setProperty("selected", "true" if self._selected else "false")
        self._sel_blend.set(1.0 if self._selected else 0.0, animated=animated)

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self.update()

    def set_render_transform(self, scale: float, rot_deg: float = 0.0):
        if abs(self._render_scale - scale) > 0.001 or abs(self._render_rot - rot_deg) > 0.02:
            self._render_scale = scale
            self._render_rot = rot_deg
            self.update()

    def sizeHint(self) -> QSize:
        return QSize(self.HIT_SIZE, self.HIT_SIZE)

    def enterEvent(self, event):
        super().enterEvent(event)
        self._hover_blend.set(1.0)
        self.hoveredChanged.emit(True)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._hover_blend.set(0.0)
        self.hoveredChanged.emit(False)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.hoveredChanged.emit(True)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.hoveredChanged.emit(False)

    def mousePressEvent(self, event):
        self._pressed = True
        self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def _swatch_rect(self) -> QRectF:
        inset = (self.HIT_SIZE - self.SWATCH_DIAMETER) / 2.0
        return QRectF(inset, inset, self.SWATCH_DIAMETER, self.SWATCH_DIAMETER)

    def _cutout_rect(self) -> QRectF:
        inset = (self.HIT_SIZE - self.CUTOUT_DIAMETER) / 2.0
        return QRectF(inset, inset, self.CUTOUT_DIAMETER, self.CUTOUT_DIAMETER)

    def _ring_rect(self) -> QRectF:
        r = self._swatch_rect()
        expand = self.RING_GAP + self.RING_WIDTH / 2.0
        return r.adjusted(-expand, -expand, expand, expand)

    def _inner_border_color(self) -> QColor:
        if self._mode in ("light", "lavender", "lavender_light", "autumn_light", "sage", "sage_light"):
            return QColor(0, 0, 0, 44)
        if self._mode in ("dark", "true_dark", "autumn", "autumn_dark", "autumn_oled", "sage_dark", "lavender_dark"):
            return QColor(255, 255, 255, 62) if self._theme.is_dark else QColor(0, 0, 0, 40)
        return QColor(255, 255, 255, 56) if self._theme.is_dark else QColor(0, 0, 0, 48)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        eff_scale = self._render_scale * (SCALE_PRESS if self._pressed else 1.0)
        if abs(eff_scale - 1.0) > 0.001 or abs(self._render_rot) > 0.02:
            c = self.HIT_SIZE / 2.0
            p.translate(c, c)
            if abs(self._render_rot) > 0.02:
                p.rotate(self._render_rot)
            if abs(eff_scale - 1.0) > 0.001:
                p.scale(eff_scale, eff_scale)
            p.translate(-c, -c)

        swatch = self._swatch_rect()
        cutout = self._cutout_rect()
        ring = self._ring_rect()

        # 0. Recorte circular na cor da superfície do card (separa círculos sobrepostos)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(surface_color(self, self._theme))
        p.drawEllipse(cutout)

        # 1. Anel externo de seleção / foco / hover
        sel = max(0.0, min(1.0, self._sel_blend.value))
        hov = max(0.0, min(1.0, self._hover_blend.value))

        if sel > 0.01:
            ring_color = QColor(self._theme.accent)
            ring_color.setAlphaF(sel)
            p.setPen(QPen(ring_color, self.RING_WIDTH))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(ring)
        elif self.hasFocus():
            ring_color = QColor(self._theme.accent)
            ring_color.setAlphaF(0.75)
            p.setPen(QPen(ring_color, 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(ring)
        elif hov > 0.01:
            hover_color = QColor(self._theme.mute)
            hover_color.setAlphaF(0.45 * hov)
            p.setPen(QPen(hover_color, 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(ring)

        # 2. Preenchimento circular do modo
        clip = QPainterPath()
        clip.addEllipse(swatch)
        p.save()
        p.setClipPath(clip)
        p.setPen(Qt.PenStyle.NoPen)

        if self._mode == "light":
            p.setBrush(QColor(THEME_LIGHT.bg))
            p.drawRect(swatch)
        elif self._mode == "lavender":
            p.setBrush(QColor("#CFBDF2"))
            p.drawRect(swatch)
        elif self._mode == "dark":
            p.setBrush(QColor(THEME_DARK.bg))
            p.drawRect(swatch)
        elif self._mode == "true_dark":
            p.setBrush(QColor(THEME_TRUE_DARK.bg))
            p.drawRect(swatch)
        elif self._mode in GRADIENT_FILLS:
            grad = QLinearGradient(swatch.topLeft(), swatch.bottomLeft())
            for pos, color in GRADIENT_FILLS[self._mode]:
                grad.setColorAt(pos, QColor(color))
            p.setBrush(grad)
            p.drawRect(swatch)
        else:
            # Sistema: 50% Claro (canto superior esquerdo) + 50% Escuro (canto inferior direito) em diagonal
            p.setBrush(QColor(THEME_LIGHT.bg))
            p.drawRect(swatch)
            dark_half = QPolygonF([
                QPointF(swatch.right(), swatch.top()),
                QPointF(swatch.right(), swatch.bottom()),
                QPointF(swatch.left(), swatch.bottom()),
            ])
            p.setBrush(QColor(THEME_DARK.bg))
            p.drawPolygon(dark_half)
        p.restore()

        # 3. Filete interno sutil para separar o círculo do fundo do card
        p.setPen(QPen(self._inner_border_color(), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(swatch.adjusted(0.5, 0.5, -0.5, -0.5))
        p.end()


@dataclass
class _SwatchSlot:
    key: str
    btn: ThemeSwatchButton
    x: _Spring
    y: _Spring
    k: _Spring
    lean: _Spring
    rot: _Spring


class ThemeSwatchGroup(QWidget):
    """Pilha de círculos de aparência com física Fan & Bloom (280ms)."""

    SIDE_PAD = 14
    TOP_PAD = 10
    BOTTOM_PAD = 4

    def __init__(
        self,
        items: Iterable[Tuple[str, str]],
        on_pick: Callable[[str], None],
        theme: HubTheme = THEME_LIGHT,
        selected: str | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._theme = theme
        self._buttons: dict[str, ThemeSwatchButton] = {}
        self._slots: list[_SwatchSlot] = []
        self._selected: str | None = None
        self._hovered_key: str | None = None

        for idx, (key, label) in enumerate(items):
            btn = ThemeSwatchButton(key, label, theme=theme, parent=self)
            btn.clicked.connect(lambda _=False, k=key: on_pick(k))
            btn.hoveredChanged.connect(lambda on, k=key: self._on_hover_changed(k, on))
            self._buttons[key] = btn
            slot = _SwatchSlot(
                key=key,
                btn=btn,
                x=_Spring(idx * SLOT_GAP, idx * SLOT_GAP, K_SLIDE, C_SLIDE),
                y=_Spring(0.0, 0.0, K_LIFT, C_LIFT),
                k=_Spring(1.0, 1.0, K_POP, C_POP),
                lean=_Spring(0.0, 0.0, K_LIFT, C_LIFT),
                rot=_Spring(0.0, 0.0, K_LIFT, C_LIFT),
            )
            self._slots.append(slot)

        n = max(1, len(self._slots))
        w = int(self.SIDE_PAD * 2 + (n - 1) * SLOT_GAP + ThemeSwatchButton.HIT_SIZE)
        h = int(self.TOP_PAD + ThemeSwatchButton.HIT_SIZE + self.BOTTOM_PAD)
        self.setFixedSize(w, h)

        self._last_t = time.perf_counter()
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

        if selected is not None:
            self.set_selected(selected, animated=False)
        else:
            self._apply_targets(snap=True)
            self._apply_geometry()
            self._update_z_order()

    @property
    def buttons(self) -> dict[str, ThemeSwatchButton]:
        return self._buttons

    def button(self, key: str) -> ThemeSwatchButton:
        return self._buttons[key]

    def set_label(self, key: str, label: str):
        if key in self._buttons:
            self._buttons[key].set_label(label)

    def set_selected(self, key: str | None, animated: bool = True):
        self._selected = key
        for k, btn in self._buttons.items():
            btn.set_selected(k == key, animated=animated)

        if animated and key is not None:
            slot = next((s for s in self._slots if s.key == key), None)
            if slot is not None:
                slot.k.x = 0.84
                slot.k.v = 0.0
                slot.k.t = 1.0

        self._apply_targets(snap=not animated)
        self._update_z_order()
        if animated:
            self._ensure_running()
        else:
            self._apply_geometry()

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        for btn in self._buttons.values():
            btn.set_theme(theme)

    def _on_hover_changed(self, key: str, is_hovered: bool):
        if is_hovered:
            self._hovered_key = key
        elif self._hovered_key == key:
            self._hovered_key = None
        self._apply_targets(snap=False)
        self._update_z_order()
        self._ensure_running()

    def _apply_targets(self, snap: bool = False):
        hi = next((i for i, s in enumerate(self._slots) if s.key == self._hovered_key), -1)
        for i, s in enumerate(self._slots):
            tx = i * SLOT_GAP
            if hi < 0:
                ty = 0.0
                tlean = 0.0
                trot = 0.0
                tk = 1.0
            elif i == hi:
                ty = LIFT_Y
                tlean = 0.0
                trot = 0.0
                tk = SCALE_HOVER
            else:
                dist = abs(i - hi)
                direction = -1.0 if i < hi else 1.0
                ty = min(0.0, -2.0 + dist * 1.2)
                tlean = direction * max(0.0, LEAN_AMP - (dist - 1) * (LEAN_AMP * 0.35))
                trot = direction * min(12.0, dist * ROT_AMP * 0.65)
                tk = 1.0

            if snap:
                s.x.snap(tx)
                s.y.snap(ty)
                s.lean.snap(tlean)
                s.rot.snap(trot)
                s.k.snap(tk)
            else:
                s.x.t = tx
                s.y.t = ty
                s.lean.t = tlean
                s.rot.t = trot
                s.k.t = tk

    def _update_z_order(self):
        for s in reversed(self._slots):
            s.btn.raise_()
        if self._selected in self._buttons:
            self._buttons[self._selected].raise_()
        if self._hovered_key in self._buttons:
            self._buttons[self._hovered_key].raise_()

    def _apply_geometry(self):
        for s in self._slots:
            px = int(round(self.SIDE_PAD + s.x.x + s.lean.x))
            py = int(round(self.TOP_PAD + s.y.x))
            s.btn.move(px, py)
            s.btn.set_render_transform(max(0.05, s.k.x), s.rot.x)

    def _ensure_running(self):
        if not self._timer.isActive():
            self._last_t = time.perf_counter()
            self._timer.start()

    def _tick(self):
        now = time.perf_counter()
        raw_dt = min(now - self._last_t, 1.0 / 24.0)
        self._last_t = now
        dt = raw_dt * SPEED_SCALE

        sub = 4
        sub_dt = dt / sub
        for _ in range(sub):
            for s in self._slots:
                s.x.step(sub_dt)
                s.y.step(sub_dt)
                s.k.step(sub_dt)
                s.lean.step(sub_dt)
                s.rot.step(sub_dt)

        self._apply_geometry()

        if all(
            s.x.settled() and s.y.settled() and s.k.settled() and s.lean.settled() and s.rot.settled()
            for s in self._slots
        ):
            for s in self._slots:
                s.x.snap(s.x.t)
                s.y.snap(s.y.t)
                s.k.snap(s.k.t)
                s.lean.snap(s.lean.t)
                s.rot.snap(s.rot.t)
            self._apply_geometry()
            self._timer.stop()
