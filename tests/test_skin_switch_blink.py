"""
Troca de skin / de tema sem piscar, medida na tela composta pelo DWM (tools/blink_probe.py: uma janela magenta atrás do
widget e leituras da tela a cada quadro).

- Troca de SKIN do Timer: antes da correção, todo efeito com janela própria piscava 1-2 quadros (a skin antiga fechava
  antes do primeiro quadro do efeito chegar à tela).
- Troca de TEMA (Padrão <-> tema com figurinhas que passam da borda), no Timer e na Música: a janela não pode ser
  redimensionada (isso faz o cartão pular um quadro, só às vezes: ~1 em 4). A regra é determinística, então é ela
  que o teste confere, além do que a sonda vê na tela.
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


@pytest.mark.native
@pytest.mark.parametrize("kind", ["timer", "music"])
def test_switching_to_a_sticker_theme_never_resizes_the_window_or_blinks(kind):
    import blink_probe

    ok, blinks, resizes = blink_probe.run_theme(kind, rounds=6, verbose=False)
    assert ok, "a sonda não enxergou o fundo com o widget escondido: o teste não vale nesta tela"
    assert resizes == 0, f"{kind}: a janela foi redimensionada em {resizes} trocas de tema (causa da piscada)"
    assert blinks == 0, f"{kind}: o cartão piscou/pulou em {blinks} trocas de tema"
