"""
Troca de skin do Timer sem piscar: a sonda (tools/blink_probe.py) põe uma janela magenta atrás do widget, troca de
skin e lê a tela composta pelo DWM. Antes da correção, todo efeito com janela própria piscava 1-2 quadros (a skin
antiga fechava antes do primeiro quadro do efeito chegar à tela).
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))


@pytest.mark.native
def test_switching_timer_skins_never_shows_what_is_behind():
    import blink_probe

    ok, results = blink_probe.run(["morph", "flip", "fade"], rounds=3, verbose=False)
    assert ok, "a sonda não enxergou o magenta com o widget escondido: o teste não vale nesta tela"
    blinks = {effect: b for effect, (b, _mid) in results.items() if b}
    assert not blinks, f"trocas que piscaram, por efeito: {blinks}"
