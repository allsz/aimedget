"""
Novidades da versão: o que o modal "Novidades" (`components/whats_new_modal.py`) mostra depois de uma atualização.
Protótipo aprovado: `mockups/whats-new-modal.html`.

Cada versão com novidades tem um `Release`:
- `highlights`: os destaques com palco (o que mudou e se VÊ: skins, balões...). Cada um aponta um palco de
  `components/whats_new_stages.py` (`stage`) e as chaves do título e do texto.
- `extras`: "Também nesta versão", linhas compactas (ícone, título, uma frase) para o que não tem visual.
- `changelog`: a lista completa ("Ver todas as mudanças"), em grupos (Novo, Desempenho, Correções).
Os textos ficam em `app/core/i18n.py`.

Regras de quando mostrar (`pending_release`):
- uma vez por versão (a chave é "maior.menor": uma correção 1.4.1 não mostra de novo o modal da 1.4);
- nunca na primeira instalação (não há "novo" para quem acabou de chegar);
- quem pulou versões vê só a última.
O Hub também reabre o modal pelo botão "Novidades" em Geral > Atualizações.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional, Tuple

from app.core.version import __version__

SEEN_KEY = "whats_new_seen"          # em settings.json: a última versão cujas novidades o usuário já viu
FORCE_ENV = "AIMEDGET_WHATS_NEW"     # =1: mostra o modal na próxima abertura do Hub (para testar antes de lançar)


@dataclass(frozen=True)
class Highlight:
    stage: str           # "skins" | "help"
    title_key: str
    body_key: str


@dataclass(frozen=True)
class Extra:
    icon: str            # "bolt" | "phone" (ícones desenhados em whats_new_modal.py)
    title_key: str
    body_key: str


@dataclass(frozen=True)
class Release:
    key: str                                   # "1.4"
    date_key: str                              # mês e ano já traduzidos ("dezembro de 2026")
    highlights: Tuple[Highlight, ...]
    extras: Tuple[Extra, ...] = ()
    changelog: Tuple[Tuple[str, Tuple[str, ...]], ...] = ()   # (título do grupo, itens)


RELEASES: Tuple[Release, ...] = (
    Release(
        key="1.4",
        date_key="wn_1_4_date",
        highlights=(
            Highlight("skins", "wn_1_4_skins_title", "wn_1_4_skins_body"),
            Highlight("help", "wn_1_4_help_title", "wn_1_4_help_body"),
        ),
        extras=(
            Extra("bolt", "wn_1_4_perf_title", "wn_1_4_perf_body"),
            Extra("phone", "wn_1_4_pair_title", "wn_1_4_pair_body"),
        ),
        changelog=(
            ("wn_group_new", ("wn_1_4_cl_new_1", "wn_1_4_cl_new_2", "wn_1_4_cl_new_3", "wn_1_4_cl_new_4",
                              "wn_1_4_cl_new_5", "wn_1_4_cl_new_6", "wn_1_4_cl_new_7", "wn_1_4_cl_new_8",
                              "wn_1_4_cl_new_9", "wn_1_4_cl_new_10", "wn_1_4_cl_new_11", "wn_1_4_cl_new_12")),
            ("wn_group_perf", ("wn_1_4_cl_perf_1", "wn_1_4_cl_perf_2", "wn_1_4_cl_perf_3", "wn_1_4_cl_perf_4",
                               "wn_1_4_cl_perf_5", "wn_1_4_cl_perf_6", "wn_1_4_cl_perf_7", "wn_1_4_cl_perf_8")),
            ("wn_group_fixes", ("wn_1_4_cl_fix_1", "wn_1_4_cl_fix_2", "wn_1_4_cl_fix_3", "wn_1_4_cl_fix_4",
                                "wn_1_4_cl_fix_5", "wn_1_4_cl_fix_6", "wn_1_4_cl_fix_7", "wn_1_4_cl_fix_8",
                                "wn_1_4_cl_fix_9", "wn_1_4_cl_fix_10", "wn_1_4_cl_fix_11", "wn_1_4_cl_fix_12",
                                "wn_1_4_cl_fix_13", "wn_1_4_cl_fix_14")),
        ),
    ),
)


def release_key(version: str) -> str:
    """ "1.4.2" -> "1.4" """
    parts = (version or "").strip().lstrip("v").split(".")
    return ".".join(parts[:2])


def _as_tuple(key: str) -> tuple:
    out = []
    for part in key.split("."):
        try:
            out.append(int(part))
        except ValueError:
            out.append(0)
    return tuple(out)


def release_for(key: str) -> Optional[Release]:
    return next((r for r in RELEASES if r.key == key), None)


def latest_release() -> Optional[Release]:
    """As novidades mais recentes (o botão "Novidades" do Hub abre estas)."""
    return max(RELEASES, key=lambda r: _as_tuple(r.key), default=None)


def pending_release(seen: Optional[str], fresh_install: bool, version: str = __version__,
                    forced: bool = False) -> Optional[Release]:
    """O `Release` a mostrar agora, ou None.

    `seen`: a chave da última versão já vista (None = nunca registrada). `fresh_install`: não havia configurações
    quando o app abriu (primeira instalação). `forced`: mostra as últimas novidades mesmo assim (teste)."""
    if forced:
        return latest_release()
    if fresh_install:
        return None
    rel = release_for(release_key(version))
    if rel is None:
        return None
    if seen is not None and _as_tuple(seen) >= _as_tuple(rel.key):
        return None
    return rel


def forced_by_env() -> bool:
    return os.environ.get(FORCE_ENV, "").strip() not in ("", "0")


def take_pending(config) -> Optional[Release]:
    """Decide se o modal abre agora e já marca como visto (uma vez por versão, mesmo que o usuário feche na hora).
    Na primeira instalação só registra a versão atual, para a próxima atualização mostrar as novidades dela."""
    seen = config.get_whats_new_seen()
    fresh = bool(getattr(config, "fresh_install", False))
    rel = pending_release(seen, fresh, version=__version__, forced=forced_by_env())
    current = release_key(__version__)
    if rel is not None:
        newest = max((_as_tuple(rel.key), rel.key), (_as_tuple(current), current))[1]
        config.set_whats_new_seen(newest)
    elif seen is None or _as_tuple(seen) < _as_tuple(current):
        config.set_whats_new_seen(current)
    return rel
