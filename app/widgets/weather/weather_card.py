"""
Janela do Weather Widget: cartão flutuante sem moldura baseado em `FloatingCard`.

- Desenho em `card_painter` (o mesmo da miniatura do Hub); aqui ficam o estado do clima, as abas dos dias e o menu
  de contexto.
- Toda a mecânica do container (escala, arraste, canto de redimensionamento, sombra, fixação no desktop com onda de
  pontos e Win+D) é herdada de `FloatingCard`.
"""

import time

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QAction, QPainter

from app.core.anchor_manager import anchor_bar_items
from app.core.config_manager import config_manager
from app.core.i18n import t
from app.core.widget_animator import animations_enabled
from app.hub.theme import resolve_theme
from app.ui_components.floating_card import (
    AMBIENT_FRAME_MS,
    APPEAR_MS,
    GRIP,
    HIDE_MS,
    MAX_SCALE,
    MIN_SCALE,
    SCALES,
    SHADOW,
    FloatingCard,
    ambient_interval_ms,
)
from app.ui_components.fluent_menu import FluentMusicMenu
from app.ui_components.menu_action_bar import ActionBarItem
from app.widgets.weather.card_painter import ambient_speed, paint_card, tab_at, tab_rect
from app.widgets.weather.card_state import CardState
from app.widgets.weather.sky_painter import CARD_H, CARD_W

__all__ = ["WeatherCard", "SCALES", "MIN_SCALE", "MAX_SCALE", "GRIP", "SHADOW", "APPEAR_MS", "HIDE_MS"]


WHEEL_THRESHOLD = 0.75       # fração de entalhe que conta como um passo (touchpads de alta resolução)
CITY_STEP_COOLDOWN_S = 0.25  # pausa mínima entre duas trocas de cidade ou de previsão pela roda


class WeatherCard(FloatingCard):
    ANCHOR_KEY = "weather"
    GROUP_SECTION = "weather_widget"
    SHAPE_KEY = "card_shape_minimal"   # o tamanho que a skin Mínima lembra (formato livre)
    refresh_requested = Signal()
    units_changed = Signal(str)            # 'c' / 'f'
    forecast_mode_changed = Signal(str)    # 'daily' / 'hourly'
    day_selected = Signal(int)
    city_step = Signal(int)                # +1 próxima cidade, -1 anterior (a lista dá a volta)
    city_selected = Signal(int)            # escolhida no menu "Cidade"
    manage_cities_requested = Signal()     # "Gerenciar cidades…": abre o Hub na página do Clima

    def __init__(self, scale: float = 1.0, desktop_mode: bool = False):
        self.state = CardState(animated=animations_enabled())
        self._paint_cache: dict = {}       # camadas reaproveitadas entre quadros (ver card_painter.paint_card)
        self.city_names: list = []         # nomes para o menu "Cidade" (o controller mantém atualizado)
        self._wheel_acc = 0.0              # roda acumulada (touchpads mandam frações de entalhe)
        self._last_city_step = 0.0
        self._last_forecast_step = 0.0
        super().__init__(scale=scale, desktop_mode=desktop_mode, card_w=CARD_W, card_h=CARD_H)

    # --- Relógio e ciclo de vida ---

    def _on_before_show(self):
        self.state.animated = animations_enabled()
        self.state.hover.set(False, self.now(), False)   # reaberto: o hover começa recolhido (o enterEvent reabre)

    def _is_minimal(self) -> bool:
        from app.widgets.weather import font_skins
        return self.state.skin_id == font_skins.MINIMAL_SKIN

    # --- Formato livre (skin Mínima) ---

    def free_shape_active(self) -> bool:
        return self._is_minimal()

    def remembered_free_shape(self):
        saved = config_manager.get_weather(self.SHAPE_KEY, None)
        if isinstance(saved, (list, tuple)) and len(saved) >= 2:
            try:
                return float(saved[0]), float(saved[1])
            except (TypeError, ValueError):
                return None
        return None

    def save_free_shape(self, w: float, h: float):
        config_manager.set_weather(self.SHAPE_KEY, [round(float(w), 1), round(float(h), 1)])

    def _on_hover_changed(self, hovered: bool):
        if self._is_minimal():
            self.state.hover.set(hovered, self.now(), self.state.animated and self.isVisible())
            self.kick()

    def _card_needs_frames(self, now: float) -> bool:
        if self._is_minimal():
            # Parado sem hover: nada anda (zero quadros); com o ícone à vista, ele tem a vida dele
            return self.state.animated and self.state.hover.shown(now)
        return self.state.animated

    def _card_is_busy(self, now: float) -> bool:
        return self.state.transitions_busy(now)

    def _ambient_interval_ms(self) -> int:
        """Céu limpo ou nublado anda poucos px por segundo: menos quadros, mesmo movimento (ver ambient_interval_ms).
        Nothing Dot e Midnight têm desenho próprio e seguem nos 33 ms."""
        from app.widgets.weather import font_skins
        if self._is_minimal():
            from app.widgets.weather.minimal_icons import icon_speed, kind_for
            from app.widgets.weather.minimal_painter import ICON_SIZE
            px = self._render_scale() * ICON_SIZE / 24.0 * (self.devicePixelRatioF() or 1.0)
            return ambient_interval_ms(self, icon_speed(kind_for(self.state.icon.current)) * px)
        if font_skins.is_nothing_skin(self.state.skin_id) or self.state.skin_id == font_skins.MIDNIGHT_SKIN:
            return AMBIENT_FRAME_MS
        px = self.card_rect().width() / CARD_W * (self.devicePixelRatioF() or 1.0)
        return ambient_interval_ms(self, ambient_speed(self.state) * px)

    # --- Pintura ---

    def paint_card_content(self, p: QPainter, rect: QRectF, now: float):
        from app.widgets.weather import font_skins
        from app.widgets.weather.theme import load_user_theme
        theme = self._nothing_theme(font_skins.is_nothing_skin(self.state.skin_id), load_user_theme)
        paint_card(p, rect, self.state, now, cache=self._paint_cache, nothing_theme=theme, shape=self.card_shape())

    # --- Mouse e teclado ---

    def _grip_blocked(self, card_pos: QPointF) -> bool:
        return not self._is_minimal() and tab_rect(4).contains(card_pos)

    def _on_card_press(self, card_pos: QPointF) -> bool:
        if self._is_minimal():
            return False   # sem abas: o cartão inteiro arrasta
        tab = tab_at(card_pos)
        if tab >= 0 and self.state.days and not self.state.message:
            self.state.pressed_tab = tab
            self.state.press_t0 = self.now()
            self.kick()
            return True
        return False

    def _on_card_hover(self, card_pos: QPointF, grip: bool) -> bool:
        tab = tab_at(card_pos) if not self.state.message and not grip and not self._is_minimal() else -1
        if tab != self.state.hovered_tab:
            self.state.hovered_tab = tab
            self.update()
        return tab >= 0

    def _on_card_release(self, card_pos: QPointF) -> bool:
        if self.state.pressed_tab >= 0:
            pressed = self.state.pressed_tab
            self.state.pressed_tab = -1
            if tab_at(card_pos) == pressed:
                self.day_selected.emit(pressed)
            self.kick()
            return True
        return False

    def _on_card_leave(self):
        self.state.hovered_tab = -1

    def _on_drag_finished(self, origin: QPoint):
        if config_manager.get_weather("remember_position", False):
            config_manager.set_weather("position", [origin.x(), origin.y()])

    def keyPressEvent(self, event):
        n = len(self.state.days)
        if n and event.key() == Qt.Key.Key_Right:
            self.day_selected.emit((self.state.selected + 1) % n)
        elif n and event.key() == Qt.Key.Key_Left:
            self.day_selected.emit((self.state.selected - 1 + n) % n)
        elif event.key() == Qt.Key.Key_Down and len(self.city_names) > 1:
            self.city_step.emit(1)
        elif event.key() == Qt.Key.Key_Up and len(self.city_names) > 1:
            self.city_step.emit(-1)
        else:
            super().keyPressEvent(event)

    def wheelEvent(self, event):
        """
        Roda: troca de cidade (para baixo = próxima), um passo por entalhe com uma pausa curta entre passos, para um
        gesto de touchpad não varrer a lista inteira. Ctrl+roda: alterna entre previsão diária e por hora.
        """
        dy = event.angleDelta().y()
        if not dy:
            return super().wheelEvent(event)
        ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        if not ctrl and len(self.city_names) < 2:
            event.ignore()
            return
        self._wheel_acc += dy / 120.0
        if abs(self._wheel_acc) < WHEEL_THRESHOLD:
            event.accept()
            return
        direction = 1 if self._wheel_acc < 0 else -1
        self._wheel_acc = 0.0
        now = time.monotonic()
        if ctrl:
            if now - self._last_forecast_step >= CITY_STEP_COOLDOWN_S:
                self._last_forecast_step = now
                cur = "hourly" if config_manager.get_weather("forecast_mode", "daily") == "hourly" else "daily"
                self.forecast_mode_changed.emit("daily" if cur == "hourly" else "hourly")
        elif now - self._last_city_step >= CITY_STEP_COOLDOWN_S:
            self._last_city_step = now
            self.city_step.emit(direction)
        event.accept()

    # --- Menu de contexto ---

    def contextMenuEvent(self, event):
        theme = resolve_theme(config_manager.get_hub_theme("system"))
        menu = FluentMusicMenu(parent=self, theme=theme)

        remembered = bool(config_manager.get_weather("remember_position", False))
        bar_items = [
            ActionBarItem(
                key="refresh",
                icon="refresh",
                tooltip=t("weather_menu_refresh"),
                spin_on_click=True,
                on_trigger=self.refresh_requested.emit,
            ),
            ActionBarItem(
                key="pin",
                icon="pin",
                tooltip=t("timer_menu_remember"),
                toggle=True,
                checked=remembered,
                on_trigger=self.remember_position_changed.emit,
            ),
            ActionBarItem(
                key="desktop",
                icon="desktop",
                tooltip=t("weather_menu_desktop"),
                toggle=True,
                checked=self._desktop_mode,
                on_trigger=self.desktop_mode_changed.emit,
            ),
            *anchor_bar_items(self),
        ]
        menu.add_action_bar(bar_items)

        city_menu = FluentMusicMenu(t("weather_menu_city"), menu, theme=theme)
        for i, name in enumerate(self.city_names):
            act = QAction(name, self)
            city_menu.set_trailing_check(act, i == self.state.city_index)
            act.triggered.connect(lambda checked=False, k=i: self.city_selected.emit(k))
            city_menu.addAction(act)
        if self.city_names:
            city_menu.addSeparator()
        act_manage = QAction(t("weather_menu_manage_cities"), self)
        act_manage.triggered.connect(self.manage_cities_requested.emit)
        city_menu.addAction(act_manage)
        menu.addMenu(city_menu)

        fmode = "hourly" if config_manager.get_weather("forecast_mode", "daily") == "hourly" else "daily"
        mode_menu = FluentMusicMenu(t("weather_mode_title"), menu, theme=theme)
        for key, label in (("daily", t("weather_mode_daily")), ("hourly", t("weather_mode_hourly"))):
            act = QAction(label, self)
            mode_menu.set_trailing_check(act, fmode == key)
            act.triggered.connect(lambda checked=False, k=key: self.forecast_mode_changed.emit(k))
            mode_menu.addAction(act)
        menu.addMenu(mode_menu)

        unit = config_manager.get_weather("units", "c")
        units_menu = FluentMusicMenu(t("weather_menu_units"), menu, theme=theme)
        for key, label in (("c", "°C"), ("f", "°F")):
            act = QAction(label, self)
            units_menu.set_trailing_check(act, unit == key)
            act.triggered.connect(lambda checked=False, k=key: self.units_changed.emit(k))
            units_menu.addAction(act)
        menu.addMenu(units_menu)

        menu.addSeparator()
        if self.has_custom_shape():   # skin Mínima com tamanho próprio: só aparece quando há o que desfazer
            act_reset = QAction(t("menu_reset_size"), self)
            act_reset.triggered.connect(self.reset_card_shape)
            menu.addAction(act_reset)
        act_configure = QAction(t("menu_configure_widget"), self)
        act_configure.triggered.connect(self.configure_requested.emit)
        menu.addAction(act_configure)
        act_close = QAction(t("menu_close_widget"), self)
        act_close.triggered.connect(self.close_requested.emit)
        menu.addAction(act_close)
        menu.exec(event.globalPos())
