"""
Luminância e contraste (WCAG 2.x): a única fonte dessa conta no app.

Quem precisa decidir "tinta clara ou escura sobre este fundo" (alça de redimensionamento, destaque do Hub, OSD de
volume) usa estas funções, em vez de reescrever a fórmula com outro limiar. O núcleo é Python puro (canais 0..1 ou
hex), então `app/hub/theme.py` continua sem depender do Qt; `image_luminance` só usa os métodos de uma `QImage`.
"""

from __future__ import annotations

_R, _G, _B = 0.2126, 0.7152, 0.0722   # pesos da luminância relativa (sRGB / WCAG)


def srgb_to_linear(c: float) -> float:
    """Canal sRGB (0..1) para luz linear."""
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(r: float, g: float, b: float) -> float:
    """Luminância relativa (0 = preto, 1 = branco) de canais sRGB em 0..1."""
    return _R * srgb_to_linear(r) + _G * srgb_to_linear(g) + _B * srgb_to_linear(b)


def luminance_of(color) -> float:
    """Luminância de um `QColor` (ou de qualquer objeto com redF/greenF/blueF) ou de um hex '#RRGGBB'."""
    if isinstance(color, str):
        c = color.lstrip("#")
        return relative_luminance(int(c[0:2], 16) / 255, int(c[2:4], 16) / 255, int(c[4:6], 16) / 255)
    return relative_luminance(color.redF(), color.greenF(), color.blueF())


def contrast_between(la: float, lb: float) -> float:
    """Razão de contraste WCAG (1..21) entre duas luminâncias."""
    hi, lo = (la, lb) if la >= lb else (lb, la)
    return (hi + 0.05) / (lo + 0.05)


def contrast_ratio(a, b) -> float:
    """Razão de contraste WCAG entre duas cores (hex ou `QColor`)."""
    return contrast_between(luminance_of(a), luminance_of(b))


_LSTAR_EPS = 216.0 / 24389.0   # (6/29)^3 — limiar linear da escala CIE L*
_LSTAR_K = 24389.0 / 27.0      # (29/3)^3


def lightness_lstar(color) -> float:
    """Luminosidade perceptual CIE L* (0 = preto, 100 = branco).

    A razão WCAG `(L1 + 0,05) / (L2 + 0,05)` fica quase cega perto do preto por causa do `+0,05`, onde superfícies
    escuras colapsam em monitores sem calibração. `L*` mantém a escala perceptual uniforme do preto ao branco."""
    y = luminance_of(color)
    return 116.0 * (y ** (1.0 / 3.0)) - 16.0 if y > _LSTAR_EPS else _LSTAR_K * y


def lightness_diff(a, b) -> float:
    """Distância perceptual em CIE L* entre duas cores (0..100)."""
    return abs(lightness_lstar(a) - lightness_lstar(b))


def pick_ink(background: float, light: float, dark: float, current: str | None = None,
             hysteresis: float = 1.0, tie: float | None = None) -> str:
    """'light' ou 'dark': a tinta (pelas luminâncias) com mais contraste sobre o fundo `background`.

    `current` + `hysteresis` (> 1) evitam a troca de lado por pouco: a outra tinta só vence se contrastar
    `hysteresis` vezes mais. Útil quando o fundo é vivo (capa de álbum, céu animado) e passa perto do empate.

    `tie`: luminância do fundo em que as duas empatam, no lugar do empate da fórmula (~0,18 a 0,22). A razão da WCAG
    favorece demais a tinta escura nos tons médios (cinza de nuvem, roxo vivo); quem desenha algo pequeno ali pode
    levar o empate mais para o claro, e o resto da conta (histerese) continua a mesma."""
    c_light = contrast_between(background, light)
    c_dark = contrast_between(background, dark)
    if tie is not None:
        c_light *= contrast_between(tie, dark) / contrast_between(tie, light)
    if current == "light":
        return "dark" if c_dark > c_light * hysteresis else "light"
    if current == "dark":
        return "light" if c_light > c_dark * hysteresis else "dark"
    return "light" if c_light >= c_dark else "dark"


def image_luminance(image, max_samples: int = 24, min_coverage: float = 0.35) -> float | None:
    """Luminância média dos pixels de uma `QImage`, ponderada pela opacidade de cada um.

    Pixels transparentes (fora do cartão, na folga da sombra) quase não pesam. Se a área for quase toda
    transparente (cobertura média abaixo de `min_coverage`), não há fundo para julgar: devolve None.
    Amostra no máximo `max_samples` x `max_samples` pontos, para custar pouco em qualquer tamanho."""
    if image is None or image.isNull() or image.width() <= 0 or image.height() <= 0:
        return None
    w, h = image.width(), image.height()
    step_x = max(1, w // max_samples)
    step_y = max(1, h // max_samples)
    total = weight = 0.0
    count = 0
    for y in range(0, h, step_y):
        for x in range(0, w, step_x):
            c = image.pixelColor(x, y)
            a = c.alphaF()
            count += 1
            if a <= 0.0:
                continue
            total += a * relative_luminance(c.redF(), c.greenF(), c.blueF())
            weight += a
    if count == 0 or weight / count < min_coverage:
        return None
    return total / weight
