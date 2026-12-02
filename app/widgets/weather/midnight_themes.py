"""
Temas visuais da skin Midnight do Weather Widget (Classic e Sky Hours).

`sky_hours` interpola continuamente 10 paletas atmosféricas de 4 paradas ao longo do dia
(04:58 Astronomical Dawn até 23:30 Midnight), mantendo texto branco e aplicando sobreposições
climáticas limpas (all-gray em nublado/chuva forte/tempestade, diagonal superior esquerda em
chuva fraca e Celestial Peek em parcialmente nublado).
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass

from PySide6.QtGui import QColor

from app.widgets.weather import conditions as cond

CLASSIC_THEME = "classic"
SKY_HOURS_THEME = "sky_hours"
VALID_THEMES = (CLASSIC_THEME, SKY_HOURS_THEME)


@dataclass(frozen=True)
class SkyHourStop:
    minute: int                           # minutos desde 00:00 (0..1439)
    name: str
    stops: tuple[str, str, str, str]      # 0%, 33%, 67%, 100%
    sun_deg: float
    is_moon: bool
    stars: float
    orb_color: str


@dataclass(frozen=True)
class ResolvedSkyHour:
    stops: tuple[QColor, QColor, QColor, QColor]
    sun_deg: float
    is_moon: float                        # 0.0 (sol) .. 1.0 (lua)
    stars: float                          # 0.0 .. 1.0
    orb_color: QColor


# 10 céus do dia (Morning Haze escurecido para manter texto #FFFFFF legível)
SKY_HOURS: tuple[SkyHourStop, ...] = (
    SkyHourStop(4 * 60 + 58,  "Astronomical Dawn", ("#0B1026", "#1B2350", "#3A3F7A", "#6E5A93"), -18.0, True,  0.75, "#DCE5F7"),
    SkyHourStop(6 * 60 + 12,  "Blue Hour",         ("#1E2A5A", "#3E5A9A", "#8FA6CF", "#D7C3D3"),  -6.0, True,  0.25, "#EEF2FF"),
    SkyHourStop(6 * 60 + 47,  "First Light",       ("#4B5E9C", "#A58CB8", "#F2A7A0", "#FFD3A5"),   0.0, False, 0.0,  "#FFF7E0"),
    SkyHourStop(8 * 60 + 30,  "Morning Haze",      ("#5F8BB8", "#7EA2C6", "#9DB1C4", "#B5AB9C"),  18.0, False, 0.0,  "#FFFDF2"),
    SkyHourStop(12 * 60 + 4,  "High Noon",         ("#2D7FD3", "#5FA4E8", "#A9CFF3", "#E9F4FD"),  62.0, False, 0.0,  "#FFFDF5"),
    SkyHourStop(15 * 60 + 40, "Afternoon Gold",    ("#6FA3D8", "#B9C9D9", "#EBD7B1", "#F6C58A"),  31.0, False, 0.0,  "#FFF8E1"),
    SkyHourStop(17 * 60 + 55, "Golden Hour",       ("#F2C14E", "#F29A4A", "#E8644C", "#A63D55"),   6.0, False, 0.0,  "#FFF7DF"),
    SkyHourStop(18 * 60 + 22, "Sunset Fire",       ("#2B1B4A", "#8A2F5E", "#E8554A", "#FFB45E"),   0.0, False, 0.0,  "#FFF2D6"),
    SkyHourStop(18 * 60 + 48, "Dusk Violet",       ("#141B3D", "#3D2C6B", "#8C4F8E", "#E58A86"),  -8.0, True,  0.45, "#EDE9FE"),
    SkyHourStop(23 * 60 + 30, "Midnight",          ("#04060F", "#0A1024", "#14213F", "#22355E"), -52.0, True,  0.90, "#E2E8F5"),
)

_ALL_GRAY_CONDS = frozenset({
    cond.CLOUDY, cond.CLOUDY_NIGHT,
    cond.HEAVY_RAIN, cond.HEAVY_RAIN_NIGHT,
    cond.THUNDERSTORM, cond.THUNDERSTORM_NIGHT,
})

_DIAGONAL_SPLIT_CONDS = frozenset({
    cond.LIGHT_RAIN, cond.LIGHT_RAIN_NIGHT,
    cond.RAIN, cond.RAIN_NIGHT,
})

_PARTLY_CLOUDY_CONDS = frozenset({
    cond.PARTLY_CLOUDY, cond.PARTLY_CLOUDY_NIGHT,
})

_TIME_RE = re.compile(r"^(\d{1,2})(?::(\d{2})|h)$", re.IGNORECASE)


def normalize_theme(theme_id: str | None) -> str:
    return theme_id if theme_id in VALID_THEMES else CLASSIC_THEME


def is_all_gray_condition(condition: str) -> bool:
    return condition in _ALL_GRAY_CONDS


def is_diagonal_split_condition(condition: str) -> bool:
    return condition in _DIAGONAL_SPLIT_CONDS


def is_partly_cloudy_condition(condition: str) -> bool:
    return condition in _PARTLY_CLOUDY_CONDS


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _lerp_color(c1: QColor, c2: QColor, t: float) -> QColor:
    return QColor(
        int(round(_lerp(c1.red(), c2.red(), t))),
        int(round(_lerp(c1.green(), c2.green(), t))),
        int(round(_lerp(c1.blue(), c2.blue(), t))),
        int(round(_lerp(c1.alpha(), c2.alpha(), t))),
    )


def desaturate_to_gray(color: QColor, amount: float = 0.95) -> QColor:
    """Converte uma parada do céu para cinza nublado coerente com a luminosidade da hora."""
    lum = color.red() * 0.299 + color.green() * 0.587 + color.blue() * 0.114
    gray = QColor(
        int(round(min(185.0, max(28.0, lum * 0.88 + 10.0)))),
        int(round(min(192.0, max(32.0, lum * 0.91 + 12.0)))),
        int(round(min(204.0, max(40.0, lum * 0.96 + 16.0)))),
        color.alpha(),
    )
    return _lerp_color(color, gray, amount)


def sky_hours_for_minute(minute_of_day: float) -> ResolvedSkyHour:
    """Interpola suavemente as 4 paradas e metadados celestes para qualquer minuto do dia (0..1440)."""
    m = minute_of_day % 1440.0
    n = len(SKY_HOURS)
    prev_idx = n - 1
    next_idx = 0
    for i in range(n):
        if m >= SKY_HOURS[i].minute:
            prev_idx = i
            next_idx = (i + 1) % n
        else:
            break

    a = SKY_HOURS[prev_idx]
    b = SKY_HOURS[next_idx]
    span = (b.minute - a.minute) % 1440
    if span <= 0:
        t = 0.0
    else:
        dist = (m - a.minute) % 1440.0
        t = max(0.0, min(1.0, dist / float(span)))

    stops = tuple(
        _lerp_color(QColor(a.stops[i]), QColor(b.stops[i]), t)
        for i in range(4)
    )
    return ResolvedSkyHour(
        stops=stops,  # type: ignore[arg-type]
        sun_deg=_lerp(a.sun_deg, b.sun_deg, t),
        is_moon=_lerp(1.0 if a.is_moon else 0.0, 1.0 if b.is_moon else 0.0, t),
        stars=_lerp(a.stars, b.stars, t),
        orb_color=_lerp_color(QColor(a.orb_color), QColor(b.orb_color), t),
    )


def minute_for_day_view(day_view, condition: str, fallback_minute: float | None = None) -> float:
    """
    Descobre o minuto do dia para o slot selecionado:
    - se o slot for um horário ("16:00", "22h"), usa exatamente essa hora;
    - caso contrário ("Agora" ou previsão diária), usa o relógio local (ou `fallback_minute` na miniatura).
    """
    if day_view is not None:
        for text in (getattr(day_view, "full", ""), getattr(day_view, "short", "")):
            m = _TIME_RE.match((text or "").strip())
            if m:
                hh = int(m.group(1)) % 24
                mm = int(m.group(2)) if m.group(2) else 0
                return float(hh * 60 + mm)
    if fallback_minute is not None:
        return fallback_minute
    now_dt = datetime.datetime.now()
    # Se a previsão for diária noturna explícita e o relógio estiver de dia (ex.: preview de condição),
    # ou vice-versa, ainda respeitamos o relógio real no cartão vivo.
    return float(now_dt.hour * 60 + now_dt.minute)
