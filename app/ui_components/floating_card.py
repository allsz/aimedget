"""
FloatingCard - Container reutilizável de cartão flutuante da suíte Aimedget.

Compartilhado por widgets de cartão (Clima, Desempenho, etc.):
- Dimensões de referência (300x262, raio 27), sombra suave com transição ao fixar no desktop.
- Arraste livre entre monitores, redimensionamento proporcional pelo canto inferior direito e presets de escala.
- Fixação na área de trabalho (`desktop_layer` + `DesktopPinGuard` + `show_desktop_watcher`) com onda de pontos.
- Relógio de quadros sob demanda: só roda enquanto há animação ativa (custo zero parado).
"""

import math
import time
from ctypes import wintypes
from typing import Optional

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from app.core import desktop_layer
from app.core.anchor_manager import anchor_manager
from app.core.desktop_pin_guard import DesktopPinGuard
from app.core.position_glide import glide_widget_to
from app.core.refresh_rate import refresh_hz, refresh_interval_ms
from app.core.scale_animator import ScaleAnimator
from app.core import screen_watcher
from app.core.screen_metrics import get_screen_scale_ratio
from app.core.show_desktop_watcher import show_desktop_watcher
from app.core.typography import init_app_font
from app.core.widget_animator import AnimatedSkinMixin, animations_enabled
from app.core.window_occlusion import window_occlusion_watcher
from app.core.frame_clock import FrameTimer
from app.ui_components.resize_grip import GripInk, ResizeCursorMixin, paint_resize_grip
from app.core.theme_crossfade import (
    DURATION_MS as THEME_FADE_MS,
    SHRINK as THEME_FADE_SHRINK,
    ease_in_out_cubic as mode_ease,
    ease_out_cubic,
)

CARD_W = 300.0
CARD_H = 262.0
CARD_RADIUS = 27.0

SCALES = (0.85, 1.0, 1.2)
APPEAR_MS, HIDE_MS = 200, 160
MIN_SCALE, MAX_SCALE = 0.7, 1.6
GRIP = 22.0
SHADOW = 18.0
MIN_FRAME_MS = 16
AMBIENT_FRAME_MS = 33
# Modo ambiente adaptável (`ambient_interval_ms`): o cartão parado só redesenha quando algo andou o bastante para se
# ver. Nada anda mais que AMBIENT_STEP_PX (px de tela) entre dois quadros; no mais lento, AMBIENT_MAX_MS.
AMBIENT_STEP_PX = 0.35
AMBIENT_MAX_MS = 100
SCREEN_MARGIN = 24

# Formato livre (skins mínimas): largura e altura do desenho seguem o canto, cada uma por si; a escala é só o texto
FREE_MIN = (150.0, 110.0)
FREE_MAX = (720.0, 600.0)
FREE_SNAP_PX = 8.0   # px de tela: o canto gruda na largura/altura dos vizinhos

# Onda de pontos ao fixar/soltar da área de trabalho
WAVE_DUR = 0.750
WAVE_GAP = 5.0
WAVE_BAND = 0.35
WAVE_SWITCH_AT = 0.5
SETTLE_DUR = 0.300
WAVE_LEVELS = 12


def ease_in_out_cubic(x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    if x < 0.5:
        return 4.0 * x * x * x
    return 1.0 - ((-2.0 * x + 2.0) ** 3) / 2.0


def card_path(w: float = CARD_W, h: float = CARD_H, radius: float = CARD_RADIUS) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, w, h), radius, radius)
    return path


def paint_dot_wave(
    p: QPainter,
    rect: QRectF,
    progress: float,
    gap: float = WAVE_GAP,
    band: float = WAVE_BAND,
    card_w: float = CARD_W,
    card_h: float = CARD_H,
    radius: float = CARD_RADIUS,
):
    """Faixa diagonal de pontos brancos que atravessa o cartão ao fixar/soltar do desktop."""
    if not 0.0 < progress < 1.0:
        return
    s = rect.width() / card_w
    front = -band + ease_in_out_cubic(progress) * (1.0 + 2.0 * band)
    r_max = gap * 0.42
    levels = [[] for _ in range(WAVE_LEVELS + 1)]
    diag = card_w + card_h
    y = gap / 2.0
    while y < card_h + gap:
        x_lo = max(gap / 2.0, (front - band) * diag - y)
        x_hi = min(card_w + gap, (front + band) * diag - y)
        if x_lo < x_hi:
            x = gap / 2.0 + math.ceil((x_lo - gap / 2.0) / gap) * gap
            while x < x_hi:
                u = (front - (x + y) / diag) / band
                if abs(u) < 1.0:
                    k = math.cos(u * math.pi / 2.0)
                    level = int(round(k * WAVE_LEVELS))
                    if level > 0:
                        levels[level].append((x, y))
                x += gap
        y += gap

    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(rect.topLeft())
    p.scale(s, s)
    p.setClipPath(card_path(card_w, card_h, radius))
    p.setPen(Qt.PenStyle.NoPen)
    for level, points in enumerate(levels):
        if not points:
            continue
        k = level / WAVE_LEVELS
        p.setBrush(QColor(255, 255, 255, int(0.9 * k * 255)))
        dot_r = r_max * k
        for x, y in points:
            p.drawEllipse(QPointF(x, y), dot_r, dot_r)
    p.restore()


# --- Utilitários compartilhados de posicionamento multi-monitor ---


def is_rect_on_screen(x: int, y: int, w: int, h: int) -> bool:
    """Confere se pelo menos uma parte utilizável do cartão cabe em algum monitor conectado."""
    app = QApplication.instance()
    if not app:
        return True
    rect = QRect(x, y, max(1, w), max(1, h))
    for screen in app.screens():
        inter = screen.geometry().intersected(rect)
        if inter.width() >= min(w, 50) and inter.height() >= min(h, 50):
            return True
    return False


def place_card_default(card: "FloatingCard", margin: int = SCREEN_MARGIN):
    """Posiciona o cartão no canto superior direito da tela principal."""
    app = QApplication.instance()
    if app and app.primaryScreen():
        geo = app.primaryScreen().availableGeometry()
        w, _h = card.card_size()
        card.move_card_to(geo.right() - w - margin + 1, geo.y() + margin)


def restore_card_position(
    card: "FloatingCard",
    remember: bool,
    saved_pos,
    margin: int = SCREEN_MARGIN,
):
    """Restaura a posição salva (em qualquer monitor) ou cai na posição padrão."""
    if remember and isinstance(saved_pos, (list, tuple)) and len(saved_pos) >= 2:
        w, h = card.card_size()
        x, y = int(saved_pos[0]), int(saved_pos[1])
        if is_rect_on_screen(x, y, w, h):
            card.move_card_to(x, y)
            return
    place_card_default(card, margin=margin)


def ambient_interval_ms(widget: QWidget | None, speed_px_s: float) -> int:
    """
    Intervalo do modo ambiente para um movimento de pico `speed_px_s` (px de tela por segundo): o mais longo em que
    nada anda mais que AMBIENT_STEP_PX entre dois quadros, entre AMBIENT_FRAME_MS e AMBIENT_MAX_MS, num número
    inteiro de vblanks do monitor (o relógio bate preso a ele, sem alternar 4 e 5 vblanks). `inf` (chuva, neve,
    raio) = AMBIENT_FRAME_MS. O movimento é função do tempo: menos quadros não mudam onde as coisas estão.
    """
    if speed_px_s == math.inf:
        return AMBIENT_FRAME_MS
    wanted = AMBIENT_MAX_MS if speed_px_s <= 0.0 else min(AMBIENT_MAX_MS, 1000.0 * AMBIENT_STEP_PX / speed_px_s)
    if wanted <= AMBIENT_FRAME_MS:
        return AMBIENT_FRAME_MS
    period = 1000.0 / refresh_hz(widget)
    k = max(1, int(wanted / period + 1e-6))   # 100 ms a 60 Hz = 6 vblanks, não 5 por arredondamento
    return max(AMBIENT_FRAME_MS, int(round(k * period)))


class FloatingCard(ResizeCursorMixin, AnimatedSkinMixin, QWidget):
    """Base de janela flutuante sem moldura com sombra, escala, arraste e fixação no desktop."""

    close_requested = Signal()
    configure_requested = Signal()   # "Configurar" no menu: abre o Hub na página do widget
    scale_changed = Signal(float)   # pedido de um tamanho novo (menu, roda, soltar a alça): quem decide é o controlador
    scale_applied = Signal(float)   # o tamanho de fato aplicado, a cada quadro (o Hub acompanha a animação)
    desktop_mode_changed = Signal(bool)
    remember_position_changed = Signal(bool)

    ANCHOR_KEY: Optional[str] = None   # chave do widget na ancoragem ("weather", "performance"); ver anchor_manager
    _occluded: bool = False

    def __init__(
        self,
        scale: float = 1.0,
        desktop_mode: bool = False,
        card_w: float = CARD_W,
        card_h: float = CARD_H,
        radius: float = CARD_RADIUS,
    ):
        super().__init__()
        init_app_font()
        self._card_w = float(card_w)
        self._card_h = float(card_h)
        self._base_shape = (float(card_w), float(card_h))   # o cartão das skins de formato fixo
        self._shape_anim: Optional[ScaleAnimator] = None
        self._shape_from = self._shape_to = self._base_shape
        self._resize_room = None
        self._card_radius = float(radius)
        self._desktop_mode = bool(desktop_mode)

        self.setWindowFlags(self._window_flags())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._init_animator()

        self._scale = 1.0
        self._dpi_factor = 1.0         # compensação temporária ao arrastar entre monitores de DPIs diferentes
        self._dpi_drag_lock: Optional[tuple[float, int, int]] = None
        self._shadows: dict = {}
        self._wave_t0: Optional[float] = None
        self._wave_target: Optional[bool] = None
        self._settle_from = 1.0 if self._desktop_mode else 0.0
        self._settle_t0 = -1e9
        self._skin_swap_prev: Optional[QPixmap] = None
        self._photographing = False   # a foto da troca em curso: pinta o tema que ESTAVA na tela
        self._shown_nothing_theme = None   # tema da Nothing Dot do último quadro (None = outra skin)
        self._skin_swap_t0: float = -1e9
        self._skin_swap_dur: float = 0.160
        self._skin_swap_mode: bool = False   # troca claro/escuro: curva in-out, sem encolher (ver mode_crossfade)
        self._skin_swap_effect: Optional[str] = None   # troca de SKIN (app/core/skin_switch.py); None = dissolver
        self._skin_swap_old: Optional[tuple] = None    # (tamanho, raio) do cartão antigo
        self._skin_swap_origin = None
        # Durante a troca de skin a janela guarda lugar para o cartão antigo (px), senão a foto dele é cortada na borda
        # quando a skin nova é menor; e o que fazer quando o efeito acaba (a Mínima vai ao tamanho dela)
        self._skin_swap_room: Optional[tuple[float, float]] = None
        self._skin_swap_after = None
        self._drag_offset: Optional[QPoint] = None
        self._dragged = False
        self._resize_start: Optional[tuple] = None
        self._grip_hovered = False
        self._grip_ink = GripInk(self)   # cor da alça pelo fundo do próprio cartão (ui_components/resize_grip.py)
        self._hovered = False
        self.scale_auto = False        # True: o tamanho acompanha a resolução da tela (o controlador liga)
        self._scale_animator = ScaleAnimator(self, self.set_scale, tolerance=0.003)
        self._dpi_animator = ScaleAnimator(self, self._set_dpi_factor, tolerance=0.003)
        self.set_scale(scale)

        self._pin_guard = DesktopPinGuard(self)
        self._sd_suspended = False
        self._sd_subscribed = False
        self._occluded = False
        self._clock = FrameTimer(self)
        self._clock.setTimerType(Qt.TimerType.PreciseTimer)
        self._clock.timeout.connect(self._on_frame)

    # --- Geometria ---

    def scale(self) -> float:
        return self._scale

    def _render_scale(self) -> float:
        """Escala efetiva de desenho (escala do usuário * compensação de DPI durante arraste entre telas)."""
        return self._scale * self._dpi_factor

    def margin(self) -> float:
        return SHADOW * self._render_scale()

    def card_rect(self) -> QRectF:
        m = self.margin()
        s = self._render_scale()
        return QRectF(m, m, self._card_w * s, self._card_h * s)

    def anchor_card_radius(self) -> float:
        """Raio dos cantos na tela: o mesmo de `card_path`, que pinta o cartão (contrato do brilho/rede)."""
        return self._card_radius * self._render_scale()

    def card_size(self) -> tuple[int, int]:
        s = self._render_scale()
        return int(round(self._card_w * s)), int(round(self._card_h * s))

    def card_origin(self) -> QPoint:
        """Canto do CARTÃO na tela (sem a folga da sombra e sem o deslocamento da animação de surgir)."""
        m = int(round(self.margin()))
        return self.rest_pos() + QPoint(m, m)

    def move_card_to(self, x: int, y: int):
        m = int(round(self.margin()))
        self.move(x - m, y - m)

    def glide_card_to(self, x: int, y: int):
        m = int(round(self.margin()))
        glide_widget_to(self, x - m, y - m)

    def _fit_window(self):
        """A janela: cartão + sombra; durante a troca de skin, também o lugar do cartão antigo (à direita e abaixo,
        o canto de cima à esquerda do cartão fica parado)."""
        s = self._render_scale()
        m = 2.0 * self.margin()
        w, h = self._card_w * s, self._card_h * s
        if self._skin_swap_room is not None:
            w, h = max(w, self._skin_swap_room[0]), max(h, self._skin_swap_room[1])
        self.setFixedSize(int(round(w + m)), int(round(h + m)))

    def set_scale(self, scale: float):
        origin = self.card_origin() if self.isVisible() else None
        self._scale = max(MIN_SCALE, min(MAX_SCALE, float(scale)))
        self._fit_window()
        self._shadows = {}
        if origin is not None:
            self.move_card_to(origin.x(), origin.y())
            anchor_manager().member_resized(self)   # num grupo, os vizinhos acompanham o tamanho novo
        self.update()
        self.scale_applied.emit(self._scale)

    def match_card_size(self, target_w: Optional[float] = None, target_h: Optional[float] = None,
                        animate: bool = False):
        """Contrato polimórfico da ancoragem: iguala largura ou altura pela escala do cartão. No formato livre muda só
        o lado pedido (o texto não muda de tamanho) e o lado vale enquanto o widget está no grupo."""
        if target_w is None and target_h is None:
            return
        if self.free_shape_active():
            s = self._render_scale() or 1.0
            w, h = self.card_shape()
            if target_w is not None:
                w = float(target_w) / s
                self.set_group_side(("w", float(target_w)))
            if target_h is not None:
                h = float(target_h) / s
                self.set_group_side(("h", float(target_h)))
            if animate:
                self.animate_shape_to(w, h, save=False)
            else:
                self.set_card_shape(w, h)
            return
        base = float(self._card_w) if target_w is not None else float(self._card_h)
        target = float(target_w if target_w is not None else target_h)
        if base <= 0:
            return
        scale = target / base
        if animate and hasattr(self, "animate_scale_to"):
            self.animate_scale_to(scale)
        else:
            self.set_scale(scale)
            scale = self._scale
        sig = getattr(self, "scale_changed", None)
        if sig is not None:
            sig.emit(scale)

    # --- Formato livre (skins mínimas do Clima e do Desempenho) ---
    # Cada widget diz se a skin atual é livre e onde guarda o tamanho dela; o resto (canto, freio na borda, ímã nos
    # vizinhos, "Igualar tamanho" do grupo, mola de tamanho) é igual para todos, no modelo do Music (base_skin.py).

    GROUP_SECTION: Optional[str] = None   # seção da config onde fica o lado imposto pelo grupo

    def free_shape_active(self) -> bool:
        return False

    def default_free_shape(self) -> tuple[float, float]:
        return 280.0, 252.0

    def remembered_free_shape(self) -> Optional[tuple[float, float]]:
        """O tamanho que a skin livre atual lembra (None = o de sempre)."""
        return None

    def save_free_shape(self, w: float, h: float):
        pass

    def fit_free_shape(self, w: float, h: float) -> tuple[float, float]:
        return (max(FREE_MIN[0], min(FREE_MAX[0], float(w))), max(FREE_MIN[1], min(FREE_MAX[1], float(h))))

    def card_shape(self) -> tuple[float, float]:
        return self._card_w, self._card_h

    def set_group_side(self, side):
        if self.GROUP_SECTION:
            from app.core.config_manager import config_manager
            config_manager.set_widget_group_side(self.GROUP_SECTION, side)

    def wanted_card_shape(self) -> tuple[float, float]:
        """O formato da skin atual: o fixo, ou o lembrado da livre (num grupo que igualou o tamanho, o lado do grupo
        vence enquanto agrupado, sem mudar o lembrado)."""
        if not self.free_shape_active():
            return self._base_shape
        w, h = self.fit_free_shape(*(self.remembered_free_shape() or self.default_free_shape()))
        if not self.GROUP_SECTION or not self.ANCHOR_KEY:
            return w, h
        from app.core.config_manager import config_manager
        from app.core.skin_lifecycle import resolve_group_side
        side = resolve_group_side(self.ANCHOR_KEY, lambda: config_manager.get_widget_group_side(self.GROUP_SECTION),
                                  self.set_group_side)
        if side is None:
            return w, h
        s = self._render_scale() or 1.0
        return self.fit_free_shape(side[1] / s, h) if side[0] == "w" else self.fit_free_shape(w, side[1] / s)

    def has_custom_shape(self) -> bool:
        """O tamanho lembrado difere do de sempre (o menu só oferece "Tamanho padrão" nesse caso)."""
        if not self.free_shape_active():
            return False
        w, h = self.fit_free_shape(*(self.remembered_free_shape() or self.default_free_shape()))
        dw, dh = self.fit_free_shape(*self.default_free_shape())
        return abs(w - dw) > 0.5 or abs(h - dh) > 0.5

    def reset_card_shape(self):
        """"Tamanho padrão": esquece o tamanho da skin e volta ao de sempre com a mola."""
        if not self.free_shape_active():
            return
        self.save_free_shape(*self.default_free_shape())
        self.animate_shape_to(*self.screen_fit_shape(*self.wanted_card_shape()), save=False)

    def screen_fit_shape(self, w: float, h: float) -> tuple[float, float]:
        """O formato limitado ao maior cartão que cabe no monitor do widget (só para mostrar; o lembrado não muda)."""
        if not self.isVisible():
            return w, h
        size = anchor_manager().max_card_size(self)
        if size is None:
            return w, h
        s = self._render_scale() or 1.0
        return min(w, max(FREE_MIN[0], size[0] / s)), min(h, max(FREE_MIN[1], size[1] / s))

    def set_card_shape(self, w: float, h: float):
        """Aplica o formato na hora: janela, sombra e vizinhos ancorados acompanham."""
        if self.free_shape_active():
            w, h = self.fit_free_shape(w, h)
        w, h = float(w), float(h)
        if abs(w - self._card_w) < 0.01 and abs(h - self._card_h) < 0.01:
            return
        origin = self.card_origin() if self.isVisible() else None
        self._card_w, self._card_h = w, h
        self._fit_window()
        self._shadows = {}
        self._on_shape_changed()
        if origin is not None:
            self.move_card_to(origin.x(), origin.y())
            anchor_manager().member_resized(self)
        self.update()

    def _on_shape_changed(self):
        pass

    def is_shape_animating(self) -> bool:
        return self._shape_anim is not None and self._shape_anim.is_active()

    def animate_shape_to(self, w: float, h: float, save: bool = True):
        """Leva o formato até (w, h) na mola de tamanho; sem animações do Windows ou oculto, vale na hora."""
        if self.free_shape_active():
            w, h = self.fit_free_shape(w, h)
            if save:
                self.save_free_shape(w, h)
        w0, h0 = self.card_shape()
        if not animations_enabled() or not self.isVisible() or (abs(w - w0) < 1.0 and abs(h - h0) < 1.0):
            if self._shape_anim is not None:
                self._shape_anim.stop()
            self.set_card_shape(w, h)
            self.finish_interactive_resize()
            return
        if self._shape_anim is None:
            def apply(t: float):
                (a, b), (c, d) = self._shape_from, self._shape_to
                self.set_card_shape(a + (c - a) * t, b + (d - b) * t)
            self._shape_anim = ScaleAnimator(self, apply, tolerance=0.0008)
        self._shape_anim.stop()
        self._shape_from, self._shape_to = (w0, h0), (w, h)
        self._shape_anim.start(0.0, 1.0)
        s = self._render_scale()
        self.finish_interactive_resize(target_size=(w * s, h * s))

    def apply_skin_shape(self):
        """
        A skin mudou: o cartão vai ao formato dela. Na tela com animações ligadas ("Live settle", como no Music):
        troca primeiro a skin no tamanho da antiga (o efeito não estica/corta a foto nem faz vizinhos na stack
        pularem de uma vez) e, quando o efeito acaba, anima o formato passo a passo até o tamanho da skin nova.
        """
        if self._shape_anim is not None:
            self._shape_anim.stop()
        w, h = self.wanted_card_shape()
        if self.free_shape_active():
            w, h = self.screen_fit_shape(w, h)
        if self._skin_switch_running() and self._skin_swap_old is not None:
            (ow, oh), _radius = self._skin_swap_old
            s = self._render_scale() or 1.0
            start_w, start_h = ow / s, oh / s
            if abs(start_w - w) >= 1.0 or abs(start_h - h) >= 1.0:
                self.set_card_shape(start_w, start_h)
                self._skin_swap_after = self._settle_skin_shape
                return
        self.set_card_shape(w, h)
        if self.isVisible():
            self.finish_interactive_resize()

    def _skin_switch_running(self) -> bool:
        return (self.isVisible() and self._skin_swap_effect is not None and self._skin_swap_prev is not None
                and self._skin_swap_progress(self.now()) is not None)

    def _settle_skin_shape(self):
        """Fim do "Live settle": a skin nova vai passo a passo do tamanho da antiga até o formato dela."""
        w, h = self.wanted_card_shape()
        if self.free_shape_active():
            w, h = self.screen_fit_shape(w, h)
        self.animate_shape_to(w, h, save=False)

    # Alias retrocompatível para eventuais chamadas/testes antigos
    _settle_free_shape = _settle_skin_shape

    def _end_skin_swap(self):
        """O efeito da troca acabou (ou o cartão sumiu): a janela solta o lugar do antigo e o depois roda."""
        room, after = self._skin_swap_room, self._skin_swap_after
        self._skin_swap_room = self._skin_swap_after = None
        if room is not None:
            self._fit_window()
            self._shadows = {}
        if after is not None:
            after()

    def _neighbor_card_sizes(self) -> list[tuple[float, float]]:
        from app.core.anchor_manager import KNOWN_KEYS, card_rect
        mgr = anchor_manager()
        out = []
        for k in KNOWN_KEYS:
            w = mgr.window(k)
            if w is None or w is self or not w.isVisible():
                continue
            r = card_rect(w)
            out.append((float(r.r - r.l), float(r.b - r.t)))
        return out

    def _snapped_shape(self, w_px: float, h_px: float) -> tuple[float, float]:
        """O canto gruda (a FREE_SNAP_PX px) na largura e na altura dos outros widgets."""
        snapped_w = snapped_h = False
        for ow, oh in self._neighbor_card_sizes():
            if not snapped_w and abs(w_px - ow) <= FREE_SNAP_PX:
                w_px, snapped_w = ow, True
            if not snapped_h and abs(h_px - oh) <= FREE_SNAP_PX:
                h_px, snapped_h = oh, True
        return w_px, h_px

    def _braked_size(self, w_px: float, h_px: float) -> tuple[float, float]:
        """"Freio antes da borda" (mockups/widget-edge-stop-resize.html): o canto anda cada vez menos perto da borda
        do monitor e para à folga dela."""
        room = self._resize_room
        if room is None:
            return w_px, h_px
        from app.core import edge_fit
        from app.core.anchor_manager import visual_overhang
        area, _ = room
        ov = visual_overhang(self)
        o = self.card_origin()
        return (edge_fit.brake(w_px, area.r - ov[2] - o.x()), edge_fit.brake(h_px, area.b - ov[3] - o.y()))

    def _set_dpi_factor(self, factor: float):
        origin = self.card_origin() if self.isVisible() else None
        self._dpi_factor = max(0.25, min(4.0, float(factor)))
        self._fit_window()
        self._shadows = {}
        if origin is not None:
            self.move_card_to(origin.x(), origin.y())
            anchor_manager().member_resized(self)
        self.update()

    def begin_dpi_drag(self):
        """Trava o tamanho físico atual durante o arraste entre monitores de DPIs diferentes."""
        if not desktop_layer.IS_WINDOWS or not self.isVisible():
            return
        self._dpi_animator.stop()
        box = desktop_layer.native_window_box(int(self.winId()))
        if box is None:
            return
        _x, _y, pw, ph = box
        cur_dpr = max(0.25, float(self.devicePixelRatioF() or 1.0))
        self._dpi_drag_lock = (cur_dpr * self._dpi_factor, pw, ph)

    def end_dpi_drag(self, animate: bool = True):
        """Soltou o cartão: se cruzou para outro DPI, anima suavemente o ajuste final de tamanho."""
        self._dpi_drag_lock = None
        if abs(self._dpi_factor - 1.0) <= 0.004:
            self._dpi_factor = 1.0
            return
        if not animate or not animations_enabled() or not self.isVisible():
            self._dpi_animator.stop()
            self._set_dpi_factor(1.0)
            return
        self._dpi_animator.start(self._dpi_factor, 1.0)

    def _on_dpi_changed_during_drag(self, msg):
        """Mantém o tamanho físico exato ao cruzar a emenda de monitores de DPIs diferentes (sem explodir)."""
        dpi = int(msg.wParam) & 0xFFFF
        if dpi <= 0 or not msg.lParam or self._dpi_drag_lock is None:
            return
        new_dpr = dpi / 96.0
        lock_dpr, phys_w, phys_h = self._dpi_drag_lock
        rc = wintypes.RECT.from_address(msg.lParam)
        rc.right = rc.left + phys_w
        rc.bottom = rc.top + phys_h
        self._dpi_factor = lock_dpr / new_dpr
        self._shadows = {}
        self.setFixedSize(max(1, int(round(phys_w / new_dpr))), max(1, int(round(phys_h / new_dpr))))
        self.update()

    def animate_scale_to(self, target: float):
        """Leva o tamanho até `target` com mola; sem animações do Windows ou com o cartão oculto, vale na hora."""
        target = max(MIN_SCALE, min(MAX_SCALE, float(target)))
        s = target * self._dpi_factor
        target_card = (self._card_w * s, self._card_h * s)
        if not animations_enabled() or not self.isVisible() or abs(self._scale - target) < 0.004:
            self._scale_animator.stop()
            self.set_scale(target)
            self.finish_interactive_resize(target_size=target_card)
            return
        self._scale_animator.start(self._scale, target)
        self.finish_interactive_resize(target_size=target_card)

    def is_scale_animating(self) -> bool:
        return self._scale_animator.is_active() or self._dpi_animator.is_active()

    def stop_scale_animation(self):
        self._scale_animator.stop()
        self._dpi_animator.stop()

    def auto_scale_target(self) -> float:
        """Tamanho proporcional à tela onde o cartão está (1440p = 100%), dentro dos limites do cartão."""
        return max(MIN_SCALE, min(MAX_SCALE, get_screen_scale_ratio(widget=self)))

    def _retarget_auto_scale(self):
        """Soltou o cartão (talvez em outra tela): no automático, o tamanho acompanha a tela nova, com movimento."""
        if self.scale_auto:
            target = self.auto_scale_target()
            if abs(self._scale - target) >= 0.02:
                self.animate_scale_to(target)

    def _to_card(self, pos) -> QPointF:
        r = self.card_rect()
        s = self._render_scale()
        return QPointF((pos.x() - r.x()) / s, (pos.y() - r.y()) / s)

    # --- Relógio ---

    def now(self) -> float:
        return time.perf_counter()

    def is_occluded(self) -> bool:
        return self._occluded

    def set_occluded(self, occluded: bool):
        """Pausa o relógio e as repinturas enquanto o cartão está 100% coberto por outras janelas opacas."""
        occluded = bool(occluded)
        if occluded == self._occluded:
            return
        self._occluded = occluded
        if occluded:
            self._clock.stop()
            # A troca de camada pendente na onda não pode esperar o relógio (que acabou de parar): um widget fixado
            # fica atrás das janelas abertas e nunca voltava para cima. Ninguém vê a onda agora; aplica já.
            if self._wave_target is not None:
                self._apply_desktop_mode(self._wave_target)
            self._wave_t0 = None
            self._wave_target = None
        elif self.isVisible():
            self.kick()

    def update(self, *args):
        if self._occluded:
            return
        super().update(*args)

    def kick(self):
        """Algo mudou: redesenha e garante o relógio rodando enquanto houver movimento."""
        if self._occluded:
            return
        self.update()
        if self.isVisible() and self._needs_frames():
            self._set_frame_interval()

    def _card_needs_frames(self, now: float) -> bool:
        return False

    def _card_is_busy(self, now: float) -> bool:
        return False

    def _needs_frames(self) -> bool:
        now = self.now()
        return self._busy(now) or self._card_needs_frames(now)

    def begin_skin_crossfade(self, duration_ms: int = THEME_FADE_MS, mode_switch: bool = False):
        """Captura a aparência atual do cartão para fazer crossfade suave ao trocar de skin ou tema.
        `mode_switch`: troca claro/escuro do app, a dissolvência longa e suave do Hub (sem encolher)."""
        if not self.isVisible() or not animations_enabled():
            self._skin_swap_prev = None
            return
        rect = self.card_rect()
        dpr = max(1.0, self.devicePixelRatioF())
        pm = QPixmap(max(1, int(round(rect.width() * dpr))), max(1, int(round(rect.height() * dpr))))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        self._photographing = True
        try:
            self.paint_card_content(p, QRectF(0.0, 0.0, rect.width(), rect.height()), self.now())
        finally:
            self._photographing = False
            p.end()
        self._skin_swap_prev = pm
        self._skin_swap_t0 = self.now()
        self._skin_swap_dur = max(0.04, duration_ms / 1000.0)
        self._skin_swap_mode = bool(mode_switch)
        self._skin_swap_effect = None
        self.kick()

    def _nothing_theme(self, active: bool, load):
        """O tema da Nothing Dot a pintar. Quando o Hub avisa da troca, o novo já está escolhido: a foto usa o que
        estava na tela."""
        if not active:
            theme = None
        elif self._photographing and self._shown_nothing_theme is not None:
            return self._shown_nothing_theme
        else:
            theme = load()
        if not self._photographing:
            self._shown_nothing_theme = theme
        return theme

    def begin_theme_switch(self, load):
        """O tema da Nothing Dot foi trocado no Hub: o mesmo efeito da troca de skin, se algo muda na tela."""
        shown = self._shown_nothing_theme
        if shown is not None and shown != load():
            self.begin_skin_switch()
        self.update()

    def begin_skin_switch(self):
        """
        Troca de skin ou de tema: fotografa o cartão e anima com o efeito escolhido no Hub (skin_switch.py).
        Chame antes de aplicar a skin nova; o cartão novo é pintado ao vivo durante a troca.
        """
        from app.core import skin_switch
        self.begin_skin_crossfade(int(skin_switch.duration_s(skin_switch.current_effect()) * 1000))
        if self._skin_swap_prev is None:
            return
        rect = self.card_rect()
        self._skin_swap_effect = skin_switch.current_effect()
        self._skin_swap_old = ((rect.width(), rect.height()), self.anchor_card_radius())
        self._skin_swap_room = (rect.width(), rect.height())
        self._skin_swap_after = None
        self._skin_swap_origin = None
        if self._skin_swap_effect == "iris":
            old = skin_switch.Layer(lambda p: None, (rect.width(), rect.height()), QRectF(0, 0, rect.width(), rect.height()))
            self._skin_swap_origin = skin_switch.cursor_origin(self.mapToGlobal(rect.topLeft().toPoint()), old, old)

    def _paint_skin_switch(self, p: QPainter, rect: QRectF, now: float, t: float):
        from app.core import skin_switch
        (ow, oh), orad = self._skin_swap_old
        prev = self._skin_swap_prev
        old = skin_switch.Layer(lambda q: q.drawPixmap(QPointF(0.0, 0.0), prev), (ow, oh), QRectF(0, 0, ow, oh), orad)
        w, h = rect.width(), rect.height()
        new = skin_switch.Layer(lambda q: self.paint_card_content(q, QRectF(0.0, 0.0, w, h), now), (w, h),
                                QRectF(0, 0, w, h), self.anchor_card_radius())
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(rect.topLeft())
        skin_switch.paint_switch(p, self._skin_swap_effect, t, old, new, self._skin_swap_origin)
        p.restore()

    def _skin_swap_progress(self, now: float) -> Optional[float]:
        if self._skin_swap_prev is None:
            return None
        p = (now - self._skin_swap_t0) / self._skin_swap_dur
        if p >= 1.0:
            self._skin_swap_prev = None
            return None
        return max(0.0, min(1.0, p))

    def _busy(self, now: float) -> bool:
        return (
            self._wave_t0 is not None
            or now < self._settle_t0 + SETTLE_DUR
            or self._skin_swap_progress(now) is not None
            or self._card_is_busy(now)
        )

    def _ambient_interval_ms(self) -> int:
        """Intervalo do modo ambiente (nada em transição). Cartões com movimento lento conhecido sobrescrevem."""
        return AMBIENT_FRAME_MS

    def _set_frame_interval(self):
        busy = self._busy(self.now())
        interval = max(MIN_FRAME_MS, refresh_interval_ms(self)) if busy else self._ambient_interval_ms()
        if not self._clock.isActive():
            self._clock.start(interval)
        elif self._clock.interval() != interval:
            self._clock.setInterval(interval)

    def _on_frame(self):
        if self._occluded:
            self._clock.stop()
            return
        self._step_wave(self.now())
        if ((self._skin_swap_room is not None or self._skin_swap_after is not None)
                and self._skin_swap_progress(self.now()) is None):
            self._end_skin_swap()
        if not self.isVisible() or not self._needs_frames():
            self._clock.stop()
        else:
            self._set_frame_interval()
        self.update()

    def _on_before_show(self):
        pass

    def showEvent(self, event):
        self._occluded = False
        self._on_before_show()
        super().showEvent(event)
        desktop_layer.apply_layer(int(self.winId()), self._desktop_mode)
        self._sync_pin_guard()
        self._sync_show_desktop()
        anchor_manager().register(self)
        window_occlusion_watcher().register(self)
        self.kick()

    def hideEvent(self, event):
        window_occlusion_watcher().unregister(self)
        self._occluded = False
        self._clock.stop()
        self._skin_swap_prev = None
        self._end_skin_swap()   # oculto não anima: a troca acaba aqui (a Mínima assenta no tamanho dela)
        self._scale_animator.finish()   # oculto não anima: assenta no tamanho final
        if self._shape_anim is not None:
            self._shape_anim.finish()
        if self._wave_target is not None:
            target, self._wave_target = self._wave_target, None
            self._apply_desktop_mode(target)
        self._wave_t0 = None
        self._pin_guard.stop()
        super().hideEvent(event)
        self._sync_show_desktop()

    def _sync_pin_guard(self):
        if self._desktop_mode and self.isVisible():
            self._pin_guard.start()
        else:
            self._pin_guard.stop()

    def pin_guard(self) -> DesktopPinGuard:
        return self._pin_guard

    # --- Win+D sem fixar: esconder junto com as janelas ---

    def _sync_show_desktop(self):
        want = desktop_layer.IS_WINDOWS and not self._desktop_mode and (self.isVisible() or self._sd_suspended)
        if want == self._sd_subscribed:
            return
        watcher = show_desktop_watcher()
        if want:
            watcher.active_changed.connect(self._on_show_desktop)
            watcher.acquire()
        else:
            watcher.active_changed.disconnect(self._on_show_desktop)
            watcher.release()
        self._sd_subscribed = want

    def _on_show_desktop(self, active: bool):
        if active:
            if not self._desktop_mode and self.isVisible() and not self.animator.is_hiding():
                self._sd_suspended = True
                self.animator.hide(HIDE_MS)
        elif self._sd_suspended:
            self._sd_suspended = False
            if not self._desktop_mode:
                self.animator.show(APPEAR_MS)
            self._sync_show_desktop()

    def is_suspended_by_show_desktop(self) -> bool:
        return self._sd_suspended

    def forget_show_desktop(self):
        self._sd_suspended = False
        self._sync_show_desktop()

    # --- Nível na pilha de janelas ---

    def _window_flags(self):
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.SubWindow
        if not desktop_layer.IS_WINDOWS and not self._desktop_mode:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        return flags

    def is_desktop_mode(self) -> bool:
        return self._desktop_mode

    def desktop_mode_target(self) -> bool:
        """A camada para onde o cartão vai (durante a onda de pontos a troca ainda não aconteceu)."""
        return self._wave_target if self._wave_target is not None else self._desktop_mode

    def set_desktop_mode(self, enabled: bool):
        enabled = bool(enabled)
        target = self.desktop_mode_target()
        if enabled == target:
            return
        anchor_manager().member_layer_changed(self, enabled)   # num grupo ancorado, todos mudam de camada juntos
        # Coberto: o relógio está parado e a onda nunca chegaria ao ponto da troca (o widget ficava preso na camada)
        if self.isVisible() and animations_enabled() and not self._occluded:
            if self._wave_t0 is None:
                self._wave_t0 = self.now()
            self._wave_target = enabled
            self.kick()
            return
        self._wave_t0 = None
        self._wave_target = None
        self._apply_desktop_mode(enabled)

    def _step_wave(self, now: float):
        if self._wave_t0 is None:
            return
        progress = (now - self._wave_t0) / WAVE_DUR
        if progress >= WAVE_SWITCH_AT and self._wave_target is not None:
            self._apply_desktop_mode(self._wave_target)
            self._wave_target = None
        if progress >= 1.0:
            self._wave_t0 = None

    def wave_progress(self, now: float) -> Optional[float]:
        return None if self._wave_t0 is None else (now - self._wave_t0) / WAVE_DUR

    def _apply_desktop_mode(self, enabled: bool):
        if enabled == self._desktop_mode:
            return
        now = self.now()
        self._settle_from = self._settle_value(now)
        self._settle_t0 = now if self.isVisible() and animations_enabled() else -1e9
        self._desktop_mode = enabled
        if not desktop_layer.IS_WINDOWS:
            was_visible = self.isVisible()
            self.setWindowFlags(self._window_flags())
            if was_visible:
                self.show()
            return
        if self.isVisible():
            desktop_layer.apply_layer(int(self.winId()), enabled)
        if enabled and self._sd_suspended:
            self._sd_suspended = False
            self.animator.show(APPEAR_MS)
        self._sync_pin_guard()
        self._sync_show_desktop()

    def is_resizing_now(self) -> bool:
        return self._resize_start is not None

    def is_in_resize_grip(self, pos: QPointF) -> bool:
        return self._on_grip(self._to_card(pos))

    def _on_hover_point(self, pos: QPointF) -> None:
        card_pos = self._to_card(pos)
        grip = self._on_grip(card_pos)
        pointer = self._on_card_hover(card_pos, grip)
        if grip != self._grip_hovered:
            self._grip_hovered = grip
            self.update()
        if grip:
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor if pointer else Qt.CursorShape.ArrowCursor)

    def nativeEvent(self, event_type, message):
        if self._handle_wm_setcursor(message):
            return True, 1
        screen_watcher.native_event(self, message)   # troca de monitor (e o diagnóstico, se ligado)
        if desktop_layer.IS_WINDOWS:
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == desktop_layer.WM_DPICHANGED and self._dpi_drag_lock is not None:
                    self._on_dpi_changed_during_drag(msg)
                elif self._desktop_mode and msg.message == desktop_layer.WM_WINDOWPOSCHANGING:
                    desktop_layer.on_window_pos_changing(msg.lParam, int(msg.hWnd or 0))
                elif self._desktop_mode and msg.message == desktop_layer.WM_WINDOWPOSCHANGED:
                    desktop_layer.on_window_pos_changed(msg.lParam, int(msg.hWnd or 0))
            except (TypeError, ValueError, OSError):
                pass
        return False, 0

    # --- Pintura ---

    def _settle_value(self, now: float) -> float:
        target = 1.0 if self._desktop_mode else 0.0
        p = min(1.0, max(0.0, (now - self._settle_t0) / SETTLE_DUR)) if SETTLE_DUR > 0 else 1.0
        e = ease_in_out_cubic(p)
        return self._settle_from + (target - self._settle_from) * e

    def _shadow_pixmap(self, settled: bool) -> QPixmap:
        dpr = self.devicePixelRatioF()
        key = (settled, round(dpr, 2))
        pm = self._shadows.get(key)
        if pm is not None:
            return pm
        pm = QPixmap(int(self.width() * dpr), int(self.height() * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        r = self.card_rect()
        steps = 14
        s = self._render_scale()
        spread = self.margin() * (0.38 if settled else 0.9)
        offset = (2.5 if settled else 6.0) * s
        strength = 0.8 if settled else 1.0
        for i in range(steps):
            f = i / (steps - 1)
            grow = spread * (1.0 - f) - 4.0 * s
            alpha = (0.012 + 0.03 * f * f) * strength
            p.setBrush(QColor(0, 0, 0, int(alpha * 255)))
            rad = self._card_radius * s + grow
            p.drawRoundedRect(r.adjusted(-grow, -grow + offset, grow, grow + offset), rad, rad)
        p.end()
        self._shadows[key] = pm
        return pm

    def paint_card_content(self, p: QPainter, rect: QRectF, now: float):
        """Subclasses desenham o interior do cartão em `rect`."""
        raise NotImplementedError

    def paintEvent(self, event):
        now = self.now()
        p = QPainter(self)
        settle = self._settle_value(now)
        if settle < 1.0:
            p.setOpacity(1.0 - settle)
            p.drawPixmap(0, 0, self._shadow_pixmap(False))
        if settle > 0.0:
            p.setOpacity(settle)
            p.drawPixmap(0, 0, self._shadow_pixmap(True))
        p.setOpacity(1.0)
        rect = self.card_rect()
        swap_p = self._skin_swap_progress(now)
        if swap_p is not None and self._skin_swap_prev is not None and self._skin_swap_effect:
            self._paint_skin_switch(p, rect, now, swap_p)
        elif swap_p is not None and self._skin_swap_prev is not None and self._skin_swap_mode:
            # Claro/escuro: o cartão novo por baixo, inteiro, e a foto antiga sumindo por cima (como o Hub)
            self.paint_card_content(p, rect, now)
            p.setOpacity(1.0 - mode_ease(swap_p))
            p.drawPixmap(rect.topLeft(), self._skin_swap_prev)
            p.setOpacity(1.0)
        elif swap_p is not None and self._skin_swap_prev is not None:
            e = ease_out_cubic(swap_p)   # a mesma curva e duração de toda troca de tema (app/core/theme_crossfade.py)
            cx, cy = rect.center().x(), rect.center().y()
            # Skin antiga saindo com fade e leve redução
            p.save()
            p.setOpacity(1.0 - e)
            s_out = 1.0 - THEME_FADE_SHRINK * e
            p.translate(cx, cy)
            p.scale(s_out, s_out)
            p.translate(-cx, -cy)
            p.drawPixmap(rect.topLeft(), self._skin_swap_prev)
            p.restore()
            # Skin nova entrando com fade e leve expansão
            p.save()
            p.setOpacity(e)
            s_in = (1.0 - THEME_FADE_SHRINK) + THEME_FADE_SHRINK * e
            p.translate(cx, cy)
            p.scale(s_in, s_in)
            p.translate(-cx, -cy)
            self.paint_card_content(p, rect, now)
            p.restore()
            p.setOpacity(1.0)
        else:
            self.paint_card_content(p, rect, now)
        wave = self.wave_progress(now)
        if wave is not None:
            paint_dot_wave(
                p, rect, wave,
                card_w=self._card_w, card_h=self._card_h, radius=self._card_radius,
            )
        if self._hovered or self._resize_start is not None:
            self._paint_grip(p, rect)
        p.end()

    def _paint_grip(self, p: QPainter, rect: QRectF):
        s = self._render_scale()
        alpha = 240 if (self._grip_hovered or self._resize_start is not None) else 145
        margin = max(10.0, self._card_radius * 0.54)
        p.save()
        p.translate(rect.topLeft())
        p.scale(s, s)
        paint_resize_grip(p, self._grip_ink, self._card_w - margin, self._card_h - margin, alpha=alpha)
        p.restore()

    # --- Mouse ---

    def _grip_blocked(self, card_pos: QPointF) -> bool:
        return False

    def _on_grip(self, card_pos: QPointF) -> bool:
        if card_pos.x() < self._card_w - GRIP or card_pos.y() < self._card_h - GRIP:
            return False
        if card_pos.x() > self._card_w or card_pos.y() > self._card_h:
            return False
        return not self._grip_blocked(card_pos)

    def _on_card_press(self, card_pos: QPointF) -> bool:
        return False

    def _on_card_move(self, card_pos: QPointF) -> bool:
        return False

    def _on_card_hover(self, card_pos: QPointF, grip: bool) -> bool:
        """Retorna True se o cursor deve ser PointingHandCursor."""
        return False

    def _on_card_release(self, card_pos: QPointF) -> bool:
        return False

    def _on_card_leave(self):
        pass

    def _on_drag_finished(self, origin: QPoint):
        pass

    def mousePressEvent(self, event):
        window_occlusion_watcher().mark_visible(self)
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        card_pos = self._to_card(event.position())
        if self._on_grip(card_pos):
            self._scale_animator.stop()
            if self._shape_anim is not None:
                self._shape_anim.stop()
            self._resize_start = (event.globalPosition(), self._scale, self.card_shape())
            # O monitor (e a folga) vale para o arraste inteiro: é o que tem mais do widget agora
            self._resize_room = anchor_manager().fit_room(self) if self.free_shape_active() else None
            return
        if self._on_card_press(card_pos):
            return
        self._drag_offset = event.globalPosition().toPoint() - self.pos()
        self._dragged = False

    def mouseMoveEvent(self, event):
        if self._resize_start is not None and event.buttons() & Qt.MouseButton.LeftButton:
            start, start_scale, start_shape = self._resize_start
            delta = event.globalPosition() - start
            if self.free_shape_active():
                s = self._render_scale() or 1.0
                w0, h0 = start_shape
                w_px, h_px = self._braked_size(*self._snapped_shape(w0 * s + delta.x(), h0 * s + delta.y()))
                self.set_card_shape(w_px / s, h_px / s)
                return
            grow = (delta.x() / self._card_w + delta.y() / self._card_h) / 2.0
            self.set_scale(start_scale + grow)
            return
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            anchor_manager().drag_to(self, event.globalPosition().toPoint() - self._drag_offset)   # grupo + ímã
            self._dragged = True
            return
        card_pos = self._to_card(event.position())
        if event.buttons() & Qt.MouseButton.LeftButton and self._on_card_move(card_pos):
            return
        self._on_hover_point(event.position())

    def mouseReleaseEvent(self, event):
        if self._resize_start is not None:
            self._resize_start = None
            self._resize_room = None
            if self.free_shape_active():
                self.save_free_shape(*self.card_shape())   # grava o que se vê: o freio já parou antes da borda
                self.set_group_side(None)                  # o canto é escolha do usuário: o lado do grupo sai
            else:
                self.scale_changed.emit(self._scale)
            self.finish_interactive_resize()
            self.update()
            return
        if self._on_card_release(self._to_card(event.position())):
            return
        if self._drag_offset is not None and self._dragged:
            anchor_manager().drag_end(self)
            self._on_drag_finished(self.card_origin())
            self._retarget_auto_scale()
        self._drag_offset = None

    def anchor_position_committed(self):
        """Num grupo, este cartão foi movido junto com outro: grava a posição como se tivesse sido arrastado."""
        self._on_drag_finished(self.card_origin())

    def _on_hover_changed(self, hovered: bool):
        """O ponteiro entrou (True) ou saiu (False) do cartão."""

    def enterEvent(self, event):
        window_occlusion_watcher().mark_visible(self)
        self._hovered = True
        self._sync_enter_hover(event)
        self._on_hover_changed(True)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._grip_hovered = False
        self._on_card_leave()
        self._on_hover_changed(False)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()
        super().leaveEvent(event)
