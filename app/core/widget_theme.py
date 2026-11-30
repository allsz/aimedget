"""
Peças comuns aos temas de WIDGET (Música / Timer), que usam o mesmo motor dos temas de flyout (cores, fundo,
figurinhas; ver theme_loader.py e theme_art.py).

Diferença em relação aos flyouts: por padrão a janela do widget tem exatamente o tamanho do cartão. Quando o tema
tem figurinhas que passam da borda, o widget ganha uma MARGEM transparente em volta do cartão (`art_margin_px`), só
o suficiente para a arte não ser cortada; sem figurinhas para fora, nada muda. Não há nada ATRÁS do cartão:
figurinhas com `"layer": "behind"` viram `"below"` (entre o fundo e o conteúdo) e `shadow` é ignorada, ambos com aviso.
"""

import math
from dataclasses import replace

from app.core.theme_art import Sticker, issue_scope, overflow_margins, report_issue

MAX_ART_MARGIN = 48   # px LÓGICOS do tema: o quanto uma figurinha pode passar do cartão (além disso é cortada)


def _capped_margin(reach_logical: float, k: float, free: float) -> int:
    """
    `reach_logical` (px do tema) vira px de tela com `k`, menos a folga `free` que a janela já tem. O limite também é
    em px do tema: em px de tela ele crescia menos que a arte, e com o texto grande (Capa Empilhada acima de ~0,92) a
    própria janela cortava a figurinha. Agora o que cabe no limite cabe em qualquer escala.
    """
    reach = min(reach_logical, MAX_ART_MARGIN) * k - free
    return int(max(0, math.ceil(reach)))


def art_margin_px(stickers, card_w: float, card_h: float, k: float = 1.0, free: float = 0.0) -> int:
    """
    Margem (px, igual nos quatro lados) que a janela precisa para as figurinhas que passam da borda do cartão.
    `card_w`/`card_h` em px lógicos do tema, `k` = px de tela por px lógico, `free` = folga que a janela já tem
    (ex.: a margem da sombra do Timer). 0 se nenhuma figurinha sai do cartão.
    """
    if not stickers:
        return 0
    return _capped_margin(max(overflow_margins(stickers, None, card_w, card_h)), k, free)


def reserved_art_margin(loader, card_w: float, card_h: float, k: float = 1.0, free: float = 0.0) -> int:
    """
    Margem (px) que a janela do widget deve RESERVAR desde o início para o pior tema instalado deste `loader`
    (mesmos parâmetros de `art_margin_px`). Trocar o tema nunca redimensiona a janela: ela já tem a folga. O
    redimensionamento de uma janela translúcida faz o DWM mostrar o cartão deslocado por um quadro (piscada, às vezes).

    Todo widget com temas de figurinhas que passam da borda deve usar o maior entre `art_margin_px` (o tema de agora) e
    isto, e testar com `tools/blink_probe.py theme <widget>` (há um teste nativo por widget).
    """
    return _capped_margin(loader.max_sticker_overflow(card_w, card_h), k, free)


def drop_unsupported(changes: dict, label: str) -> dict:
    """Tira de `changes` o que é comum aos temas mas não existe nos widgets (a sombra do cartão: a janela do widget
    não tem margem para ela), com aviso. Devolve o próprio `changes`."""
    if changes.pop("shadow", None) is not None:
        with issue_scope(label=label):
            report_issue("'shadow' não existe nos widgets (a janela tem o tamanho exato do cartão): ignorada")
    return changes


def widget_stickers(stickers: tuple[Sticker, ...], label: str) -> tuple[Sticker, ...]:
    """Converte a camada "behind" (inexistente nos widgets) em "below"."""
    if not any(st.layer == "behind" for st in stickers):
        return stickers
    with issue_scope(label=label):
        report_issue("'layer': 'behind' não existe nos widgets (não há espaço atrás do cartão): usando 'below'")
    return tuple(replace(st, layer="below") if st.layer == "behind" else st for st in stickers)


def parse_bool(data: dict, key: str, default: bool, label: str) -> bool:
    if key not in data:
        return default
    value = data[key]
    if isinstance(value, bool):
        return value
    with issue_scope(label=label):
        report_issue("'%s' precisa ser true ou false, mas veio %r (usando %s)", key, value, str(default).lower())
    return default
