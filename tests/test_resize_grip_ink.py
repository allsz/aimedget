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


def test_tie_moves_the_balance_and_keeps_the_default():
    light, dark = contrast.luminance_of(LIGHT_INK), contrast.luminance_of(DARK_INK)
    assert contrast.pick_ink(0.40, light, dark) == "dark"                # sem `tie`: a conta de sempre (Hub, OSD)
    assert contrast.pick_ink(0.40, light, dark, tie=0.50) == "light"
    assert contrast.pick_ink(0.51, light, dark, tie=0.50) == "dark"
    # A histerese continua valendo em volta do novo empate
    assert contrast.pick_ink(0.51, light, dark, current="light", hysteresis=1.12, tie=0.50) == "light"
    assert contrast.pick_ink(0.49, light, dark, current="dark", hysteresis=1.12, tie=0.50) == "dark"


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


def test_mid_tones_get_white_with_a_shade():
    """Roxo do Exclusivo e cinza do "Nublado" (Meia-Noite, Horas do céu): o grafite se confundia com o fundo."""
    for bg in ("#B78AF0", "#B0B3B8", "#A0A6AE"):
        w = _Surface(bg)
        assert _sample(w) == LIGHT_INK, bg
        assert 0.3 < w.ink.shade() <= 1.0, bg
    for bg in ("#101114", "#3A2A6B"):       # fundo escuro: branco puro, sem sombra
        w = _Surface(bg)
        _sample(w)
        assert w.ink.shade() == 0.0, bg
    for bg in ("#F4EEDF", "#E8C7D0", "#FFFFFF"):   # claro de verdade: grafite, sem sombra
        w = _Surface(bg)
        assert _sample(w) == DARK_INK, bg
        assert w.ink.shade() == 0.0, bg


def test_cloudy_sky_hours_is_white_all_day():
    from app.widgets.weather import card_painter as cp, conditions as cond
    from app.widgets.weather.card_state import CardState, DayView

    class _Card(QWidget):
        def __init__(self):
            super().__init__()
            self.resize(int(cp.CARD_W), int(cp.CARD_H))
            self.state = CardState(skin_id="midnight", midnight_theme="sky_hours", animated=False)
            self.ink = GripInk(self)

        def paintEvent(self, event):
            p = QPainter(self)
            cp.paint_card(p, QRectF(self.rect()), self.state, 1.0)
            m = cp.RADIUS * 0.54
            paint_resize_grip(p, self.ink, self.width() - m, self.height() - m)
            p.end()

    w = _Card()
    with mock.patch.object(resize_grip, "animations_enabled", return_value=False):
        for condition, hours, expected in ((cond.CLOUDY, range(24), "light"), (cond.SUNNY, (12,), "dark"),
                                           (cond.CLOUDY, (12,), "light")):   # voltando do grafite, sem prender nele
            for hour in hours:
                day = DayView(f"{hour:02d}h", f"{hour:02d}h", condition, 20, 22, 18)
                w.state.set_days("X", [day] * 5, {condition: condition}, 0.0, False)
                w.grab()
                assert w.ink.refresh() == expected, (condition, hour)


def test_shade_change_animates_and_ends_clean():
    w = _Surface("#101114")
    with mock.patch.object(resize_grip, "animations_enabled", return_value=True):
        _sample(w)
        w.bg = QColor("#B78AF0")
        w.ink.refresh()
        assert w.ink.side == "light"
        assert w.ink._anim.state() == w.ink._anim.State.Running   # a sombra entra aos poucos
        assert w.ink.shade() == 0.0
        assert w.ink.color() == LIGHT_INK                          # a tinta não passa por outra cor
        w.ink._on_mix(0.5)
        half = w.ink.shade()
        w.ink._anim.setCurrentTime(w.ink._anim.duration())
        assert 0.0 < half < w.ink.shade()
        assert w.ink._mix == 1.0


def test_shade_change_without_animations_is_instant():
    w = _Surface("#101114")
    with mock.patch.object(resize_grip, "animations_enabled", return_value=False):
        _sample(w)
        w.bg = QColor("#B78AF0")
        w.ink.refresh()
        assert w.ink._anim.state() != w.ink._anim.State.Running
        assert w.ink.shade() > 0.3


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
