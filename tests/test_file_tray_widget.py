"""Testes do File Tray Widget (Bandeja de Arquivos): estado, pintura, física sem overshoot e Ctrl+Scroll."""

import os
import tempfile
import unittest

from PySide6.QtCore import QMimeData, QPoint, QPointF, QRectF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QImage, QPainter, QWheelEvent
from PySide6.QtWidgets import QApplication
import pytest

_APP = QApplication.instance() or QApplication([])

from app.hub.theme import THEME_DARK, THEME_LIGHT, THEME_TRUE_DARK
from app.widgets.file_tray.card_painter import (
    DOC_ASPECT,
    _clear_body_transform,
    badge_rect_for_card,
    compute_layout,
    hit_test_mode_dot,
    layout_band,
    paint_file_tray_card,
)
from app.widgets.file_tray.drag_overlay import DragPhysicsEngine
from app.widgets.file_tray.file_tray_card import FileTrayCard
from app.widgets.file_tray.tray_state import (
    DEFAULT_SHAPE,
    VIEW_FAN,
    VIEW_HYBRID,
    FileTrayState,
    TrayItem,
    group_items,
)


def _sample_items() -> list[TrayItem]:
    mb = 1024 * 1024
    return [
        TrayItem("C:\\demo\\a.fig", "a.fig", "FIG", int(2.0 * mb)),
        TrayItem("C:\\demo\\b.fig", "b.fig", "FIG", int(1.5 * mb)),
        TrayItem("C:\\demo\\c.png", "c.png", "PNG", int(3.0 * mb)),
        TrayItem("C:\\demo\\d.png", "d.png", "PNG", int(1.2 * mb)),
        TrayItem("C:\\demo\\e.pdf", "e.pdf", "PDF", int(2.4 * mb)),
        TrayItem("C:\\demo\\f.pdf", "f.pdf", "PDF", int(1.6 * mb)),
        TrayItem("C:\\demo\\g.pdf", "g.pdf", "PDF", int(1.0 * mb)),
        TrayItem("C:\\demo\\h.mp4", "h.mp4", "MP4", int(2.5 * mb)),
    ]


class TestFileTrayStateAndGrouping(unittest.TestCase):
    def test_group_by_extension_and_overflow(self):
        items = _sample_items()
        groups = group_items(items, max_cards=4)
        self.assertEqual([(g.ext, g.count) for g in groups], [("FIG", 2), ("PNG", 2), ("PDF", 3), ("MP4", 1)])

        extra = items + [
            TrayItem("C:\\demo\\i.xlsx", "i.xlsx", "XLS", 500_000),
            TrayItem("C:\\demo\\j.zip", "j.zip", "ZIP", 700_000),
        ]
        over = group_items(extra, max_cards=4)
        self.assertEqual(len(over), 4)
        self.assertTrue(over[-1].is_overflow)
        self.assertEqual(over[-1].ext, "+3")   # MP4 + XLS + ZIP
        self.assertEqual(over[-1].count, 3)

    def test_deduplication_selection_and_active_drag_fallback(self):
        st = FileTrayState(animated=False)
        items = _sample_items()
        added1 = st.add_items(items, animate=False)
        added2 = st.add_items(items[:2], animate=False)
        self.assertEqual(len(added1), 8)
        self.assertEqual(len(added2), 0)

        # Sem seleção => arrastar lote leva todos os itens
        self.assertEqual(len(st.active_drag_items()), 8)

        # Com seleção => arrastar lote leva só os selecionados
        st.toggle_select(items[0])
        st.toggle_select(items[4])
        self.assertEqual(len(st.active_drag_items()), 2)

        st.select_all()
        self.assertTrue(st.all_selected())
        st.clear_selection()
        self.assertEqual(len(st.selected_keys), 0)

    def test_mode_switch_animates_smoothly_and_instant_when_disabled(self):
        st = FileTrayState(animated=True, view_mode=VIEW_FAN)
        self.assertTrue(st.set_view_mode(VIEW_HYBRID, animate=True))
        self.assertTrue(st.busy())

        st.step(0.08)
        mid = st.mode_blend.x
        self.assertGreater(mid, 0.05)
        self.assertLess(mid, 0.99)

        # Sem overshoot durante o assentamento até 1.0
        for _ in range(60):
            st.step(0.016)
            self.assertLessEqual(st.mode_blend.x, 1.002)
        self.assertFalse(st.busy())
        self.assertAlmostEqual(st.mode_blend.x, 1.0, places=3)

        # Com animações desligadas: troca na hora
        st_off = FileTrayState(animated=False, view_mode=VIEW_FAN)
        st_off.set_view_mode(VIEW_HYBRID, animate=True)
        self.assertFalse(st_off.busy())
        self.assertEqual(st_off.mode_blend.x, 1.0)

    def test_clear_choreography_lifts_then_drops_and_instant_when_disabled(self):
        st = FileTrayState(animated=True, view_mode=VIEW_FAN)
        st.add_items(_sample_items(), animate=False)
        self.assertTrue(st.clear(animate=True))
        self.assertEqual(len(st.items), 0)
        self.assertTrue(st.is_clearing())
        self.assertEqual(len(st.clear_snapshot), 8)

        # Antecipação (cresce/sobe) antes de descer em fade (estilo KeyLock)
        dy_up, sc_up, op_up = _clear_body_transform(0.16)
        self.assertLess(dy_up, -2.0)
        self.assertGreater(sc_up, 1.01)
        self.assertEqual(op_up, 1.0)

        dy_down, sc_down, op_down = _clear_body_transform(0.60)
        self.assertGreater(dy_down, 0.0)
        self.assertLess(op_down, 0.8)
        self.assertLess(sc_down, sc_up)

        # Pintura ao longo da animação em OLED sem erros (0.36 s em passos de 40 ms)
        for _ in range(10):
            st.step(0.04)
            img = QImage(280, 252, QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(0)
            p = QPainter(img)
            paint_file_tray_card(p, QRectF(0, 0, 280, 252), st, theme=THEME_TRUE_DARK)
            p.end()

        self.assertFalse(st.is_clearing())
        self.assertEqual(len(st.clear_snapshot), 0)

        # Sem animações: limpa instantaneamente
        st_off = FileTrayState(animated=False, view_mode=VIEW_FAN)
        st_off.add_items(_sample_items(), animate=False)
        st_off.clear(animate=True)
        self.assertFalse(st_off.is_clearing())

    def test_per_card_hover_spring_and_infinite_list_scroll_wrap(self):
        st = FileTrayState(animated=True, view_mode=VIEW_FAN)
        st.add_items(_sample_items(), animate=False)

        # Hover suave por card (crescimento sem corte e sem overshoot)
        st.set_hovered_card(2)
        self.assertTrue(st.busy())
        st.step(0.05)
        self.assertGreater(st.card_hover[2].x, 0.05)
        self.assertLess(st.card_hover[2].x, 0.99)
        for _ in range(50):
            st.step(0.016)
            self.assertLessEqual(st.card_hover[2].x, 1.003)
        self.assertAlmostEqual(st.card_hover[2].x, 1.0, places=2)

        # Scroll infinito na lista do Híbrido
        st.max_scroll = 120.0
        st.scroll.snap(120.0)
        self.assertTrue(st.scroll_by(40.0, allow_wrap=True))
        self.assertEqual(st.scroll.target, 0.0)

        st.scroll.snap(0.0)
        self.assertTrue(st.scroll_by(-40.0, allow_wrap=True))
        self.assertEqual(st.scroll.target, 120.0)


class TestFileTrayLayoutAndBadges(unittest.TestCase):
    def test_responsive_bands_and_paint_all_themes(self):
        self.assertEqual(layout_band(280, 252), "square")
        self.assertEqual(layout_band(460, 88), "horizontal")
        self.assertEqual(layout_band(150, 360), "vertical")
        self.assertEqual(layout_band(176, 176), "compact")

        st = FileTrayState(animated=False, view_mode=VIEW_HYBRID)
        st.add_items(_sample_items(), animate=False)

        for theme in (THEME_LIGHT, THEME_DARK, THEME_TRUE_DARK):
            for mode in (VIEW_FAN, VIEW_HYBRID):
                st.set_view_mode(mode, animate=False)
                for w, h in ((280, 252), (460, 88), (150, 360), (176, 176)):
                    img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
                    img.fill(0)
                    p = QPainter(img)
                    paint_file_tray_card(p, QRectF(0, 0, w, h), st, theme=theme)
                    p.end()

    def test_top_left_count_badge_is_never_covered_by_next_fan_card(self):
        st = FileTrayState(animated=False, view_mode=VIEW_FAN)
        st.add_items(_sample_items(), animate=False)
        lay = compute_layout(280.0, 252.0, st)
        self.assertEqual(len(lay.fan_cards), 4)

        for i in range(len(lay.fan_cards) - 1):
            cur = lay.fan_cards[i]
            nxt = lay.fan_cards[i + 1]
            badge = badge_rect_for_card(cur.cx, cur.cy, cur.w, cur.h, cur.angle_deg)
            nxt_left = nxt.cx - nxt.w * 0.5
            # O badge do canto superior esquerdo do card `i` fica totalmente à esquerda do card `i+1`!
            self.assertLess(badge.right(), nxt_left + 1.0)

    def test_hybrid_peeking_cards_keep_orbit_aspect_and_stay_inside_tray_horizontally(self):
        st = FileTrayState(animated=False, view_mode=VIEW_HYBRID)
        st.add_items(_sample_items(), animate=False)
        lay = compute_layout(280.0, 252.0, st)
        self.assertEqual(len(lay.tray_cards), 4)

        tray = lay.drag_tray_rect
        for slot in lay.tray_cards:
            # Proporção exata dos mini-cards em órbita
            self.assertAlmostEqual(slot.h / slot.w, DOC_ASPECT, places=2)
            # Nunca cortados na esquerda ou na direita da bandeja!
            self.assertGreaterEqual(slot.cx - slot.w * 0.5, tray.left() + 1.0)
            self.assertLessEqual(slot.cx + slot.w * 0.5, tray.right() - 1.0)
            # Aparecem "pela metade" na borda inferior da bandeja (base passa da linha inferior)
            self.assertGreater(slot.cy + slot.h * 0.5, tray.bottom())


class TestDragPhysicsEngine(unittest.TestCase):
    def test_drag_left_tilts_right_and_brakes_with_zero_overshoot(self):
        groups = group_items(_sample_items(), max_cards=4)
        eng = DragPhysicsEngine(groups, cursor_x=400.0, cursor_y=300.0, animated=True)

        # Completa pick-up (280 ms)
        for _ in range(25):
            eng.step(0.016)
        self.assertEqual(eng.phase, "drag")

        # Arrasta rápido para a esquerda (-x) => tilt deve ficar POSITIVO (inclinado para a direita!)
        x = 400.0
        peak_tilt = 0.0
        for _ in range(15):
            x -= 18.0
            eng.set_cursor(x, 300.0)
            eng.step(0.016)
            peak_tilt = max(peak_tilt, eng.tilt.x)
        self.assertGreater(peak_tilt, 5.0)

        # Frenagem brusca: cursor para em x e tilt volta a 0 SEM OVERSHOOT (nunca cruza abaixo de -0.05°)
        min_tilt_during_brake = 999.0
        for _ in range(80):
            eng.set_cursor(x, 300.0)
            eng.step(0.016)
            min_tilt_during_brake = min(min_tilt_during_brake, eng.tilt.x)
        self.assertGreaterEqual(min_tilt_during_brake, -0.05)
        self.assertAlmostEqual(eng.tilt.x, 0.0, delta=0.15)

    def test_pickup_drop_and_cancel_lifecycle(self):
        groups = group_items(_sample_items(), max_cards=4)
        eng = DragPhysicsEngine(groups, cursor_x=100.0, cursor_y=100.0, animated=True)
        self.assertEqual(eng.phase, "pickup")
        eng.finish(dropped=True)
        self.assertEqual(eng.phase, "drop")
        self.assertIsNotNone(eng.ripple_progress())
        for _ in range(30):
            eng.step(0.016)
        self.assertTrue(eng.done())

        # Sem animações: finaliza na hora
        eng_off = DragPhysicsEngine(groups, cursor_x=100.0, cursor_y=100.0, animated=False)
        self.assertEqual(eng_off.phase, "drag")
        eng_off.finish(dropped=False)
        self.assertTrue(eng_off.done())


class TestFileTrayCardWidget(unittest.TestCase):
    def test_ctrl_scroll_switches_mode_and_free_resize_works(self):
        card = FileTrayCard(scale=1.0, desktop_mode=False, view_mode=VIEW_FAN)
        self.addCleanup(card.deleteLater)
        self.assertTrue(card.free_shape_active())
        self.assertEqual(card.default_free_shape(), DEFAULT_SHAPE)

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tf.write(b"aimedget-test")
            path = tf.name
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))

        card.add_paths([path], animate=False)
        self.assertEqual(len(card.state.items), 1)
        self.assertFalse(card.state.items[0].missing)

        # Ctrl + Scroll para baixo -> Híbrido; Ctrl + Scroll para baixo de novo -> volta pro Leque (infinito!)
        ev_down = QWheelEvent(
            QPointF(100, 100),
            QPointF(100, 100),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        card.wheelEvent(ev_down)
        self.assertEqual(card.state.view_mode, VIEW_HYBRID)

        # Simula pausa entre passos e rola para baixo novamente: dá a volta pro Leque!
        card._last_mode_step = 0.0
        card.wheelEvent(ev_down)
        self.assertEqual(card.state.view_mode, VIEW_FAN)

        # Bolinhas verticais na borda: clicar na bolinha 1 vai para Híbrido e na 0 volta para Leque
        lay = card._layout()
        dot1_center = lay.mode_dot_rects[1].center()
        self.assertEqual(hit_test_mode_dot(lay, dot1_center), 1)
        self.assertTrue(card._on_card_press(dot1_center))
        self.assertTrue(card._on_card_release(dot1_center))
        self.assertEqual(card.state.view_mode, VIEW_HYBRID)

        dot0_center = lay.mode_dot_rects[0].center()
        self.assertEqual(hit_test_mode_dot(lay, dot0_center), 0)
        self.assertTrue(card._on_card_press(dot0_center))
        self.assertTrue(card._on_card_release(dot0_center))
        self.assertEqual(card.state.view_mode, VIEW_FAN)

        # Redimensionamento livre para barra horizontal
        card.set_card_shape(460.0, 88.0)
        self.assertEqual(card.card_shape(), (460.0, 88.0))

        # Menu de contexto constrói sem erro com barra de ações (fixar/ancorar) + selecionar tudo + configurar + fechar
        menu = card._build_context_menu()
        self.addCleanup(menu.deleteLater)
        labels = [a.text() for a in menu.actions() if not a.isSeparator() and a.text()]
        self.assertTrue(any("Selecionar tudo" in l or "Select all" in l for l in labels))
        self.assertTrue(any("Configurar" in l or "Configure" in l for l in labels))
        self.assertTrue(any("Fechar" in l or "Close" in l for l in labels))

    def test_drop_in_accepts_pdf_with_copy_action(self):
        card = FileTrayCard(scale=1.0, desktop_mode=False, view_mode=VIEW_FAN)
        self.addCleanup(card.deleteLater)
        self.assertTrue(card.acceptDrops())
        self.assertEqual(card.windowType(), Qt.WindowType.Tool)

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tf.write(b"%PDF-1.4")
            path = tf.name
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(path)])
        enter_ev = QDragEnterEvent(
            QPoint(100, 100),
            Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        card.dragEnterEvent(enter_ev)
        self.assertTrue(enter_ev.isAccepted())
        self.assertEqual(enter_ev.dropAction(), Qt.DropAction.CopyAction)

        drop_ev = QDropEvent(
            QPointF(100, 100),
            Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        card.dropEvent(drop_ev)
        self.assertTrue(drop_ev.isAccepted())
        self.assertEqual(len(card.state.items), 1)
        self.assertEqual(card.state.items[0].ext, "PDF")

    @pytest.mark.native
    def test_windows_registers_ole_drop_target(self):
        import ctypes
        import sys

        if sys.platform != "win32":
            self.skipTest("Windows only")
        card = FileTrayCard(scale=1.0, desktop_mode=False, view_mode=VIEW_FAN)
        self.addCleanup(card.close)
        card.show()
        _APP.processEvents()
        prop = ctypes.windll.user32.GetPropW(int(card.winId()), "OleDropTargetInterface")
        self.assertNotEqual(prop, 0)

    def test_win_shell_drag_data_object_attaches_hdrop_and_transparent_image(self):
        import ctypes
        import sys

        if sys.platform != "win32":
            self.skipTest("Windows only")
        from app.services.win_shell_drag import (
            CF_HDROP,
            create_shell_file_data_object,
            query_data_object_has_format,
            release_com_object,
        )

        ctypes.windll.ole32.OleInitialize(None)
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tf.write(b"%PDF-1.4")
            path = tf.name
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))

        p_data = create_shell_file_data_object([path])
        self.assertIsNotNone(p_data)
        self.addCleanup(lambda: release_com_object(p_data))

        cf_dib = ctypes.windll.user32.RegisterClipboardFormatW("DragImageBits")
        cf_ddt = ctypes.windll.user32.RegisterClipboardFormatW("DisableDragText")
        self.assertTrue(query_data_object_has_format(p_data, CF_HDROP))
        self.assertTrue(query_data_object_has_format(p_data, cf_dib))
        self.assertTrue(query_data_object_has_format(p_data, cf_ddt))


if __name__ == "__main__":
    unittest.main()
