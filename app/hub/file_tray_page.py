"""
Página da Bandeja de Arquivos (File Tray Widget) no Hub:
- Posição, tamanho (escala + formato livre), modo padrão (Leque / Híbrido), ações rápidas
  (adicionar / limpar), comportamento (lembrar posição, fixar no desktop, abrir ao iniciar) e atalho.
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QHBoxLayout

from app.core.config_manager import config_manager
from app.core.i18n import t
from app.core.screen_metrics import SCALE_PCT_MAX, SCALE_PCT_MIN
from app.hub.components.chips import chip_row
from app.hub.components.position_picker import PositionPicker
from app.hub.components.scale_card import ScaleCard
from app.hub.components.shortcut_picker import ShortcutPicker
from app.hub.pages import BaseHubPage
from app.hub.service_bridge import get_service_bridge
from app.hub.theme import HubTheme, THEME_LIGHT
from app.hub.ui_tokens import ROWS_GAP
from app.widgets.file_tray.tray_state import VIEW_FAN, VIEW_HYBRID


class FileTrayPage(BaseHubPage):
    def __init__(self, theme: HubTheme = THEME_LIGHT, parent=None):
        super().__init__(title=t("file_tray_title"), subtitle=t("file_tray_subtitle"), theme=theme, parent=parent)
        self.bridge = get_service_bridge()
        self.controller = self.bridge.file_tray_controller
        self._build_ui()
        self.controller.view_mode_changed.connect(self._sync_mode_chips)
        self.controller.files_changed.connect(self._sync_clear_state)

    def _build_ui(self):
        # 1. Posição
        card, row = self._card()
        pos_info = self._info("weather_pos_title", "weather_pos_sub", 14)
        row.addLayout(pos_info, stretch=1)
        row.setAlignment(pos_info, Qt.AlignmentFlag.AlignVCenter)
        self.pos_picker = PositionPicker(current_pos="tr", theme=self._theme, parent=card)
        self.pos_picker.position_changed.connect(self.bridge.move_file_tray_to_screen_position)
        row.addWidget(self.pos_picker)
        self.content_layout.addWidget(card)

        # 2. Tamanho
        self.scale_card = ScaleCard(
            "weather_size_title", "weather_size_sub", self._theme, SCALE_PCT_MIN, SCALE_PCT_MAX, self
        )
        self.scale_card.auto_clicked.connect(lambda: self.controller.set_scale(None))
        self.scale_card.live_changed.connect(lambda pct: self.controller.apply_scale_live(pct / 100.0))
        self.scale_card.committed.connect(lambda pct: self.controller.set_scale(pct / 100.0))
        self.content_layout.addWidget(self.scale_card)
        self.controller.skin.scale_applied.connect(lambda _s: self._sync_size())
        self.controller.scale_changed.connect(lambda _s: self._sync_size())
        self._sync_size()

        # 3. Visualização e conteúdo
        card, col = self._card(vertical=True)
        col.setSpacing(ROWS_GAP)

        mode_row = QHBoxLayout()
        mode_info = self._info("file_tray_mode_title", "file_tray_mode_sub")
        mode_row.addLayout(mode_info, stretch=1)
        mode_row.setAlignment(mode_info, Qt.AlignmentFlag.AlignVCenter)
        self.btn_mode_fan = self._chip(t("file_tray_mode_fan"), lambda: self.controller.set_view_mode(VIEW_FAN))
        self.btn_mode_hybrid = self._chip(t("file_tray_mode_hybrid"), lambda: self.controller.set_view_mode(VIEW_HYBRID))
        mode_row.addLayout(chip_row(self.btn_mode_fan, self.btn_mode_hybrid))
        col.addLayout(mode_row)
        col.addWidget(self._divider())

        files_row = QHBoxLayout()
        files_info = self._info("file_tray_items_title", "file_tray_items_sub")
        files_row.addLayout(files_info, stretch=1)
        files_row.setAlignment(files_info, Qt.AlignmentFlag.AlignVCenter)
        self.btn_add_files = self._chip(t("file_tray_add_files"), self._on_add_files)
        self.btn_clear_files = self._chip(t("file_tray_clear"), self.controller.clear_files)
        files_row.addLayout(chip_row(self.btn_add_files, self.btn_clear_files))
        col.addLayout(files_row)
        self.content_layout.addWidget(card)

        # 4. Comportamento
        card, col = self._card(vertical=True)
        col.setSpacing(ROWS_GAP)

        self.sw_remember = self._switch_row(
            col,
            "weather_opt_remember_title",
            "weather_opt_remember_sub",
            bool(config_manager.get_file_tray("remember_position", False)),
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
            bool(config_manager.get_file_tray("show_on_startup", False)),
            lambda on: config_manager.set_file_tray("show_on_startup", bool(on)),
        )
        col.addWidget(self._divider())

        show_row = QHBoxLayout()
        show_info = self._info("weather_opt_show_title", "weather_opt_show_sub")
        show_row.addLayout(show_info, stretch=1)
        show_row.setAlignment(show_info, Qt.AlignmentFlag.AlignVCenter)
        self.btn_show = self._chip(t("weather_opt_show_btn"), self._on_show_clicked)
        show_row.addWidget(self.btn_show, alignment=Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(show_row)
        self.content_layout.addWidget(card)

        # 5. Atalho de teclado
        card, row = self._card()
        hk_info = self._info("perf_hotkey_title", "perf_hotkey_sub", 14)
        row.addLayout(hk_info, stretch=1)
        row.setAlignment(hk_info, Qt.AlignmentFlag.AlignVCenter)
        self.hk_picker = ShortcutPicker(
            current_shortcut=config_manager.get_file_tray("hotkey", "Win+Alt+F"),
            default_shortcut="Win+Alt+F",
            theme=self._theme,
            parent=card,
        )
        self.hk_picker.shortcut_changed.connect(self.bridge.set_file_tray_hotkey)
        row.addWidget(self.hk_picker)
        self.content_layout.addWidget(card)

        self.content_layout.addStretch()
        self._sync_mode_chips(self.controller.view_mode())
        self._sync_clear_state()

    def _on_add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, t("file_tray_pick_files_title"))
        if paths:
            self.controller.add_files(paths)

    def _on_show_clicked(self):
        self.bridge.set_file_tray_enabled(True)
        self.controller.skin.raise_()
        self.controller.skin.activateWindow()

    def _sync_mode_chips(self, mode: str = ""):
        cur = mode or self.controller.view_mode()
        for btn, is_on in ((self.btn_mode_fan, cur == VIEW_FAN), (self.btn_mode_hybrid, cur == VIEW_HYBRID)):
            btn.setProperty("active", is_on)
            btn.setStyleSheet(
                f"background-color: {self._theme.chip_on}; color: {self._theme.chip_ink}; border-color: {self._theme.chip_on};"
                if is_on
                else ""
            )

    def _sync_clear_state(self):
        self.btn_clear_files.setEnabled(self.controller.file_count() > 0)

    def _sync_size(self):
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

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_size()
        self._sync_mode_chips(self.controller.view_mode())
        self._sync_clear_state()
        self._sync_desktop(self.controller.skin.is_desktop_mode())
        self._sync_remember(bool(config_manager.get_file_tray("remember_position", False)))

    def set_theme(self, theme: HubTheme):
        super().set_theme(theme)
        for w in (self.scale_card, self.pos_picker, self.hk_picker, self.sw_remember, self.sw_desktop, self.sw_startup):
            if hasattr(w, "set_theme"):
                w.set_theme(theme)
        self._sync_mode_chips()

    def retranslate_ui(self):
        self.set_header(t("file_tray_title"), t("file_tray_subtitle"))
        for lbl, key in self._texts:
            txt = t(key)
            lbl.setText(txt)
            if lbl in self._subs:
                lbl.setVisible(bool(txt))
        self.scale_card.retranslate()
        self.btn_mode_fan.setText(t("file_tray_mode_fan"))
        self.btn_mode_hybrid.setText(t("file_tray_mode_hybrid"))
        self.btn_add_files.setText(t("file_tray_add_files"))
        self.btn_clear_files.setText(t("file_tray_clear"))
        self.btn_show.setText(t("weather_opt_show_btn"))
