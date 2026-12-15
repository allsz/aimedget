import ctypes
import math
import sys
import time
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QPainter, QPainterPath, QPen, QWheelEvent
from PySide6.QtWidgets import QToolTip, QWidget

from app.core import osd_anchor
from app.core.position_glide import PositionGlide, reposition_with_glide
from app.widgets.volume_mixer.skin_transition import DURATION_MS as SKIN_SWITCH_MS, SkinTransition, mix_color
from app.core.refresh_rate import refresh_interval_ms
from app.core.typography import get_ui_font
from app.services.audio_endpoint_service import AudioEndpoint
from app.services.audio_mixer_service import AppAudioSession
from app.core.theme_art import (
    paint_background,
    paint_card_shadow,
    paint_stickers,
    paint_stickers_behind,
)
from app.ui_components.fluent_slider import FluentSlider
from app.widgets.volume_mixer.theme import DEFAULT_THEME, MixerTheme, load_user_theme
from app.widgets.volume_mixer.theme_shape import (
    DEFAULT_HEADER, POP_DURATION_S, Header, art_overflow, digits_overhang, hairline, paint_digits, paint_plates, pop_amount,
    tilt_transform,
)
from app.core.theme_crossfade import mode_crossfade
from app.core.widget_animator import animations_enabled
from app.widgets.volume_mixer.app_volume_row import AppVolumeRow, MasterDeviceDrawer
from app.widgets.volume_mixer import type_skin
from app.core.frame_clock import FrameTimer


class VolumeMixerFlyout(QWidget):
    """
    Flyout Redesign do Controle de Volume e Mixer por Aplicativo (Windows 11 / FluentFlyouts):
    - Posicionado no centro inferior da tela, logo acima da barra de tarefas.
    - Animação de entrada surgindo de baixo para cima em poucos ms (cubic-out).
    - Barra superior (240x50px): Ícone de Speaker (mute), Master Slider, Volume numérico e botão retrátil (^ / v).
    - Gaveta retrátil (até 240x270px): Lista de aplicativos com ícones nativos reais, sliders individuais e scroll suave.
    - Âncora configurável (8 posições, compartilhada com o Caps Lock; ver app/core/osd_anchor.py): a borda ancorada
      do card fica parada e a gaveta cresce para longe dela (para cima embaixo, para baixo no topo, dos dois lados
      no meio). Nada é desenhado de cabeça para baixo.
    """

    master_volume_dragged = Signal(int)
    master_mute_toggled = Signal()
    app_volume_dragged = Signal(str, int)
    app_mute_toggled = Signal(str)
    app_routing_changed = Signal(str, str, str)  # (app_id, flow, device_id)
    default_device_changed = Signal(str, str)    # (flow, device_id): gaveta do ícone do volume principal
    refresh_requested = Signal()
    card_top_changed = Signal(float, bool)
    card_bounds_changed = Signal(float, float, bool)   # (topo visual, base visual, ativo) em coordenadas de tela
    visibility_changed = Signal(bool)   # na tela / fora: o serviço só varre os apps com o mixer visível

    CARD_W = 240
    COLLAPSED_H = 50
    EXPANDED_MAX_H = 370
    HEADER_H = 48.5
    ROW_PITCH = 34.5
    FIRST_ROW_OFFSET_Y = 70.5
    MAX_VISIBLE_ROWS = 6
    LIST_BOTTOM_PAD = 14.0   # do fim da lista à base do card aberto
    LIST_TAIL = 8.0          # o que a conta da área visível da lista desconta embaixo
    # As medidas acima mudam com o `layout` do tema (ver _apply_layout_metrics); estas são as do desenho original
    FLUENT_METRICS = {"HEADER_H": 48.5, "COLLAPSED_H": 50, "FIRST_ROW_OFFSET_Y": 70.5, "LIST_BOTTOM_PAD": 14.0,
                      "LIST_TAIL": 8.0}

    SHADOW_MARGIN = 14
    SLIDE_TRAVEL_PX = 28
    TASKBAR_GAP_PX = 12

    HOLD_DURATION_MS = 2400
    SLIDE_IN_DURATION_S = 0.19
    SLIDE_OUT_DURATION_S = 0.16
    EXPAND_DURATION_S = 0.20

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)

        # Estado Master
        self.master_volume = 50
        self.master_muted = False
        self.master_slider = FluentSlider(*DEFAULT_HEADER.slider, cy=24.5)
        self.master_slider.value = 50
        self.theme: MixerTheme = DEFAULT_THEME
        # Folga da janela transparente (esq., topo, dir., base) e quanto a arte passa do card em cima/embaixo;
        # recalculados quando o tema muda
        self._margins = (float(self.SHADOW_MARGIN),) * 4
        self._art_top = 0.0
        self._art_bottom = 0.0
        self._art_left = 0.0
        self._art_right = 0.0
        # Número em imagem (tema com `digits`): último valor desenhado e quando ele mudou (o "pulo")
        self._digits_value: int | None = None
        self._digits_pop_start = 0.0
        # Troca de visual em curso (mola de morph / encolhe e salta; ver skin_transition.py). `_content_only`: a foto do
        # conteúdo antigo é tirada com o cartão e a arte omitidos.
        self._skin_tx: SkinTransition | None = None
        self._content_only = False
        self._tx_from_h: float | None = None   # altura do card quando a troca começou (a altura vai na mola do card)
        # Visual "Mínima" (layout "type", type_skin.py): movimentos pequenos e o arrasto para os lados em curso
        self._type_fx = type_skin.TypeFx()
        self._scrub: type_skin.Scrub | None = None

        # Âncora na tela e empilhamento com o Caps Lock no meio da tela: o mixer desce metade da altura do
        # Caps Lock (+ o espaço entre eles) para o PAR ficar centralizado; animado para os dois se afastarem juntos
        self._anchor = osd_anchor.DEFAULT_ANCHOR
        self._caps_active = False
        self._caps_visual_h = 0.0
        self._stack_offset = 0.0
        self._stack_offset_target = 0.0

        # Estado de hover/press nos botões do cabeçalho
        self._speaker_hovered = False
        self._chevron_hovered = False
        self._chevron_pressed = False

        # Estado retrátil (Mixer de Apps)
        self.is_expanded = False
        self._expand_t = 0.0          # 0.0 = recolhido (50px), 1.0 = expandido (até EXPANDED_MAX_H)
        self._expand_start_t = 0.0
        self._expand_target_t = 0.0
        self._expand_anim_start = 0.0

        # Altura dinâmica contínua do container do card (interpolação a 144 Hz)
        self._anim_card_h = float(self.COLLAPSED_H)

        # Lista de linhas de aplicativos e rolagem (scroll)
        self._rows: list[AppVolumeRow] = []
        self._scroll_y = 0.0
        self._target_scroll_y = 0.0
        self._dragging_scrollbar = False
        self._scrollbar_drag_start_y = 0.0
        self._scrollbar_start_scroll = 0.0
        self._active_drag_row: AppVolumeRow | None = None

        # Roteamento de áudio por aplicativo (Opção B - Gaveta Inline)
        self._cached_outputs: list[AudioEndpoint] = []
        self._cached_inputs: list[AudioEndpoint] = []
        self._app_routing_map: dict[str, dict[str, str]] = {}

        # Botão direito no alto-falante do cabeçalho: gaveta dos dispositivos PADRÃO do Windows (Saída/Entrada).
        # Abre logo abaixo do cabeçalho com o mixer recolhido ou expandido (aí empurra a lista de apps).
        self._master_drawer = MasterDeviceDrawer(on_routing_changed=self._on_master_routing_changed)

        # Barra de rolagem dinâmica (Fluent Design):
        # Só existe quando _max_scroll() > 0.5; aparece temporariamente em scroll ou hover
        self._scrollbar_opacity = 0.0
        self._scrollbar_target_opacity = 0.0
        self._scrollbar_hovered = False
        self._scrollbar_fade_timer = QTimer(self)
        self._scrollbar_fade_timer.setSingleShot(True)
        self._scrollbar_fade_timer.timeout.connect(self._on_scrollbar_fade_timeout)

        # Estado de animação de entrada/saída (Slide-up + Fade)
        self._slide_t = 0.0           # 0.0 = oculto embaixo, 1.0 = posição final acima da taskbar
        self._slide_start_t = 0.0
        self._slide_target_t = 0.0
        self._slide_anim_start = 0.0
        self._is_hiding = False

        # Timer de renderização sincronizado com o Refresh Rate (Hz) do monitor via PreciseTimer
        self._last_tick_time = time.perf_counter()
        self._anim_timer = FrameTimer(self)
        self._anim_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._sync_refresh_rate_interval()
        self._anim_timer.timeout.connect(self._on_tick)

        # Timer de auto-ocultação por inatividade
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._try_start_hide)

        # Troca de posição com o flyout na tela: o card desliza do lugar antigo para o novo (ver set_anchor)
        self._glide = PositionGlide(self.move, parent=self)
        self._glide.finished.connect(self._on_glide_finished)

        # Clique fora do card esconde o mixer (ver _poll_outside_click); só roda enquanto a janela está visível
        self._mouse_was_down = False
        self._click_timer = QTimer(self)
        self._click_timer.setInterval(15)
        self._click_timer.timeout.connect(self._poll_outside_click)

        # Nome do app ao passar o mouse no ícone: some com um atraso curto (ver _update_app_tooltip)
        self._tip_hide_timer = QTimer(self)
        self._tip_hide_timer.setSingleShot(True)
        self._tip_hide_timer.setInterval(self.TOOLTIP_HIDE_DELAY_MS)
        self._tip_hide_timer.timeout.connect(self._hide_app_tooltip)

        self._apply_window_canvas_size()

    def _sync_refresh_rate_interval(self):
        """Ajusta o intervalo do timer para a taxa de atualização nativa do monitor onde o OSD aparece."""
        interval_ms = refresh_interval_ms(self)
        if self._anim_timer.interval() != interval_ms:
            self._anim_timer.setInterval(interval_ms)

    def _start_anim_timer(self):
        """Inicia o timer de animação garantindo timestamp atualizado sem freeze ou saltos residuais."""
        self._last_tick_time = time.perf_counter()
        if not self._anim_timer.isActive():
            self._anim_timer.start()

    def _target_expanded_height(self) -> float:
        """Calcula a altura ideal do container adaptando-se às linhas de apps e gavetas inline abertas."""
        total_rows_h = sum(r.get_target_height() for r in self._rows)
        wanted = self.HEADER_H + self._master_drawer.target_extra_height() + total_rows_h + self.LIST_BOTTOM_PAD
        return min(float(self.EXPANDED_MAX_H), max(self._collapsed_height(target=True), wanted))

    def _collapsed_height(self, target: bool = False) -> float:
        """Altura do card recolhido: o cabeçalho e, se aberta, a gaveta de dispositivos do volume principal."""
        d = self._master_drawer
        extra = d.target_extra_height() if target else d.extra_height()
        return min(float(self.EXPANDED_MAX_H), self.COLLAPSED_H + extra)

    def _list_top(self) -> float:
        """Onde começa a lista de apps (y relativo ao card): abaixo do cabeçalho e da gaveta do volume principal."""
        return self.HEADER_H + self._master_drawer.extra_height()

    def _list_rows_top(self, y0: float) -> float:
        """Y (janela) do topo da primeira linha de app, já com a rolagem."""
        return (y0 + (self.FIRST_ROW_OFFSET_Y - self.ROW_PITCH * 0.5)
                + self._master_drawer.extra_height() - self._scroll_y)

    def _current_card_height(self) -> float:
        return self._anim_card_h

    def _visible_content_height(self) -> float:
        """Retorna a altura visível real disponível para a lista de aplicativos dentro do card."""
        current_h = (self._anim_card_h if self._anim_card_h > self._collapsed_height() + 0.5
                     else self._target_expanded_height())
        floor = 60.0 if self._master_drawer.extra_height() < 1.0 else 20.0
        return max(floor, current_h - self._list_top() - self.LIST_TAIL)

    def _target_visible_content_height(self) -> float:
        """Retorna a altura visível que o card terá ao final da transição."""
        target_h = self._target_expanded_height() if self.is_expanded else self._collapsed_height(target=True)
        extra = self._master_drawer.target_extra_height()
        floor = 60.0 if extra < 1.0 else 20.0
        return max(floor, target_h - self.HEADER_H - extra - self.LIST_TAIL)

    # --- Gaveta de dispositivos do volume principal (botão direito no alto-falante) ---

    def toggle_master_drawer(self):
        """Abre/fecha a gaveta dos dispositivos padrão. Abrir fecha a gaveta de qualquer app (modo acordeão)."""
        d = self._master_drawer
        if not d.is_routing_open:
            for r in self._rows:
                r.close_routing()
        d.toggle_routing()
        if not animations_enabled():
            d.snap()
            for r in self._rows:
                if not r.is_routing_open:
                    r.reset_routing()   # a que o acordeão fechou some na hora também
            self._anim_card_h = self._target_expanded_height() if self.is_expanded else self._collapsed_height()
        self._clamp_scroll()
        self._restart_hide_timer()
        self._sync_refresh_rate_interval()
        self._start_anim_timer()
        self._notify_card_top()
        self.update()

    def _on_master_routing_changed(self, _app_id: str, flow: str, device_id: str):
        """Usuário escolheu um dispositivo na gaveta do volume principal: vira o padrão do Windows."""
        self.default_device_changed.emit(flow, device_id)
        self._restart_hide_timer()
        self._start_anim_timer()
        self.update()

    def on_endpoints_updated(self, outputs: list[AudioEndpoint], inputs: list[AudioEndpoint]):
        """Atualiza a lista de dispositivos de Saída e Entrada conhecidos pelo sistema."""
        self._cached_outputs = outputs
        self._cached_inputs = inputs
        self._master_drawer.set_system_endpoints(outputs, inputs)
        for row in self._rows:
            rout = self._app_routing_map.get(row.app_id, {})
            row.set_endpoints(
                outputs,
                inputs,
                rout.get("output", "__default__"),
                rout.get("input", "__default__"),
            )
        if self.isVisible():
            self.update()

    def _on_row_routing_changed(self, app_id: str, flow: str, device_id: str):
        """Disparado quando o usuário altera a rota de um aplicativo na gaveta inline."""
        if app_id not in self._app_routing_map:
            self._app_routing_map[app_id] = {}
        self._app_routing_map[app_id][flow] = device_id
        self.app_routing_changed.emit(app_id, flow, device_id)
        self._restart_hide_timer()
        self._start_anim_timer()
        self.update()

    def _apply_window_canvas_size(self, override_pos: tuple[int, int] | None = None):
        """
        Ajusta o tamanho da janela e a reposiciona pela âncora. A janela fica SEMPRE com espaço para a gaveta:
        expandir/recolher só muda o que é pintado dentro dela. Redimensionar uma
        janela translúcida a cada clique mostrava, por um quadro, o bitmap antigo (o card recolhido) no topo da
        janela nova antes de o conteúdo certo chegar: era o flash do card "pulando" antes da animação. Os pixels
        transparentes da janela deixam o clique passar, então a área extra não bloqueia nada.
        """
        ml, mt, mr, mb = self._margins
        win_w = int(self.CARD_W + ml + mr)
        win_h = int(self._slot_height() + mt + mb + self.SLIDE_TRAVEL_PX)
        if (win_w, win_h) == (self.width(), self.height()):
            if override_pos is not None:
                self.move(override_pos[0], override_pos[1])
            else:
                self._place_window()
            return
        # Tamanho E posição numa operação só. Antes era setFixedSize + move (duas chamadas ao Windows): entre elas a
        # janela translúcida aparecia um quadro com o bitmap antigo na posição errada (o flicker/tearing ao expandir
        # e ao fim do recolhimento). Sem travar o tamanho primeiro, o setGeometry não é limitado pelo fixo antigo.
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)
        pos = override_pos if override_pos is not None else self._target_pos(win_h)
        if pos is None:
            self.resize(win_w, win_h)
        else:
            self.setGeometry(pos[0], pos[1], win_w, win_h)
        self.setFixedSize(win_w, win_h)   # já está no tamanho: só trava, sem novo resize
        if self.isVisible() and self.updatesEnabled():
            self.repaint()   # pinta já no tamanho novo, antes de o compositor mostrar um quadro com o conteúdo velho

    def _slot_height(self) -> float:
        """Altura máxima que o card pode ter com o tamanho de janela em uso."""
        return float(self.EXPANDED_MAX_H)

    def _vertical(self) -> str:
        return osd_anchor.vertical(self._anchor)

    def _place_window(self):
        """
        Move a janela para que a borda ANCORADA do card fique sempre no mesmo ponto da tela; a folga (e a arte
        que passa da borda) ficam por fora disso. Layout vertical da janela (o deslize vem do lado da âncora):
        - embaixo / meio: [folga][card][folga][deslize]
        - em cima:        [folga][deslize][card][folga]
        """
        if self._glide.is_running():
            return   # o deslize leva a janela; ao terminar ela é posta no lugar exato (_on_glide_finished)
        pos = self._target_pos(self.height())
        if pos is not None:
            self.move(pos[0], pos[1])

    def _target_pos(self, win_h: int) -> tuple[int, int] | None:
        """Posição (x, y) da janela para a altura `win_h` (separado do move para poder mover e redimensionar juntos)."""
        avail = osd_anchor.primary_available_geometry()
        if avail is None:
            return None
        ml, mt, _mr, mb = self._margins
        card_x = osd_anchor.card_left_x(self._anchor, avail, float(self.CARD_W), self._art_left, self._art_right)
        x = int(round(card_x - ml))
        edge_gap = self.TASKBAR_GAP_PX + self.SHADOW_MARGIN
        v = self._vertical()
        if v == "top":
            card_top = avail.y() + edge_gap + self._art_top
            y = card_top - mt - self.SLIDE_TRAVEL_PX
        elif v == "middle":
            center = avail.y() + avail.height() / 2.0 + self._stack_offset
            y = center - (mt + self._slot_height() / 2.0)
        else:
            card_bottom_gap = edge_gap + self._art_bottom
            y = avail.y() + avail.height() - card_bottom_gap + mb + self.SLIDE_TRAVEL_PX - win_h
        return x, int(round(y))

    def _card_rect(self) -> QRectF:
        x0 = self._margins[0]
        mt = self._margins[1]
        card_h = self._current_card_height()
        slide_offset = (1.0 - self._slide_t) * self.SLIDE_TRAVEL_PX
        v = self._vertical()
        if v == "top":
            # topo fixo: a gaveta cresce para BAIXO e o card desliza vindo de cima
            y0 = mt + self.SLIDE_TRAVEL_PX - slide_offset
        elif v == "middle":
            # centro fixo: a gaveta cresce para os dois lados
            y0 = mt + self._slot_height() / 2.0 - card_h / 2.0 + slide_offset
        else:
            base_bottom = float(self.height() - self._margins[3] - self.SLIDE_TRAVEL_PX)
            y0 = base_bottom + slide_offset - card_h
        return QRectF(x0, y0, float(self.CARD_W), card_h)

    def _header(self) -> Header:
        """Onde ficam a faixa do volume principal e o botão da seta (o tema pode mudar; o padrão é o original)."""
        return self.theme.header or DEFAULT_HEADER

    def _master_span(self, x0: float) -> tuple[float, float]:
        """(x inicial, x final) da faixa do volume principal na tela do card."""
        a, b = self._header().slider
        return x0 + a, x0 + b

    def _tilt_transform(self):
        """Rotação do card pedida pelo tema (`tilt`), ou None. Vale para a pintura e, invertida, para o mouse."""
        tilt = self._skin_tx.tilt() if self._skin_tx is not None else self.theme.tilt
        if not tilt:
            return None
        return tilt_transform(self._card_rect(), tilt, self._vertical())

    def _card_point(self, pos: QPointF) -> QPointF:
        """Ponto do mouse no sistema do card (desfaz a inclinação do tema)."""
        tf = self._tilt_transform()
        if tf is None:
            return pos
        inverse, ok = tf.inverted()
        return inverse.map(pos) if ok else pos

    # --- Âncora e empilhamento com o Caps Lock ---

    def set_anchor(self, anchor: str):
        """
        Troca a âncora (Hub) e reposiciona, inclusive com o flyout na tela: o card desliza do lugar antigo até o
        novo (ver app/core/position_glide.py). Escondido, ou sem efeitos de animação, vai direto.
        """
        anchor = osd_anchor.normalize(anchor)
        if anchor == self._anchor:
            return

        def relayout():
            self._anchor = anchor
            self._update_stack_offset_target()
            self._stack_offset = self._stack_offset_target
            self._apply_window_canvas_size()   # a janela vai ao lugar FINAL

        gliding = reposition_with_glide(self, self._glide, lambda: self._card_rect().topLeft(), relayout)
        if self.isVisible() and not gliding:
            self._notify_card_top()
        if self.isVisible():
            self.update()

    def _on_glide_finished(self):
        """Terminou de deslizar: confere o lugar exato (pode ter mudado no caminho) e avisa o Caps Lock empilhado."""
        self._place_window()
        self._notify_card_top()

    def anchor(self) -> str:
        return self._anchor

    def column_center_x(self) -> float | None:
        """Centro X (tela) do card na âncora atual, mesmo fora da tela: o Caps Lock se alinha por ele."""
        avail = osd_anchor.primary_available_geometry()
        if avail is None:
            return None
        left = osd_anchor.card_left_x(self._anchor, avail, float(self.CARD_W), self._art_left, self._art_right)
        return left + self.CARD_W / 2.0

    def _update_stack_offset_target(self):
        if self._vertical() == "middle" and self._caps_active:
            self._stack_offset_target = (self._caps_visual_h + osd_anchor.STACK_GAP_PX) / 2.0
        else:
            self._stack_offset_target = 0.0

    def on_caps_presence_changed(self, visual_h: float, is_active: bool):
        """O Caps Lock apareceu/sumiu: no meio da tela, abre (ou fecha) espaço para o par ficar centralizado."""
        self._caps_active = is_active
        self._caps_visual_h = float(visual_h) if is_active else 0.0
        self._update_stack_offset_target()
        if not self.isVisible():
            self._stack_offset = self._stack_offset_target
            return
        if abs(self._stack_offset - self._stack_offset_target) > 0.3:
            self._start_anim_timer()

    def _apply_theme(self, theme: MixerTheme, mode_switch: bool = False, showing: bool = False):
        """Propaga o tema ao cabeçalho e a todas as linhas. Não faz nada se o tema não mudou.
        `mode_switch`: o Windows trocou de claro/escuro (visual "Windows"): dissolvência de modo em vez da de tema.
        `showing`: quem chama vai mostrar o flyout em seguida (`show_osd`), então uma saída em curso é desfeita e o
        cartão ainda na tela conta como parado. Escolher um visual no Hub é um clique FORA do flyout: o monitor de
        clique-fora (15 ms) às vezes via o aperto antes do pedido do Hub chegar e começava a esconder o flyout, e a
        troca acontecia no corte, sem o "encolhe e salta" das figurinhas (de/para a Mínima, ao acaso)."""
        if theme is self.theme:
            return
        if showing:
            on_screen = self._slide_t >= 0.5   # o mesmo limiar do clique-fora: abaixo disso o cartão já quase saiu
        else:
            on_screen = not self._is_hiding and self._slide_t >= 0.98   # já parado na tela
        settled = self.isVisible() and on_screen
        if self.isVisible() and mode_switch:
            with mode_crossfade(self):
                self._apply_theme_now(theme)
        elif settled and animations_enabled() and self.width() > 1:
            self._begin_skin_transition(theme)   # escolhendo temas em sequência: mola de morph / encolhe e salta
        else:
            self._apply_theme_now(theme)

    def _begin_skin_transition(self, theme: MixerTheme):
        """
        Troca de visual com o flyout na tela (skin_transition.py). A foto leva só o CONTEÚDO antigo; o cartão e a arte
        são pintados ao vivo dos dois visuais. A janela vai ao tamanho do visual novo com folga para a arte antiga
        (as figurinhas saem de dentro dela) e o card desliza ao lugar novo na mesma duração (a âncora depende da arte).
        """
        # Se outra troca estava no meio, limpa antes de fotografar para nunca capturar conteúdo apagado (piscada)
        self._skin_tx = None
        self._content_only = True
        try:
            photo = self.grab()
        finally:
            self._content_only = False
        tx = SkinTransition(self.theme, theme, photo, self._card_rect().topLeft(), SKIN_SWITCH_MS)
        self._tx_from_h = self._anim_card_h   # visuais de alturas diferentes: o card vai à nova na mola do cartão

        def relayout():
            self._skin_tx = tx
            self._apply_theme_now(theme)

        was_enabled = self.updatesEnabled()
        if was_enabled:
            self.setUpdatesEnabled(False)
        try:
            # Sem unseen_while_relayout e sem duplo salto (final -> start): calcula `start` ANTES do setGeometry
            # para posicionar a janela direto em `start` numa única chamada Win32, deslizando suavemente até `final`.
            animate = self.isVisible() and animations_enabled()
            start = final = None
            if animate:
                self._glide.stop()
                old_card_tl = QPointF(self.pos()) + self._card_rect().topLeft()
            self._skin_tx = tx
            self._apply_theme_props(theme)
            self._update_margins()
            ml, mt, mr, mb = self._margins
            win_h = int(self._slot_height() + mt + mb + self.SLIDE_TRAVEL_PX)
            target = self._target_pos(win_h)
            if animate and target is not None:
                # Calcula onde o card ficará dentro da nova altura `win_h` antes de redimensionar
                card_h = self._current_card_height()
                slide_offset = (1.0 - self._slide_t) * self.SLIDE_TRAVEL_PX
                v = self._vertical()
                if v == "top":
                    new_y0 = mt + self.SLIDE_TRAVEL_PX - slide_offset
                elif v == "middle":
                    new_y0 = mt + self._slot_height() / 2.0 - card_h / 2.0 + slide_offset
                else:
                    new_y0 = float(win_h - mb - self.SLIDE_TRAVEL_PX) + slide_offset - card_h
                new_card_offset = QPointF(ml, new_y0)
                start_pt = (old_card_tl - new_card_offset).toPoint()
                final = QPoint(target[0], target[1])
                start = start_pt
                self._apply_window_canvas_size(override_pos=(start.x(), start.y()))
            else:
                self._apply_window_canvas_size()
            tx.start()
            self._start_anim_timer()
            if animate and start is not None and final is not None and start != final:
                self._glide.start(start, final, SKIN_SWITCH_MS)
        finally:
            if was_enabled:
                self.setUpdatesEnabled(True)
                if self.isVisible():
                    self.repaint()

    def _end_skin_tx(self):
        """Fim da troca: a janela encolhe para a folga do visual novo (o card não se mexe)."""
        was_enabled = self.updatesEnabled()
        if was_enabled:
            self.setUpdatesEnabled(False)
        try:
            self._skin_tx = None
            self._tx_from_h = None
            self._update_margins()
            self._apply_window_canvas_size()
        finally:
            if was_enabled:
                self.setUpdatesEnabled(True)
                if self.isVisible():
                    self.repaint()

    def _apply_layout_metrics(self, theme: MixerTheme):
        """Altura do cabeçalho, do card fechado e onde a lista começa: dependem do desenho (`layout`) do tema."""
        metrics = type_skin.METRICS if theme.layout == "type" else self.FLUENT_METRICS
        for name, value in metrics.items():
            setattr(self, name, value)
        self._scrub = None
        if theme.layout != "type":
            self.unsetCursor()

    def _settled_card_height(self) -> float:
        return self._target_expanded_height() if self.is_expanded else self._collapsed_height(target=True)

    def _apply_theme_props(self, theme: MixerTheme):
        self._apply_layout_metrics(theme)
        self.theme = theme
        self.master_slider.apply_colors(
            theme.accent, theme.thumb, theme.thumb_outer, theme.thumb_border, theme.track_inactive
        )
        self.master_slider.apply_style(theme.slider_style, theme.slider_height, theme.slider_slant, theme.slider_taper)
        self._digits_value = None   # o primeiro número do tema novo aparece sem pulo
        for row in self._rows:
            row.apply_theme(theme)
        self._master_drawer.apply_theme(theme)
        self._master_drawer.lead = digits_overhang(theme.digits, self.HEADER_H)   # gaveta abaixo do número em imagem

    def _apply_theme_now(self, theme: MixerTheme):
        self._apply_theme_props(theme)
        if abs(self._expand_t - self._expand_target_t) <= 0.004:
            self._anim_card_h = self._settled_card_height()   # outro desenho pode ter outra altura
        self._update_margins()
        # A janela SEMPRE acompanha as margens (mesmo com o flyout na tela, ex.: trocar de tema no Hub): o card
        # fica no mesmo ponto da tela por construção, então não há salto; sem isso o card sairia cortado.
        self._apply_window_canvas_size()

    def _update_margins(self):
        """Folga da janela para sombra e figurinhas que passam da borda (senão a janela transparente as corta)."""
        base = float(self.SHADOW_MARGIN)
        heights = (float(self.COLLAPSED_H), float(self.EXPANDED_MAX_H))
        own = art_overflow(self.theme, float(self.CARD_W), heights)
        ov_l, ov_t, ov_r, ov_b = own
        # Na troca de visual a janela guarda também a folga do visual ANTIGO (as figurinhas saem de dentro dela);
        # o lugar do card (`_art_*`) já é o do visual novo
        wide = own
        if self._skin_tx is not None:
            wide = tuple(max(a, b) for a, b in zip(own, art_overflow(self._skin_tx.old, float(self.CARD_W), heights)))
        grow = lambda ov: max(base, math.ceil(ov) + 2.0) if ov else base
        self._margins = tuple(grow(ov) for ov in wide)
        self._art_top = float(math.ceil(ov_t)) if ov_t else 0.0
        self._art_bottom = float(math.ceil(ov_b)) if ov_b else 0.0
        self._art_left = float(math.ceil(ov_l)) if ov_l else 0.0
        self._art_right = float(math.ceil(ov_r)) if ov_r else 0.0

    def on_master_volume_changed(self, volume: int, is_muted: bool):
        """Sincroniza o estado do volume principal vindo do AudioMixerService."""
        self.master_volume = volume
        self.master_muted = is_muted
        if not self.master_slider.is_dragging:
            # vindo de fora (troca de dispositivo, teclas de volume): desliza; o arrasto e a roda já puseram o valor
            self.master_slider.glide_to(volume)
        self.master_slider.is_muted = is_muted
        if self.isVisible():
            if self.master_slider.is_gliding():
                self._start_anim_timer()
            self.update()

    def on_sessions_updated(self, sessions: list[AppAudioSession]):
        """Atualiza a lista de aplicativos preservando sliders e gavetas inline abertas."""
        existing_map = {r.app_id: r for r in self._rows}
        new_rows: list[AppVolumeRow] = []
        for s in sessions:
            rout = self._app_routing_map.get(s.app_id, {})
            sel_out = rout.get("output", "__default__")
            sel_in = rout.get("input", "__default__")
            if s.app_id in existing_map:
                row = existing_map[s.app_id]
                row.sync_from_session(s.volume, s.is_muted, s.icon)
                row.set_endpoints(self._cached_outputs, self._cached_inputs, sel_out, sel_in)
                new_rows.append(row)
            else:
                row = AppVolumeRow(
                    app_id=s.app_id,
                    name=s.name,
                    volume=s.volume,
                    is_muted=s.is_muted,
                    icon=s.icon,
                    on_routing_changed=self._on_row_routing_changed,
                )
                row.set_endpoints(self._cached_outputs, self._cached_inputs, sel_out, sel_in)
                row.apply_theme(self.theme)
                new_rows.append(row)
        self._rows = new_rows
        self._type_fx.forget({r.app_id for r in new_rows})
        if self.isVisible() and any(r.slider.is_gliding() for r in new_rows):
            self._start_anim_timer()
        self._clamp_scroll()
        if not self._has_scrollable_content():
            self._target_scroll_y = 0.0
            self._scroll_y = 0.0
            self._scrollbar_opacity = 0.0
            self._scrollbar_target_opacity = 0.0
            self._scrollbar_hovered = False
            self._dragging_scrollbar = False
        if self.isVisible():
            self.update()

    def get_card_screen_top(self) -> float | None:
        """Retorna a coordenada Y global (tela) do topo do card se estiver visível e ativo."""
        if not self.isVisible():
            return None
        if self._is_hiding and self._slide_t <= 0.02:
            return None
        # topo VISUAL (inclui figurinhas e sombra acima do card): o Caps Lock empilha acima disso
        return float(self.y() + self._card_rect().top() - self._art_top)

    def get_card_screen_bounds(self) -> tuple[float, float] | None:
        """(topo, base) VISUAIS do card na tela, incluindo a arte que passa das bordas; None se não está ativo."""
        top = self.get_card_screen_top()
        if top is None:
            return None
        return top, float(self.y() + self._card_rect().bottom() + self._art_bottom)

    def _notify_card_top(self):
        bounds = self.get_card_screen_bounds()
        is_active = (bounds is not None)
        top, bottom = bounds if is_active else (0.0, 0.0)
        self.card_top_changed.emit(top, is_active)
        self.card_bounds_changed.emit(top, bottom, is_active)

    def _buttons_down(self) -> bool:
        """Algum botão do mouse (esquerdo, direito ou do meio) está apertado em QUALQUER lugar do sistema?"""
        if sys.platform != "win32":
            return False
        get_state = ctypes.windll.user32.GetAsyncKeyState
        return any(get_state(vk) & 0x8000 for vk in (0x01, 0x02, 0x04))

    def _poll_outside_click(self):
        """
        O flyout não recebe foco, então um clique em outra janela não chega até ele. Aqui o clique é detectado pelo
        estado global do mouse (só a borda de descida: apertar) e, se caiu fora do card, o mixer some na hora.
        """
        down = self._buttons_down()
        pressed_now = down and not self._mouse_was_down
        self._mouse_was_down = down
        if not pressed_now or self._is_hiding or self._slide_t < 0.5:
            return
        # Mesmo mapeamento do mouse do resto do flyout: desfaz a inclinação do tema; a arte que sai do card (placas,
        # figurinhas) conta como dentro, senão clicar na seta de um tema inclinado/com placas seria "fora"
        pt = self._card_point(QPointF(self.mapFromGlobal(QCursor.pos())))
        card = self._card_rect().adjusted(
            -(self._art_left + 6.0), -(self._art_top + 6.0), self._art_right + 6.0, self._art_bottom + 6.0)
        if not card.contains(pt):
            self._hide_now()

    def _hide_now(self):
        """Esconde já (clique fora), sem esperar o tempo de inatividade."""
        self._hide_timer.stop()
        self._is_hiding = True
        self._slide_start_t = self._slide_t
        self._slide_target_t = 0.0
        self._slide_anim_start = time.perf_counter()
        self._start_anim_timer()
        self._notify_card_top()

    def showEvent(self, event):
        super().showEvent(event)
        self._mouse_was_down = self._buttons_down()   # um clique que já estava apertado ao abrir não conta
        self._click_timer.start()
        self.visibility_changed.emit(True)

    def hideEvent(self, event):
        self._glide.stop(settle=True)   # escondido no meio do deslize: já fica no lugar final para a próxima vez
        if self._skin_tx is not None:   # escondido no meio da troca de visual: termina na hora
            self._end_skin_tx()
        self._click_timer.stop()
        self._tip_hide_timer.stop()
        QToolTip.hideText()
        # hide() direto (atalho que alterna o mixer) também precisa soltar o Caps Lock empilhado
        self.card_top_changed.emit(0.0, False)
        self.card_bounds_changed.emit(0.0, 0.0, False)
        self.visibility_changed.emit(False)
        super().hideEvent(event)

    def show_osd(self, volume: int | None = None, is_muted: bool | None = None):
        """
        Exibe o flyout animando de baixo para cima (estilo FluentFlyouts).
        Se já estiver visível, apenas atualiza os valores e renova o tempo de exposição.
        """
        self._apply_theme(load_user_theme(), showing=True)  # relê só se algum arquivo do tema mudou
        # Quem pede para mostrar o flyout pode estar reagindo a um clique que ainda está apertado (o seletor de posição
        # do Hub age ao APERTAR). Esse aperto não é um "clique fora": sem isto, com o preview anterior ainda na tela
        # (o showEvent não roda), o monitor de clique-fora via o mesmo aperto e escondia o flyout recém-mostrado.
        self._mouse_was_down = self._buttons_down()

        if volume is not None and is_muted is not None:
            self.on_master_volume_changed(volume, is_muted)

        self.refresh_requested.emit()

        now = time.perf_counter()
        if not self.isVisible() or self._is_hiding:
            if not self.isVisible():
                # Sempre inicia recolhido ao surgir por atalho de teclado
                self.is_expanded = False
                self._expand_t = 0.0
                self._expand_start_t = 0.0
                self._expand_target_t = 0.0
                self._anim_card_h = float(self.COLLAPSED_H)
                self._stack_offset = self._stack_offset_target   # já nasce no lugar certo do par
                self._apply_window_canvas_size()
                self._slide_t = 0.0
                for r in self._rows:
                    r.reset_routing()
                self._master_drawer.reset_routing()
                self._target_scroll_y = 0.0
                self._scroll_y = 0.0
                self.show()

            self._is_hiding = False
            self._slide_start_t = self._slide_t
            self._slide_target_t = 1.0
            self._slide_anim_start = now

        self._restart_hide_timer()
        self._sync_refresh_rate_interval()
        self._start_anim_timer()
        self._notify_card_top()
        self.update()

    def toggle_expanded(self):
        """Alterna a gaveta retrátil do mixer de volumes por aplicativo."""
        self.is_expanded = not self.is_expanded
        if self.is_expanded:
            self.refresh_requested.emit()
            self._apply_window_canvas_size()
        else:
            self._scrollbar_opacity = 0.0
            self._scrollbar_target_opacity = 0.0
            self._scrollbar_hovered = False
            self._dragging_scrollbar = False
            for r in self._rows:
                r.reset_routing()
            self._target_scroll_y = 0.0
            self._scroll_y = 0.0

        self._expand_start_t = self._expand_t
        self._expand_target_t = 1.0 if self.is_expanded else 0.0
        self._expand_anim_start = time.perf_counter()
        self._restart_hide_timer()
        self._sync_refresh_rate_interval()
        self._start_anim_timer()
        self._notify_card_top()
        self.update()

    def _flash_scrollbar(self):
        """Ativa a visibilidade temporária da barra de rolagem durante ou logo após o scroll."""
        if not self._has_scrollable_content():
            return
        self._scrollbar_target_opacity = 1.0
        self._scrollbar_fade_timer.stop()
        self._scrollbar_fade_timer.start(1000)
        self._start_anim_timer()

    def _on_scrollbar_fade_timeout(self):
        if not self._scrollbar_hovered and not self._dragging_scrollbar:
            self._scrollbar_target_opacity = 0.0
            self._start_anim_timer()

    def _restart_hide_timer(self):
        self._hide_timer.start(self.HOLD_DURATION_MS)

    def _is_user_interacting(self) -> bool:
        if self.master_slider.is_dragging or self._active_drag_row is not None or self._dragging_scrollbar:
            return True
        if self.underMouse():
            return True
        return False

    def _try_start_hide(self):
        if self._is_user_interacting():
            # Enquanto o mouse estiver sobre o card ou arrastando sliders, mantém aberto
            self._hide_timer.start(800)
            return
        self._is_hiding = True
        self._slide_start_t = self._slide_t
        self._slide_target_t = 0.0
        self._slide_anim_start = time.perf_counter()
        self._start_anim_timer()
        self._notify_card_top()

    def _on_tick(self):
        now = time.perf_counter()
        dt = max(0.001, min(0.05, now - self._last_tick_time))
        self._last_tick_time = now
        needs_update = False

        # 1. Animação de Slide-up / Slide-down + Opacidade
        if abs(self._slide_t - self._slide_target_t) > 0.004:
            dur = self.SLIDE_OUT_DURATION_S if self._is_hiding else self.SLIDE_IN_DURATION_S
            raw = min(1.0, max(0.0, (now - self._slide_anim_start) / dur))
            eased = 1.0 - (1.0 - raw) ** 3
            self._slide_t = self._slide_start_t + (self._slide_target_t - self._slide_start_t) * eased
            needs_update = True
        else:
            self._slide_t = self._slide_target_t

        # 1.1 Gaveta de dispositivos do volume principal: anda antes da altura do card, que depende dela
        if self._master_drawer.step_animation(dt):
            needs_update = True
            self._clamp_scroll()

        # 2. Animação de Expansão / Retração do Mixer de Apps
        if abs(self._expand_t - self._expand_target_t) > 0.004:
            raw_e = min(1.0, max(0.0, (now - self._expand_anim_start) / self.EXPAND_DURATION_S))
            eased_e = 1.0 - (1.0 - raw_e) ** 3
            self._expand_t = self._expand_start_t + (self._expand_target_t - self._expand_start_t) * eased_e
            collapsed_h = self._collapsed_height()
            self._anim_card_h = collapsed_h + (self._target_expanded_height() - collapsed_h) * self._expand_t
            needs_update = True
            if raw_e >= 1.0 and not self.is_expanded:
                self._expand_t = 0.0
                self._anim_card_h = self._collapsed_height()
                self._apply_window_canvas_size()
                for r in self._rows:
                    r.reset_routing()
                self._target_scroll_y = 0.0
                self._scroll_y = 0.0
        else:
            if self._expand_t != self._expand_target_t:
                self._expand_t = self._expand_target_t
                if not self.is_expanded:
                    self._anim_card_h = self._collapsed_height()
                    self._apply_window_canvas_size()
                    for r in self._rows:
                        r.reset_routing()
                    self._target_scroll_y = 0.0
                    self._scroll_y = 0.0
                needs_update = True

            # Quando totalmente expandido, adapta a altura do container continuamente às gavetas e abas
            if self.is_expanded and abs(self._expand_t - 1.0) <= 0.004:
                target_card_h = self._target_expanded_height()
                diff_card_h = target_card_h - self._anim_card_h
                if abs(diff_card_h) > 0.15:
                    card_alpha = 1.0 - math.exp(-34.0 * dt)
                    self._anim_card_h += diff_card_h * card_alpha
                    needs_update = True
                else:
                    self._anim_card_h = target_card_h
            elif not self.is_expanded:
                # Recolhido: o card acompanha a gaveta do volume principal quadro a quadro (mesma linha do tempo)
                collapsed_h = self._collapsed_height()
                if self._anim_card_h != collapsed_h:
                    self._anim_card_h = collapsed_h
                    needs_update = True

        # 2.1 Troca de visual com outra altura (ex.: "Mínima"): o card vai à altura nova na mola do cartão
        if (self._skin_tx is not None and self._tx_from_h is not None
                and abs(self._expand_t - self._expand_target_t) <= 0.004):
            goal = self._settled_card_height()
            self._anim_card_h = self._tx_from_h + (goal - self._tx_from_h) * self._skin_tx.sample().morph
            needs_update = True

        # 3. Interpolação suave de Scroll independente de FPS (rápida e fluida a 144 Hz)
        if abs(self._scroll_y - self._target_scroll_y) > 0.15:
            scroll_alpha = 1.0 - math.exp(-34.0 * dt)
            self._scroll_y += (self._target_scroll_y - self._scroll_y) * scroll_alpha
            needs_update = True
        else:
            self._scroll_y = self._target_scroll_y

        # 4. Animação dos thumbs dos sliders e gavetas inline dos apps a 144 Hz
        if self.master_slider.step_animation(dt):
            needs_update = True
        for r in self._rows:
            if r.step_animation(dt):
                needs_update = True
                self._clamp_scroll()

        # 5. Animação de Fade da Scrollbar (Fluent)
        if abs(self._scrollbar_opacity - self._scrollbar_target_opacity) > 0.01:
            sb_alpha = 1.0 - math.exp(-18.0 * dt)
            self._scrollbar_opacity += (self._scrollbar_target_opacity - self._scrollbar_opacity) * sb_alpha
            needs_update = True
        else:
            self._scrollbar_opacity = self._scrollbar_target_opacity

        # 5.0 Visual "Mínima": seta no hover, traço do mudo, cor do arrasto
        if self.theme.layout == "type" and self._type_fx.busy(now):
            needs_update = True

        # 5.1 Pulo do número em imagem (tema com `digits`)
        if self.theme.digits is not None and now - self._digits_pop_start < POP_DURATION_S:
            needs_update = True

        # 5.2 Troca de visual: pinta a cada quadro; só acaba quando o card também chegou ao lugar novo (o deslize)
        if self._skin_tx is not None:
            needs_update = True
            if self._skin_tx.finished() and not self._glide.is_running():
                self._end_skin_tx()

        # 6. Deslocamento do par no meio da tela (Caps Lock chegou/saiu): os dois se afastam/reaproximam do centro
        diff_off = self._stack_offset_target - self._stack_offset
        if abs(diff_off) > 0.3:
            self._stack_offset += diff_off * (1.0 - math.exp(-24.0 * dt))
            self._place_window()
            needs_update = True
        elif self._stack_offset != self._stack_offset_target:
            self._stack_offset = self._stack_offset_target
            self._place_window()
            needs_update = True

        # Notifica os limites do card para empilhar o Caps Lock cooperativamente em tempo real
        self._notify_card_top()

        if needs_update:
            self.update()

        target_card_h = self._target_expanded_height() if self.is_expanded else self._collapsed_height(target=True)
        if (
            abs(self._slide_t - self._slide_target_t) <= 0.004
            and self._stack_offset == self._stack_offset_target
            and abs(self._expand_t - self._expand_target_t) <= 0.004
            and abs(self._anim_card_h - target_card_h) <= 0.15
            and abs(self._scroll_y - self._target_scroll_y) <= 0.15
            and abs(self._scrollbar_opacity - self._scrollbar_target_opacity) <= 0.01
            and self._skin_tx is None
            and not needs_update
        ):
            self._anim_timer.stop()
            if self._is_hiding and self._slide_t <= 0.01:
                self.hide()   # hideEvent avisa o Caps Lock que o mixer saiu
                for r in self._rows:
                    r.reset_routing()
                self._master_drawer.reset_routing()
                self._target_scroll_y = 0.0
                self._scroll_y = 0.0

    # =========================================================================
    # PINTURA 1:1 (FLUENT DESIGN)
    # =========================================================================
    def paintEvent(self, event):
        if self._slide_t <= 0.005:
            return

        p = QPainter(self)
        try:
            self._paint_frame(p)
        finally:
            # Fechado aqui, e não pelo coletor: quem guardar o painter depois do quadro (um mock, um callback)
            # segura um painter já encerrado. Destruir um painter ATIVO depois que o dispositivo dele (a imagem do
            # render()) já morreu aborta o processo ou corrompe a memória (test_mixer_minimal travava assim).
            p.end()

    def _paint_frame(self, p: QPainter):
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        base = min(1.0, self._slide_t * 1.15)
        p.setOpacity(base)

        th = self.theme
        tx = self._skin_tx
        sm = tx.sample() if tx is not None else None
        morph = sm.morph if sm is not None else 1.0
        mc = max(0.0, min(1.0, morph))
        # Durante a troca de visual o cartão é a mistura dos dois (cor, borda, raio); o conteúdo antigo vem da foto
        radius = th.radius if tx is None else max(0.0, tx.old.radius + (th.radius - tx.old.radius) * morph)
        card_rect = self._card_rect()
        x0 = card_rect.left()
        y0 = card_rect.top()
        tilt = self._tilt_transform()
        if tilt is not None:
            p.setTransform(tilt, True)
        bg_rect = card_rect.adjusted(0.5, 0.5, -0.5, -0.5)

        # Figurinhas: (visual, efeito por figurinha). Na troca as antigas se recolhem e as novas saem da borda
        if tx is None:
            art = [(th, None)]
        else:
            n_old, n_new = len(tx.old.stickers), len(th.stickers)
            art = [(tx.old, lambda i, _st: tx.leaving(i, n_old)), (th, lambda i, _st: tx.arriving(i, n_new))]

        if not self._content_only:
            # `looks`: (visual, peso 0..1) do cartão; sem troca só o visual atual, inteiro
            looks = [(th, 1.0)] if tx is None else [(tx.old, 1.0 - mc), (th, mc)]

            # 1. Sombra externa: a do tema (suave, colorida) ou a multicamada original
            for look, weight in looks:
                if weight > 0.003:
                    p.setOpacity(base * weight)
                    self._paint_shadow(p, card_rect, look, radius)
            p.setOpacity(base)

            # 1.1 Figurinhas "behind": atrás do card (só a parte que sai pelas bordas aparece)
            for look, fx in art:
                if look.stickers:
                    paint_stickers_behind(p, card_rect, look.stickers, fx=fx)
            for look, weight in looks:
                if look.plates and weight > 0.003:
                    p.setOpacity(base * weight)
                    paint_plates(p, card_rect, look.plates)
            p.setOpacity(base)

            # 2. Fundo do Card (#1e1e1e) e Borda 1px (#373737)
            if tx is None:
                fill, edge = th.card_bg, th.border
            else:
                fill, edge = mix_color(tx.old.card_bg, th.card_bg, mc), mix_color(tx.old.border, th.border, mc)
            p.setBrush(fill)
            p.setPen(QPen(edge, hairline(th)))
            p.drawRoundedRect(bg_rect, radius, radius)

            # 2.1 Imagem de fundo (sobre o fundo liso, sob o conteúdo) e figurinhas "below"
            for look, weight in looks:
                if look.background is not None and weight > 0.003:
                    p.setOpacity(base * weight)
                    paint_background(p, card_rect, look.background, radius)
            p.setOpacity(base)
            for look, fx in art:
                if look.stickers:
                    paint_stickers(p, card_rect, look.stickers, above=False, fx=fx)

        # Conteúdo antigo (foto, sem cartão nem arte): some logo; o novo, pintado ao vivo, entra depois
        content_a = 1.0
        if tx is not None:
            content_a = sm.new_content
            if tx.photo is not None and sm.old_content > 0.003:
                p.save()
                p.resetTransform()
                p.setOpacity(base * sm.old_content)
                p.drawPixmap(card_rect.topLeft() - tx.photo_origin, tx.photo)
                p.restore()
        p.setOpacity(base * content_a)

        if th.layout == "type":
            type_skin.paint(self, p, card_rect, bg_rect, radius, time.perf_counter(), animations_enabled())
        else:
            self._paint_fluent_content(p, th, card_rect, bg_rect, radius)

        # 5. Figurinhas "above" (por cima de tudo, fora do recorte da lista)
        if not self._content_only:
            p.setOpacity(base)
            for look, fx in art:
                if look.stickers:
                    paint_stickers(p, card_rect, look.stickers, above=True, fx=fx)
            p.setOpacity(base * content_a)

        # 6. Número do volume em imagem (tema com `digits`), com o pulo ao mudar
        if th.digits is not None:
            value = self.master_slider.value   # o pulo é por mudança de volume, não por número contado no deslize
            now = time.perf_counter()
            if value != self._digits_value:
                if self._digits_value is not None and th.digits.pop:
                    self._digits_pop_start = now
                    self._start_anim_timer()
                self._digits_value = value
            paint_digits(p, card_rect, th.digits, self.master_slider.display_value(), self.master_muted,
                         pop_amount(now - self._digits_pop_start))

        # 7. Gaveta de dispositivos do volume principal, logo abaixo do cabeçalho. Por último, por cima da arte do
        # tema: com `digits` o número em imagem pode descer do cabeçalho e cobriria os nomes dos dispositivos.
        if self._master_drawer.extra_height() > 0.0:
            p.save()
            clip_path = QPainterPath()
            clip_path.addRoundedRect(bg_rect, radius, radius)
            p.setClipPath(clip_path)
            self._master_drawer.draw_drawer(p, x0, y0 + self.HEADER_H)
            p.restore()

    def _paint_fluent_content(self, p: QPainter, th: MixerTheme, card_rect: QRectF, bg_rect: QRectF, radius: float):
        """Cabeçalho (alto-falante, trilho, número, seta) e lista do desenho original."""
        x0, y0 = card_rect.left(), card_rect.top()

        # 3. Cabeçalho: Controle Master (y0 .. y0 + 50)
        header_cy = y0 + 24.5
        self._draw_speaker_icon(p, x0 + 23.0, header_cy)

        self.master_slider.set_geometry(*self._master_span(x0), header_cy)
        self.master_slider.draw(p)

        # Número do Volume Master (ex: "40", "44"); com `digits` no tema ele é desenhado no fim, por cima de tudo
        if th.digits is None:
            p.setFont(get_ui_font(14, QFont.Weight.Normal))
            p.setPen(th.muted_text if self.master_muted else th.text)
            num_cx = x0 + self._header().number_center_x(FluentSlider.THUMB_OUTER_R)
            num_rect = QRectF(num_cx - 15.5, header_cy - 11.0, 31.0, 22.0)
            p.drawText(
                num_rect,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                str(self.master_slider.display_value()),
            )

        # Botão Retrátil (^ / v) em x0 + 203, y0 + 11 (26x26px)
        self._draw_chevron_button(p, x0 + self._header().chevron_x, y0 + 11.0)

        # 4. Seção Retrátil: Mixer de Volumes por Aplicativo
        if self._expand_t > 0.01 and card_rect.height() > 52.0:
            p.save()
            clip_path = QPainterPath()
            clip_path.addRoundedRect(bg_rect, radius, radius)
            p.setClipPath(clip_path)

            # Linha divisória horizontal em y0 + 48.5 (#313131)
            sep_y = y0 + self._list_top()
            p.setPen(QPen(th.divider, hairline(th)))
            p.drawLine(QPointF(x0 + 1.0, sep_y), QPointF(x0 + self.CARD_W - 1.0, sep_y))

            # Recorte exclusivo para a área da lista de aplicativos (abaixo do divisor)
            list_clip = QRectF(x0, sep_y + 1.0, float(self.CARD_W), card_rect.height() - self._list_top() - 2.0)
            p.setClipRect(list_clip, Qt.ClipOperation.IntersectClip)

            curr_y = self._list_rows_top(y0)
            for row in self._rows:
                row_h = row.get_total_height()
                if curr_y + row_h >= sep_y and curr_y <= card_rect.bottom():
                    row.draw(p, x0, curr_y)
                curr_y += row_h

            # Barra de rolagem lateral direita (x_rel = 232..235.5)
            self._draw_scrollbar(p, x0, y0, card_rect.height())
            p.restore()

    def _paint_shadow(self, p: QPainter, card_rect: QRectF, th: MixerTheme, radius: float):
        """Sombra externa do card: a do tema (suave, colorida) ou a multicamada original."""
        if th.shadow is not None:
            paint_card_shadow(p, card_rect, radius, th.shadow)
            return
        for i in range(1, 6):
            sh_rect = card_rect.adjusted(-i * 1.6, -i * 1.0 + 2.0, i * 1.6, i * 2.0 + 2.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, int(30 / i)))
            p.drawRoundedRect(sh_rect, radius + i, radius + i)

    def _draw_speaker_icon(self, p: QPainter, cx: float, cy: float):
        """Desenha o ícone vetorial de alto-falante fiel ao Windows 11 (com ondas dinâmicas ou mudo)."""
        if self._master_drawer.is_routing_open:
            # gaveta de dispositivos aberta: o mesmo realce em cor de destaque dos ícones dos apps com a gaveta aberta
            tint = QColor(self.theme.accent)
            tint.setAlpha(45)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(tint)
            p.drawRoundedRect(QRectF(cx - 12.0, cy - 12.0, 24.0, 24.0), 4.0, 4.0)
        elif self._speaker_hovered:
            hover = QColor(self.theme.icon)   # claro no cartão escuro, escuro no claro
            hover.setAlpha(20)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(hover)
            p.drawRoundedRect(QRectF(cx - 12.0, cy - 12.0, 24.0, 24.0), 4.0, 4.0)

        pen = QPen(self.theme.icon, 1.45)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)

        # Cone do alto-falante (x: cx-6 .. cx+0.5, y: cy-5.5 .. cy+5.5)
        cone = QPainterPath()
        cone.moveTo(cx - 5.5, cy - 2.2)
        cone.lineTo(cx - 2.8, cy - 2.2)
        cone.lineTo(cx + 0.6, cy - 5.2)
        cone.lineTo(cx + 0.6, cy + 5.2)
        cone.lineTo(cx - 2.8, cy + 2.2)
        cone.lineTo(cx - 5.5, cy + 2.2)
        cone.closeSubpath()
        p.drawPath(cone)

        vol = self.master_slider.value
        if self.master_muted or vol == 0:
            # X de mudo à direita do cone
            p.drawLine(QPointF(cx + 3.2, cy - 2.4), QPointF(cx + 7.2, cy + 2.4))
            p.drawLine(QPointF(cx + 7.2, cy - 2.4), QPointF(cx + 3.2, cy + 2.4))
        else:
            # 1ª onda sonora
            p.drawArc(QRectF(cx + 0.2, cy - 3.3, 4.4, 6.6), -55 * 16, 110 * 16)
            # 2ª onda sonora (para volumes >= 35%)
            if vol >= 35:
                p.drawArc(QRectF(cx + 1.2, cy - 5.5, 6.6, 11.0), -55 * 16, 110 * 16)

    def _draw_chevron_button(self, p: QPainter, bx: float, by: float):
        """Desenha o botão quadrado 26x26px (#2c2c2c, borda #343434) com o chevron animado (^ <-> v)."""
        btn_rect = QRectF(bx, by, 26.0, 26.0)
        th = self.theme
        if self._chevron_pressed:
            bg = th.button_pressed
        elif self._chevron_hovered:
            bg = th.button_hover
        else:
            bg = th.button_bg

        p.setBrush(bg)
        p.setPen(QPen(th.button_border, hairline(th)))
        p.drawRoundedRect(btn_rect, th.button_radius, th.button_radius)

        # Chevron centralizado em (bx + 13, by + 13)
        # Quando recolhido (_expand_t = 0.0): aponta para CIMA (^)
        # Quando expandido (_expand_t = 1.0): aponta para BAIXO (v)
        cx = bx + 13.0
        cy = by + 13.3
        dy = -2.1 + 4.2 * self._expand_t  # -2.1 (topo do ^) -> +2.1 (ponta do v)
        if self._vertical() == "top":
            dy = -dy   # ancorado no topo a gaveta abre para baixo: a seta aponta para onde ela vai crescer

        ic = self.theme.icon  # a seta é ~4% mais escura que o ícone (padrão: 255 -> 245)
        chev_pen = QPen(QColor(ic.red() * 245 // 255, ic.green() * 245 // 255, ic.blue() * 245 // 255, ic.alpha()), 1.5)
        chev_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        chev_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(chev_pen)

        path = QPainterPath()
        path.moveTo(cx - 4.2, cy - dy)
        path.lineTo(cx, cy + dy)
        path.lineTo(cx + 4.2, cy - dy)
        p.drawPath(path)

    def _max_scroll(self) -> float:
        total_rows_h = sum(r.get_total_height() for r in self._rows)
        visible_h = self._visible_content_height()
        return max(0.0, total_rows_h - visible_h)

    def _target_max_scroll(self) -> float:
        total_rows_h = sum(r.get_target_height() for r in self._rows)
        visible_h = self._target_visible_content_height()
        return max(0.0, total_rows_h - visible_h)

    def _clamp_scroll(self):
        mx = self._target_max_scroll()
        self._target_scroll_y = max(0.0, min(mx, self._target_scroll_y))
        if self._scroll_y < 0.0:
            self._scroll_y = 0.0

    def _has_scrollable_content(self) -> bool:
        return self._target_max_scroll() > 0.5 or self._max_scroll() > 0.5

    def _ensure_row_drawer_visible(self, target_row: AppVolumeRow):
        """
        Rola suavemente para acomodar a gaveta aberta de um aplicativo quando o conteúdo
        ultrapassa a altura máxima suportada pelo card.
        - Se o container se adaptar naturalmente (até EXPANDED_MAX_H), nenhum scroll é necessário.
        - Se a gaveta ultrapassar a área visível: rola para cima até que todos
          os dispositivos fiquem visíveis (com o Guard Rail que nunca empurra o app para fora do topo).
        - Se a gaveta encolher (ex: aba com menos itens): ajusta suavemente o scroll para baixo,
          eliminando qualquer queda brusca e garantindo transição fluida a 144 Hz.
        """
        if not target_row.is_routing_open:
            return

        # Posição da linha do aplicativo na lista somando as alturas alvo das linhas anteriores
        row_top_in_list = 0.0
        for r in self._rows:
            if r is target_row:
                break
            row_top_in_list += r.get_target_height()

        target_row_h = target_row.get_target_height()
        row_bottom_in_list = row_top_in_list + target_row_h

        # Altura visível de referência adaptável da lista de aplicativos
        visible_h = self._target_visible_content_height()

        # 1. Se o rodapé da gaveta ultrapassar a área visível inferior atual (anima scroll para cima):
        current_visible_bottom = self._target_scroll_y + visible_h
        if row_bottom_in_list > current_visible_bottom:
            needed_scroll = row_bottom_in_list - visible_h
            # Guard Rail solicitado: o app escolhido nunca ultrapassa o topo do container
            max_allowed_scroll = row_top_in_list
            target_scroll = min(needed_scroll, max_allowed_scroll)
            max_scroll = self._target_max_scroll()
            self._target_scroll_y = max(self._target_scroll_y, min(max_scroll, target_scroll))
            self._flash_scrollbar()
        else:
            # 2. Se a gaveta encolheu (aba com menos itens): anima o scroll para baixo suavemente
            max_scroll = self._target_max_scroll()
            desired_bottom_scroll = max(0.0, row_bottom_in_list - visible_h)
            new_target = max(0.0, min(max_scroll, desired_bottom_scroll))
            if new_target < self._target_scroll_y:
                self._target_scroll_y = new_target
                self._flash_scrollbar()

        self._start_anim_timer()

    def _scrollbar_track_rect(self, x0: float, y0: float, card_h: float) -> QRectF:
        track_top = y0 + self._list_top() + 4.0
        track_bottom = y0 + card_h - 10.0
        track_h = max(20.0, track_bottom - track_top)
        return QRectF(x0 + 224.0, track_top, 15.0, track_h)

    def _scrollbar_thumb_rect(self, x0: float, y0: float, card_h: float) -> QRectF:
        if not self._has_scrollable_content():
            return QRectF()
        track_top = y0 + self._list_top() + 6.0
        track_bottom = y0 + card_h - 12.0
        track_h = max(20.0, track_bottom - track_top)
        mx = self._max_scroll()
        total_rows_h = max(1.0, sum(r.get_total_height() for r in self._rows))
        visible_h = max(60.0, card_h - self._list_top() - self.LIST_TAIL)
        ratio = min(1.0, visible_h / total_rows_h)
        thumb_h = max(28.0, track_h * ratio)
        scroll_ratio = max(0.0, min(1.0, self._scroll_y / mx)) if mx > 0.0 else 0.0
        thumb_y = track_top + (track_h - thumb_h) * scroll_ratio

        is_active = self._scrollbar_hovered or self._dragging_scrollbar
        w = 5.0 if is_active else 3.0
        thumb_x = x0 + 231.5 if is_active else x0 + 233.0
        return QRectF(thumb_x, thumb_y, w, thumb_h)

    def _draw_scrollbar(self, p: QPainter, x0: float, y0: float, card_h: float):
        if not self._has_scrollable_content() or self._scrollbar_opacity <= 0.01:
            return
        thumb_rect = self._scrollbar_thumb_rect(x0, y0, card_h)
        if thumb_rect.isEmpty():
            return
        is_active = self._scrollbar_hovered or self._dragging_scrollbar
        light_card = self.theme.card_bg.lightness() > 128   # no cartão claro o cinza claro sumiria
        active_gray, idle_gray = (90, 138) if light_card else (220, 160)
        color = (
            QColor(active_gray, active_gray, active_gray, int(255 * self._scrollbar_opacity))
            if is_active
            else QColor(idle_gray, idle_gray, idle_gray, int(210 * self._scrollbar_opacity))
        )
        radius = thumb_rect.width() * 0.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(thumb_rect, radius, radius)

    # =========================================================================
    # INTERAÇÃO DE MOUSE (SLIDERS, MUTE, BOTÃO RETRÁTIL E SCROLL)
    # =========================================================================
    def _speaker_hit_rect(self, x0: float, y0: float) -> QRectF:
        return QRectF(x0 + 11.0, y0 + 11.0, 25.0, 26.0)

    def _chevron_hit_rect(self, x0: float, y0: float) -> QRectF:
        if self.theme.layout == "type":
            return type_skin.chevron_rect(self._card_rect())
        return QRectF(x0 + self._header().chevron_x - 1.0, y0 + 10.0, 28.0, 28.0)

    def mousePressEvent(self, event):
        if event.button() not in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            return
        pt = self._card_point(event.position())
        card_rect = self._card_rect()
        x0, y0 = card_rect.left(), card_rect.top()
        self._restart_hide_timer()

        # Botão DIREITO no alto-falante do cabeçalho: gaveta dos dispositivos padrão (recolhido ou expandido)
        if event.button() == Qt.MouseButton.RightButton and self._speaker_hit_rect(x0, y0).contains(pt):
            self.toggle_master_drawer()
            return

        if self.theme.layout == "type":
            type_skin.press(self, event.button(), pt, card_rect)
            return

        # Cliques dentro da gaveta de dispositivos do volume principal (✕, abas, dispositivos)
        md = self._master_drawer
        if md.is_routing_open and pt.y() > y0 + self.HEADER_H and pt.y() <= y0 + self._list_top():
            if event.button() == Qt.MouseButton.LeftButton and md.handle_drawer_press(pt, x0, y0 + self.HEADER_H):
                self._after_drawer_change()
            return

        # Interações de botão esquerdo no cabeçalho
        if event.button() == Qt.MouseButton.LeftButton:
            # 1. Clique no botão retrátil (^ / v)
            if self._chevron_hit_rect(x0, y0).contains(pt):
                self._chevron_pressed = True
                self.update()
                return

            # 2. Clique no ícone de alto-falante Master (Mute/Unmute)
            if self._speaker_hit_rect(x0, y0).contains(pt):
                self.master_mute_toggled.emit()
                return

            # 3. Clique/Arrasto no Slider Master
            self.master_slider.set_geometry(*self._master_span(x0), y0 + 24.5)
            if self.master_slider.contains(pt):
                self.master_slider.is_dragging = True
                new_val = self.master_slider.value_from_x(pt.x())
                self.master_slider.value = new_val
                self.master_volume_dragged.emit(new_val)
                self._start_anim_timer()
                self.update()
                return

        # 4. Interação na gaveta do Mixer de Apps (quando expandida)
        if self._expand_t > 0.5 and pt.y() > y0 + self._list_top():
            # Scrollbar apenas no botão esquerdo
            if event.button() == Qt.MouseButton.LeftButton and self._press_scrollbar(pt, card_rect):
                return

            curr_y = self._list_rows_top(y0)
            for idx, row in enumerate(self._rows):
                row_h = row.get_total_height()
                if curr_y + row_h >= y0 + self._list_top() and curr_y <= card_rect.bottom():
                    cy = curr_y + row.MAIN_ROW_CY

                    # A) Botão DIREITO: abre/fecha gaveta inline de roteamento (Opção B)
                    if event.button() == Qt.MouseButton.RightButton:
                        if row.icon_hit_rect(x0, cy).contains(pt):
                            row.last_x0, row.last_y_top = x0, curr_y
                            self._toggle_row_routing(row)
                            return

                    # B) Botão ESQUERDO: mute no ícone, arrasto de volume ou cliques internos na gaveta
                    elif event.button() == Qt.MouseButton.LeftButton:
                        # Mute no ícone
                        if row.icon_hit_rect(x0, cy).contains(pt):
                            self.app_mute_toggled.emit(row.app_id)
                            return

                        # Slider do app
                        row.slider.set_geometry(x0 + 45.0, x0 + 186.0, cy)
                        if row.slider.contains(pt):
                            row.slider.is_dragging = True
                            self._active_drag_row = row
                            new_val = row.slider.value_from_x(pt.x())
                            row.slider.value = new_val
                            row.volume = new_val
                            self.app_volume_dragged.emit(row.app_id, new_val)
                            self._start_anim_timer()
                            self.update()
                            return

                        # Cliques dentro da gaveta inline (botão ✕, abas de saída/entrada, pill switches)
                        if row.is_routing_open and row.handle_mouse_press(pt, Qt.MouseButton.LeftButton, x0, curr_y):
                            self._after_row_drawer_change(row)
                            return

                curr_y += row_h

    def _after_drawer_change(self):
        """Clique na gaveta do volume principal mudou algo (aba, ✕, dispositivo): altura e lugar acompanham."""
        self._clamp_scroll()
        self._start_anim_timer()
        self._notify_card_top()
        self.update()

    def _toggle_row_routing(self, row: AppVolumeRow):
        """Abre/fecha a gaveta de dispositivos de um app (modo acordeão: fecha as outras, inclusive a do sistema)."""
        for other in self._rows:
            if other is not row:
                other.close_routing()
        if not row.is_routing_open:
            self._master_drawer.close_routing()
        row.toggle_routing()
        # Se a gaveta acabou de abrir, acomoda com auto-scroll e Guard Rail
        if row.is_routing_open:
            self._ensure_row_drawer_visible(row)
        else:
            self._clamp_scroll()
        self._start_anim_timer()
        self.update()

    def _after_row_drawer_change(self, row: AppVolumeRow):
        if row.is_routing_open:
            self._ensure_row_drawer_visible(row)
        else:
            self._clamp_scroll()
        self._start_anim_timer()
        self.update()

    def _press_scrollbar(self, pt: QPointF, card_rect: QRectF) -> bool:
        """Aperto na faixa da barra de rolagem: começa a arrastá-la (fora do polegar, pula para lá). Devolve se pegou."""
        if not self._has_scrollable_content():
            return False
        x0, y0 = card_rect.left(), card_rect.top()
        track_rect = self._scrollbar_track_rect(x0, y0, card_rect.height())
        if not track_rect.contains(pt):
            return False
        thumb_rect = self._scrollbar_thumb_rect(x0, y0, card_rect.height())
        self._dragging_scrollbar = True
        self._scrollbar_drag_start_y = pt.y()
        self._scrollbar_start_scroll = self._scroll_y
        self._scrollbar_target_opacity = 1.0
        self._scrollbar_fade_timer.stop()
        # Se clicou no track fora do thumb, centraliza o thumb na posição clicada
        if not thumb_rect.contains(pt):
            track_top = y0 + self._list_top() + 6.0
            track_bottom = y0 + card_rect.height() - 12.0
            track_h = max(20.0, track_bottom - track_top)
            thumb_h = thumb_rect.height()
            avail_travel = max(1.0, track_h - thumb_h)
            ratio = max(0.0, min(1.0, (pt.y() - track_top - thumb_h * 0.5) / avail_travel))
            self._target_scroll_y = ratio * self._max_scroll()
            self._scroll_y = self._target_scroll_y
            self._scrollbar_start_scroll = self._scroll_y
        self._start_anim_timer()
        self.update()
        return True

    def mouseMoveEvent(self, event):
        pt = self._card_point(event.position())
        card_rect = self._card_rect()
        x0, y0 = card_rect.left(), card_rect.top()
        self._restart_hide_timer()

        if self.theme.layout == "type":
            self._type_mouse_move(pt, card_rect)
            return

        # 1. Arrastando Slider Master
        if self.master_slider.is_dragging:
            new_val = self.master_slider.value_from_x(pt.x())
            if new_val != self.master_slider.value:
                self.master_slider.value = new_val
                self.master_volume_dragged.emit(new_val)
                self.update()
            return

        # 2. Arrastando Slider de um Aplicativo
        if self._active_drag_row is not None:
            new_val = self._active_drag_row.slider.value_from_x(pt.x())
            if new_val != self._active_drag_row.slider.value:
                self._active_drag_row.slider.value = new_val
                self._active_drag_row.volume = new_val
                self.app_volume_dragged.emit(self._active_drag_row.app_id, new_val)
                self.update()
            return

        # 3. Arrastando Scrollbar
        if self._drag_scrollbar(pt, card_rect):
            return

        # 4. Atualização de estados de Hover e Tooltips
        spk_hov = self._speaker_hit_rect(x0, y0).contains(pt)
        chv_hov = self._chevron_hit_rect(x0, y0).contains(pt)
        self.master_slider.set_geometry(*self._master_span(x0), y0 + 24.5)
        ms_hov = self.master_slider.contains(pt)

        # Hover na scrollbar
        changed = self._update_scrollbar_hover(pt, card_rect)

        changed = (
            changed
            or (spk_hov != self._speaker_hovered)
            or (chv_hov != self._chevron_hovered)
            or (ms_hov != self.master_slider.is_hovered)
        )
        self._speaker_hovered = spk_hov
        self._chevron_hovered = chv_hov
        self.master_slider.is_hovered = ms_hov

        if self._master_drawer.is_routing_open:
            if self._master_drawer.handle_drawer_move(pt, x0, y0 + self.HEADER_H):
                changed = True

        hovered_app_name = ""
        curr_y = self._list_rows_top(y0)
        for idx, row in enumerate(self._rows):
            row_h = row.get_total_height()
            visible = self._expand_t > 0.5 and (curr_y + row_h >= y0 + self._list_top() and curr_y <= card_rect.bottom())
            cy = curr_y + row.MAIN_ROW_CY
            ic_hov = visible and row.icon_hit_rect(x0, cy).contains(pt)
            row.slider.set_geometry(x0 + 45.0, x0 + 186.0, cy)
            sl_hov = visible and row.slider.contains(pt)

            if ic_hov != row.icon_hovered or sl_hov != row.slider.is_hovered:
                changed = True
            row.icon_hovered = ic_hov
            row.slider.is_hovered = sl_hov
            if ic_hov and not row.is_routing_open:
                hovered_app_name = row.display_name()

            if row.is_routing_open and visible:
                if row.handle_mouse_move(pt, x0, curr_y):
                    changed = True

            curr_y += row_h

        self._update_app_tooltip(hovered_app_name, event.globalPosition().toPoint())

        if changed:
            self._start_anim_timer()
            self.update()

    def _type_mouse_move(self, pt: QPointF, card_rect: QRectF):
        """Mouse no visual "Mínima": arrasto para os lados, barra de rolagem, seta e gavetas."""
        if type_skin.drag(self, pt) or self._drag_scrollbar(pt, card_rect):
            return
        changed = self._update_scrollbar_hover(pt, card_rect)
        if type_skin.hover(self, pt, card_rect, time.perf_counter(), animations_enabled()):
            changed = True
        if changed:
            self._start_anim_timer()
            self.update()

    def _drag_scrollbar(self, pt: QPointF, card_rect: QRectF) -> bool:
        """Arrastando a barra de rolagem: rola a lista. Devolve se havia arrasto."""
        if not (self._dragging_scrollbar and self._has_scrollable_content()):
            return False
        x0, y0 = card_rect.left(), card_rect.top()
        track_top = y0 + self._list_top() + 6.0
        track_bottom = y0 + card_rect.height() - 12.0
        track_h = max(20.0, track_bottom - track_top)
        thumb_rect = self._scrollbar_thumb_rect(x0, y0, card_rect.height())
        thumb_h = max(28.0, thumb_rect.height())
        avail_travel = max(1.0, track_h - thumb_h)
        dy = pt.y() - self._scrollbar_drag_start_y
        mx = self._max_scroll()
        self._target_scroll_y = max(0.0, min(mx, self._scrollbar_start_scroll + (dy / avail_travel) * mx))
        self._scroll_y = self._target_scroll_y
        self.update()
        return True

    def _update_scrollbar_hover(self, pt: QPointF, card_rect: QRectF) -> bool:
        """Mouse sobre a faixa da barra de rolagem: ela aparece; ao sair, some depois de um tempo. Devolve se mudou."""
        x0, y0 = card_rect.left(), card_rect.top()
        changed = False
        if self._has_scrollable_content() and self._expand_t > 0.5 and pt.y() > y0 + self._list_top():
            track_rect = self._scrollbar_track_rect(x0, y0, card_rect.height())
            sb_hov = track_rect.contains(pt)
            if sb_hov != self._scrollbar_hovered:
                self._scrollbar_hovered = sb_hov
                changed = True
                if sb_hov:
                    self._scrollbar_target_opacity = 1.0
                    self._scrollbar_fade_timer.stop()
                else:
                    if not self._dragging_scrollbar:
                        self._scrollbar_fade_timer.start(800)
        else:
            if self._scrollbar_hovered:
                self._scrollbar_hovered = False
                changed = True
                if not self._dragging_scrollbar:
                    self._scrollbar_fade_timer.start(800)
        return changed

    TOOLTIP_HIDE_DELAY_MS = 150

    def _hide_app_tooltip(self):
        QToolTip.hideText()

    def _update_app_tooltip(self, name: str, global_pos):
        """O nome do app aparece ao passar no ícone. Entre dois ícones há uma faixa sem nada (o ícone tem 22 px para
        uma linha de 34,5 px): esconder a bolha na hora fazia o Qt animar o sumiço e, ao voltar ao ícone seguinte,
        criar outra bolha com fade, e o nome piscava. Agora o sumiço espera um instante e é cancelado se o mouse
        chega a outro ícone; a bolha que já está na tela só troca o texto, sem recriar."""
        if name:
            self._tip_hide_timer.stop()
            QToolTip.showText(global_pos, name, self)
        elif not self._tip_hide_timer.isActive():
            self._tip_hide_timer.start()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pt = self._card_point(event.position())
        card_rect = self._card_rect()
        x0, y0 = card_rect.left(), card_rect.top()

        if self.theme.layout == "type":
            type_skin.release(self)

        if self._chevron_pressed:
            self._chevron_pressed = False
            if self._chevron_hit_rect(x0, y0).contains(pt):
                self.toggle_expanded()
            self.update()

        if self.master_slider.is_dragging:
            self.master_slider.is_dragging = False
            self._start_anim_timer()

        if self._active_drag_row is not None:
            self._active_drag_row.slider.is_dragging = False
            self._active_drag_row = None
            self._start_anim_timer()

        if self._dragging_scrollbar:
            self._dragging_scrollbar = False
            if not self._scrollbar_hovered:
                self._scrollbar_fade_timer.start(800)
            self._start_anim_timer()

        self._restart_hide_timer()

    def leaveEvent(self, event):
        self._tip_hide_timer.stop()
        QToolTip.hideText()
        self._speaker_hovered = False
        self._chevron_hovered = False
        self._chevron_pressed = False
        self.master_slider.is_hovered = False
        self._scrollbar_hovered = False
        if not self._dragging_scrollbar:
            self._scrollbar_target_opacity = 0.0
        for row in self._rows:
            row.icon_hovered = False
            row.slider.is_hovered = False
        far = QPointF(-1e5, -1e5)
        self._master_drawer.handle_drawer_move(far, 0.0, 0.0)   # limpa o hover da gaveta do volume principal
        if self.theme.layout == "type":
            now, animate = time.perf_counter(), animations_enabled()
            self._type_fx.hover.set(0.0, now, animate)
            self._type_fx.chevron.set(0.0, now, animate)
            self.unsetCursor()
        self._start_anim_timer()
        self._restart_hide_timer()
        self.update()

    def _row_slider_at(self, pt: QPointF, card_rect: QRectF) -> AppVolumeRow | None:
        """A linha cujo slider está sob o ponto `pt` (sistema do card), só com a lista visível; senão None."""
        if self._expand_t <= 0.5:
            return None
        x0, y0 = card_rect.left(), card_rect.top()
        if pt.y() <= y0 + self._list_top() or pt.y() >= card_rect.bottom():
            return None
        curr_y = self._list_rows_top(y0)
        for row in self._rows:
            row.slider.set_geometry(x0 + 45.0, x0 + 186.0, curr_y + row.MAIN_ROW_CY)
            if row.slider.contains(pt):
                return row
            curr_y += row.get_total_height()
        return None

    def wheelEvent(self, event: QWheelEvent):
        pt = self._card_point(event.position())
        card_rect = self._card_rect()
        y0 = card_rect.top()
        delta = event.angleDelta().y()
        if delta == 0:
            return
        self._restart_hide_timer()

        # Sobre a gaveta de dispositivos do volume principal a roda não faz nada (nem volume, nem rolar a lista)
        if self._master_drawer.extra_height() > 0.0 and y0 + self.HEADER_H < pt.y() <= y0 + self._list_top():
            return

        # Se rolar o scroll sobre o cabeçalho (ou com mixer fechado), ajusta o volume Master em +-2%
        if not self.is_expanded or pt.y() <= y0 + self.HEADER_H:
            step = 2 if delta > 0 else -2
            new_vol = max(0, min(100, self.master_slider.value + step))
            self.master_slider.value = new_vol
            self.master_volume_dragged.emit(new_vol)
            self.update()
            return

        # Sobre o slider de um app: ajusta o volume dele (+-2%, como o Master). Fora dos sliders a roda rola a lista.
        if self.theme.layout == "type":
            row = type_skin.row_at(self, pt, card_rect)
        else:
            row = self._row_slider_at(pt, card_rect)
        if row is not None:
            step = 2 if delta > 0 else -2
            new_val = max(0, min(100, row.slider.value + step))
            if new_val != row.slider.value:
                row.slider.value = new_val
                row.volume = new_val
                self.app_volume_dragged.emit(row.app_id, new_val)
                self._start_anim_timer()
                self.update()
            return

        # Se rolar sobre a lista do mixer expandido, rola a lista de aplicativos suavemente
        if self._has_scrollable_content():
            mx = self._max_scroll()
            scroll_step = -self.ROW_PITCH * 0.85 if delta > 0 else self.ROW_PITCH * 0.85
            self._target_scroll_y = max(0.0, min(mx, self._target_scroll_y + scroll_step))
            self._flash_scrollbar()
            self._start_anim_timer()
            self.update()
