"""
FileTrayWidgetController - liga `FileTrayCard` ao `config_manager` (persistência de arquivos, modo,
formato livre, escala, posição e camada de janela).
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from app.core.config_manager import config_manager
from app.core.i18n import i18n
from app.core.widget_animator import AnimatedVisibilityMixin
from app.ui_components.floating_card import (
    MAX_SCALE,
    MIN_SCALE,
    SCREEN_MARGIN,
    is_rect_on_screen,
    place_card_default,
    restore_card_position,
)
from app.widgets.file_tray.file_tray_card import FileTrayCard
from app.widgets.file_tray.tray_archive import cleanup_orphan_archives
from app.widgets.file_tray.tray_state import VIEW_FAN, VIEW_HYBRID


class FileTrayWidgetController(AnimatedVisibilityMixin, QObject):
    status_changed = Signal(bool)
    configure_requested = Signal()
    scale_changed = Signal(float)
    desktop_mode_changed = Signal(bool)
    remember_position_changed = Signal(bool)
    view_mode_changed = Signal(str)
    files_changed = Signal()

    def __init__(self):
        super().__init__()
        saved_mode = str(config_manager.get_file_tray("view_mode", VIEW_FAN) or VIEW_FAN)
        self.skin = FileTrayCard(
            scale=float(config_manager.get_file_tray("scale", 1.0) or 1.0),
            desktop_mode=bool(config_manager.get_file_tray("desktop_mode", False)),
            view_mode=saved_mode,
        )
        self.skin.scale_auto = bool(config_manager.get_file_tray("scale_auto", False))
        if self.skin.scale_auto:
            self.skin.set_scale(self.skin.auto_scale_target())

        # Restaura a lista persistida ao abrir o Aimedget e limpa arquivos gerados órfãos
        saved_files = config_manager.get_file_tray("files", [])
        if isinstance(saved_files, list) and saved_files:
            self.skin.state.add_paths([str(p) for p in saved_files if p], animate=False)
        cleanup_orphan_archives(self.skin.state.serialize_paths())

        self.skin.desktop_mode_changed.connect(self.set_desktop_mode)
        self.skin.remember_position_changed.connect(self.set_remember_position)
        self.skin.close_requested.connect(self.on_skin_closed)
        self.skin.configure_requested.connect(self.configure_requested.emit)
        self.skin.scale_changed.connect(self.set_scale)
        self.skin.view_mode_changed.connect(self._on_skin_view_mode_changed)
        self.skin.files_changed.connect(self._on_skin_files_changed)

        i18n.language_changed.connect(lambda _lang: self.skin.update())

    # --- Persistência de itens & modo ---

    def _on_skin_files_changed(self):
        config_manager.set_file_tray("files", self.skin.state.serialize_paths())
        self.files_changed.emit()

    def _on_skin_view_mode_changed(self, mode: str):
        config_manager.set_file_tray("view_mode", mode)
        self.view_mode_changed.emit(mode)

    def set_view_mode(self, mode: str):
        clean = VIEW_HYBRID if mode == VIEW_HYBRID else VIEW_FAN
        config_manager.set_file_tray("view_mode", clean)
        self.skin.set_view_mode(clean, animate=self.skin.isVisible())
        self.view_mode_changed.emit(clean)

    def view_mode(self) -> str:
        return self.skin.state.view_mode

    def add_files(self, paths: list[str]):
        self.skin.add_paths(paths, animate=self.skin.isVisible())

    def clear_files(self):
        self.skin.clear_files()

    def file_count(self) -> int:
        return len(self.skin.state.items)

    def reset_shape(self):
        self.skin.reset_card_shape()

    # --- Opções comuns ---

    def set_scale(self, scale: float | None):
        auto = scale is None
        config_manager.set_file_tray("scale_auto", auto)
        self.skin.scale_auto = auto
        target = self.skin.auto_scale_target() if auto else max(MIN_SCALE, min(MAX_SCALE, float(scale)))
        self.skin.animate_scale_to(target)
        config_manager.set_file_tray("scale", round(target, 3))
        self.scale_changed.emit(target)

    def apply_scale_live(self, scale: float):
        self.skin.stop_scale_animation()
        self.skin.set_scale(scale)

    def is_scale_auto(self) -> bool:
        return bool(self.skin.scale_auto)

    def set_desktop_mode(self, enabled: bool):
        config_manager.set_file_tray("desktop_mode", bool(enabled))
        self.skin.set_desktop_mode(enabled)
        self.desktop_mode_changed.emit(bool(enabled))

    def set_remember_position(self, enabled: bool):
        enabled = bool(enabled)
        config_manager.set_file_tray("remember_position", enabled)
        if enabled:
            origin = self.skin.card_origin()
            config_manager.set_file_tray("position", [origin.x(), origin.y()])
        self.remember_position_changed.emit(enabled)

    # --- Posição ---

    def restore_or_place(self):
        restore_card_position(
            self.skin,
            bool(config_manager.get_file_tray("remember_position", False)),
            config_manager.get_file_tray("position", None),
            margin=SCREEN_MARGIN,
        )

    def place_default(self):
        place_card_default(self.skin, margin=SCREEN_MARGIN)

    @staticmethod
    def _on_screen(x: int, y: int, w: int, h: int) -> bool:
        return is_rect_on_screen(x, y, w, h)

    # --- Ciclo de vida ---

    def start(self):
        self.show()

    def show(self):
        self.skin.forget_show_desktop()
        if not self.skin.animator.is_animating():
            self.restore_or_place()
        self._animate_show()
        self.status_changed.emit(True)

    def hide(self):
        self.skin.forget_show_desktop()
        self._animate_hide()
        self.status_changed.emit(False)

    def on_skin_closed(self):
        self.hide()
        config_manager.set_file_tray("enabled", False)

    def stop(self):
        self.skin.shutdown_workers()
