"""
Fundos vivos do Hub: as rampas de cor do tema Outono ("Autumn ridge"), escolhidas em mockups/autumn-ridge-theme.html.

Só dados (sem Qt): `app/hub/theme.py` usa a cor do topo na barra de título e `components/dot_field.py` desenha o
degradê e os losangos. Cada modo tem dois fundos: "full" (Destacado, o pôr do sol inteiro) e "night" (Discreto).
"""

from dataclasses import dataclass

FULL = "full"
NIGHT = "night"
BACKDROPS = (FULL, NIGHT)

Stops = tuple[tuple[float, str], ...]


@dataclass(frozen=True)
class Ramp:
    bg: Stops                               # degradê do fundo (0 = topo da janela, 1 = base)
    dots: Stops                             # cor dos losangos
    sizes: tuple[tuple[float, float], ...]  # raio do losango, em fração da célula
    hot: str                                # cor do losango perto do mouse
    card: tuple[int, int, int, float]       # película do cartão sobre o degradê (r, g, b, opacidade)


_LIGHT_SIZES = ((0.0, 0.07), (0.4, 0.20), (0.75, 0.33), (1.0, 0.40))
_DARK_SIZES = ((0.0, 0.06), (0.15, 0.11), (0.45, 0.20), (0.75, 0.32), (0.9, 0.40), (1.0, 0.30))
_OLED_SIZES = ((0.0, 0.06), (0.4, 0.14), (0.8, 0.30), (1.0, 0.38))
_LIGHT_CARD = (255, 250, 242, 0.86)
_DARK_CARD = (36, 22, 15, 0.84)
_OLED_CARD = (8, 5, 4, 0.86)

RAMPS: dict[tuple[str, str], Ramp] = {
    ("autumn_light", FULL): Ramp(
        ((0.0, "#FFF8EC"), (0.35, "#FBEBD3"), (0.65, "#F3D6AE"), (0.88, "#EAC08C"), (1.0, "#D99B68")),
        ((0.0, "#F3DDBF"), (0.4, "#EAC08C"), (0.7, "#D9A06C"), (0.88, "#D38D5C"), (1.0, "#B4683E")),
        _LIGHT_SIZES, "#A45631", _LIGHT_CARD),
    ("autumn_light", NIGHT): Ramp(
        ((0.0, "#FFF8EC"), (1.0, "#F6E2C4")), ((0.0, "#F6E6CE"), (1.0, "#DDB488")),
        _LIGHT_SIZES, "#A45631", _LIGHT_CARD),
    ("autumn_dark", FULL): Ramp(
        ((0.0, "#24160F"), (0.22, "#321B12"), (0.45, "#5D2E1C"), (0.66, "#8A4528"), (0.78, "#A45631"),
         (0.9, "#D38D5C"), (1.0, "#EAC08C")),
        ((0.0, "#5D2E1C"), (0.3, "#8A4A2C"), (0.5, "#B4683E"), (0.7, "#D9965F"), (0.85, "#F0C48E"), (1.0, "#FFE6BE")),
        _DARK_SIZES, "#FFE9C4", _DARK_CARD),
    ("autumn_dark", NIGHT): Ramp(
        ((0.0, "#1C110B"), (0.6, "#24160F"), (1.0, "#43241A")), ((0.0, "#33201A"), (1.0, "#7A4028")),
        _DARK_SIZES, "#FFE9C4", _DARK_CARD),
    ("autumn_oled", FULL): Ramp(
        ((0.0, "#000000"), (0.4, "#0B0503"), (0.62, "#24160F"), (0.82, "#5D2E1C"), (1.0, "#A45631")),
        ((0.0, "#24160F"), (0.35, "#5D2E1C"), (0.6, "#A45631"), (0.85, "#D38D5C"), (1.0, "#EAC08C")),
        _OLED_SIZES, "#FFE0B0", _OLED_CARD),
    ("autumn_oled", NIGHT): Ramp(
        ((0.0, "#000000"), (1.0, "#120906")), ((0.0, "#241511"), (1.0, "#4B2A1C")),
        _OLED_SIZES, "#FFE0B0", _OLED_CARD),
}


def ramp_for(mode: str, backdrop: str) -> Ramp | None:
    return RAMPS.get((mode, backdrop))


def _segment(stops, pos: float):
    """(parada antes, parada depois, fração entre elas) para `pos`."""
    lo = stops[0]
    for hi in stops[1:]:
        if pos <= hi[0]:
            return lo, hi, max(0.0, (pos - lo[0]) / (hi[0] - lo[0]))
        lo = hi
    return lo, lo, 0.0


def rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def sample_color(stops: Stops, pos: float) -> tuple[float, float, float]:
    """Cor (r, g, b) da rampa em `pos` (0..1)."""
    lo, hi, f = _segment(stops, pos)
    return tuple(a + (b - a) * f for a, b in zip(rgb(lo[1]), rgb(hi[1])))


def sample_size(stops, pos: float) -> float:
    lo, hi, f = _segment(stops, pos)
    return lo[1] + (hi[1] - lo[1]) * f
