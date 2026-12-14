"""
Alça de redimensionamento (3 pontos diagonais no canto inferior direito), a mesma em todos os widgets.

A COR da alça não vem do tema do app nem de uma regra por skin: vem do que está pintado embaixo dela. `GripInk`
tira uma amostra pequena do próprio widget em volta da alça (sem a alça), mede a luminância (app/core/contrast.py)
e escolhe a tinta: grafite sobre fundo claro, branco sobre fundo escuro ou de tom médio (INK_TIE). Assim funciona igual
para cartões lisos, gradientes, capas de álbum, céus animados e skins de arte importadas, sem código por widget.

Nos tons médios (o cinza do "Nublado", o roxo do Exclusivo) o grafite vence na fórmula da WCAG, mas em pontos de 3 px
se confunde com o fundo. Ali a tinta é branca, mais cheia e com uma sombra fina atrás (mais fortes quanto mais claro o
fundo).

Uso em qualquer widget:

    self._grip_ink = GripInk(self)                       # no __init__
    paint_resize_grip(p, self._grip_ink, x, y, alpha=…)  # no paintEvent, no lugar dos pontos

A primeira amostra é tomada logo depois do primeiro quadro em que a alça aparece (até lá ela não é pintada: um
quadro de diferença, imperceptível). Depois disso, a amostra é refeita de tempos em tempos enquanto a alça está à
vista; se a tinta mudar de lado, a troca é uma dissolvência de DURATION_MS (a mesma das trocas de tema), nunca um corte.
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from typing import Optional

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QCursor, QPainter
from PySide6.QtWidgets import QWidget

from app.core import desktop_layer
from app.core.clock_animation import ClockAnimation
from app.core.contrast import image_luminance, luminance_of, pick_ink
from app.core.theme_crossfade import DURATION_MS
from app.core.widget_animator import animations_enabled

LIGHT_INK = QColor(255, 255, 255)
DARK_INK = QColor(36, 36, 40)   # grafite: mais macio que o preto, a mesma tinta escura que a alça já usava
_INKS = {"light": LIGHT_INK, "dark": DARK_INK}
_LUM = {"light": luminance_of(LIGHT_INK), "dark": luminance_of(DARK_INK)}

REFRESH_S = 0.75     # de quanto em quanto tempo a amostra é refeita enquanto a alça está à vista
HYSTERESIS = 1.12    # a outra tinta só vence com 12% a mais de contraste (fundo perto do empate não pisca)
INK_TIE = 0.50       # luminância do fundo em que grafite e branco empatam (acima dela, grafite)
SHADE_FROM = 0.18    # fundo a partir do qual o branco ganha sombra; ela chega ao máximo em INK_TIE
SHADE_ALPHA = 0.42   # opacidade máxima da sombra, relativa à dos pontos
SHADE_SOLID = 0.80   # com a sombra no máximo, quanto do que falta para o branco ficar opaco é preenchido
SHADE_GROW = 1.0     # px que a sombra passa do ponto, de cada lado
SHADE_STEP = 0.08    # mudança de sombra menor que esta não vale um quadro novo
SAMPLE_PAD = 4.0     # px além dos pontos, de cada lado, que entram na amostra


def paint_resize_dots(
    painter: QPainter,
    grip_x: float,
    grip_y: float,
    color: QColor,
    alpha: int = 145,
    scale: float = 1.0,
    radius: float = 1.4,
    spacing: float = 4.2,
    shade: float = 0.0,
) -> None:
    """
    Desenha os 3 pontos diagonais no canto inferior direito ancorados em (grip_x, grip_y):
    um ponto no vértice (grip_x, grip_y), um à esquerda e um acima.
    `shade` (0..1): força da sombra fina atrás dos pontos (ver `shade_for`).
    """
    col = QColor(color)
    alpha = alpha + (255 - alpha) * SHADE_SOLID * max(0.0, min(1.0, shade))   # no tom médio o branco fica mais cheio
    col.setAlpha(max(0, min(255, int(round(col.alphaF() * alpha)))))

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)

    r = radius * scale
    step = spacing * scale
    centers = (QPointF(grip_x, grip_y), QPointF(grip_x - step, grip_y), QPointF(grip_x, grip_y - step))
    if shade > 0.0:
        soft = QColor(DARK_INK)
        soft.setAlphaF(col.alphaF() * SHADE_ALPHA * min(1.0, shade))
        painter.setBrush(QBrush(soft))
        for c in centers:
            painter.drawEllipse(c, r + SHADE_GROW * scale, r + SHADE_GROW * scale)
    painter.setBrush(QBrush(col))
    for c in centers:
        painter.drawEllipse(c, r, r)
    painter.restore()


def shade_for(side: str, background: float) -> float:
    """Força (0..1) da sombra atrás dos pontos: só na tinta branca, crescendo do fundo escuro ao de tom médio."""
    if side != "light":
        return 0.0
    return max(0.0, min(1.0, (background - SHADE_FROM) / (INK_TIE - SHADE_FROM)))


def grip_footprint(grip_x: float, grip_y: float, scale: float = 1.0, radius: float = 1.4,
                   spacing: float = 4.2) -> QRectF:
    """Retângulo que os 3 pontos ocupam, com folga (SAMPLE_PAD), nas coordenadas do pintor."""
    reach = (spacing + radius) * scale + SAMPLE_PAD
    tail = radius * scale + SAMPLE_PAD
    return QRectF(grip_x - reach, grip_y - reach, reach + tail, reach + tail)


class GripInk:
    """Tinta da alça de UM widget, decidida pela luminância do que está pintado embaixo dela."""

    def __init__(self, widget: QWidget):
        self._widget = widget
        self._side: Optional[str] = None       # 'light' / 'dark'; None = ainda sem amostra
        self._from_side: Optional[str] = None  # lado de onde a dissolvência em curso parte
        self._shade = self._from_shade = 0.0   # sombra atrás dos pontos: a de agora e a de onde ela parte
        self._mix = 1.0                        # 0..1 da dissolvência (1 = só a tinta atual)
        self._region: Optional[QRectF] = None  # área amostrada, em coordenadas do widget
        self._sampled_at = -1e9
        self._pending = False
        self.sampling = False                  # True durante a amostra: a alça não se pinta na própria foto
        self._anim = ClockAnimation(widget)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setDuration(DURATION_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_mix)

    # --- Leitura ---

    @property
    def side(self) -> Optional[str]:
        return self._side

    def color(self) -> Optional[QColor]:
        """Tinta de agora (no meio da dissolvência, a mistura das duas); None antes da primeira amostra."""
        if self._side is None:
            return None
        to = _INKS[self._side]
        if self._from_side is None or self._mix >= 1.0:
            return QColor(to)
        frm, k = _INKS[self._from_side], self._mix
        return QColor(
            round(frm.red() + (to.red() - frm.red()) * k),
            round(frm.green() + (to.green() - frm.green()) * k),
            round(frm.blue() + (to.blue() - frm.blue()) * k),
        )

    def shade(self) -> float:
        """Força da sombra de agora (segue a mesma dissolvência da tinta)."""
        return self._from_shade + (self._shade - self._from_shade) * self._mix

    # --- Amostra ---

    def watch(self, region: QRectF) -> None:
        """Chamado a cada quadro em que a alça aparece (`region` em coordenadas do widget). Agenda uma amostra,
        fora da pintura, se ainda não há uma ou se a última envelheceu. Mudar de lugar (redimensionar arrastando)
        não força amostra: o canto do cartão continua o mesmo fundo, e amostrar a cada quadro dobraria a pintura."""
        self._region = QRectF(region)
        stale = time.monotonic() - self._sampled_at >= REFRESH_S
        if (self._side is None or stale) and not self._pending:
            self._pending = True
            QTimer.singleShot(0, self._refresh_later)

    def _refresh_later(self) -> None:
        self._pending = False
        try:
            if self._widget.isVisible():
                self.refresh()
        except RuntimeError:   # o widget foi destruído antes do tique
            pass

    def refresh(self) -> Optional[str]:
        """Amostra agora a área da alça (sem a alça) e atualiza a tinta. Devolve o lado escolhido."""
        if self._region is None:
            return self._side
        rect = self._region.toAlignedRect().intersected(self._widget.rect())
        if rect.isEmpty():
            return self._side
        self.sampling = True
        try:
            image = self._widget.grab(rect).toImage()
        finally:
            self.sampling = False
        self._sampled_at = time.monotonic()
        lum = image_luminance(image)
        if lum is None:   # nada opaco embaixo da alça: mantém o que havia (ou branco, a tinta de sempre)
            self._set_side(self._side or "light", self._shade)
            return self._side
        side = pick_ink(lum, _LUM["light"], _LUM["dark"], current=self._side, hysteresis=HYSTERESIS,
                        tie=INK_TIE)
        self._set_side(side, shade_for(side, lum))
        return side

    def _set_side(self, side: str, shade: float = 0.0) -> None:
        if side == self._side and abs(shade - self._shade) < SHADE_STEP:
            return
        shade_now = self.shade()
        previous, self._side = self._side, side
        self._from_shade, self._shade = shade_now, shade
        if previous is None or not animations_enabled():
            # Primeira tinta (a alça ainda não foi vista) ou sem animações do Windows: direto
            self._anim.stop()
            self._from_side, self._mix = None, 1.0
        else:
            self._from_side, self._mix = (previous if previous != side else None), 0.0
            self._anim.stop()
            self._anim.start()
        self._widget.update()

    def _on_mix(self, value) -> None:
        self._mix = float(value)
        if self._mix >= 1.0:
            self._from_side = None
        self._widget.update()


def paint_resize_grip(
    painter: QPainter,
    ink: GripInk,
    grip_x: float,
    grip_y: float,
    alpha: int = 145,
    scale: float = 1.0,
    radius: float = 1.4,
    spacing: float = 4.2,
) -> None:
    """Pinta a alça com a tinta que `ink` mediu embaixo dela (e pede uma amostra nova quando precisa)."""
    if ink.sampling:
        return
    ink.watch(painter.transform().mapRect(grip_footprint(grip_x, grip_y, scale, radius, spacing)))
    color = ink.color()
    if color is None:
        return
    paint_resize_dots(painter, grip_x, grip_y, color, alpha=alpha, scale=scale, radius=radius, spacing=spacing,
                      shade=ink.shade())


# --- Sincronização compartilhada de cursor & hover da alça (Windows WM_SETCURSOR + enterEvent) ---

_WM_SETCURSOR, _HTCLIENT = 0x0020, 1
_IDC_ARROW, _IDC_SIZENWSE, _IDC_SIZENS, _IDC_NO, _IDC_HAND = 32512, 32642, 32645, 32648, 32649
_STANDARD_WIN32_CURSORS = {
    Qt.CursorShape.ArrowCursor: _IDC_ARROW,
    Qt.CursorShape.SizeFDiagCursor: _IDC_SIZENWSE,
    Qt.CursorShape.SizeVerCursor: _IDC_SIZENS,
    Qt.CursorShape.ForbiddenCursor: _IDC_NO,
    Qt.CursorShape.PointingHandCursor: _IDC_HAND,
}
_ACTIVE_NON_RESIZE_CURSORS = (
    Qt.CursorShape.PointingHandCursor,
    Qt.CursorShape.OpenHandCursor,
    Qt.CursorShape.ClosedHandCursor,
    Qt.CursorShape.SizeVerCursor,
    Qt.CursorShape.ForbiddenCursor,
)
_QT_CURSOR_HANDLES: dict[Qt.CursorShape, int] = {}


def _win32_cursor_handle(shape: Qt.CursorShape) -> int | None:
    """Retorna o HCURSOR do Windows para o formato pedido (padrão do SO ou mão aberta/fechada do Qt)."""
    user32 = ctypes.windll.user32
    idc = _STANDARD_WIN32_CURSORS.get(shape)
    if idc is not None:
        user32.LoadCursorW.restype = wintypes.HANDLE
        return user32.LoadCursorW(None, ctypes.c_void_p(idc))
    if shape in (Qt.CursorShape.OpenHandCursor, Qt.CursorShape.ClosedHandCursor):
        cached = _QT_CURSOR_HANDLES.get(shape)
        if cached:
            return cached
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is None:
            return None
        user32.GetCursor.restype = wintypes.HANDLE
        user32.CopyIcon.argtypes = [wintypes.HANDLE]
        user32.CopyIcon.restype = wintypes.HANDLE
        app.setOverrideCursor(shape)
        try:
            raw = user32.GetCursor()
            copied = user32.CopyIcon(raw) if raw else None
        finally:
            app.restoreOverrideCursor()
        if copied:
            _QT_CURSOR_HANDLES[shape] = copied
            return copied
    return None


def _apply_win32_cursor(shape: Qt.CursorShape) -> bool:
    handle = _win32_cursor_handle(shape)
    if not handle:
        return False
    ctypes.windll.user32.SetCursor(handle)
    return True


class ResizeCursorMixin:
    """
    Mixin polimórfico herdado por TODAS as bases de janela flutuante (`FloatingCard`, `BaseMusicSkin`,
    `BaseTimerSkin` e qualquer widget futuro):
    - Sincroniza o cursor do Windows em `WM_SETCURSOR (HTCLIENT)` (corrige janelas translúcidas sem `hCursor`
      quando o mouse entra de fora para dentro diretamente na alça, após menu de contexto ou troca de skin).
    - Garante avaliação imediata de hover/cursor em `enterEvent` via gancho `_on_hover_point(pos)`.
    """

    def is_resizing_now(self) -> bool:
        return bool(getattr(self, "_is_resizing", False))

    def is_in_resize_grip(self, pos: QPointF) -> bool:
        fn = getattr(self, "get_resize_grip_rect", None)
        return bool(fn is not None and fn().contains(pos))

    def _on_hover_point(self, pos: QPointF) -> None:
        """Hook sobrescrito por cada família de janela para atualizar hover/cursor ao entrar ou mover o mouse."""

    def _sync_enter_hover(self, event) -> None:
        """Avalia hover/cursor no ponto exato em que o mouse entra no widget (evita cursor atrasado vindo de fora)."""
        pos = event.position() if hasattr(event, "position") else QPointF(self.mapFromGlobal(QCursor.pos()))
        self._on_hover_point(QPointF(pos))

    def _wanted_cursor_shape(self, local_pos: QPointF) -> Qt.CursorShape:
        if self.is_resizing_now() or self.is_in_resize_grip(local_pos):
            return Qt.CursorShape.SizeFDiagCursor
        shape = self.cursor().shape()
        if shape in _ACTIVE_NON_RESIZE_CURSORS:
            return shape
        return Qt.CursorShape.ArrowCursor

    def _apply_native_cursor(self, shape: Qt.CursorShape) -> bool:
        return _apply_win32_cursor(shape)

    def finish_interactive_resize(self, target_size: Optional[tuple[float, float]] = None) -> None:
        """
        Pós-redimensionamento compartilhado por todas as janelas de widget (alça do canto ou controle do Hub):
        encerra a sessão de resize ao vivo (gravando eventual ajuste de borda) e garante que o cartão
        (com pontas/figurinhas) fique inteiro dentro do monitor.
        """
        if not self.isVisible():
            return
        from app.core.anchor_manager import anchor_manager
        mgr = anchor_manager()
        mgr.end_live_resize(self, persist=True)
        mgr.keep_on_screen(self, target_size=target_size)

    def _handle_wm_setcursor(self, message) -> bool:
        if not desktop_layer.IS_WINDOWS:
            return False
        try:
            msg = wintypes.MSG.from_address(int(message))
            if msg.message != _WM_SETCURSOR or (int(msg.lParam) & 0xFFFF) != _HTCLIENT:
                return False
            shape = self._wanted_cursor_shape(QPointF(self.mapFromGlobal(QCursor.pos())))
            return self._apply_native_cursor(shape)
        except (TypeError, ValueError, OSError, AttributeError):
            return False
