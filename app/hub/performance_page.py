"""
Página do Performance Widget no Hub: posição, tamanho, comportamento (lembrar posição, fixar no desktop,
exibir ao iniciar, abrir agora) e atalho de teclado.
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout

from app.core.config_manager import config_manager
from app.core.i18n import t
from app.core.preview_card import PreviewCard
from app.hub.components.collapsible_section import skin_and_theme_deck
from app.hub.components.help_badge import HelpBadge
from app.hub.components.pill_switch import PillSwitch
from app.hub.components.position_picker import PositionPicker
from app.hub.components.responsive_grid import ResponsiveCardGrid
from app.hub.components.shortcut_picker import ShortcutPicker
from app.hub.components.tab_pill import ChipGroup
from app.hub.components.scale_card import ScaleCard
from app.hub.components.theme_gallery import ThemeGalleryCard
from app.core.screen_metrics import SCALE_PCT_MAX, SCALE_PCT_MIN
from app.hub.pages import BaseHubPage
from app.hub.service_bridge import get_service_bridge
from app.hub.theme import HubTheme, THEME_LIGHT
from app.services.fps_service import fps_capability_status, perf_log_users_group_name, request_fps_permission
from app.widgets.performance import init_performance_skin_specs
from app.widgets.performance.card_state import SKIN_MINIMAL, SKIN_NOTHING_DOT
from app.widgets.performance.theme import loader as perf_theme_loader
from app.widgets.performance.theme_specs import make_theme_spec as make_perf_theme_spec
from app.hub.ui_tokens import INLINE_GAP, ROWS_GAP


class PerformancePage(BaseHubPage):
    def __init__(self, theme: HubTheme = THEME_LIGHT, parent=None):
        super().__init__(title=t("perf_title"), subtitle=t("perf_subtitle"), theme=theme, parent=parent)
        self.bridge = get_service_bridge()
        self.controller = self.bridge.performance_controller
        self._fps_perm_requested = False
        self._bento_cells: list[QFrame] = []
        self._bento_titles: list[tuple[QLabel, str]] = []
        self._build_ui()
        self.bridge.performance_skin_changed.connect(self._sync_skin_selection)

    def _build_ui(self):
        # 1. Posição
        card, row = self._card()
        pos_info = self._info("weather_pos_title", "weather_pos_sub", 14)
        row.addLayout(pos_info, stretch=1)
        row.setAlignment(pos_info, Qt.AlignmentFlag.AlignVCenter)
        self.pos_picker = PositionPicker(current_pos="tr", theme=self._theme, parent=card)
        self.pos_picker.position_changed.connect(self.bridge.move_performance_to_screen_position)
        row.addWidget(self.pos_picker)
        self.content_layout.addWidget(card)

        # 2. Estilo (skins do cartão de desempenho)
        card, col = self._card(vertical=True)
        col.setContentsMargins(22, 20, 22, 22)
        col.addLayout(self._info("perf_style_title", "perf_style_sub", 14.5))
        col.addSpacing(18)
        self._skin_grid = ResponsiveCardGrid(min_card_width=150, spacing=16, parent=card)
        self._skin_cards: dict[str, PreviewCard] = {}
        for spec in init_performance_skin_specs():
            pc = PreviewCard(
                spec=spec,
                theme=self._theme,
                is_selected=(spec.id == self.controller.active_skin_name),
                parent=self._skin_grid,
            )
            pc.clicked.connect(self.bridge.set_performance_skin)
            self._skin_cards[spec.id] = pc
            self._skin_grid.add_card(pc)
        col.addWidget(self._skin_grid)
        self.theme_picker = ThemeGalleryCard(
            perf_theme_loader,
            "performance",
            make_perf_theme_spec,
            self.bridge.apply_performance_theme,
            self._theme,
            appliers=self.bridge.theme_appliers(),
            parent=self,
            subtitle_key="theme_picker_sub_performance",
            default_title_key="theme_default_nothing",
        )
        skin_block, self.theme_section = skin_and_theme_deck(
            card,
            {
                SKIN_NOTHING_DOT: self.theme_picker,
                SKIN_MINIMAL: self._build_minimal_card(),
            },
            self.content_layout.spacing(),
            active_key=self._detail_card_key(self.controller.active_skin_name),
        )
        self.content_layout.addWidget(skin_block)

        # 2b. Tamanho (depois de escolher a skin)
        self.scale_card = ScaleCard("weather_size_title", "weather_size_sub", self._theme, SCALE_PCT_MIN, SCALE_PCT_MAX, self)
        self.scale_card.auto_clicked.connect(lambda: self.controller.set_scale(None))
        self.scale_card.live_changed.connect(lambda pct: self.controller.apply_scale_live(pct / 100.0))
        self.scale_card.committed.connect(lambda pct: self.controller.set_scale(pct / 100.0))
        self.content_layout.addWidget(self.scale_card)
        self.controller.skin.scale_applied.connect(lambda _s: self._sync_size())   # acompanha a animação quadro a quadro
        self.controller.scale_changed.connect(lambda _s: self._sync_size())
        self._sync_size()

        # 3. Contador de FPS (opcional, somente em jogos)
        card, col = self._card(vertical=True)
        col.setSpacing(ROWS_GAP)
        fps_row = QHBoxLayout()
        fps_row.setSpacing(16)
        fps_info = QVBoxLayout()
        fps_info.setSpacing(3)
        fps_title_row = QHBoxLayout()
        fps_title_row.setContentsMargins(0, 0, 0, 0)
        fps_title_row.setSpacing(6)
        lbl_fps_title = QLabel(t("perf_fps_title"))
        lbl_fps_title.setStyleSheet("font-size: 13.5px; font-weight: 600;")
        self._texts.append((lbl_fps_title, "perf_fps_title"))
        self.fps_help = HelpBadge(t("perf_fps_help"), theme=self._theme, key="perf_fps_help")
        fps_title_row.addWidget(lbl_fps_title)
        fps_title_row.addWidget(self.fps_help, alignment=Qt.AlignmentFlag.AlignVCenter)
        fps_title_row.addStretch()
        lbl_fps_sub = QLabel(t("perf_fps_sub"))
        lbl_fps_sub.setWordWrap(True)
        lbl_fps_sub.setStyleSheet(f"color: {self._theme.mute}; font-size: 12.5px;")
        self._texts.append((lbl_fps_sub, "perf_fps_sub"))
        self._subs.append(lbl_fps_sub)
        fps_info.addLayout(fps_title_row)
        fps_info.addWidget(lbl_fps_sub)
        fps_row.addLayout(fps_info, stretch=1)
        fps_row.setAlignment(fps_info, Qt.AlignmentFlag.AlignVCenter)
        self.sw_fps = PillSwitch(
            checked=bool(config_manager.get_performance("fps_enabled", False)),
            theme=self._theme,
        )
        self.sw_fps.toggled.connect(self.controller.set_fps_enabled)
        fps_row.addWidget(self.sw_fps, alignment=Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(fps_row)
        self.controller.fps_enabled_changed.connect(self._sync_fps)

        col.addWidget(self._divider())

        fps_foot = QHBoxLayout()
        fps_foot.setSpacing(INLINE_GAP)
        self.lbl_fps_status = QLabel()
        self.lbl_fps_status.setWordWrap(True)
        self.lbl_fps_status.setStyleSheet(f"color: {self._theme.mute}; font-size: 12px;")
        self._subs.append(self.lbl_fps_status)
        fps_foot.addWidget(self.lbl_fps_status, stretch=1, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.btn_grant_fps = self._chip(t("perf_fps_grant_btn"), self._on_grant_fps_clicked)
        fps_foot.addWidget(self.btn_grant_fps, alignment=Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(fps_foot)
        self.content_layout.addWidget(card)
        self._refresh_fps_status()

        # 4. Comportamento
        card, col = self._card(vertical=True)
        col.setSpacing(ROWS_GAP)
        self.sw_remember = self._switch_row(
            col,
            "weather_opt_remember_title",
            "weather_opt_remember_sub",
            bool(config_manager.get_performance("remember_position", False)),
            self.controller.set_remember_position,
        )
        self.controller.remember_position_changed.connect(self._sync_remember)
        col.addWidget(self._divider())
        self.sw_desktop = self._switch_row(
            col,
            "weather_opt_desktop_title",
            "weather_opt_desktop_sub",
            self.controller.skin.is_desktop_mode(),
            self.controller.set_desktop_mode,
        )
        self.controller.desktop_mode_changed.connect(self._sync_desktop)
        col.addWidget(self._divider())
        self.sw_startup = self._switch_row(
            col,
            "weather_opt_startup_title",
            "weather_opt_startup_sub",
            bool(config_manager.get_performance("show_on_startup", False)),
            lambda v: config_manager.set_performance("show_on_startup", bool(v)),
        )
        col.addWidget(self._divider())
        row = QHBoxLayout()
        show_info = self._info("weather_opt_show_title", "weather_opt_show_sub")
        row.addLayout(show_info, stretch=1)
        row.setAlignment(show_info, Qt.AlignmentFlag.AlignVCenter)
        self.btn_show = self._chip(t("weather_opt_show_btn"), self._on_show_clicked)
        row.addWidget(self.btn_show, alignment=Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(row)
        self.content_layout.addWidget(card)

        # 4. Atalho
        card, row = self._card()
        hk_info = self._info("perf_hotkey_title", "perf_hotkey_sub", 14)
        row.addLayout(hk_info, stretch=1)
        row.setAlignment(hk_info, Qt.AlignmentFlag.AlignVCenter)
        self.hk_picker = ShortcutPicker(
            current_shortcut=config_manager.get_performance("hotkey", "Win+Alt+P"),
            default_shortcut="Win+Alt+P",
            theme=self._theme,
            parent=card,
        )
        self.hk_picker.shortcut_changed.connect(self.bridge.update_performance_hotkey)
        row.addWidget(self.hk_picker)
        self.content_layout.addWidget(card)

        self.content_layout.addStretch()

    def _bento_cell(self, title_key: str, help_key: str = "") -> tuple[QFrame, QVBoxLayout]:
        cell = QFrame()
        cell.setObjectName("BentoCell")
        col = QVBoxLayout(cell)
        col.setContentsMargins(14, 12, 14, 12)
        col.setSpacing(10)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        lbl = QLabel(t(title_key))
        head.addWidget(lbl)
        if help_key:
            badge = HelpBadge(t(help_key), self._theme, cell, key=help_key)
            self._help_badges.append((badge, help_key))
            head.addWidget(badge, alignment=Qt.AlignmentFlag.AlignVCenter)
        head.addStretch()
        col.addLayout(head)
        self._bento_cells.append(cell)
        self._bento_titles.append((lbl, title_key))
        return cell, col

    def _style_bento(self, theme: HubTheme):
        cell_css = (
            f"QFrame#BentoCell {{ background-color: {theme.panel2}; "
            f"border: 1px solid {theme.line}; border-radius: 12px; }}"
        )
        for c in self._bento_cells:
            c.setStyleSheet(cell_css)
        for lbl, _k in self._bento_titles:
            lbl.setStyleSheet(f"font-size: 12.5px; font-weight: 600; color: {theme.body}; background: transparent;")

    def _build_minimal_card(self):
        card, outer = self._card(vertical=True)
        outer.setSpacing(ROWS_GAP)
        header = QLabel(t("perf_min_title"))
        header.setStyleSheet("font-size: 14px; font-weight: 600;")
        self._texts.append((header, "perf_min_title"))
        outer.addWidget(header)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(10)
        grid.setColumnStretch(0, 10)
        grid.setColumnStretch(1, 11)

        c_color, l_color = self._bento_cell("perf_min_color_title")
        self._min_color = ChipGroup(
            [(k, t(f"perf_min_color_{k}")) for k in ("blue", "metric", "accent")],
            self._on_minimal_color, self._theme, selected=self.controller.minimal_color(), parent=c_color,
            segmented=True,
        )
        l_color.addStretch()
        l_color.addWidget(self._min_color)
        grid.addWidget(c_color, 0, 0)

        c_layout, l_layout = self._bento_cell("perf_min_layout_title", help_key="perf_min_layout_help")
        self._min_layout = ChipGroup(
            [(k, t(f"perf_min_layout_{k}")) for k in ("auto", "grid", "row", "col")],
            self._on_minimal_layout, self._theme, selected=self.controller.minimal_layout(), parent=c_layout,
            segmented=True,
        )
        l_layout.addStretch()
        l_layout.addWidget(self._min_layout)
        grid.addWidget(c_layout, 0, 1)

        outer.addLayout(grid)
        self._style_bento(self._theme)
        return card

    def _on_minimal_color(self, mode: str):
        self.controller.set_minimal_color(mode)
        self._min_color.set_selected(self.controller.minimal_color())
        pc = self._skin_cards.get(SKIN_MINIMAL)
        state = getattr(pc, "_state", None)
        if pc is not None and state is not None and state.minimal_color != self.controller.minimal_color():
            from app.core.theme_crossfade import MODE_DURATION_MS, theme_crossfade
            # A miniatura passa à cor nova no mesmo tempo do widget, sem encolher (o cartão por baixo é o mesmo)
            with theme_crossfade(pc, MODE_DURATION_MS, 0.0):
                state.minimal_color = self.controller.minimal_color()
                pc._invalidate_cache()
                pc.update()

    def _on_minimal_layout(self, layout: str):
        self.controller.set_minimal_layout(layout)
        self._min_layout.set_selected(self.controller.minimal_layout())

    def _sync_size(self):
        """Chip Automático e polegar seguem o cartão (inclusive enquanto ele anima até o tamanho novo)."""
        pct = max(SCALE_PCT_MIN, min(SCALE_PCT_MAX, int(round(self.controller.skin.scale() * 100))))
        self.scale_card.set_state(self.controller.is_scale_auto(), pct)

    def _sync_desktop(self, enabled: bool):
        if self.sw_desktop.isChecked() != enabled:
            self.sw_desktop.blockSignals(True)
            self.sw_desktop.set_checked(enabled, animated=False)
            self.sw_desktop.blockSignals(False)

    def _sync_remember(self, enabled: bool):
        if self.sw_remember.isChecked() != enabled:
            self.sw_remember.blockSignals(True)
            self.sw_remember.set_checked(enabled, animated=False)
            self.sw_remember.blockSignals(False)

    def _sync_fps(self, enabled: bool):
        if self.sw_fps.isChecked() != enabled:
            self.sw_fps.blockSignals(True)
            self.sw_fps.set_checked(enabled, animated=False)
            self.sw_fps.blockSignals(False)

    def _refresh_fps_status(self):
        status = fps_capability_status()
        if status == "ready":
            self.lbl_fps_status.setText(t("perf_fps_status_ready"))
            self.btn_grant_fps.hide()
        elif status == "missing_binary":
            self.lbl_fps_status.setText(t("perf_fps_status_missing"))
            self.btn_grant_fps.hide()
        elif self._fps_perm_requested:
            self.lbl_fps_status.setText(t("perf_fps_status_relogin"))
            self.btn_grant_fps.hide()
        else:
            self.lbl_fps_status.setText(t("perf_fps_status_perm", group=perf_log_users_group_name()))
            self.btn_grant_fps.show()

    def _on_grant_fps_clicked(self):
        if request_fps_permission():
            self._fps_perm_requested = True
            self._refresh_fps_status()

    def _on_show_clicked(self):
        self.bridge.set_performance_enabled(True)
        self.controller.skin.raise_()
        self.controller.skin.activateWindow()

    def _detail_card_key(self, skin_id: str) -> str | None:
        if skin_id in (SKIN_NOTHING_DOT, SKIN_MINIMAL):
            return skin_id
        return None

    def _sync_skin_selection(self, skin_id: str):
        for key, card in getattr(self, "_skin_cards", {}).items():
            card.set_selected(key == skin_id)
        if hasattr(self, "theme_section"):
            self.theme_section.set_active(self._detail_card_key(skin_id))

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_skin_selection(self.controller.active_skin_name)
        self._sync_size()
        self._sync_desktop(self.controller.skin.is_desktop_mode())
        self._sync_remember(bool(config_manager.get_performance("remember_position", False)))
        self._sync_fps(bool(config_manager.get_performance("fps_enabled", False)))
        self._refresh_fps_status()

    def retranslate_ui(self):
        self.set_header(t("perf_title"), t("perf_subtitle"))
        for label, key in self._texts:
            txt = t(key)
            label.setText(txt)
            if label in self._subs:
                label.setVisible(bool(txt))
        for sid, key in (("fluent", "perf_skin_label"), (SKIN_MINIMAL, "skin_minimal")):
            card = getattr(self, "_skin_cards", {}).get(sid)
            if card is not None:
                card._spec.title = t(key)
                card._invalidate_cache()
                card.update()
        for lbl, key in self._bento_titles:
            lbl.setText(t(key))
        for badge, key in self._help_badges:
            badge.set_text(t(key))
        for group, prefix, keys in ((self._min_color, "perf_min_color_", ("blue", "metric", "accent")),
                                    (self._min_layout, "perf_min_layout_", ("auto", "grid", "row", "col"))):
            for k in keys:
                group.button(k).setText(t(prefix + k))
        self.scale_card.retranslate()
        if hasattr(self, "theme_picker"):
            self.theme_picker.retranslate_ui()
        self.btn_show.setText(t("weather_opt_show_btn"))
        self.btn_grant_fps.setText(t("perf_fps_grant_btn"))
        self.fps_help.set_text(t("perf_fps_help"))
        self._refresh_fps_status()

    def set_theme(self, theme: HubTheme):
        super().set_theme(theme)
        self._style_bento(theme)
        for sub in self._subs:
            px = "12px" if sub is self.lbl_fps_status else "12.5px"
            sub.setStyleSheet(f"color: {theme.mute}; font-size: {px};")
        for card in getattr(self, "_skin_cards", {}).values():
            card.set_theme(theme)
        for w in (self.scale_card, self.theme_picker, self.pos_picker, self.hk_picker, self.sw_fps, self.sw_remember, self.sw_desktop, self.sw_startup, self._min_color, self._min_layout):
            if hasattr(w, "set_theme"):
                w.set_theme(theme)
