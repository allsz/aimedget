"""Regressão: cursor de redimensionamento deve voltar para ArrowCursor ao sair da alça para área vazia."""

import ctypes
import unittest
from ctypes import wintypes
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QEnterEvent, QMouseEvent
from PySide6.QtWidgets import QApplication

from app.widgets.music.skins import base_skin as bs
from app.widgets.music.skins.capa_empilhada_skin import CapaEmpilhadaSkin
from app.widgets.music.skins.fullcover_skin import FullCoverSkin
from app.widgets.music.skins.ripple_skin import RippleSkin
from app.widgets.music.skins.vinyl_skin import VinylMusicSkin

_app = QApplication.instance() or QApplication([])
SKINS = (CapaEmpilhadaSkin, FullCoverSkin, RippleSkin, VinylMusicSkin)


def _make(cls):
    try:
        return cls(scale=0.5)
    except TypeError:
        return cls()


def _move_mouse(widget, pos: QPointF):
    event = QMouseEvent(
        QEvent.Type.MouseMove,
        pos,
        pos,
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    widget.mouseMoveEvent(event)


class ResizeHoverCursorTests(unittest.TestCase):
    def test_cursor_resets_when_leaving_resize_grip_to_empty_area(self):
        for cls in SKINS:
            with self.subTest(skin=cls.__name__):
                skin = _make(cls)
                grip_rect = skin.get_resize_grip_rect()
                grip_pos = QPointF(grip_rect.center())
                # Ponto neutro no canto superior esquerdo (fora de botões e da alça)
                empty_pos = QPointF(4.0, 4.0)
                self.assertFalse(skin.is_in_resize_grip(empty_pos))
                self.assertIsNone(skin._hit_test(empty_pos))

                _move_mouse(skin, grip_pos)
                self.assertTrue(skin._resize_hovered)
                self.assertEqual(skin.cursor().shape(), Qt.CursorShape.SizeFDiagCursor)

                _move_mouse(skin, empty_pos)
                self.assertFalse(skin._resize_hovered)
                self.assertEqual(skin.cursor().shape(), Qt.CursorShape.ArrowCursor)

    def test_cursor_updates_on_enter_event_directly_over_resize_grip(self):
        for cls in SKINS:
            with self.subTest(skin=cls.__name__):
                skin = _make(cls)
                grip_rect = skin.get_resize_grip_rect()
                grip_pos = QPointF(grip_rect.center())
                enter = QEnterEvent(grip_pos, grip_pos, grip_pos)
                skin.enterEvent(enter)
                self.assertTrue(skin._hovered)
                self.assertTrue(skin._resize_hovered)
                self.assertEqual(skin.cursor().shape(), Qt.CursorShape.SizeFDiagCursor)

                # Also verify the dots' top-left margin is covered by the resize grip rect
                margin = skin.get_resize_grip_margin()
                card = skin.card_rect()
                dots_top_left = QPointF(card.right() - margin - 5.6, card.bottom() - margin - 5.6)
                self.assertTrue(skin.is_in_resize_grip(dots_top_left))

    def test_wm_setcursor_syncs_diagonal_hand_and_arrow_without_sticking(self):
        for cls in SKINS:
            with self.subTest(skin=cls.__name__):
                skin = _make(cls)
                grip_pos = QPointF(skin.get_resize_grip_rect().center())
                empty_pos = QPointF(skin.card_rect().center())
                self.assertFalse(skin.is_in_resize_grip(empty_pos))

                # 1. On the grip (even if Qt's cursor is still ArrowCursor): must request SizeFDiagCursor
                skin.setCursor(Qt.CursorShape.ArrowCursor)
                self.assertEqual(skin._wanted_cursor_shape(grip_pos), Qt.CursorShape.SizeFDiagCursor)

                # 2. Moving off the grip onto empty space (even if Qt's cursor is still SizeFDiagCursor):
                #    must immediately reset to ArrowCursor so diagonal never sticks on the card
                skin.setCursor(Qt.CursorShape.SizeFDiagCursor)
                self.assertEqual(skin._wanted_cursor_shape(empty_pos), Qt.CursorShape.ArrowCursor)

                # 3. On a button / progress bar: PointingHandCursor
                skin.setCursor(Qt.CursorShape.PointingHandCursor)
                self.assertEqual(skin._wanted_cursor_shape(empty_pos), Qt.CursorShape.PointingHandCursor)

                # 4. On stacked cover / vinyl arm: OpenHandCursor and ClosedHandCursor are also synced in WM_SETCURSOR
                skin.setCursor(Qt.CursorShape.OpenHandCursor)
                self.assertEqual(skin._wanted_cursor_shape(empty_pos), Qt.CursorShape.OpenHandCursor)
                skin.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.assertEqual(skin._wanted_cursor_shape(empty_pos), Qt.CursorShape.ClosedHandCursor)

                # 5. End-to-end _handle_wm_setcursor dispatch with mocked Win32 cursor apply
                msg = wintypes.MSG()
                msg.message = bs._WM_SETCURSOR
                msg.lParam = bs._HTCLIENT
                applied = []

                def record(shape):
                    applied.append(shape)
                    return True

                with patch.object(bs.desktop_layer, "IS_WINDOWS", True), \
                     patch.object(bs, "_apply_win32_cursor", side_effect=record), \
                     patch.object(skin, "mapFromGlobal", return_value=grip_pos.toPoint()):
                    skin.setCursor(Qt.CursorShape.ArrowCursor)
                    self.assertTrue(skin._handle_wm_setcursor(ctypes.addressof(msg)))
                    self.assertEqual(applied[-1], Qt.CursorShape.SizeFDiagCursor)

                with patch.object(bs.desktop_layer, "IS_WINDOWS", True), \
                     patch.object(bs, "_apply_win32_cursor", side_effect=record), \
                     patch.object(skin, "mapFromGlobal", return_value=empty_pos.toPoint()):
                    skin.setCursor(Qt.CursorShape.SizeFDiagCursor)
                    self.assertTrue(skin._handle_wm_setcursor(ctypes.addressof(msg)))
                    self.assertEqual(applied[-1], Qt.CursorShape.ArrowCursor)

                    skin.setCursor(Qt.CursorShape.OpenHandCursor)
                    self.assertTrue(skin._handle_wm_setcursor(ctypes.addressof(msg)))
                    self.assertEqual(applied[-1], Qt.CursorShape.OpenHandCursor)

                # Non-HTCLIENT must be ignored
                msg.lParam = 2  # HTCAPTION
                with patch.object(bs.desktop_layer, "IS_WINDOWS", True):
                    self.assertFalse(skin._handle_wm_setcursor(ctypes.addressof(msg)))

    def test_win32_cursor_handles_exist_for_open_and_closed_hand(self):
        if not bs.desktop_layer.IS_WINDOWS:
            self.skipTest("Windows only")
        self.assertTrue(bs._win32_cursor_handle(Qt.CursorShape.OpenHandCursor))
        self.assertTrue(bs._win32_cursor_handle(Qt.CursorShape.ClosedHandCursor))
