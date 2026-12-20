"""Testes do File Tray Widget (Bandeja de Arquivos): estado, pintura, física sem overshoot e Ctrl+Scroll."""

import os
import tarfile
import tempfile
import threading
import unittest
import zipfile
from unittest import mock

from PySide6.QtCore import QMimeData, QPoint, QPointF, QRectF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QFont, QFontMetricsF, QImage, QKeyEvent, QPainter, QWheelEvent
from PySide6.QtWidgets import QApplication
import pytest

_APP = QApplication.instance() or QApplication([])

from app.hub.theme import THEME_DARK, THEME_LIGHT, THEME_TRUE_DARK
from app.widgets.file_tray.card_painter import (
    DOC_ASPECT,
    _card_body_cache,
    _card_font,
    _clear_body_transform,
    _font,
    badge_rect_for_card,
    clear_doc_card_cache,
    compute_layout,
    hit_test_archive_format,
    hit_test_mode_dot,
    hit_test_mode_rail,
    layout_band,
    paint_doc_card,
    paint_file_tray_card,
    palette_for,
)
from app.widgets.file_tray.drag_overlay import DragPhysicsEngine
from app.widgets.file_tray.file_tray_card import FileTrayCard
from app.widgets.file_tray.tray_archive import (
    ARCHIVE_FORMAT_TAR_GZ,
    ARCHIVE_FORMAT_ZIP,
    ArchiveCancelledError,
    cleanup_orphan_archives,
    create_archive,
    is_managed_archive_path,
    plan_archive_entries,
    safe_delete_managed_archive,
    sanitize_archive_name,
    suggest_archive_name,
)
from app.widgets.file_tray.tray_state import (
    ARCHIVE_COMPRESSING,
    ARCHIVE_IDLE,
    ARCHIVE_NAMING,
    ARCHIVE_PICK_FORMAT,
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

    def test_per_card_hover_spring_and_clamped_list_scroll(self):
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

        # Scroll na lista do Híbrido para nos limites (0 .. max_scroll), sem puxar de volta ao extremo oposto
        st.max_scroll = 120.0
        st.scroll.snap(120.0)
        self.assertFalse(st.scroll_by(40.0))
        self.assertEqual(st.scroll.target, 120.0)

        st.scroll.snap(0.0)
        self.assertFalse(st.scroll_by(-40.0))
        self.assertEqual(st.scroll.target, 0.0)

        self.assertTrue(st.scroll_by(40.0))
        self.assertEqual(st.scroll.target, 40.0)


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

    def test_native_drag_image_dodges_cards_to_the_side_without_overshoot(self):
        groups = group_items(_sample_items(), max_cards=4)
        eng = DragPhysicsEngine(groups, cursor_x=400.0, cursor_y=300.0, animated=True)
        for _ in range(25):
            eng.step(0.016)

        base_x = eng.poses()[0].x
        eng.set_native_drag_visible(True)
        target_dodge = eng.dodge_x.target
        self.assertGreater(target_dodge, 100.0)

        max_dx = 0.0
        for _ in range(60):
            eng.step(0.016)
            max_dx = max(max_dx, eng.dodge_x.x)
        # Sem overshoot e deslocado suavemente para a direita (ao lado do SysDragImage)
        self.assertLessEqual(max_dx, target_dodge + 0.25)
        self.assertGreater(eng.poses()[0].x, base_x + 100.0)

        # Saindo do alvo: volta suavemente para a posição normal acima do ponteiro
        eng.set_native_drag_visible(False)
        for _ in range(60):
            eng.step(0.016)
        self.assertAlmostEqual(eng.dodge_x.x, 0.0, delta=0.2)


class TestHoverScalingAndEdgeRailScroll(unittest.TestCase):
    def test_card_font_uses_no_hinting_and_paint_doc_card_accepts_affine_scale(self):
        f = _card_font(9.5, QFont.Weight.DemiBold)
        self.assertEqual(f.hintingPreference(), QFont.HintingPreference.PreferNoHinting)

        grp = group_items(_sample_items(), max_cards=4)[0]
        pal = palette_for(THEME_DARK)
        clear_doc_card_cache()

        # Todas as escalas intermediárias do hover reutilizam a MESMA entrada 2x do cache (0 re-rasterização de fonte!)
        for sc in (0.9, 1.0, 1.022, 1.051, 1.075):
            img = QImage(120, 140, QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(0)
            p = QPainter(img)
            paint_doc_card(p, 60.0, 70.0, 58.0, 76.0, grp, pal, angle_deg=4.0, scale=sc, hover_progress=0.5)
            p.end()
        self.assertEqual(len(_card_body_cache), 1)

        # Validação visual cache 2x vs desenho direto em Format_ARGB32_Premultiplied (regra qt-performance)
        img_cached = QImage(120, 140, QImage.Format.Format_ARGB32_Premultiplied)
        img_direct = QImage(120, 140, QImage.Format.Format_ARGB32_Premultiplied)
        img_cached.fill(0)
        img_direct.fill(0)
        p1 = QPainter(img_cached)
        paint_doc_card(p1, 60.0, 70.0, 58.0, 76.0, grp, pal, angle_deg=0.0, scale=1.0, use_cache=True)
        p1.end()
        p2 = QPainter(img_direct)
        paint_doc_card(p2, 60.0, 70.0, 58.0, 76.0, grp, pal, angle_deg=0.0, scale=1.0, use_cache=False)
        p2.end()

        b1 = bytes(img_cached.constBits())
        b2 = bytes(img_direct.constBits())
        mean_diff = sum(abs(a - b) for a, b in zip(b1, b2)) / max(1, len(b1))
        self.assertLess(mean_diff, 3.0)

    def test_responsive_tray_info_never_clips_and_large_sizes_scale_up(self):
        # 1 item selecionado de 53.7 MB: singular "1 item" e largura real suficiente para "Puxar · 53.7 MB"
        st = FileTrayState(animated=False, view_mode=VIEW_HYBRID)
        st.add_items([TrayItem("C:\\demo\\teste_cod.zip", "teste_cod.zip", "ZIP", int(53.7 * 1024 * 1024))], animate=False)
        lay = compute_layout(280.0, 252.0, st)
        self.assertEqual(lay.tray_info_mode, "full")
        self.assertEqual(lay.tray_info_title, "1 item")
        sub_w = QFontMetricsF(_font(10.0, QFont.Weight.DemiBold)).horizontalAdvance(lay.tray_info_sub)
        self.assertLessEqual(sub_w, lay.tray_info_rect.width())

        # Tamanho estreito (vertical): esconde texto lateral sem cortar letras
        lay_narrow = compute_layout(156.0, 320.0, st)
        self.assertEqual(lay_narrow.tray_info_mode, "none")

        # Tamanho grande (520x440): cards do Leque e bandeja Híbrida escalam proporcionalmente acima do teto antigo
        st_many = FileTrayState(animated=False, view_mode=VIEW_FAN)
        st_many.add_items(_sample_items(), animate=False)
        lay_big = compute_layout(520.0, 440.0, st_many)
        self.assertGreater(lay_big.fan_cards[0].h, 96.0)
        self.assertGreater(lay_big.drag_tray_rect.height(), 85.0)

    def test_hybrid_selected_row_selection_ring_is_not_clipped_on_sides(self):
        st = FileTrayState(animated=False, view_mode=VIEW_HYBRID)
        items = _sample_items()[:2]
        st.add_items(items, animate=False)
        st.toggle_select(items[1])

        img = QImage(280, 252, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(0)
        p = QPainter(img)
        paint_file_tray_card(p, QRectF(0, 0, 280, 252), st, theme=THEME_TRUE_DARK)
        p.end()

        lay = compute_layout(280.0, 252.0, st)
        r = lay.rows[1].rect
        cy = int(round(r.center().y()))
        # Procura pixels com cor de acento (laranja: R > G > B) nas bordas esquerda e direita da linha selecionada
        left_hits = sum(
            1 for x in range(int(r.left()) - 1, int(r.left()) + 4)
            if (c := img.pixelColor(x, cy)) and c.red() > 140 and c.red() > c.blue() + 60
        )
        right_hits = sum(
            1 for x in range(int(r.right()) - 4, int(r.right()) + 2)
            if (c := img.pixelColor(x, cy)) and c.red() > 140 and c.red() > c.blue() + 60
        )
        self.assertGreater(left_hits, 0)
        self.assertGreater(right_hits, 0)

    def test_mode_rail_hit_test_and_hover_scroll_without_ctrl(self):
        card = FileTrayCard(scale=1.0, desktop_mode=False, view_mode=VIEW_FAN)
        self.addCleanup(card.deleteLater)
        card.state.add_items(_sample_items(), animate=False)

        # Testa faixa na borda direita e na borda esquerda
        for side in ("right", "left"):
            card.state.edge_side = side
            lay = card._layout()
            self.assertTrue(hit_test_mode_rail(lay, lay.mode_rail_rect.center()))
            self.assertTrue(hit_test_mode_rail(lay, lay.mode_dot_rects[0].center()))
            self.assertFalse(hit_test_mode_rail(lay, QPointF(140.0, 126.0)))

        # Scroll SEM Ctrl sobre a faixa das bolinhas alterna Leque -> Híbrido
        card.state.edge_side = "right"
        lay = card._layout()
        cr = card.card_rect()
        s = card._render_scale()
        rail_pt = QPointF(cr.x() + lay.mode_rail_rect.center().x() * s, cr.y() + lay.mode_rail_rect.center().y() * s)
        ev_rail = QWheelEvent(
            rail_pt,
            rail_pt,
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        card.wheelEvent(ev_rail)
        self.assertEqual(card.state.view_mode, VIEW_HYBRID)

        # No modo Híbrido, scroll na faixa das bolinhas tem prioridade sobre o scroll da lista
        card.state.scroll.snap(0.0)
        card._last_mode_step = 0.0
        card.wheelEvent(ev_rail)
        self.assertEqual(card.state.view_mode, VIEW_FAN)
        self.assertEqual(card.state.scroll.target, 0.0)

        # Scroll no centro da lista no modo Híbrido continua rolando a lista normalmente
        card.set_view_mode(VIEW_HYBRID, animate=False)
        lay_h = card._layout()
        mid_list = QPointF(cr.x() + lay_h.list_viewport.center().x() * s, cr.y() + lay_h.list_viewport.center().y() * s)
        ev_list = QWheelEvent(
            mid_list,
            mid_list,
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        card.wheelEvent(ev_list)
        self.assertEqual(card.state.view_mode, VIEW_HYBRID)
        self.assertGreater(card.state.scroll.target, 0.0)


class TestTrayArchiveBackend(unittest.TestCase):
    def test_sanitize_archive_name_and_suggest(self):
        self.assertEqual(sanitize_archive_name('Trabalho: Calc*1/2?"<>|'), "Trabalho_ Calc_1_2_")
        self.assertEqual(sanitize_archive_name("entrega.zip"), "entrega")
        self.assertEqual(sanitize_archive_name("backup.tar.gz"), "backup")
        self.assertEqual(sanitize_archive_name("   ...  "), "Arquivos")
        self.assertEqual(sanitize_archive_name("CON"), "CON_arquivo")
        self.assertEqual(sanitize_archive_name("nul.txt"), "nul.txt_arquivo")

        self.assertEqual(suggest_archive_name([r"C:\docs\relatorio.pdf"]), "relatorio")
        multi = suggest_archive_name([r"C:\a.pdf", r"C:\b.png"], default_prefix="Files")
        self.assertTrue(multi.startswith("Files_"))

    def test_zip_disambiguation_stored_vs_deflated_and_subfolders(self):
        with tempfile.TemporaryDirectory() as tmp:
            dir_a = os.path.join(tmp, "pasta_a")
            dir_b = os.path.join(tmp, "pasta_b")
            sub = os.path.join(tmp, "projeto", "src")
            empty_sub = os.path.join(tmp, "projeto", "vazio")
            out_dir = os.path.join(tmp, "tray_archives")
            os.makedirs(dir_a)
            os.makedirs(dir_b)
            os.makedirs(sub)
            os.makedirs(empty_sub)

            f_pdf_a = os.path.join(dir_a, "relatorio.pdf")
            f_pdf_b = os.path.join(dir_b, "relatorio.pdf")
            f_txt = os.path.join(sub, "notas.txt")
            with open(f_pdf_a, "wb") as fp:
                fp.write(b"%PDF-1.4 A")
            with open(f_pdf_b, "wb") as fp:
                fp.write(b"%PDF-1.4 B")
            with open(f_txt, "wb") as fp:
                fp.write(b"texto repetido " * 200)

            entries, total = plan_archive_entries([f_pdf_a, f_pdf_b, os.path.join(tmp, "projeto")])
            self.assertGreater(total, 0)
            arcnames = [e[1] for e in entries]
            self.assertIn("relatorio.pdf", arcnames)
            self.assertIn("relatorio (2).pdf", arcnames)
            self.assertIn("projeto/src/notas.txt", arcnames)

            progress_vals: list[float] = []
            zip_path = create_archive(
                [f_pdf_a, f_pdf_b, os.path.join(tmp, "projeto")],
                archive_name="Entrega*Lab",
                fmt=ARCHIVE_FORMAT_ZIP,
                dest_dir=out_dir,
                on_progress=progress_vals.append,
            )
            self.assertTrue(os.path.isfile(zip_path))
            self.assertTrue(zip_path.endswith(".zip"))
            self.assertEqual(progress_vals[-1], 1.0)

            with zipfile.ZipFile(zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("relatorio.pdf", names)
                self.assertIn("relatorio (2).pdf", names)
                self.assertIn("projeto/src/notas.txt", names)
                self.assertIn("projeto/vazio/", names)
                self.assertEqual(zf.read("relatorio.pdf"), b"%PDF-1.4 A")
                self.assertEqual(zf.read("relatorio (2).pdf"), b"%PDF-1.4 B")
                # PDF já comprimido -> ZIP_STORED; TXT -> ZIP_DEFLATED
                self.assertEqual(zf.getinfo("relatorio.pdf").compress_type, zipfile.ZIP_STORED)
                self.assertEqual(zf.getinfo("projeto/src/notas.txt").compress_type, zipfile.ZIP_DEFLATED)

    def test_tar_gz_creation_and_cancellation_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = os.path.join(tmp, "tray_archives")
            f1 = os.path.join(tmp, "a.txt")
            f2 = os.path.join(tmp, "b.txt")
            with open(f1, "wb") as fp:
                fp.write(b"hello aim" * 50)
            with open(f2, "wb") as fp:
                fp.write(b"world aim" * 50)

            tar_path = create_archive([f1, f2], "Pacote", fmt=ARCHIVE_FORMAT_TAR_GZ, dest_dir=out_dir)
            self.assertTrue(tar_path.endswith(".tar.gz"))
            with tarfile.open(tar_path, "r:gz") as tf:
                self.assertEqual(set(tf.getnames()), {"a.txt", "b.txt"})

            # Cancelamento pré-disparado não deixa arquivo parcial no disco
            ev = threading.Event()
            ev.set()
            with self.assertRaises(ArchiveCancelledError):
                create_archive([f1], "Cancelado", fmt=ARCHIVE_FORMAT_ZIP, dest_dir=out_dir, cancel_event=ev)
            self.assertFalse(os.path.exists(os.path.join(out_dir, "Cancelado.zip")))

    def test_safe_delete_and_orphan_cleanup_never_touch_user_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            managed = os.path.join(tmp, "tray_archives")
            os.makedirs(managed)
            user_file = os.path.join(tmp, "meu_trabalho.pdf")
            kept_zip = os.path.join(managed, "ativo.zip")
            orphan_zip = os.path.join(managed, "orfao.zip")
            for p in (user_file, kept_zip, orphan_zip):
                with open(p, "wb") as fp:
                    fp.write(b"data")

            self.assertFalse(is_managed_archive_path(user_file, archive_dir=managed))
            self.assertTrue(is_managed_archive_path(kept_zip, archive_dir=managed))

            # Jamais apaga arquivo fora da pasta gerenciada
            self.assertFalse(safe_delete_managed_archive(user_file, archive_dir=managed))
            self.assertTrue(os.path.exists(user_file))

            # Tolerante a PermissionError (arquivo em uso durante upload)
            with mock.patch("os.remove", side_effect=PermissionError("locked")):
                self.assertFalse(safe_delete_managed_archive(orphan_zip, archive_dir=managed))

            # Faxina de órfãos apaga só o órfão e preserva o ativo + arquivo do usuário
            removed = cleanup_orphan_archives([kept_zip], archive_dir=managed)
            self.assertEqual(removed, 1)
            self.assertFalse(os.path.exists(orphan_zip))
            self.assertTrue(os.path.exists(kept_zip))
            self.assertTrue(os.path.exists(user_file))


class TestArchiveFooterMorphAndLifecycle(unittest.TestCase):
    def test_footer_state_machine_paint_all_bands_and_cancel_with_escape(self):
        card = FileTrayCard(scale=1.0, desktop_mode=False, view_mode=VIEW_FAN)
        self.addCleanup(card.deleteLater)
        card.state.animated = False
        card.state.add_items(_sample_items()[:3], animate=False)

        # Idle -> clica no botão zip -> pick_format
        lay = card._layout()
        self.assertTrue(card._on_card_press(lay.zip_btn_rect.center()))
        self.assertTrue(card._on_card_release(lay.zip_btn_rect.center()))
        self.assertEqual(card.state.archive_phase, ARCHIVE_PICK_FORMAT)

        # pick_format -> clica na pílula ZIP -> naming (QLineEdit visível com nome sugerido)
        lay = card._layout()
        self.assertEqual(hit_test_archive_format(lay, lay.fmt_btn_rects[0].center()), 0)
        self.assertTrue(card._on_card_press(lay.fmt_btn_rects[0].center()))
        self.assertTrue(card._on_card_release(lay.fmt_btn_rects[0].center()))
        self.assertEqual(card.state.archive_phase, ARCHIVE_NAMING)
        self.assertIsNotNone(card._name_edit)
        self.assertTrue(bool(card._name_edit.text()))

        # Pintura de todas as fases (pick_format, naming, compressing, erro) em todos os formatos livres
        for phase in (ARCHIVE_PICK_FORMAT, ARCHIVE_NAMING, ARCHIVE_COMPRESSING):
            card.state.archive_phase = phase
            card.state.archive_morph.snap(1.0)
            card.state.archive_progress_spring.snap(0.62)
            for theme in (THEME_LIGHT, THEME_DARK, THEME_TRUE_DARK):
                for w, h in ((280, 252), (460, 88), (150, 360), (176, 176)):
                    img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
                    img.fill(0)
                    p = QPainter(img)
                    paint_file_tray_card(p, QRectF(0, 0, w, h), card.state, theme=theme)
                    p.end()

        # Esc cancela e retorna a idle
        card.state.archive_phase = ARCHIVE_PICK_FORMAT
        esc = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        card.keyPressEvent(esc)
        self.assertEqual(card.state.archive_phase, ARCHIVE_IDLE)

        # Menu de contexto oferece Comprimir
        menu = card._build_context_menu()
        self.addCleanup(menu.deleteLater)
        labels = [a.text() for a in menu.actions() if not a.isSeparator() and a.text()]
        self.assertTrue(any("Comprimir" in l or "Compress" in l for l in labels))

    def test_compress_selected_replaces_only_selected_and_clear_deletes_only_generated(self):
        with tempfile.TemporaryDirectory() as tmp:
            managed = os.path.join(tmp, "tray_archives")
            f1 = os.path.join(tmp, "doc1.txt")
            f2 = os.path.join(tmp, "doc2.txt")
            f3 = os.path.join(tmp, "extra.pdf")
            for p, content in ((f1, b"um"), (f2, b"dois"), (f3, b"%PDF")):
                with open(p, "wb") as fp:
                    fp.write(content)

            card = FileTrayCard(scale=1.0, desktop_mode=False, view_mode=VIEW_HYBRID)
            self.addCleanup(card.deleteLater)
            card._archive_dest_dir = managed
            card.state.animated = False
            card.add_paths([f1, f2, f3], animate=False)

            # Seleciona apenas f1 e f2; f3 fica de fora!
            card.state.toggle_select(card.state.items[0])
            card.state.toggle_select(card.state.items[1])

            # Fluxo no modo Híbrido: botão compacto do cabeçalho abre pick_format -> naming -> compressão real
            lay = card._layout()
            self.assertTrue(card._on_card_press(lay.hybrid_zip_btn_rect.center()))
            self.assertTrue(card._on_card_release(lay.hybrid_zip_btn_rect.center()))
            self.assertEqual(card.state.archive_phase, ARCHIVE_PICK_FORMAT)

            card.select_archive_format(ARCHIVE_FORMAT_ZIP)
            card._name_edit.setText("Faculdade_Lab1")
            card._confirm_archive_name()
            self.assertIsNotNone(card._archive_worker)
            self.assertTrue(card._archive_worker.wait(5000))
            _APP.processEvents()

            # Apenas f1 e f2 viraram o zip; f3 continuou na bandeja intacto!
            self.assertEqual(card.state.archive_phase, ARCHIVE_IDLE)
            self.assertEqual(len(card.state.items), 2)
            gen_items = [it for it in card.state.items if it.is_generated_archive]
            kept_items = [it for it in card.state.items if not it.is_generated_archive]
            self.assertEqual(len(gen_items), 1)
            self.assertEqual(len(kept_items), 1)
            self.assertEqual(kept_items[0].name, "extra.pdf")
            gen_path = gen_items[0].path
            self.assertTrue(os.path.isfile(gen_path))
            # Originais no disco continuam intactos!
            self.assertTrue(os.path.isfile(f1))
            self.assertTrue(os.path.isfile(f2))
            self.assertTrue(os.path.isfile(f3))

            # Limpar a bandeja apaga SOMENTE o zip gerado, jamais os originais!
            card.clear_files()
            self.assertFalse(os.path.exists(gen_path))
            self.assertTrue(os.path.isfile(f1))
            self.assertTrue(os.path.isfile(f2))
            self.assertTrue(os.path.isfile(f3))


if __name__ == "__main__":
    unittest.main()
