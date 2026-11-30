"""Ecos e Capa Completa: a fileira de baixo (pular faixa, repetir...) não disputa o canto com a alça de redimensionar."""

import unittest

from PySide6.QtCore import QRectF
from PySide6.QtWidgets import QApplication

from app.widgets.music.skins import free_layout as fl
from app.widgets.music.skins.fullcover_skin import FullCoverSkin
from app.widgets.music.skins.ripple_skin import RippleSkin

_app = QApplication.instance() or QApplication([])
SHAPES = ((960, 540), (700, 300), (480, 240), (640, 280), (900, 200), (800, 360), (1100, 540))


class GripClearanceTests(unittest.TestCase):
    def test_no_visible_icon_touches_the_grip(self):
        for cls in (FullCoverSkin, RippleSkin):
            for scale in (0.3, 0.5, 0.8, 1.0):
                for w, h in SHAPES:
                    with self.subTest(skin=cls.__name__, scale=scale, shape=(w, h)):
                        skin = cls(scale=scale)
                        skin.set_card_shape(w, h)
                        lay, grip = skin._layout(), skin.get_resize_grip_rect()
                        for key in ("prev", "next", "shuffle", "repeat"):
                            box = lay[key]
                            if not box.show:
                                continue
                            cx, cy = skin.art_margin + box.x * scale, skin.art_margin + box.y * scale
                            icon = QRectF(cx - 20 * scale, cy - 20 * scale, 40 * scale, 40 * scale)
                            self.assertFalse(icon.intersects(grip), key)
                        skin.close()

    def test_default_layout_is_unchanged_without_a_grip(self):
        lay = fl.cover_layout(960, 540, "fullcover")
        self.assertEqual(fl.cover_layout(960, 540, "fullcover", grip=0.0)["bar"].w, lay["bar"].w)
        self.assertEqual(fl.cover_layout(960, 540, "fullcover", grip=40.0)["bar"].w, lay["bar"].w)   # roomy: já livre

    def test_bar_shrinks_to_make_room(self):
        free = fl.cover_layout(480, 240, "ripple", shuffle=False, repeat=False)
        with_grip = fl.cover_layout(480, 240, "ripple", shuffle=False, repeat=False, grip=60.0)
        self.assertLess(with_grip["bar"].w, free["bar"].w)
        self.assertLess(with_grip["next"].x, free["next"].x)


if __name__ == "__main__":
    unittest.main()
