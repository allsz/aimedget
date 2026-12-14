import math
import time
from typing import Optional
from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QMenu, QWidget

from app.core.anchor_manager import anchor_bar_items, anchor_manager
from app.core.config_manager import config_manager
from app.core.i18n import i18n, t
from app.core.position_glide import glide_widget_to
from app.core.widget_animator import AnimatedSkinMixin, animations_enabled
from app.core.window_occlusion import window_occlusion_watcher
from app.core.desktop_pin import DesktopPinMixin
from app.core.widget_theme import art_margin_px, reserved_art_margin
from app.core.typography import get_ui_font, init_app_font
from app.hub.components.tab_pill import Blend
from app.hub.theme import HubTheme, resolve_theme
from app.ui_components.fluent_menu import get_fluent_menu_stylesheet
from app.ui_components.menu_action_bar import ActionBarItem, attach_action_bar
from app.ui_components.resize_grip import GripInk, ResizeCursorMixin
from app.widgets.timer import theme as timer_theme
from app.widgets.timer.alarm_rules import format_clock
from app.widgets.timer.mode_motion import ArmFlight, ModeChange
from app.widgets.timer.time_layout import MORPH_SPRING, morph_target
from app.core.frame_clock import FrameTimer


class FluentTimerMenu(QMenu):
    """
    Menu de contexto com visual Fluent e indicador de status (trailing check)
    com adaptação de contraste para modos Claro e Escuro.
    """

    def __init__(self, title_or_parent=None, parent=None, theme: Optional[HubTheme] = None):
        if isinstance(title_or_parent, str):
            super().__init__(title_or_parent, parent)
        else:
            super().__init__(title_or_parent)
        self.theme = theme
        self._trailing_checked_actions = set()
        self._action_bar = None

    @property
    def action_bar(self):
        return self._action_bar

    def add_action_bar(self, items):
        theme = self.theme or resolve_theme(config_manager.get_hub_theme("system"))
        self._action_bar = attach_action_bar(self, items, theme)
        return self._action_bar

    def set_trailing_check(self, action: QAction, is_checked: bool):
        if is_checked:
            self._trailing_checked_actions.add(action)
        else:
            self._trailing_checked_actions.discard(action)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._trailing_checked_actions:
            return

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        is_dark = not self.theme or self.theme.is_dark
        check_color = QColor(255, 255, 255, 240) if is_dark else QColor(31, 30, 29, 230)

        for action in self._trailing_checked_actions:
            if not action.isVisible():
                continue
            rect = self.actionGeometry(action)
            if rect.isEmpty():
                continue

            check_size = 16
            chk_x = rect.right() - 24
            chk_y = rect.top() + (rect.height() - check_size) // 2

            path = QPainterPath()
            path.moveTo(chk_x + 3.5, chk_y + 8.5)
            path.lineTo(chk_x + 6.5, chk_y + 11.5)
            path.lineTo(chk_x + 12.5, chk_y + 4.5)

            pen = QPen(
                check_color,
                1.8,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)

        p.end()


class BaseTimerSkin(ResizeCursorMixin, DesktopPinMixin, AnimatedSkinMixin, QWidget):
    """
    Classe base para skins do Timer Widget:
    - Janela frameless flutuante com fundo translúcido e Always-On-Top
    - Arraste livre (free drag) e persistência de posição ("Lembrar posição")
    - Redimensionamento interativo suave (resize) a partir do canto inferior direito
    - Botão Fechar oculto no topo esquerdo que se revela ao passar o mouse (hover)
    - Menu de contexto Fluent com alternância de modo, ajuste inteligente e fixação
    """

    play_pause_clicked = Signal()
    reset_clicked = Signal()
    duration_changed = Signal(int)
    alarm_time_changed = Signal(int)   # horário do modo Alarme (segundos desde a meia-noite)
    mode_changed = Signal(str)
    close_requested = Signal()
    configure_requested = Signal()
    skin_switch_requested = Signal(str)
    desktop_mode_changed = Signal(bool)   # "Fixar na área de trabalho" no menu (o controller aplica e grava)
    remember_position_changed = Signal(bool)
    smart_hover_changed = Signal(bool)
    side_applied = Signal(int)          # lado do quadrado de fato aplicado, a cada quadro (o Hub acompanha)
    size_committed = Signal(int)        # soltou a alça do canto: lado escolhido à mão
    auto_size_requested = Signal()      # "Tamanho padrão" no menu: o controller anima até o tamanho da tela
    drag_finished = Signal()            # soltou o arraste (talvez em outra tela)

    ANCHOR_KEY = "timer"   # chave na ancoragem (ver anchor_manager)
    SUPPORTS_MODES: bool = True
    MODES = ("timer", "stopwatch", "alarm")
    MODE_WHEEL_THRESHOLD = 0.75
    MODE_WHEEL_COOLDOWN_S = 0.2
    DEFAULT_SIZE = 164
    MIN_SCALE_RATIO = 0.75
    MAX_SCALE_RATIO = 1.55
    MIN_WIDTH = int(round(DEFAULT_SIZE * MIN_SCALE_RATIO))   # 123 px
    MIN_HEIGHT = MIN_WIDTH
    MAX_WIDTH = int(round(DEFAULT_SIZE * MAX_SCALE_RATIO))   # 254 px
    MAX_HEIGHT = MAX_WIDTH

    def __init__(self, width: int = DEFAULT_SIZE, height: int = DEFAULT_SIZE):
        super().__init__()
        init_app_font()

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.SubWindow
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self._init_animator()   # surgir/sumir como o widget de música (ver widget_animator.py)
        self._init_desktop_pin(config_manager.get_widget_desktop_mode("timer_widget"))

        # Tema visual escolhido no Hub (themes/timer/): cores por cima das do app, fundo e figurinhas
        self.skin_theme: timer_theme.TimerTheme = timer_theme.load_user_theme()
        self._hub_theme: HubTheme = self._resolve_active_theme()
        self.theme: HubTheme = self.skin_theme.apply_to(self._hub_theme)   # cores efetivas usadas no desenho

        # O "quadrado" é o cartão com a folga da sombra (o que sempre foi a janela). Figurinhas que passam da borda
        # pedem uma margem transparente EXTRA em volta dele: a janela fica maior, o quadrado não muda.
        side = max(self.MIN_WIDTH, width)
        self.art_margin = self._effective_art_margin(side)
        self.resize(side + 2 * self.art_margin, side + 2 * self.art_margin)

        # Estado do Timer
        self.current_seconds: float = 300.0
        self.target_duration: float = 300.0
        self.is_running: bool = False
        self.mode: str = config_manager.get_timer_mode("timer")  # 'timer', 'stopwatch' ou 'alarm'
        self.alarm_time: int = 0            # horário do Alarme (o controller mantém atualizado)
        self.alarm_finished: bool = False   # o alarme tocou: rótulo "CONCLUÍDO" até a próxima ação
        i18n.language_changed.connect(self.update)   # o rótulo do topo é desenhado no idioma do app

        # Formato do tempo (HH:MM:SS <-> MM:SS:cc): a mola abre/fecha os campos que entram/saem, sem corte
        self._morph_target = morph_target(self.mode, self.current_seconds)
        self._morph = Blend(self._morph_target, self.update, self, spring=MORPH_SPRING)

        # Troca de modo: os números entram com o pop-in da temperatura do Clima (mode_motion.py). O controller muda
        # `self.mode` antes de chamar set_time_state, então a skin guarda o que ESTÁ na tela para comparar.
        self._mode_change = ModeChange()
        self._shown = (self.mode, self.current_seconds, self._morph_target)
        self._shown_label: Optional[str] = None
        self._shown_running = self.is_running
        # Armar/desarmar o Alarme: o horário voa entre os números e o lugar do nome (mode_motion.ArmFlight)
        self._arm_flight = ArmFlight()
        self._mode_clock = FrameTimer(self)
        self._mode_clock.setInterval(16)
        self._mode_clock.timeout.connect(self._step_mode_change)

        # Interações de mouse
        self._drag_pos = QPoint()
        self._is_resizing = False
        self._resize_start_pos = QPoint()
        self._resize_start_size = QSize()
        self._resize_start_side = 0
        self._hovered = False
        self._close_hovered = False
        self._resize_hovered = False
        self._grip_ink = GripInk(self)   # cor da alça pelo que está embaixo dela (ui_components/resize_grip.py)
        self._mode_wheel_acc = 0.0
        self._last_mode_step = 0.0

        # Animação de revelação do botão fechar (Fade-in no hover)
        self._occluded = False
        self._close_opacity = 0.0
        self._close_target_opacity = 0.0
        self._close_anim_timer = FrameTimer(self)
        self._close_anim_timer.setInterval(16)
        self._close_anim_timer.timeout.connect(self._step_close_anim)

    # --- Quadrado x janela (margem transparente para arte que passa da borda) ---

    ART_FREE_PAD = 8.0   # folga que já existe em volta do cartão (a margem da sombra)

    def square_side(self) -> int:
        """Lado do quadrado (cartão + folga da sombra), sem a margem de arte. É o que o usuário redimensiona e salva."""
        return self.width() - 2 * self.art_margin

    def square_rect(self) -> QRectF:
        """Retângulo do quadrado (cartão + folga da sombra) em coordenadas da janela, descontando `art_margin`."""
        m = float(self.art_margin)
        return QRectF(m, m, self.width() - 2.0 * m, self.height() - 2.0 * m)

    def square_origin(self) -> QPoint:
        """Canto superior esquerdo do quadrado na tela, sem o deslocamento da animação de surgir/sumir: as posições
        salvas falam dele, não da janela."""
        return self.rest_pos() + QPoint(self.art_margin, self.art_margin)

    def move_square_to(self, x: int, y: int):
        self.move(x - self.art_margin, y - self.art_margin)

    def get_card_rect(self) -> QRectF:
        """Retângulo da superfície visível do cartão em coordenadas da janela (subclasses podem sobrescrever)."""
        p = float(getattr(self, "SHADOW_PAD", self.ART_FREE_PAD)) + self.art_margin
        return QRectF(p, p, self.width() - 2.0 * p, self.height() - 2.0 * p)

    def card_rect(self) -> QRectF:
        """Contrato polimórfico comum a todas as janelas de widget."""
        return self.get_card_rect()

    def card_origin(self) -> QPoint:
        """Canto superior esquerdo do cartão visível na tela (mesmo vocabulário de FloatingCard e BaseMusicSkin)."""
        tl = self.card_rect().topLeft()
        return self.rest_pos() + QPoint(int(round(tl.x())), int(round(tl.y())))

    def move_card_to(self, x: int, y: int):
        """Posiciona o cartão visível em `(x, y)` na tela, independentemente de `art_margin` ou `SHADOW_PAD`."""
        tl = self.card_rect().topLeft()
        self.move(x - int(round(tl.x())), y - int(round(tl.y())))

    def set_group_side(self, side: Optional[tuple[str, float]]):
        """Contrato polimórfico da ancoragem: grava/limpa o lado imposto pelo grupo sem alterar a memória da skin."""
        config_manager.set_widget_group_side("timer_widget", side)

    def match_card_size(self, target_w: Optional[float] = None, target_h: Optional[float] = None,
                        animate: bool = False):
        """Contrato polimórfico da ancoragem: iguala o lado do quadrado à dimensão do grupo sem apagar a skin."""
        if target_w is None and target_h is None:
            return
        target = float(target_w if target_w is not None else target_h)
        pad = float(getattr(self, "SHADOW_PAD", self.ART_FREE_PAD))
        side = max(int(self.MIN_WIDTH), min(int(self.MAX_WIDTH), int(round(target + 2.0 * pad))))
        self.set_group_side(("w" if target_w is not None else "h", target))
        if animate and abs(self.square_side() - side) >= 1:
            from app.core.scale_animator import ScaleAnimator
            anim = getattr(self, "_align_side_anim", None)
            if anim is None:
                anim = self._align_side_anim = ScaleAnimator(
                    self, lambda v, w=self: w.set_square_side(int(round(v))), tolerance=0.5,
                )
            anim.start(float(self.square_side()), float(side))
        else:
            self.set_square_side(side)

    def glide_square_to(self, x: int, y: int):
        """Como move_square_to, mas com o widget na tela o quadrado desliza do lugar atual até (x, y)."""
        glide_widget_to(self, x - self.art_margin, y - self.art_margin)

    def _theme_loader(self):
        """O loader dos temas desta skin (a Nothing Dot tem o seu): de onde sai a margem reservada."""
        return timer_theme.loader

    def _wanted_art_margin(self, side: int) -> int:
        """
        Margem extra (px) da janela para um quadrado de `side` px: a do tema de agora e, no mínimo, a do PIOR tema
        instalado. Reservar o pior desde o início faz trocar Padrão <-> tema com figurinhas nunca redimensionar a
        janela (o redimensionamento fazia o cartão pular por um quadro, às vezes: a piscada do tema Exclusivo).
        """
        scale = max(0.8, (side - 2 * self.ART_FREE_PAD) / (self.DEFAULT_SIZE - 2 * self.ART_FREE_PAD))
        card = self.DEFAULT_SIZE - 2 * self.ART_FREE_PAD   # px lógicos do cartão no tamanho padrão
        own = art_margin_px(self.skin_theme.stickers, card, card, k=scale, free=self.ART_FREE_PAD)
        return max(own, reserved_art_margin(self._theme_loader(), card, card, k=scale, free=self.ART_FREE_PAD))

    def anchor_sticker_info(self):
        """Figurinhas do tema e lado lógico do cartão (para o brilho de ancoragem contornar a silhueta)."""
        if self.skin_theme.stickers:
            card = float(self.DEFAULT_SIZE - 2 * self.ART_FREE_PAD)
            return (self.skin_theme.stickers, card, card)
        return None

    ANCHOR_GLOW_ROOM = 16      # px de janela em volta do cartão enquanto o brilho de "ancorado" está aceso
    _anchor_room = False
    _occluded: bool = False

    def _effective_art_margin(self, side: int) -> int:
        """Margem extra da janela: a do tema e, com o brilho de ancorado aceso, o que falta da folga para ele."""
        # A folga do brilho é fixa, como no widget de música: mudar o tamanho da janela translúcida ao ancorar
        # mostrava um quadro com o quadrado fora do lugar.
        wanted = self._wanted_art_margin(side)
        held = getattr(self, "_crossfade_min_margin", 0)
        if wanted > 0:
            return max(wanted + self.ANCHOR_GLOW_ROOM, held)
        room = self.ANCHOR_GLOW_ROOM - self.ART_FREE_PAD + self._shape_overhang(side)
        return max(wanted, int(round(room)), held)

    def _shape_overhang(self, side: int) -> int:
        """Quanto o contorno (`card_path_for`, skins de pacote) passa do cartão num quadrado de `side` px. Calculado
        só pelo lado: é chamado no __init__, antes de a janela ter tamanho ou margem."""
        fn = getattr(self, "card_path_for", None)
        if fn is None:
            return 0
        n = side - 2 * self.ART_FREE_PAD
        card = QRectF(0, 0, n, n)
        path = fn(card)
        if path is None or path.isEmpty():
            return 0
        box = path.boundingRect()
        over = max(-box.left(), -box.top(), box.right() - n, box.bottom() - n, 0.0)
        return int(math.ceil(over))

    def anchor_card_radius(self) -> float:
        """Raio dos cantos como o cartão é pintado (fixo em px, não acompanha a escala): contrato do brilho/rede."""
        from app.widgets.timer.skins.skin import CORNER_RADIUS
        return CORNER_RADIUS

    def anchor_glow_room(self, on: bool):
        """O gerenciador de ancoragem pede (ou devolve) a folga para o brilho; o quadrado fica onde está."""
        self._anchor_room = bool(on)
        self.set_square_side(self.square_side())

    def set_square_side(self, side: int):
        """
        Dá ao quadrado o lado `side` (já dentro de MIN/MAX) e ajusta a margem ao tema e à escala, mantendo o
        canto do quadrado exatamente onde está (a janela cresce/encolhe em volta dele).
        """
        origin = self.square_origin()
        self.art_margin = self._effective_art_margin(side)
        full = side + 2 * self.art_margin
        self.setGeometry(origin.x() - self.art_margin, origin.y() - self.art_margin, full, full)
        if self.isVisible():
            anchor_manager().member_resized(self)   # num grupo, os vizinhos acompanham o tamanho novo
        self.update()
        self.side_applied.emit(int(side))

    def _drag_window_to(self, pos: QPoint):
        """Arraste da janela: move o grupo ancorado inteiro e aplica o ímã de alinhamento."""
        anchor_manager().drag_to(self, pos)

    def _drag_window_end(self):
        """Ao soltar o arraste: firma o ímã (e junta ao grupo, se estava travado)."""
        anchor_manager().drag_end(self)

    def anchor_position_committed(self):
        """Num grupo, este widget foi movido junto com outro: grava a posição se ela é lembrada."""
        if config_manager.is_timer_position_remembered():
            origin = self.square_origin()
            config_manager.save_timer_position(origin.x(), origin.y())

    def _resolve_active_theme(self) -> HubTheme:
        hub_pref = config_manager.get_hub_theme("system")
        return resolve_theme(hub_pref)

    def update_theme(self, theme: Optional[HubTheme] = None):
        """Atualiza a paleta de cores para acompanhar o Hub em tempo real (o tema do Timer continua por cima)."""
        self._hub_theme = theme if theme is not None else self._resolve_active_theme()
        self.theme = self.skin_theme.apply_to(self._hub_theme)
        self.update()

    def reload_skin_theme(self):
        """Relê o tema escolhido (barato se nada mudou). Chamado ao mostrar o widget e quando o Hub aplica um tema."""
        theme = timer_theme.load_user_theme()
        if theme is self.skin_theme:
            return
        self.skin_theme = theme
        self.theme = theme.apply_to(self._hub_theme)
        self.set_square_side(self.square_side())   # figurinhas novas podem pedir (ou dispensar) a margem
        self.update()

    def is_occluded(self) -> bool:
        return self._occluded

    def set_occluded(self, occluded: bool):
        """Pausa repinturas e animações visuais enquanto o Timer está 100% coberto (o relógio lógico continua)."""
        occluded = bool(occluded)
        if occluded == self._occluded:
            return
        self._occluded = occluded
        if occluded:
            self._mode_clock.stop()
            self._close_anim_timer.stop()
        elif self.isVisible():
            self.update()

    def update(self, *args):
        if self._occluded:
            return
        super().update(*args)

    def showEvent(self, event):
        self._occluded = False
        self.reload_skin_theme()
        super().showEvent(event)
        self._desktop_pin_shown()          # camada: logo acima do desktop (fixado) ou sempre no topo
        anchor_manager().register(self)   # num grupo, volta ao lugar dele em relação aos outros widgets
        window_occlusion_watcher().register(self)

    def hideEvent(self, event):
        window_occlusion_watcher().unregister(self)
        self._occluded = False
        self._desktop_pin_hidden()
        super().hideEvent(event)

    def nativeEvent(self, event_type, message):
        if self._handle_wm_setcursor(message):
            return True, 1
        return self.desktop_pin_native_event(event_type, message)

    def set_time_state(self, current_seconds: float, is_running: bool, mode: str):
        """Atualiza o estado de contagem vindo do TimerController."""
        self.current_seconds = current_seconds
        self.is_running = is_running
        self.mode = mode
        if not is_running and mode == "timer":
            self.target_duration = current_seconds
        target = morph_target(mode, current_seconds)
        if target != self._morph_target:
            self._morph_target = target
            self._morph.set(target, animated=self.isVisible())   # escondido: já fica no formato certo
        old_mode, old_seconds, old_target = self._shown
        old_label = self._shown_label if self._shown_label is not None else self.mode_label_text()
        old_running = self._shown_running
        self._shown = (mode, current_seconds, target)
        self._shown_running = is_running
        new_label = self.mode_label_text()
        self._shown_label = new_label
        animate = self.isVisible() and animations_enabled()
        now = time.perf_counter()
        if self._arm_flight.busy(now) and (mode != "alarm" or self._arm_flight.idle_seconds != self.alarm_time):
            self._arm_flight.clear()   # trocou de modo ou de horário no meio do voo (reiniciar, por exemplo)
        if mode != old_mode:
            if animate:
                self._mode_change.start(old_mode, old_seconds, old_target, old_label,
                                        mode, current_seconds, target, new_label, now)
                self._mode_clock.start()
            else:   # escondido ou sem animações do Windows: troca na hora
                self._mode_change.clear()
                self._mode_clock.stop()
        elif mode == "alarm" and is_running != old_running and not self.alarm_finished:
            # Armar/desarmar: o horário voa entre os números grandes e o lugar do nome
            if animate:
                self._arm_flight.start(1 if is_running else -1, t("timer_label_alarm"), format_clock(self.alarm_time),
                                       float(self.alarm_time), None if is_running else old_seconds, now)
                self._mode_clock.start()
            else:
                self._arm_flight.clear()
        elif new_label != old_label and animate:
            # Mesmo modo, outro rótulo (o Temporizador acabou, outro horário no Alarme armado): só o rótulo troca
            self._arm_flight.clear()
            self._mode_change.start_label(old_label, new_label, now)
            self._mode_clock.start()
        self.update()

    def mode_label_text(self) -> str:
        """O rótulo do topo para o estado de agora (o mesmo texto que as skins desenham)."""
        from app.widgets.timer.skins.skin import TimerState, mode_label
        return mode_label(TimerState(current_seconds=self.current_seconds, target_duration=self.target_duration,
                                     mode=self.mode, is_running=self.is_running, alarm_time=self.alarm_time,
                                     alarm_finished=self.alarm_finished))

    def _step_mode_change(self):
        now = time.perf_counter()
        if not self._mode_change.busy(now) and not self._arm_flight.busy(now):
            self._mode_clock.stop()
        self.update()

    def mode_change_fx(self) -> tuple:
        """(digit_fx, label_fx) para o TimerState da pintura: o pop-in em curso, ou (None, None) parado."""
        now = time.perf_counter()
        if not self._mode_change.busy(now):
            return None, None
        change = self._mode_change
        return (lambda key, i: change.char_state(key, i, now)), change.label_state(now)

    def arm_change_fx(self):
        """O quadro do voo do horário (armar/desarmar o Alarme) para o TimerState da pintura, ou None parado."""
        return self._arm_flight.fx(time.perf_counter())

    @property
    def time_morph(self) -> float:
        """0 = MM:SS:cc, 1 = HH:MM:SS; no meio da troca de formato, o valor intermediário da mola."""
        return max(0.0, min(1.0, self._morph.value))

    @staticmethod
    def format_time_digits(seconds: float) -> str:
        """Formata o tempo no padrão clássico do Windows Timer (HH:MM:SS)."""
        tot = max(0, int(round(seconds)))
        hrs = tot // 3600
        mins = (tot % 3600) // 60
        secs = tot % 60
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"

    # --- Animação do Botão Fechar no Topo Esquerdo ---

    def enterEvent(self, event):
        window_occlusion_watcher().mark_visible(self)
        self._hovered = True
        self._close_target_opacity = 1.0
        if not self._close_anim_timer.isActive():
            self._close_anim_timer.start()
        self._sync_enter_hover(event)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._close_hovered = False
        self._resize_hovered = False
        if hasattr(self, "hovered_btn"):
            self.hovered_btn = None
        if hasattr(self, "_hovered_btn"):
            self._hovered_btn = None
        self._mode_wheel_acc = 0.0
        self._last_mode_step = 0.0
        self._close_target_opacity = 0.0
        if not self._close_anim_timer.isActive():
            self._close_anim_timer.start()
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()
        super().leaveEvent(event)

    def _step_close_anim(self):
        diff = self._close_target_opacity - self._close_opacity
        if abs(diff) < 0.04:
            self._close_opacity = self._close_target_opacity
            self._close_anim_timer.stop()
        else:
            self._close_opacity += diff * 0.3
        self.update()

    # --- Geometrias e Hit Testing ---

    def get_close_btn_rect(self) -> QRectF:
        """Retorna o retângulo do botão fechar no topo esquerdo do card."""
        pad = 12.0
        size = 22.0
        return QRectF(pad, pad, size, size)

    def get_resize_grip_rect(self) -> QRectF:
        """Retorna a área de clique para redimensionamento no canto inferior direito."""
        grip_size = 20.0
        return QRectF(self.width() - grip_size, self.height() - grip_size, grip_size, grip_size)

    # --- Menu de Contexto Fluent Adaptativo ---

    def _build_menu_qss(self) -> str:
        # O menu é do Windows/Hub, não do tema do Timer: o texto do tema (ex.: branco) sobre o fundo do menu claro o
        # deixaria ilegível, e a borda translúcida do tema aparece mais clara nas curvas.
        return get_fluent_menu_stylesheet(self._hub_theme)

    def contextMenuEvent(self, event):
        # Atualiza o tema do Hub (claro/escuro/destaque) SEM perder o tema do Timer que vai por cima no widget: antes
        # isto atribuía o tema do Hub a `self.theme` e descartava as cores do tema (destaque, borda, botões).
        self.update_theme()
        menu_qss = self._build_menu_qss()

        menu = FluentTimerMenu(parent=self, theme=self._hub_theme)
        menu.setFont(get_ui_font(13))
        menu.setStyleSheet(menu_qss)

        # Barra superior Fluent Rail: ações rápidas sem submenu
        is_remembered = config_manager.is_timer_position_remembered()
        is_smart = config_manager.is_timer_smart_hover_enabled()
        bar_items = [
            ActionBarItem(
                key="pin",
                icon="pin",
                tooltip=t("timer_menu_remember"),
                toggle=True,
                checked=is_remembered,
                on_trigger=self._toggle_remember_position,
            ),
            ActionBarItem(
                key="smart_hover",
                icon="smart_hover",
                tooltip=t("timer_menu_smart_hover"),
                toggle=True,
                checked=is_smart,
                on_trigger=self._toggle_smart_hover,
            ),
            ActionBarItem(
                key="reset_size",
                icon="reset_size",
                tooltip=t("timer_menu_reset_size"),
                spin_on_click=True,
                on_trigger=self._reset_default_size,
            ),
            ActionBarItem(
                key="desktop",
                icon="desktop",
                tooltip=t("weather_menu_desktop"),     # "Fixar na área de trabalho" (o mesmo texto em todo widget)
                toggle=True,
                checked=self.desktop_mode_target(),
                on_trigger=self.desktop_mode_changed.emit,
            ),
            *anchor_bar_items(self),
        ]
        menu.add_action_bar(bar_items)

        # Alternar Modo (Temporizador vs Cronômetro vs Alarme) — omitido em skins de foco puro
        if self.SUPPORTS_MODES:
            mode_menu = FluentTimerMenu(t("timer_menu_mode"), menu, theme=self._hub_theme)
            mode_menu.setFont(get_ui_font(13))
            mode_menu.setStyleSheet(menu_qss)

            act_timer = QAction(t("timer_mode_timer"), self)
            mode_menu.set_trailing_check(act_timer, self.mode == "timer")
            act_timer.triggered.connect(lambda: self.mode_changed.emit("timer"))
            mode_menu.addAction(act_timer)

            act_stopwatch = QAction(t("timer_mode_stopwatch"), self)
            mode_menu.set_trailing_check(act_stopwatch, self.mode == "stopwatch")
            act_stopwatch.triggered.connect(lambda: self.mode_changed.emit("stopwatch"))
            mode_menu.addAction(act_stopwatch)

            act_alarm = QAction(t("timer_mode_alarm"), self)
            mode_menu.set_trailing_check(act_alarm, self.mode == "alarm")
            act_alarm.triggered.connect(lambda: self.mode_changed.emit("alarm"))
            mode_menu.addAction(act_alarm)
            menu.addMenu(mode_menu)

            menu.addSeparator()

        # Fechar Widget
        act_configure = QAction(t("menu_configure_widget"), self)
        act_configure.triggered.connect(self.configure_requested.emit)
        menu.addAction(act_configure)
        act_close = QAction(t("menu_close_widget"), self)
        act_close.triggered.connect(self.close_requested.emit)
        menu.addAction(act_close)

        menu.exec(event.globalPos())

    def _toggle_remember_position(self, checked: bool):
        checked = bool(checked)
        if checked:
            origin = self.square_origin()
            config_manager.set_timer_position_remembered(True, origin.x(), origin.y())
        else:
            config_manager.set_timer_position_remembered(False)
        self.remember_position_changed.emit(checked)

    def _toggle_smart_hover(self, checked: bool):
        checked = bool(checked)
        config_manager.set_timer_smart_hover_enabled(checked)
        self.update()
        self.smart_hover_changed.emit(checked)

    def _reset_default_size(self):
        """Volta ao tamanho automático (proporcional à tela); o controller anima e grava, como o botão do Hub."""
        self.auto_size_requested.emit()

    def _handle_mode_wheel(self, event) -> bool:
        """Ctrl+roda alterna entre os modos (Temporizador, Cronômetro, Alarme)."""
        if not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            return False
        if not self.SUPPORTS_MODES:
            event.ignore()
            return True
        dy = event.angleDelta().y()
        if not dy:
            return True
        self._mode_wheel_acc += dy / 120.0
        if abs(self._mode_wheel_acc) < self.MODE_WHEEL_THRESHOLD:
            event.accept()
            return True
        direction = 1 if self._mode_wheel_acc < 0 else -1
        self._mode_wheel_acc = 0.0
        now = time.monotonic()
        if now - self._last_mode_step >= self.MODE_WHEEL_COOLDOWN_S:
            self._last_mode_step = now
            cur = self.MODES.index(self.mode) if self.mode in self.MODES else 0
            self.mode_changed.emit(self.MODES[(cur + direction) % len(self.MODES)])
        event.accept()
        return True

    def wheelEvent(self, event):
        if self._handle_mode_wheel(event):
            return
        super().wheelEvent(event)
