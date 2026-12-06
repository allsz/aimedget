import datetime
import time
from typing import Optional, Type
from PySide6.QtCore import QRect, QTimer, Signal
from PySide6.QtWidgets import QApplication

from app.core.alarm_sound import play_alarm, stop_alarm
from app.core.config_manager import config_manager
from app.core.frame_clock import FrameTimer
from app.core.refresh_rate import refresh_interval_ms
from app.core.scale_animator import ScaleAnimator
from app.core.screen_metrics import BASELINE_TIMER_SIZE, get_auto_timer_size
from app.core.skin_lifecycle import BaseSkinController, SwitchContext, fit_square_side_to_screen
from app.core.widget_animator import animations_enabled
from app.widgets.timer.alarm_rules import default_alarm_time, next_alarm, normalize_alarm_time
from app.widgets.timer.duration_rules import MIN_RUN_SECONDS, normalize_duration
from app.widgets.timer.skins.base_skin import BaseTimerSkin
from app.widgets.timer.skins import timer_skin_classes
from app.widgets.timer.skins.windows_skin import WindowsTimerSkin
from app.widgets.timer.time_layout import is_compact

BASE_SIDE = BASELINE_TIMER_SIZE[0]   # lado do quadrado em 100% (o controle de Tamanho do Hub fala em % dele)


class TimerWidgetController(BaseSkinController):
    """
    Controlador central do Timer Widget:
    - Motor de contagem de alta precisão via monotonic `time.perf_counter()`
    - Suporta modo Temporizador (contagem regressiva), Cronômetro (progressiva) e Alarme (contagem até um horário)
    - Herda troca de skin, `desktop_mode`, preservação de posição e `keep_on_screen` de `BaseSkinController`
    - Efeito de aviso sonoro e pulso luminoso visual ao concluir contagem
    """

    WIDGET_CONFIG_KEY = "timer_widget"
    ANCHOR_KEY = "timer"
    DEFAULT_SKIN = "windows"
    MODES = ("timer", "stopwatch", "alarm")
    TICK_MS = 100   # segundos inteiros na tela (Temporizador, Alarme e Cronômetro a partir de 1 h)

    status_changed = Signal(bool)
    time_updated = Signal(float, bool, str)  # current_seconds, is_running, mode
    remember_position_changed = Signal(bool)
    smart_hover_changed = Signal(bool)
    scale_changed = Signal(float)            # tamanho escolhido (Hub, menu, alça do canto), em fração do lado padrão
    scale_applied = Signal(float)            # tamanho de fato aplicado, a cada quadro (o Hub acompanha a animação)

    @staticmethod
    def available_skins() -> dict[str, Type[BaseTimerSkin]]:
        """Skins disponíveis agora (a Padrão e os pacotes de skin em disco); relido a cada chamada."""
        return timer_skin_classes()

    def __init__(self, skin_name: Optional[str] = None):
        super().__init__()

        # Estado da contagem
        self.is_running: bool = False
        self.mode: str = config_manager.get_timer_mode("timer")
        if self.mode not in self.MODES:
            self.mode = "timer"
        self.target_duration: float = float(config_manager.get_timer_duration(300))
        saved_alarm = config_manager.get_timer_alarm_time()
        self.alarm_time: int = saved_alarm if saved_alarm is not None else default_alarm_time(datetime.datetime.now())
        self.alarm_finished: bool = False            # o alarme tocou ("CONCLUÍDO") até a próxima ação
        self._alarm_deadline: Optional[float] = None  # instante (time.time) em que o alarme armado toca
        self.current_seconds: float = self._idle_seconds()
        self._last_tick_time: float = 0.0

        # Ticker periódico preciso
        self._ticker = FrameTimer(self)   # no compasso da tela: os centésimos do Cronômetro andam sem tropeço
        self._ticker.setInterval(self.TICK_MS)
        self._ticker.timeout.connect(self._on_tick)

        # Pulso visual de alarme
        self._alarm_pulse_count = 0
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(220)
        self._pulse_timer.timeout.connect(self._step_alarm_pulse)

        # Inicializa a skin
        self.skin: Optional[BaseTimerSkin] = None
        self._side_anim: Optional[ScaleAnimator] = None
        saved_skin = config_manager.get_timer_active_skin("windows")
        initial_skin = skin_name or saved_skin
        if initial_skin not in self.available_skins():
            initial_skin = "windows"
        self.active_skin_name = initial_skin

        self.set_skin(initial_skin)

    def _wanted_side_for_skin(self, skin_name: str, screen=None) -> int:
        """
        Precedência de tamanho do Timer:
        1. Ancorado numa stack com "Igualar tamanho" ativo -> mantém o lado do grupo sem sobrescrever a skin.
        2. Modo de tamanho Automático -> tamanho proporcional ao monitor.
        3. Tamanho lembrado individualmente para `skin_name` (com fallback retrocompatível).
        """
        group_side = self.group_side()
        if group_side is not None:
            return self._clamp_side(group_side[1] + 2.0 * BaseTimerSkin.ART_FREE_PAD)
        if config_manager.is_timer_size_auto():
            return self._clamp_side(get_auto_timer_size(screen=screen)[0])
        return self._clamp_side(config_manager.get_timer_saved_size(screen=screen, skin_id=skin_name)[0])

    def _resolve_skin_class(self, skin_name: str):
        return self.available_skins().get(skin_name, WindowsTimerSkin)

    def _snapshot_old_skin(self, old_skin, ctx: SwitchContext):
        if self._side_anim is not None:
            self._side_anim.stop()
        return old_skin.square_side() if old_skin is not None else None

    def _create_skin(self, skin_cls, skin_name: str, old_skin, ctx: SwitchContext):
        target_side = self._wanted_side_for_skin(skin_name, screen=ctx.old_screen)
        skin = skin_cls(width=target_side, height=target_side)
        # Limita visualmente ao monitor atual (considerando pontas/figurinhas) sem sobrescrever a memória da skin
        if ctx.was_visible or ctx.old_area is not None:
            fit_side = fit_square_side_to_screen(
                skin,
                target_side,
                BaseTimerSkin.MIN_WIDTH,
                BaseTimerSkin.MAX_WIDTH,
                area=ctx.old_area,
                art_free_pad=BaseTimerSkin.ART_FREE_PAD,
            )
            if fit_side != skin.square_side():
                skin.set_square_side(fit_side)
        return skin

    def _connect_skin(self, skin):
        super()._connect_skin(skin)
        skin.play_pause_clicked.connect(self.toggle_play_pause)
        skin.reset_clicked.connect(self.reset)
        skin.duration_changed.connect(self.set_duration)
        skin.alarm_time_changed.connect(self.set_alarm_time)
        skin.mode_changed.connect(self.set_mode)
        skin.remember_position_changed.connect(self.remember_position_changed.emit)
        skin.smart_hover_changed.connect(self.smart_hover_changed.emit)
        skin.side_applied.connect(self._on_side_applied)
        skin.size_committed.connect(self._on_size_committed)
        skin.auto_size_requested.connect(self._on_auto_size_requested)
        skin.drag_finished.connect(self._retarget_auto_size)
        self._side_anim = ScaleAnimator(skin, self._apply_scale, tolerance=0.003)

    def _disconnect_skin(self, skin):
        super()._disconnect_skin(skin)
        for sig, slot in (
            (skin.play_pause_clicked, self.toggle_play_pause),
            (skin.reset_clicked, self.reset),
            (skin.duration_changed, self.set_duration),
            (skin.alarm_time_changed, self.set_alarm_time),
            (skin.mode_changed, self.set_mode),
            (skin.remember_position_changed, self.remember_position_changed.emit),
            (skin.smart_hover_changed, self.smart_hover_changed.emit),
            (skin.side_applied, self._on_side_applied),
            (skin.size_committed, self._on_size_committed),
            (skin.auto_size_requested, self._on_auto_size_requested),
            (skin.drag_finished, self._retarget_auto_size),
        ):
            try:
                sig.disconnect(slot)
            except Exception:
                pass

    def _restore_new_skin(self, new_skin, carried, old_skin, ctx: SwitchContext) -> None:
        self._old_side_before_switch = carried
        self._sync_skin()

    def _after_skin_switched(self, skin_name: str, old_skin, new_skin, ctx: SwitchContext) -> None:
        old_side = getattr(self, "_old_side_before_switch", None)
        applied_side = new_skin.square_side()
        if old_side is not None and old_side != applied_side:
            self.scale_changed.emit(applied_side / BASE_SIDE)

    def _place_initial_skin(self) -> None:
        self.restore_or_place_at_top()

    def _is_position_remembered(self) -> bool:
        return config_manager.is_timer_position_remembered()

    def _save_current_position(self) -> None:
        if self.skin is not None:
            pos = self.skin.square_origin()
            config_manager.save_timer_position(pos.x(), pos.y())

    def _handle_skin_close(self) -> None:
        self.on_skin_closed()

    # --- Tamanho (controle do Hub: % do lado padrão; o canto do widget continua valendo) ---

    def scale(self) -> float:
        return self.skin.square_side() / BASE_SIDE if self.skin else 1.0

    def is_scale_auto(self) -> bool:
        return config_manager.is_timer_size_auto()

    @staticmethod
    def _clamp_side(side: float) -> int:
        return max(BaseTimerSkin.MIN_WIDTH, min(BaseTimerSkin.MAX_WIDTH, int(round(side))))

    def _apply_scale(self, scale: float):
        if self.skin:
            self.skin.set_square_side(self._clamp_side(scale * BASE_SIDE))

    def set_scale(self, scale: float | None):
        """None = automático (proporcional à tela). Anima até o lado novo e grava por skin."""
        if not self.skin:
            return
        auto = scale is None
        config_manager.set_timer_group_side(None)   # escolha direta do usuário libera o lado do grupo
        config_manager.set_timer_size_auto(auto)
        side = get_auto_timer_size(widget=self.skin)[0] if auto else float(scale) * BASE_SIDE
        side = self._clamp_side(side)
        target = side / BASE_SIDE
        if animations_enabled() and self.skin.isVisible() and abs(self.scale() - target) > 0.003:
            self._side_anim.start(self.scale(), target)
        else:
            self._side_anim.stop()
            self._apply_scale(target)
        config_manager.save_timer_size(side, side, skin_id=self.active_skin_name)
        card_side = max(1.0, float(side) - 2.0 * BaseTimerSkin.ART_FREE_PAD)
        self.skin.finish_interactive_resize(target_size=(card_side, card_side))
        self.scale_changed.emit(target)

    def apply_scale_live(self, scale: float):
        self._side_anim.stop()
        self._apply_scale(scale)

    def _on_side_applied(self, side: int):
        self.scale_applied.emit(side / BASE_SIDE)

    def _on_size_committed(self, side: int):
        """Alça do canto: o tamanho passa a ser manual, lembrado para a skin atual e mantido na tela."""
        config_manager.set_timer_group_side(None)
        config_manager.set_timer_size_auto(False)
        config_manager.save_timer_size(side, side, skin_id=self.active_skin_name)
        if self.skin is not None:
            self.skin.finish_interactive_resize()
        self.scale_changed.emit(side / BASE_SIDE)

    def _on_auto_size_requested(self):
        self.set_scale(None)

    def _retarget_auto_size(self):
        """Soltou o widget (talvez em outra tela): no automático, o tamanho acompanha a tela nova, com movimento."""
        if self.skin and self.is_scale_auto():
            target = self._clamp_side(get_auto_timer_size(widget=self.skin)[0]) / BASE_SIDE
            if abs(self.scale() - target) >= 0.02:
                self.set_scale(None)

    def restore_or_place_at_top(self):
        """
        Posicionamento padrão:
        - Se 'Lembrar posição' estiver ativo e houver posição válida, posiciona lá.
        - Por padrão, senta centralizado no topo da tela com margem elegante de 28px.
        """
        if not self.skin:
            return

        if config_manager.is_timer_position_remembered():
            pos = config_manager.get_timer_saved_position()
            side = self.skin.square_side()
            if pos is not None and self._is_position_on_screen(pos[0], pos[1], side, side):
                self.skin.move_square_to(pos[0], pos[1])
                return

        self.place_at_screen_top()

    def place_at_screen_top(self):
        """Centraliza o widget no topo da tela primária disponível."""
        app = QApplication.instance()
        if app and app.primaryScreen() and self.skin:
            geo = app.primaryScreen().availableGeometry()
            x = geo.x() + (geo.width() - self.skin.square_side()) // 2
            y = geo.y() + 28
            self.skin.move_square_to(x, y)

    def _is_position_on_screen(self, x: int, y: int, w: int, h: int) -> bool:
        app = QApplication.instance()
        if not app:
            return True
        widget_rect = QRect(x, y, max(1, w), max(1, h))
        for screen in app.screens():
            inter = screen.geometry().intersected(widget_rect)
            if inter.width() >= min(w, 50) and inter.height() >= min(h, 50):
                return True
        return False

    # --- Controles de Operação (Play / Pause / Reset / Config) ---

    def toggle_play_pause(self):
        if self.is_running:
            self.pause()
        else:
            self.play()

    def can_start(self) -> bool:
        """O temporizador só inicia com 10 s ou mais (00:00:00 é válido, mas não conta)."""
        return self.mode != "timer" or self.target_duration >= MIN_RUN_SECONDS

    def play(self):
        if not self.can_start():
            return
        # Se for modo temporizador e já estiver zerado, reinicia com a duração alvo
        if self.mode == "timer" and self.current_seconds <= 0:
            self.current_seconds = self.target_duration
        if self.mode == "alarm":
            # Arma para a próxima vez em que o relógio marcar o horário (hoje, ou amanhã se já passou)
            self._alarm_deadline = next_alarm(datetime.datetime.now(), self.alarm_time).timestamp()
            self.current_seconds = max(0.0, self._alarm_deadline - time.time())
            self.alarm_finished = False

        self.is_running = True
        self._last_tick_time = time.perf_counter()
        self._ticker.setInterval(self._tick_interval())
        self._ticker.start()
        self._stop_alarm_pulse()
        self._sync_skin()
        self.time_updated.emit(self.current_seconds, self.is_running, self.mode)

    def pause(self):
        self.is_running = False
        self._ticker.stop()
        if self.mode == "alarm":
            # Pausar um alarme é desarmá-lo: o widget volta a mostrar o horário configurado
            self._alarm_deadline = None
            if not self.alarm_finished:
                self.current_seconds = float(self.alarm_time)
        self._sync_skin()
        self.time_updated.emit(self.current_seconds, self.is_running, self.mode)

    def reset(self):
        self.pause()
        self._stop_alarm_pulse()
        if self.mode == "timer":
            # Reiniciar zera o relógio (00:00:00); a duração antiga não volta
            self.target_duration = 0.0
            config_manager.set_timer_duration(0)
        if self.mode == "alarm":
            # Como no Temporizador: reiniciar desarma e zera o horário (00:00:00)
            self.alarm_time = 0
            config_manager.set_timer_alarm_time(0)
        self.alarm_finished = False
        self.current_seconds = 0.0

        if self.skin:
            self.skin.target_duration = self.target_duration
        self._sync_skin()
        self.time_updated.emit(self.current_seconds, self.is_running, self.mode)

    def set_duration(self, seconds: int):
        self.target_duration = float(normalize_duration(seconds))
        config_manager.set_timer_duration(int(self.target_duration))
        if not self.is_running and self.mode == "timer":
            self.current_seconds = self.target_duration
        if self.skin:
            self.skin.target_duration = self.target_duration
        self._sync_skin()
        self.time_updated.emit(self.current_seconds, self.is_running, self.mode)

    def set_alarm_time(self, seconds: int):
        """Horário do modo Alarme (ajustado no widget). Com o alarme armado, a contagem já mira o horário novo."""
        self.alarm_time = normalize_alarm_time(seconds)
        config_manager.set_timer_alarm_time(self.alarm_time)
        self.alarm_finished = False
        if self.mode == "alarm":
            if self.is_running:
                self._alarm_deadline = next_alarm(datetime.datetime.now(), self.alarm_time).timestamp()
                self.current_seconds = max(0.0, self._alarm_deadline - time.time())
            else:
                self.current_seconds = float(self.alarm_time)
        self._sync_skin()
        self.time_updated.emit(self.current_seconds, self.is_running, self.mode)

    def set_mode(self, mode: str):
        if mode in self.MODES:
            self.pause()
            self._stop_alarm_pulse()
            self.mode = mode
            config_manager.set_timer_mode(mode)
            self.alarm_finished = False
            self.current_seconds = self._idle_seconds()

            if self.skin:
                self.skin.mode = mode
            self._sync_skin()
            self.time_updated.emit(self.current_seconds, self.is_running, self.mode)

    def _idle_seconds(self) -> float:
        """O que o widget mostra parado: a duração (Temporizador), zero (Cronômetro) ou o horário (Alarme)."""
        if self.mode == "timer":
            return self.target_duration
        if self.mode == "alarm":
            return float(self.alarm_time)
        return 0.0

    def _sync_skin(self):
        if self.skin:
            self.skin.alarm_time = self.alarm_time
            self.skin.alarm_finished = self.alarm_finished
            self.skin.set_time_state(self.current_seconds, self.is_running, self.mode)

    # --- Motor de Contagem Monotônica ---

    def _tick_interval(self) -> int:
        """Um tique por quadro enquanto o Cronômetro mostra centésimos; 100 ms quando só há segundos inteiros."""
        return refresh_interval_ms() if is_compact(self.mode, self.current_seconds) else self.TICK_MS

    def _on_tick(self):
        if not self.is_running:
            return

        now = time.perf_counter()
        dt = now - self._last_tick_time
        self._last_tick_time = now

        if self.mode == "stopwatch":
            self.current_seconds += dt
            self._ticker.setInterval(self._tick_interval())   # passou de 1 h: os centésimos saem, volta a 100 ms
        elif self.mode == "alarm":
            # Pelo relógio do sistema, não por acumulação: certo mesmo depois de o PC dormir
            remaining = (self._alarm_deadline or 0.0) - time.time()
            if remaining <= 0.0:
                self.current_seconds = 0.0
                self.alarm_finished = True
                self.pause()
                self._trigger_alarm_finish()
            else:
                self.current_seconds = remaining
        else:
            self.current_seconds -= dt
            if self.current_seconds <= 0.0:
                self.current_seconds = 0.0
                self.pause()
                self._trigger_alarm_finish()

        self._sync_skin()
        self.time_updated.emit(self.current_seconds, self.is_running, self.mode)

    def _trigger_alarm_finish(self):
        """Ao zerar a contagem regressiva, toca o som (se ligado no Hub) e inicia o pulso luminoso."""
        if config_manager.is_timer_alarm_sound_enabled():
            play_alarm()

        self._alarm_pulse_count = 8
        self._pulse_timer.start()

    def _step_alarm_pulse(self):
        if not self.skin:
            self._pulse_timer.stop()
            return

        if self._alarm_pulse_count > 0:
            if hasattr(self.skin, "is_alarm_pulsing"):
                self.skin.is_alarm_pulsing = not self.skin.is_alarm_pulsing
                self.skin.update()
            self._alarm_pulse_count -= 1
        else:
            self._stop_alarm_pulse()

    def _stop_alarm_pulse(self):
        self._pulse_timer.stop()
        stop_alarm()   # iniciar ou reiniciar o Timer também silencia o som que ainda estiver tocando
        if self.skin and hasattr(self.skin, "is_alarm_pulsing"):
            self.skin.is_alarm_pulsing = False
            self.skin.update()

    # --- Ciclo de Vida ---

    def start(self):
        self.show()

    def show(self):
        if self.skin:
            if not self.skin.animator.is_animating():   # no meio de surgir/sumir a janela já está no lugar: não mexe
                self.restore_or_place_at_top()
            self._animate_show()
            from app.core.anchor_manager import anchor_manager
            anchor_manager().keep_on_screen(self.skin)
            self.status_changed.emit(True)

    def hide(self):
        if self.skin:
            self._animate_hide()
            self.status_changed.emit(False)

    def on_skin_closed(self):
        self.hide()
        config_manager.set_timer_enabled(False)

    def update_theme(self, theme=None):
        if self.skin:
            self.skin.update_theme(theme)
