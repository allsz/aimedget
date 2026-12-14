"""Trocar de camada (fixar/desafixar do desktop) com o cartão coberto por outras janelas.

Um widget fixado fica atrás das janelas abertas, o vigia de oclusão para o relógio dele, e a onda de pontos que
aplica a troca nunca chegava ao ponto da troca: o widget ficava preso no desktop.
"""

import sys

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.ui_components.floating_card import FloatingCard


class _Card(FloatingCard):
    ANCHOR_KEY = "performance"

    def __init__(self):
        super().__init__(scale=1.0)

    def paint_card_content(self, p, rect, now):
        pass


@pytest.fixture
def card():
    QApplication.instance() or QApplication(sys.argv)
    c = _Card()
    c.desktop_mode_changed.connect(c.set_desktop_mode)
    c.show()
    QTest.qWait(50)
    yield c
    c.set_occluded(False)
    c.hide()
    c.deleteLater()


def test_a_covered_card_switches_layer_at_once(card):
    card.set_occluded(True)
    card.set_desktop_mode(True)
    assert card.is_desktop_mode() is True
    card.set_desktop_mode(False)
    assert card.is_desktop_mode() is False


def test_a_wave_in_progress_lands_when_the_card_gets_covered(card):
    card.set_desktop_mode(True)
    assert card.wave_progress(card.now()) is not None     # visível: a troca passa pela onda
    card.set_occluded(True)
    assert card.is_desktop_mode() is True
    assert card.wave_progress(card.now()) is None


def test_a_visible_card_still_switches_through_the_wave(card):
    card.set_desktop_mode(True)
    assert card.wave_progress(card.now()) is not None
    QTest.qWait(900)
    assert card.is_desktop_mode() is True
