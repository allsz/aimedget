"""
A alça de redimensionamento escolhe a cor pelo fundo do PRÓPRIO widget (luminância do que está embaixo dela),
não pelo tema claro/escuro do app. Cobre: a conta de contraste (app/core/contrast.py), a amostra (GripInk), a troca
animada de tinta (dissolvência, sem corte, termina limpa), o caso sem animações e o bug original: cartão claro com o
app no modo escuro.
"""

from unittest import mock

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from app.core import contrast
from app.ui_components import resize_grip
from app.ui_components.resize_grip import DARK_INK, LIGHT_INK, GripInk, paint_resize_grip


@pytest.fixture(scope="module", autouse=True)
def _app():
    return QApplication.instance() or QApplication([])


class _Surface(QWidget):
    """Widget mínimo: um fundo liso e a alça no canto, como os widgets reais pintam."""

    def __init__(self, bg: str):
        super().__init__()
        self.resize(120, 90)
        self.bg = QColor(bg)
        self.ink = GripInk(self)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), self.bg)
        paint_resize_grip(p, self.ink, self.width() - 10.0, self.height() - 10.0, alpha=240)
        p.end()


def _sample(w: _Surface) -> QColor:
    w.grab()             # 1º quadro: a alça registra onde fica
    w.ink.refresh()      # a amostra (no app, logo depois do quadro)
    return w.ink.color()


# --- Conta de contraste ---

def test_pick_ink_by_luminance():
    light, dark = contrast.luminance_of(LIGHT_INK), contrast.luminance_of(DARK_INK)
    assert contrast.pick_ink(contrast.luminance_of("#FFFFFF"), light, dark) == "dark"
    assert contrast.pick_ink(contrast.luminance_of("#F4EEDF"), light, dark) == "dark"   # pastel
    assert contrast.pick_ink(contrast.luminance_of("#000000"), light, dark) == "light"
    assert contrast.pick_ink(contrast.luminance_of("#1E2A44"), light, dark) == "light"  # céu noturno


def test_hysteresis_keeps_side_near_the_tie():
    light, dark = contrast.luminance_of(LIGHT_INK), contrast.luminance_of(DARK_INK)
    # Fundo um pouco do lado "escuro" do empate (~0,217): sem histerese viraria; com ela, quem estava fica
    near_tie = 0.205
    assert contrast.pick_ink(near_tie, light, dark) == "light"
    assert contrast.pick_ink(near_tie, light, dark, current="dark", hysteresis=1.12) == "dark"
    # Longe do empate, a histerese não segura
    assert contrast.pick_ink(0.9, light, dark, current="light", hysteresis=1.12) == "dark"


def test_contrast_ratio_matches_wcag():
    assert contrast.contrast_ratio("#FFFFFF", "#000000") == pytest.approx(21.0)
    assert contrast.contrast_ratio(QColor("#777777"), "#777777") == pytest.approx(1.0)


def test_image_luminance_ignores_transparent_pixels():
    img = QImage(10, 10, QImage.Format.Format_ARGB32)
    img.fill(QColor(0, 0, 0, 0))
    assert contrast.image_luminance(img) is None              # nada opaco: sem fundo para julgar
    for y in range(10):
        for x in range(10):
            if x < 7:
                img.setPixelColor(x, y, QColor(255, 255, 255))
    assert contrast.image_luminance(img) == pytest.approx(1.0)   # a parte transparente não puxa para o escuro


# --- GripInk ---

def test_grip_follows_the_widget_background():
    assert _sample(_Surface("#FFFFFF")) == DARK_INK
    assert _sample(_Surface("#F2F2F2")) == DARK_INK
    assert _sample(_Surface("#101114")) == LIGHT_INK
    assert _sample(_Surface("#3A2A6B")) == LIGHT_INK


def test_grip_is_not_painted_into_its_own_sample():
    w = _Surface("#FFFFFF")
    _sample(w)
    w.ink.sampling = True
    img = w.grab().toImage()
    w.ink.sampling = False
    corner = img.pixelColor(img.width() - 10 * int(img.devicePixelRatio()), img.height() - 10 * int(img.devicePixelRatio()))
    assert corner == QColor("#FFFFFF")


def test_ink_change_animates_then_ends_clean():
    w = _Surface("#FFFFFF")
    with mock.patch.object(resize_grip, "animations_enabled", return_value=True):
        assert _sample(w) == DARK_INK             # 1ª tinta: direto (a alça ainda não tinha sido vista)
        assert w.ink._anim.state() != w.ink._anim.State.Running
        w.bg = QColor("#000000")
        w.ink.refresh()
        assert w.ink.side == "light"
        assert w.ink._anim.state() == w.ink._anim.State.Running   # troca com movimento, não no corte
        assert w.ink.color() == DARK_INK                           # o 1º quadro ainda é a tinta antiga
        w.ink._on_mix(0.5)
        mid = w.ink.color()
        assert DARK_INK.red() < mid.red() < LIGHT_INK.red()        # no meio, uma mistura das duas
        w.ink._anim.setCurrentTime(w.ink._anim.duration())          # fim da dissolvência
        assert w.ink.color() == LIGHT_INK
        assert w.ink._from_side is None


def test_ink_change_without_animations_is_instant():
    w = _Surface("#FFFFFF")
    with mock.patch.object(resize_grip, "animations_enabled", return_value=False):
        _sample(w)
        w.bg = QColor("#000000")
        w.ink.refresh()
        assert w.ink._anim.state() != w.ink._anim.State.Running
        assert w.ink.color() == LIGHT_INK


def test_no_sample_yet_means_no_grip_drawn():
    w = _Surface("#FFFFFF")
    assert w.ink.color() is None


def test_floating_card_ignores_app_mode():
    """O bug original: cartão claro com o app no modo ESCURO ganhava pontos brancos (sumiam no branco)."""
    from app.hub.theme import THEME_DARK
    from app.ui_components.floating_card import FloatingCard

    class _LightCard(FloatingCard):
        def paint_card_content(self, p, rect: QRectF, now: float):
            p.fillRect(rect, QColor("#FAFAFA"))

    with mock.patch("app.core.app_theme.current_hub_theme", return_value=THEME_DARK):
        card = _LightCard()
        card._hovered = True
        card.grab()
        card._grip_ink.refresh()
        assert card._grip_ink.color() == DARK_INK
        card.deleteLater()
