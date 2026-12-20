"""
FileTrayCard - Janela flutuante da Bandeja de Arquivos baseada em `FloatingCard`.

- Formato livre (mesmo padrão da skin Mínima do Clima, `280 x 252` inicial, redimensionável para
  barra horizontal, coluna vertical ou compacto com freio de borda e ancoragem).
- Aceita Drag & Drop nativo do Windows (`setAcceptDrops(True)`).
- Arrastar para fora usa `QDrag` (`Qt.CopyAction`) + `DragPhysicsOverlay` ("Órbita em Arco" +
  "Levantar & Mergulhar"), mantendo os arquivos originais e na bandeja até o usuário limpar.
- `Ctrl + Scroll` alterna suavemente entre **Leque Vivo** e **Híbrido** (lista + bandeja superior).
- Menu de contexto com `Selecionar tudo`, `Limpar seleção`, `Alternar modo`, `Limpar bandeja` e
  controles padrão Aimedget.
"""

from __future__ import annotations

import os
import time
from typing import Optional

from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QRect, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QAction, QDrag, QFont, QKeyEvent, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QLineEdit

from app.core import desktop_layer
from app.core.anchor_manager import anchor_bar_items
from app.core.config_manager import config_manager
from app.core.i18n import t
from app.core.refresh_rate import refresh_interval_ms
from app.core.typography import APP_FONT_FAMILY
from app.core.widget_animator import animations_enabled
from app.hub.theme import HubTheme, resolve_theme
from app.ui_components.floating_card import AMBIENT_FRAME_MS, FloatingCard
from app.ui_components.fluent_menu import FluentMusicMenu
from app.ui_components.menu_action_bar import ActionBarItem
from app.widgets.file_tray.card_painter import (
    card_radius_for,
    compute_layout,
    hit_test_archive_format,
    hit_test_fan_card,
    hit_test_list_row,
    hit_test_mode_dot,
    hit_test_mode_rail,
    paint_file_tray_card,
    palette_for,
)
from app.widgets.file_tray.drag_overlay import DragPhysicsOverlay
from app.widgets.file_tray.tray_archive import (
    SUPPORTED_ARCHIVE_FORMATS,
    ArchiveWorker,
    safe_delete_managed_archive,
    suggest_archive_name,
)
from app.widgets.file_tray.tray_state import (
    ARCHIVE_COMPRESSING,
    ARCHIVE_IDLE,
    ARCHIVE_NAMING,
    ARCHIVE_PICK_FORMAT,
    DEFAULT_SHAPE,
    FREE_MAX_SHAPE,
    FREE_MIN_SHAPE,
    VIEW_FAN,
    VIEW_HYBRID,
    FileTrayState,
    TrayItem,
    group_items,
    norm_key,
)

_theme_cache: list = [0.0, None]


def card_theme() -> HubTheme:
    """Resolve o `HubTheme` atual (com cache curto de 0,5 s, mesmo padrão do StorageCard)."""
    now = time.monotonic()
    if _theme_cache[1] is not None and now - _theme_cache[0] < 0.5:
        return _theme_cache[1]
    pref = config_manager.get_hub_theme("system")
    resolved = resolve_theme(pref)
    _theme_cache[0], _theme_cache[1] = now, resolved
    return resolved


def invalidate_card_theme():
    _theme_cache[0] = 0.0
    _theme_cache[1] = None


WHEEL_THRESHOLD = 0.75
MODE_STEP_COOLDOWN_S = 0.22


class FileTrayCard(FloatingCard):
    ANCHOR_KEY = "file_tray"
    GROUP_SECTION = "file_tray_widget"
    SHAPE_KEY = "card_shape"

    files_changed = Signal()
    view_mode_changed = Signal(str)   # 'fan' | 'hybrid'

    def __init__(
        self,
        scale: float = 1.0,
        desktop_mode: bool = False,
        view_mode: str = VIEW_FAN,
    ):
        self.state = FileTrayState(animated=animations_enabled(), view_mode=view_mode)
        self._last_tick: float = 0.0
        self._press_intent: Optional[tuple] = None   # (kind, payload, start_card_pos)
        self._dragging_out: bool = False
        self._active_overlay: Optional[DragPhysicsOverlay] = None
        self._ctrl_wheel_acc: float = 0.0
        self._last_mode_step: float = 0.0
        self._archive_worker: Optional[ArchiveWorker] = None
        self._name_edit: Optional[QLineEdit] = None
        self._name_edit_style_key: Optional[tuple] = None
        self._archive_dest_dir: Optional[str] = None   # override opcional para testes

        w, h = self._initial_free_shape()
        super().__init__(scale=scale, desktop_mode=desktop_mode, card_w=w, card_h=h)
        self.setAcceptDrops(True)

        app = QApplication.instance()
        if app is not None and hasattr(app, "styleHints") and hasattr(app.styleHints(), "colorSchemeChanged"):
            app.styleHints().colorSchemeChanged.connect(self._on_system_color_scheme_changed)

    def _window_flags(self):
        # Qt.WindowType.SubWindow faz o QPA do Windows pular RegisterDragDrop (OleDropTargetInterface = 0),
        # exibindo cursor de proibido ao arrastar do Explorer. `Tool` mantém fora da barra de tarefas/Alt+Tab
        # e registra o OleDropTarget normalmente em ambos os modos (sempre no topo e fixado no desktop).
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if not desktop_layer.IS_WINDOWS and not self._desktop_mode:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        return flags

    def _on_system_color_scheme_changed(self, *_args):
        invalidate_card_theme()
        self._name_edit_style_key = None
        self._sync_name_edit()
        self.update()

    # --- Formato livre (`FloatingCard`) ---

    def _initial_free_shape(self) -> tuple[float, float]:
        saved = self.remembered_free_shape()
        if saved is not None:
            return self.fit_free_shape(*saved)
        return DEFAULT_SHAPE

    def free_shape_active(self) -> bool:
        return True

    def default_free_shape(self) -> tuple[float, float]:
        return DEFAULT_SHAPE

    def fit_free_shape(self, w: float, h: float) -> tuple[float, float]:
        return (
            max(FREE_MIN_SHAPE[0], min(FREE_MAX_SHAPE[0], float(w))),
            max(FREE_MIN_SHAPE[1], min(FREE_MAX_SHAPE[1], float(h))),
        )

    def remembered_free_shape(self) -> Optional[tuple[float, float]]:
        saved = config_manager.get_file_tray(self.SHAPE_KEY, None)
        if isinstance(saved, (list, tuple)) and len(saved) >= 2:
            try:
                return float(saved[0]), float(saved[1])
            except (TypeError, ValueError):
                return None
        return None

    def save_free_shape(self, w: float, h: float):
        config_manager.set_file_tray(self.SHAPE_KEY, [round(float(w), 1), round(float(h), 1)])

    def anchor_card_radius(self) -> float:
        return card_radius_for(self._card_w, self._card_h) * self._render_scale()

    def _on_shape_changed(self):
        self._card_radius = card_radius_for(self._card_w, self._card_h)
        self._sync_name_edit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_name_edit()

    # --- Relógio ---

    def _set_frame_interval(self):
        busy = self._busy(self.now())
        interval = refresh_interval_ms(self) if busy else AMBIENT_FRAME_MS
        if not self._clock.isActive():
            self._clock.start(interval)
        elif self._clock.interval() != interval:
            self._clock.setInterval(interval)

    def _sync_edge_side(self):
        """Posiciona as 2 bolinhas verticais na lateral mais próxima da borda do monitor atual."""
        scr = self.screen() or (QApplication.primaryScreen() if QApplication.instance() else None)
        if scr is None:
            return
        geo = scr.availableGeometry()
        origin = self.card_origin()
        cw, _ch = self.card_size()
        dist_left = max(0, origin.x() - geo.left())
        dist_right = max(0, geo.right() - (origin.x() + cw))
        wanted = "left" if dist_left < dist_right else "right"
        if wanted != self.state.edge_side:
            self.state.edge_side = wanted
            self.update()

    def moveEvent(self, event):
        super().moveEvent(event)
        self._sync_edge_side()

    def _on_before_show(self):
        self.state.animated = animations_enabled()
        self.state.refresh_missing_flags()
        self._sync_edge_side()
        self._last_tick = self.now()

    def _card_is_busy(self, now: float) -> bool:
        dt = max(0.0, min(0.05, now - self._last_tick)) if self._last_tick > 0 else 0.016
        self._last_tick = now
        self.state.step(dt)
        return self.state.busy()

    def _kick_state(self):
        self._last_tick = self.now()
        self.kick()
        self.update()

    # --- Pintura ---

    def paint_card_content(self, p: QPainter, rect: QRectF, now: float):
        s = self._render_scale() or 1.0
        p.save()
        p.translate(rect.topLeft())
        p.scale(s, s)
        paint_file_tray_card(p, QRectF(0.0, 0.0, self._card_w, self._card_h), self.state, theme=card_theme())
        p.restore()
        if self._name_edit is not None and self._name_edit.isVisible():
            self._sync_name_edit()

    # --- Ações de dados & modo ---

    def set_view_mode(self, mode: str, animate: bool = True):
        self.state.animated = animations_enabled()
        if self.state.set_view_mode(mode, animate=animate):
            self._kick_state()
            self.view_mode_changed.emit(self.state.view_mode)

    def toggle_view_mode(self, animate: bool = True):
        nxt = VIEW_HYBRID if self.state.view_mode == VIEW_FAN else VIEW_FAN
        self.set_view_mode(nxt, animate=animate)

    def add_paths(self, paths: list[str], animate: bool = True) -> list[TrayItem]:
        self.state.animated = animations_enabled()
        added = self.state.add_paths(paths, animate=animate)
        if added:
            self._kick_state()
            self.files_changed.emit()
        return added

    def clear_files(self):
        self._cancel_archive_flow()
        removed = list(self.state.items)
        self.state.animated = animations_enabled()
        if self.state.clear(animate=True):
            self._cleanup_removed_generated(removed)
            self._kick_state()
            self.files_changed.emit()

    def _cleanup_removed_generated(self, removed_items: list[TrayItem], exclude_path: Optional[str] = None):
        excl_key = norm_key(exclude_path) if exclude_path else None
        for item in removed_items:
            if not item.is_generated_archive:
                continue
            if excl_key is not None and item.key == excl_key:
                continue
            safe_delete_managed_archive(item.path, archive_dir=self._archive_dest_dir)

    # --- Compressão inline no rodapé (idle -> pick_format -> naming -> compressing) ---

    def _ensure_name_edit(self) -> QLineEdit:
        if self._name_edit is None:
            edit = QLineEdit(self)
            edit.setFrame(False)
            edit.setMaxLength(120)
            edit.setPlaceholderText(t("file_tray_archive_name_placeholder"))
            edit.returnPressed.connect(self._confirm_archive_name)
            edit.installEventFilter(self)
            edit.hide()
            self._name_edit = edit
        return self._name_edit

    def _sync_name_edit(self):
        if self.state.archive_phase != ARCHIVE_NAMING or not self.state.items:
            if self._name_edit is not None and self._name_edit.isVisible():
                self._name_edit.hide()
            return

        edit = self._ensure_name_edit()
        lay = self._layout()
        cr = self.card_rect()
        s = self._render_scale() or 1.0
        nr = lay.naming_input_rect
        target_geo = QRect(
            int(round(cr.x() + nr.x() * s)),
            int(round(cr.y() + nr.y() * s)),
            max(24, int(round(nr.width() * s))),
            max(16, int(round(nr.height() * s))),
        )
        if edit.geometry() != target_geo:
            edit.setGeometry(target_geo)

        pal = palette_for(card_theme())
        px = max(9, int(round(10.8 * s)))
        style_key = (pal.text.name(), pal.mute.name(), pal.accent.name(), pal.ink.name(), px)
        if self._name_edit_style_key != style_key:
            self._name_edit_style_key = style_key
            f = QFont(APP_FONT_FAMILY)
            f.setPixelSize(px)
            f.setWeight(QFont.Weight.Medium)
            edit.setFont(f)
            edit.setStyleSheet(
                f"QLineEdit {{"
                f" background: transparent;"
                f" border: none;"
                f" padding: 0px 2px;"
                f" color: {pal.text.name()};"
                f" selection-background-color: {pal.accent.name()};"
                f" selection-color: {pal.ink.name()};"
                f"}}"
            )
            edit.setPlaceholderText(t("file_tray_archive_name_placeholder"))

        if not edit.isVisible():
            edit.show()
            edit.raise_()

    def eventFilter(self, obj, event):
        if obj is self._name_edit and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self._cancel_archive_flow()
                return True
        return super().eventFilter(obj, event)

    def begin_archive_pick(self):
        self.state.animated = animations_enabled()
        if self.state.begin_archive_pick():
            self._sync_name_edit()
            self._kick_state()

    def select_archive_format(self, fmt: str):
        self.state.animated = animations_enabled()
        if not self.state.select_archive_format(fmt):
            return
        targets = self.state.active_drag_items()
        default_name = suggest_archive_name(
            [it.path for it in targets],
            default_prefix=t("file_tray_archive_default_prefix"),
        )
        edit = self._ensure_name_edit()
        edit.setText(default_name)
        self._sync_name_edit()
        if self.isVisible():
            self.activateWindow()
        edit.setFocus(Qt.FocusReason.MouseFocusReason)
        edit.selectAll()
        self._kick_state()

    def _confirm_archive_name(self):
        if self.state.archive_phase != ARCHIVE_NAMING:
            return
        raw_name = self._name_edit.text() if self._name_edit is not None else ""
        if self._name_edit is not None:
            self._name_edit.hide()
        self._start_compression(raw_name, self.state.archive_format)

    def _start_compression(self, archive_name: str, fmt: str):
        targets = self.state.active_drag_items()
        valid = [it for it in targets if not it.missing and os.path.exists(it.path)]
        if not valid:
            self.state.refresh_missing_flags()
            self.state.set_archive_error(t("file_tray_compress_no_files"))
            self._kick_state()
            return

        self.state.animated = animations_enabled()
        self.state.begin_archive_compressing()
        self._sync_name_edit()
        self._kick_state()

        worker = ArchiveWorker(
            paths=[it.path for it in valid],
            source_keys=[it.key for it in valid],
            archive_name=archive_name,
            fmt=fmt,
            dest_dir=self._archive_dest_dir,
            parent=self,
        )
        worker.progress_changed.connect(self._on_archive_progress)
        worker.succeeded.connect(self._on_archive_succeeded)
        worker.failed.connect(self._on_archive_failed)
        worker.cancelled.connect(self._on_archive_cancelled)
        worker.finished.connect(lambda w=worker: self._on_archive_worker_finished(w))
        self._archive_worker = worker
        worker.start()

    def _on_archive_progress(self, frac: float):
        if self.state.archive_phase != ARCHIVE_COMPRESSING:
            return
        self.state.set_archive_progress(frac)
        self._kick_state()

    def _on_archive_succeeded(self, output_path: str, source_keys: list[str]):
        remove_set = set(source_keys)
        removed_items = [it for it in self.state.items if it.key in remove_set]
        self.state.animated = animations_enabled()
        self.state.replace_items_with_archive(source_keys, output_path, animate=True)
        self.state.finish_archive_flow()
        self._cleanup_removed_generated(removed_items, exclude_path=output_path)
        self._sync_name_edit()
        self._kick_state()
        self.files_changed.emit()

    def _on_archive_failed(self, _error_msg: str):
        self.state.animated = animations_enabled()
        self.state.set_archive_error(t("file_tray_compress_failed"))
        self._sync_name_edit()
        self._kick_state()

    def _on_archive_cancelled(self):
        self.state.animated = animations_enabled()
        self.state.finish_archive_flow()
        self._sync_name_edit()
        self._kick_state()

    def _on_archive_worker_finished(self, worker: ArchiveWorker):
        if self._archive_worker is worker:
            self._archive_worker = None
        worker.deleteLater()

    def _cancel_archive_flow(self):
        if self._archive_worker is not None and self._archive_worker.isRunning():
            self._archive_worker.request_cancel()
        if self._name_edit is not None:
            self._name_edit.hide()
        self.state.animated = animations_enabled()
        self.state.finish_archive_flow()
        self._kick_state()

    def shutdown_workers(self):
        if self._archive_worker is not None and self._archive_worker.isRunning():
            self._archive_worker.request_cancel()
            self._archive_worker.wait(1500)

    def closeEvent(self, event):
        self.shutdown_workers()
        super().closeEvent(event)

    def select_all(self):
        self.state.select_all()
        self.update()

    def clear_selection(self):
        self.state.clear_selection()
        self.update()

    # --- Drag & Drop (entrada) ---

    def _extract_local_paths(self, mime: QMimeData) -> list[str]:
        if mime is None or not mime.hasUrls():
            return []
        paths: list[str] = []
        for url in mime.urls():
            if url.isLocalFile():
                local = url.toLocalFile()
                if local:
                    paths.append(local)
        return paths

    def dragEnterEvent(self, event):
        if self._dragging_out:
            event.ignore()
            return
        if self._extract_local_paths(event.mimeData()):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self.state.animated = animations_enabled()
            self.state.set_drop_active(True)
            self._kick_state()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if self._dragging_out:
            event.ignore()
            return
        if self._extract_local_paths(event.mimeData()):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.state.set_drop_active(False)
        self._kick_state()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self.state.set_drop_active(False)
        if self._dragging_out:
            event.ignore()
            self._kick_state()
            return
        paths = self._extract_local_paths(event.mimeData())
        if paths:
            self.add_paths(paths, animate=True)
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()
        self._kick_state()

    # --- Drag & Drop (saída com Órbita em Arco + Levantar & Mergulhar) ---

    def _start_file_drag(self, items: list[TrayItem]):
        valid = [it for it in items if not it.missing and os.path.exists(it.path)]
        if not valid:
            self.state.refresh_missing_flags()
            self.update()
            return

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(it.path) for it in valid])

        drag = QDrag(self)
        drag.setMimeData(mime)
        blank = QPixmap(1, 1)
        blank.fill(Qt.GlobalColor.transparent)
        drag.setPixmap(blank)
        drag.setHotSpot(QPoint(0, 0))

        groups = group_items(valid, max_cards=4)
        center_global = QPointF(self.mapToGlobal(self.card_rect().center().toPoint()))
        overlay = DragPhysicsOverlay(groups=groups, origin_global=center_global, theme=card_theme())
        self._active_overlay = overlay
        self._dragging_out = True
        try:
            overlay.start()
            result = drag.exec(Qt.DropAction.CopyAction, Qt.DropAction.CopyAction)
            overlay.finish(dropped=(result != Qt.DropAction.IgnoreAction))
        finally:
            self._dragging_out = False
            self._press_intent = None
            self._active_overlay = None

    # --- Mouse, Hover e Ctrl+Scroll ---

    def _layout(self):
        return compute_layout(self._card_w, self._card_h, self.state)

    def _on_hover_changed(self, hovered: bool):
        self.state.animated = animations_enabled()
        self.state.set_hovered(hovered)
        self._kick_state()

    def _on_card_hover(self, card_pos: QPointF, grip: bool) -> bool:
        if grip or not self.state.items:
            self._clear_hover()
            return False

        lay = self._layout()
        prev = (
            self.state.hovered_card,
            self.state.hovered_row,
            self.state.hovered_row_remove,
            self.state.hovered_batch,
            self.state.hovered_clear,
            self.state.hovered_dot,
            self.state.hovered_mode_rail,
            self.state.hovered_zip_btn,
            self.state.hovered_fmt_idx,
            self.state.hovered_archive_confirm,
            self.state.hovered_archive_cancel,
        )

        new_card = -1
        new_row = -1
        new_row_rm = -1
        new_batch = False
        new_clear = lay.clear_btn_rect.contains(card_pos) and not (lay.band == "horizontal" and self.state.is_archive_active())
        new_dot = -1 if new_clear else hit_test_mode_dot(lay, card_pos)
        new_rail = (not new_clear) and hit_test_mode_rail(lay, card_pos)
        new_zip = False
        new_fmt = -1
        new_conf = False
        new_cancel = False

        phase = self.state.archive_phase
        in_archive_footer = self.state.is_archive_active() and lay.footer_rect.contains(card_pos)

        if in_archive_footer:
            if lay.archive_cancel_rect.contains(card_pos):
                new_cancel = True
            elif phase == ARCHIVE_PICK_FORMAT:
                new_fmt = hit_test_archive_format(lay, card_pos)
            elif phase == ARCHIVE_NAMING and lay.archive_confirm_rect.contains(card_pos):
                new_conf = True
        elif not new_clear and new_dot < 0:
            if self.state.view_mode == VIEW_FAN:
                if not self.state.is_archive_active() and lay.zip_btn_rect.contains(card_pos):
                    new_zip = True
                elif not self.state.is_archive_active() and lay.batch_btn_rect.contains(card_pos):
                    new_batch = True
                elif not (lay.band == "horizontal" and self.state.is_archive_active()):
                    new_card = hit_test_fan_card(lay, card_pos)
            else:
                if lay.band != "horizontal" and lay.hybrid_zip_btn_rect.contains(card_pos):
                    new_zip = True
                elif lay.band == "horizontal" and not self.state.is_archive_active() and lay.zip_btn_rect.contains(card_pos):
                    new_zip = True
                elif lay.drag_tray_rect.contains(card_pos) or (lay.band == "horizontal" and not self.state.is_archive_active() and lay.batch_btn_rect.contains(card_pos)):
                    new_batch = True
                else:
                    row_idx, is_rm = hit_test_list_row(lay, card_pos)
                    new_row = row_idx
                    new_row_rm = row_idx if is_rm else -1

        self.state.animated = animations_enabled()
        self.state.set_hovered_card(new_card)
        self.state.set_hovered_batch(new_batch)
        self.state.hovered_row = new_row
        self.state.hovered_row_remove = new_row_rm
        self.state.hovered_clear = new_clear
        self.state.hovered_dot = new_dot
        self.state.hovered_mode_rail = new_rail
        self.state.hovered_zip_btn = new_zip
        self.state.hovered_fmt_idx = new_fmt
        self.state.hovered_archive_confirm = new_conf
        self.state.hovered_archive_cancel = new_cancel

        cur = (new_card, new_row, new_row_rm, new_batch, new_clear, new_dot, new_rail, new_zip, new_fmt, new_conf, new_cancel)
        if cur != prev:
            self._kick_state()

        return any((
            new_card >= 0,
            new_row >= 0,
            new_batch,
            new_clear,
            new_dot >= 0,
            new_zip,
            new_fmt >= 0,
            new_conf,
            new_cancel,
        ))

    def _on_card_leave(self):
        self._clear_hover()

    def _clear_hover(self):
        had = any((
            self.state.hovered_card >= 0,
            self.state.hovered_row >= 0,
            self.state.hovered_row_remove >= 0,
            self.state.hovered_batch,
            self.state.hovered_clear,
            self.state.hovered_dot >= 0,
            self.state.hovered_mode_rail,
            self.state.hovered_zip_btn,
            self.state.hovered_fmt_idx >= 0,
            self.state.hovered_archive_confirm,
            self.state.hovered_archive_cancel,
        ))
        self.state.animated = animations_enabled()
        self.state.set_hovered_card(-1)
        self.state.set_hovered_batch(False)
        self.state.hovered_row = -1
        self.state.hovered_row_remove = -1
        self.state.hovered_clear = False
        self.state.hovered_dot = -1
        self.state.hovered_mode_rail = False
        self.state.hovered_zip_btn = False
        self.state.hovered_fmt_idx = -1
        self.state.hovered_archive_confirm = False
        self.state.hovered_archive_cancel = False
        if had:
            self._kick_state()

    def _on_card_press(self, card_pos: QPointF) -> bool:
        self._press_intent = None
        if not self.state.items:
            return False   # cartão vazio: arrastar em qualquer lugar move o widget

        lay = self._layout()

        # Controles do rodapé de compressão têm prioridade enquanto ativos
        if self.state.is_archive_active() and lay.footer_rect.contains(card_pos):
            if lay.archive_cancel_rect.contains(card_pos):
                self._press_intent = ("archive_cancel", None, card_pos)
                return True
            if self.state.archive_phase == ARCHIVE_PICK_FORMAT:
                fmt_idx = hit_test_archive_format(lay, card_pos)
                if fmt_idx >= 0:
                    self._press_intent = ("archive_fmt", fmt_idx, card_pos)
                return True
            if self.state.archive_phase == ARCHIVE_NAMING:
                if lay.archive_confirm_rect.contains(card_pos):
                    self._press_intent = ("archive_confirm", None, card_pos)
                elif self._name_edit is not None:
                    self._name_edit.setFocus(Qt.FocusReason.MouseFocusReason)
                return True
            return True

        if not (lay.band == "horizontal" and self.state.is_archive_active()) and lay.clear_btn_rect.contains(card_pos):
            self._press_intent = ("clear", None, card_pos)
            return True
        if self.state.view_mode == VIEW_HYBRID and lay.band != "horizontal" and lay.hybrid_zip_btn_rect.contains(card_pos):
            self._press_intent = ("zip_btn", None, card_pos)
            return True
        dot_idx = hit_test_mode_dot(lay, card_pos)
        if dot_idx >= 0:
            self._press_intent = ("dot", dot_idx, card_pos)
            return True

        # Área superior livre (fora dos botões) move o widget normalmente via FloatingCard!
        if lay.band != "horizontal" and lay.header_rect.contains(card_pos):
            return False
        if lay.band == "horizontal" and lay.header_rect.contains(card_pos):
            return False

        if self.state.view_mode == VIEW_FAN:
            if not self.state.is_archive_active():
                if lay.zip_btn_rect.contains(card_pos):
                    self._press_intent = ("zip_btn", None, card_pos)
                    return True
                if lay.batch_btn_rect.contains(card_pos):
                    self._press_intent = ("batch", None, card_pos)
                    return True
            idx = hit_test_fan_card(lay, card_pos)
            if idx >= 0:
                self._press_intent = ("fan_card", lay.fan_cards[idx].group, card_pos)
                return True
            return False

        # Modo Híbrido
        if lay.band == "horizontal" and not self.state.is_archive_active() and lay.zip_btn_rect.contains(card_pos):
            self._press_intent = ("zip_btn", None, card_pos)
            return True
        if lay.drag_tray_rect.contains(card_pos) or (lay.band == "horizontal" and not self.state.is_archive_active() and lay.batch_btn_rect.contains(card_pos)):
            self._press_intent = ("batch", None, card_pos)
            return True
        row_idx, is_rm = hit_test_list_row(lay, card_pos)
        if row_idx >= 0:
            if is_rm:
                self._press_intent = ("row_remove", row_idx, card_pos)
            else:
                self._press_intent = ("row", row_idx, card_pos)
            return True
        return False

    def _on_card_move(self, card_pos: QPointF) -> bool:
        if self._press_intent is None:
            return False
        kind, payload, start_pos = self._press_intent
        if kind not in ("batch", "fan_card", "row"):
            return True

        dist = (card_pos - start_pos).manhattanLength() * self._render_scale()
        if dist < max(6.0, float(QApplication.startDragDistance())):
            return True

        if kind == "batch":
            items = self.state.active_drag_items()
        elif kind == "fan_card":
            # Se o grupo está selecionado junto com outros, puxa a seleção inteira; senão só o grupo
            if self.state.selected_keys and self.state.is_group_selected(payload):
                items = self.state.active_drag_items()
            else:
                items = list(payload.items)
        else:
            item = self.state.items[payload] if 0 <= payload < len(self.state.items) else None
            if item is None:
                self._press_intent = None
                return True
            if self.state.is_selected(item) and len(self.state.selected_keys) > 1:
                items = self.state.active_drag_items()
            else:
                items = [item]

        self._press_intent = None
        self._start_file_drag(items)
        return True

    def _on_card_release(self, card_pos: QPointF) -> bool:
        if self._press_intent is None:
            return False
        kind, payload, _start = self._press_intent
        self._press_intent = None

        lay = self._layout()
        if kind == "archive_cancel" and lay.archive_cancel_rect.contains(card_pos):
            self._cancel_archive_flow()
            return True
        if kind == "archive_fmt" and hit_test_archive_format(lay, card_pos) == payload:
            if 0 <= payload < len(SUPPORTED_ARCHIVE_FORMATS):
                self.select_archive_format(SUPPORTED_ARCHIVE_FORMATS[payload])
            return True
        if kind == "archive_confirm" and lay.archive_confirm_rect.contains(card_pos):
            self._confirm_archive_name()
            return True
        if kind == "zip_btn":
            hit_zip = lay.zip_btn_rect.contains(card_pos) or (
                self.state.view_mode == VIEW_HYBRID and lay.band != "horizontal" and lay.hybrid_zip_btn_rect.contains(card_pos)
            )
            if hit_zip:
                if self.state.is_archive_active() and self.state.archive_phase != ARCHIVE_COMPRESSING:
                    self._cancel_archive_flow()
                else:
                    self.begin_archive_pick()
            return True
        if kind == "clear" and lay.clear_btn_rect.contains(card_pos):
            self.clear_files()
            return True
        if kind == "dot" and hit_test_mode_dot(lay, card_pos) == payload:
            self.set_view_mode(VIEW_FAN if payload == 0 else VIEW_HYBRID, animate=True)
            return True
        if kind == "fan_card":
            self.state.toggle_group_select(payload)
            self.update()
            return True
        if kind == "row_remove":
            removed = [self.state.items[payload]] if 0 <= payload < len(self.state.items) else []
            if self.state.remove_at(payload):
                self._cleanup_removed_generated(removed)
                if not self.state.items:
                    self._cancel_archive_flow()
                self._kick_state()
                self.files_changed.emit()
            return True
        if kind == "row":
            if 0 <= payload < len(self.state.items):
                self.state.toggle_select(self.state.items[payload])
                self.update()
            return True
        return True

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta == 0:
            return super().wheelEvent(event)

        now = time.monotonic()
        lay = self._layout()
        card_pos = self._to_card(event.position())
        on_mode_rail = bool(self.state.items) and hit_test_mode_rail(lay, card_pos)

        # Ctrl + Scroll OU Hover + Scroll na faixa lateral das bolinhas: alterna Leque <-> Híbrido
        if (event.modifiers() & Qt.KeyboardModifier.ControlModifier) or on_mode_rail:
            self._ctrl_wheel_acc += delta / 120.0
            if abs(self._ctrl_wheel_acc) < WHEEL_THRESHOLD:
                event.accept()
                return
            self._ctrl_wheel_acc = 0.0
            if now - self._last_mode_step >= MODE_STEP_COOLDOWN_S:
                self._last_mode_step = now
                self.toggle_view_mode(animate=True)
            event.accept()
            return

        # Scroll normal no modo Híbrido: rolagem suave parada nos limites (0 .. max_scroll)
        if self.state.view_mode == VIEW_HYBRID and self.state.items:
            self.state.animated = animations_enabled()
            self.state.max_scroll = lay.max_scroll
            if self.state.scroll_by(-delta * 0.35):
                self._kick_state()
            event.accept()
            return

        super().wheelEvent(event)

    def keyPressEvent(self, event: QKeyEvent):
        mods = event.modifiers()
        key = event.key()
        if key == Qt.Key.Key_Escape and self.state.is_archive_active():
            self._cancel_archive_flow()
            event.accept()
            return
        if (mods & Qt.KeyboardModifier.ControlModifier) and key == Qt.Key.Key_A:
            self.select_all()
            event.accept()
            return
        if key == Qt.Key.Key_Escape and self.state.selected_keys:
            self.clear_selection()
            event.accept()
            return
        if key == Qt.Key.Key_Delete and self.state.selected_keys:
            removed = self.state.selected_items()
            if self.state.remove_selected() > 0:
                self._cleanup_removed_generated(removed)
                if not self.state.items:
                    self._cancel_archive_flow()
                self._kick_state()
                self.files_changed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def _on_drag_finished(self, origin: QPoint):
        if config_manager.get_file_tray("remember_position", False):
            config_manager.set_file_tray("position", [origin.x(), origin.y()])

    # --- Menu de contexto ---

    def _build_context_menu(self) -> FluentMusicMenu:
        theme = resolve_theme(config_manager.get_hub_theme("system"))
        menu = FluentMusicMenu(parent=self, theme=theme)

        remember = bool(config_manager.get_file_tray("remember_position", False))
        bar: list[ActionBarItem] = [
            ActionBarItem(
                key="pin",
                icon="pin",
                tooltip=t("timer_menu_remember"),
                toggle=True,
                checked=remember,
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
        menu.add_action_bar(bar)

        if self.state.items:
            if self.state.archive_phase != ARCHIVE_COMPRESSING:
                comp_lbl = (
                    t("file_tray_menu_compress_selected")
                    if self.state.selected_keys
                    else t("file_tray_menu_compress")
                )
                act_comp = QAction(comp_lbl, self)
                act_comp.triggered.connect(lambda _c=False: self.begin_archive_pick())
                menu.addAction(act_comp)
            if not self.state.all_selected():
                act_all = QAction(t("file_tray_menu_select_all"), self)
                act_all.triggered.connect(self.select_all)
                menu.addAction(act_all)
            if self.state.selected_keys:
                act_none = QAction(t("file_tray_menu_clear_sel"), self)
                act_none.triggered.connect(self.clear_selection)
                menu.addAction(act_none)

            act_clear = QAction(t("file_tray_menu_clear_all"), self)
            act_clear.triggered.connect(self.clear_files)
            menu.addAction(act_clear)
            menu.addSeparator()

        if self.has_custom_shape():
            act_reset = QAction(t("menu_reset_size"), self)
            act_reset.triggered.connect(self.reset_card_shape)
            menu.addAction(act_reset)
        act_configure = QAction(t("menu_configure_widget"), self)
        act_configure.triggered.connect(self.configure_requested.emit)
        menu.addAction(act_configure)
        act_close = QAction(t("menu_close_widget"), self)
        act_close.triggered.connect(self.close_requested.emit)
        menu.addAction(act_close)
        return menu

    def contextMenuEvent(self, event):
        menu = self._build_context_menu()
        menu.exec(event.globalPos())
