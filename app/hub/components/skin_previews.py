"""
Miniaturas das skins que acompanham o que elas desenham (tema escolhido, 1ª cidade da lista, ...).

Comportamento de TODA página de widget, sem código por skin: `skin_and_theme_block` liga a área das skins a todo
seletor de tema que estiver na área dos temas (qualquer widget com um sinal `theme_changed`). Quando algo muda, cada
miniatura refaz o estado pela própria spec (`spec.mock_state()`) e dissolve no novo em 160 ms, só se o desenho dela
mudou (`PreviewCard.fade_to_state`). Uma skin nova só precisa que o `mock_state`/`paint` dela leiam o que mostram.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget

from app.core.preview_card import PreviewCard


def refresh_skin_previews(skin_area: QWidget) -> int:
    """Refaz o estado de todas as miniaturas dentro de `skin_area`; cada uma dissolve se o desenho mudou.
    Devolve quantas dissolveram."""
    faded = 0
    for card in skin_area.findChildren(PreviewCard):
        spec = card.spec()
        if spec is None:
            continue
        # None também é estado (ex.: a Capa Empilhada no visual padrão); quem não mudou o desenho não dissolve
        if card.fade_to_state(spec.mock_state()):
            faded += 1
    return faded


def theme_pickers(area: QWidget) -> list[QWidget]:
    """Os seletores de tema dentro de `area` (ela inclusive): todo widget com o sinal `theme_changed`."""
    found = [area, *area.findChildren(QWidget)]
    return [w for w in found if isinstance(getattr(type(w), "theme_changed", None), Signal)]


def link_skin_previews(skin_area: QWidget, theme_area: QWidget) -> None:
    """Escolher um tema em qualquer seletor de `theme_area` atualiza as miniaturas de `skin_area`."""
    for picker in theme_pickers(theme_area):
        link_theme_picker(skin_area, picker)


def link_theme_picker(skin_area: QWidget, picker: QWidget) -> None:
    """Para seletores criados depois do bloco (ex.: os temas da Meia-noite no Clima)."""
    picker.theme_changed.connect(lambda *_: refresh_skin_previews(skin_area))
