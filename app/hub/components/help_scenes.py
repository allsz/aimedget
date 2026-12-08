"""
Registro dos balões do "?" (HelpBadge): um item por "?" do app.

Cada item diz qual cena ilustra o balão (ou nenhuma: balão compacto, só texto), os ícones do rodapé "pilha de apps"
(opcional, só onde há uma ação clara) e se a seta do balão continua o desenho do palco (o mapa da Localização).
Os textos ficam em `app/core/i18n.py`: `<chave>` = corpo (parágrafos separados por linha em branco),
`<chave>_title` = título e `<chave>_foot` = rodapé (aceita <b>).

Um "?" novo precisa entrar aqui (o teste `tests/test_help_popover.py` confere todos os "?" das páginas).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple


@dataclass(frozen=True)
class HelpEntry:
    key: str
    scene: Optional[str] = None          # nome em help_scene_art.SCENES; None = balão compacto
    foot_icons: Tuple[str, ...] = ()     # glifos de help_scene_art.GLYPHS; vazio = sem rodapé
    bleed: bool = False                  # a seta do balão mostra o próprio desenho do palco

    @property
    def title_key(self) -> str:
        return f"{self.key}_title"

    @property
    def body_key(self) -> str:
        return self.key

    @property
    def foot_key(self) -> str:
        return f"{self.key}_foot"


HELP_ENTRIES: Dict[str, HelpEntry] = {e.key: e for e in (
    HelpEntry("music_web_compat_help", "music", ("globe", "note", "desk")),
    HelpEntry("anchor_card_help", "anchor"),
    HelpEntry("keys_oem_osd_help", "oem", ("laptop", "gear")),
    HelpEntry("battery_overflow_help", "overflow"),
    HelpEntry("battery_sources_help", "sources", ("pad", "play")),
    HelpEntry("battery_phone_help", "phone"),
    HelpEntry("weather_cities_help", "cities"),
    HelpEntry("perf_min_layout_help", "layout"),
    HelpEntry("perf_fps_help", "fps"),
    HelpEntry("weather_win_loc_help", "location", bleed=True),
    HelpEntry("skin_switch_help"),
    HelpEntry("weather_style_help"),
    HelpEntry("weather_model_help"),
)}


def entry_for(key: str) -> Optional[HelpEntry]:
    return HELP_ENTRIES.get(key or "")
