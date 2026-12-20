"""
Estado, agrupamento por extensão e molas criticamente amortecidas do File Tray Widget.

- Sem dependências de Win32 nem de pintura: lógica pura e testável sem janela na tela.
- Molas em Euler semi-implícito (4 subpassos, ζ >= 1.05): frenagem sem overshoot.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Iterable, Optional

from app.core.i18n import t
from app.widgets.file_tray.tray_archive import (
    ARCHIVE_FORMAT_ZIP,
    SUPPORTED_ARCHIVE_FORMATS,
    is_managed_archive_path,
)

DEFAULT_SHAPE = (280.0, 252.0)
FREE_MIN_SHAPE = (144.0, 64.0)
FREE_MAX_SHAPE = (640.0, 540.0)

VIEW_FAN = "fan"
VIEW_HYBRID = "hybrid"

ARCHIVE_IDLE = "idle"
ARCHIVE_PICK_FORMAT = "pick_format"
ARCHIVE_NAMING = "naming"
ARCHIVE_COMPRESSING = "compressing"

MAX_VISIBLE_GROUPS = 4

# Paleta de acento sutil por extensão (pontos identificadores)
EXT_ACCENTS: dict[str, str] = {
    "PDF": "#EF5350",
    "PNG": "#42A5F5",
    "JPG": "#42A5F5",
    "JPEG": "#42A5F5",
    "WEBP": "#26C6DA",
    "SVG": "#26C6DA",
    "GIF": "#29B6F6",
    "FIG": "#AB47BC",
    "PSD": "#5C6BC0",
    "AI": "#FF7043",
    "MP4": "#FFA726",
    "MOV": "#FFA726",
    "MKV": "#FFA726",
    "MP3": "#EC407A",
    "WAV": "#EC407A",
    "XLS": "#66BB6A",
    "XLSX": "#66BB6A",
    "CSV": "#66BB6A",
    "DOC": "#42A5F5",
    "DOCX": "#42A5F5",
    "PPT": "#FF7043",
    "PPTX": "#FF7043",
    "TXT": "#90A4AE",
    "MD": "#90A4AE",
    "ZIP": "#8D6E63",
    "RAR": "#8D6E63",
    "7Z": "#8D6E63",
    "TGZ": "#8D6E63",
    "TAR": "#8D6E63",
    "GZ": "#8D6E63",
    "DIR": "#FFB74D",
}


def norm_key(path: str) -> str:
    """Chave normalizada para deduplicação e seleção (case-insensitive no Windows)."""
    return os.path.normcase(os.path.normpath(str(path)))


def ext_label_for(path: str, is_dir: bool = False) -> str:
    """Rótulo curto da extensão (até 4 caracteres) para o mini-card."""
    if is_dir:
        return "DIR"
    if str(path).lower().endswith(".tar.gz"):
        return "TGZ"
    _, raw_ext = os.path.splitext(path)
    clean = raw_ext.lstrip(".").upper()
    if not clean:
        return "FILE"
    # Encurta extensões longas mantendo clareza (XLSX -> XLS, DOCX -> DOC, JPEG -> JPG)
    aliases = {"XLSX": "XLS", "DOCX": "DOC", "PPTX": "PPT", "JPEG": "JPG"}
    clean = aliases.get(clean, clean)
    return clean[:4]


def ext_accent_hex(ext: str) -> str:
    return EXT_ACCENTS.get(ext.upper(), "#8A8A8A")


def format_size(size_bytes: int, is_dir: bool = False) -> str:
    """Formata o tamanho de arquivo em texto curto (ex.: '2.6 MB', '840 KB')."""
    if is_dir and size_bytes <= 0:
        return t("file_tray_folder")
    b = max(0, int(size_bytes))
    if b < 1024:
        return f"{b} B"
    kb = b / 1024.0
    if kb < 1024.0:
        return f"{kb:.0f} KB" if kb >= 100 else f"{kb:.1f} KB"
    mb = kb / 1024.0
    if mb < 1024.0:
        return f"{mb:.1f} MB"
    gb = mb / 1024.0
    return f"{gb:.2f} GB"


@dataclass
class TrayItem:
    path: str
    name: str
    ext: str
    size_bytes: int
    is_dir: bool = False
    missing: bool = False
    is_generated_archive: bool = False

    @property
    def key(self) -> str:
        return norm_key(self.path)


def item_from_path(path: str, is_generated_archive: Optional[bool] = None) -> TrayItem:
    """Cria um `TrayItem` inspecionando o caminho no disco (sem falhar se indisponível)."""
    cleaned = os.path.normpath(str(path))
    name = os.path.basename(cleaned.rstrip("\\/")) or cleaned
    exists = os.path.exists(cleaned)
    is_dir = os.path.isdir(cleaned) if exists else False
    size_bytes = 0
    if exists and not is_dir:
        try:
            size_bytes = int(os.path.getsize(cleaned))
        except OSError:
            size_bytes = 0
    generated = is_managed_archive_path(cleaned) if is_generated_archive is None else bool(is_generated_archive)
    return TrayItem(
        path=cleaned,
        name=name,
        ext=ext_label_for(cleaned, is_dir=is_dir),
        size_bytes=size_bytes,
        is_dir=is_dir,
        missing=not exists,
        is_generated_archive=generated,
    )


@dataclass
class ExtGroup:
    ext: str
    items: list[TrayItem] = field(default_factory=list)
    count: int = 0
    total_bytes: int = 0
    is_overflow: bool = False
    overflow_types: int = 0


def group_items(items: list[TrayItem], max_cards: int = MAX_VISIBLE_GROUPS) -> list[ExtGroup]:
    """Agrupa arquivos por extensão mantendo a ordem de chegada; excedente vira card '+N'."""
    by_ext: dict[str, ExtGroup] = {}
    for item in items:
        grp = by_ext.get(item.ext)
        if grp is None:
            grp = ExtGroup(ext=item.ext)
            by_ext[item.ext] = grp
        grp.items.append(item)
        grp.count += 1
        grp.total_bytes += max(0, item.size_bytes)

    groups = list(by_ext.values())
    if len(groups) <= max_cards or max_cards < 2:
        return groups

    head = groups[: max_cards - 1]
    tail = groups[max_cards - 1 :]
    overflow_items: list[TrayItem] = []
    overflow_bytes = 0
    for g in tail:
        overflow_items.extend(g.items)
        overflow_bytes += g.total_bytes
    head.append(
        ExtGroup(
            ext=f"+{len(tail)}",
            items=overflow_items,
            count=len(overflow_items),
            total_bytes=overflow_bytes,
            is_overflow=True,
            overflow_types=len(tail),
        )
    )
    return head


class DampedSpring:
    """
    Mola criticamente/super-amortecida (Euler semi-implícito, massa 1, 4 subpassos).
    Com `zeta >= 1.05`, assenta no alvo sem overshoot.
    """

    def __init__(self, value: float = 0.0, tau: float = 0.28, zeta: float = 1.08, eps: float = 1e-3):
        self.x = float(value)
        self.v = 0.0
        self.target = float(value)
        self.tau = max(0.05, float(tau))
        self.zeta = max(1.0, float(zeta))
        self.eps = float(eps)

    def set(self, target: float, animate: bool = True):
        self.target = float(target)
        if not animate:
            self.snap(self.target)

    def snap(self, value: float):
        self.x = float(value)
        self.target = float(value)
        self.v = 0.0

    def active(self) -> bool:
        return abs(self.x - self.target) > self.eps or abs(self.v) > self.eps * 4.0

    def step(self, dt: float):
        if not self.active():
            self.x = self.target
            self.v = 0.0
            return
        dt = max(0.0, min(0.05, float(dt)))
        omega = 4.2 / self.tau
        k = omega * omega
        c = 2.0 * self.zeta * omega
        h = dt / 4.0
        x, v, target = self.x, self.v, self.target
        for _ in range(4):
            a = -k * (x - target) - c * v
            v += a * h
            x += v * h
        self.x, self.v = x, v
        if not self.active():
            self.x = self.target
            self.v = 0.0


class FileTrayState:
    """Estado vivo do cartão da Bandeja de Arquivos."""

    def __init__(self, animated: bool = True, view_mode: str = VIEW_FAN):
        self.animated = bool(animated)
        self.items: list[TrayItem] = []
        self.selected_keys: set[str] = set()
        self.view_mode: str = VIEW_HYBRID if view_mode == VIEW_HYBRID else VIEW_FAN

        # Molas de transição (todas sem overshoot)
        self.mode_blend = DampedSpring(1.0 if self.view_mode == VIEW_HYBRID else 0.0, tau=0.28, zeta=1.08)
        self.hover_spread = DampedSpring(0.0, tau=0.24, zeta=1.08)
        self.drop_glow = DampedSpring(0.0, tau=0.20, zeta=1.08)
        self.enter_pop = DampedSpring(1.0, tau=0.28, zeta=1.08)
        self.scroll = DampedSpring(0.0, tau=0.18, zeta=1.10, eps=0.25)

        # Molas de foco por card (crescimento sutil + elevação + borda suave, ~240ms sem overshoot)
        self.card_hover: list[DampedSpring] = [
            DampedSpring(0.0, tau=0.24, zeta=1.08, eps=0.004) for _ in range(MAX_VISIBLE_GROUPS)
        ]
        self.tray_hover = DampedSpring(0.0, tau=0.24, zeta=1.08, eps=0.004)

        # Animação de limpar ("Limpar"): sobe levemente, desce em fade (KeyLock) e botão laranja encolhe ao centro
        self.clear_anim_t: float = 1.0          # 0..1 enquanto rodando; >= 1.0 inativo
        self.clear_anim_dur: float = 0.36
        self.clear_snapshot: list[TrayItem] = []
        self.clear_snapshot_mode: str = self.view_mode
        self.clear_snapshot_selected: set[str] = set()

        # Lado das 2 bolinhas verticais (encostadas na borda mais próxima da tela: 'right' ou 'left')
        self.edge_side: str = "right"

        # Estado de compressão inline no rodapé (idle -> pick_format -> naming -> compressing)
        self.archive_phase: str = ARCHIVE_IDLE
        self.archive_format: str = ARCHIVE_FORMAT_ZIP
        self.archive_progress: float = 0.0
        self.archive_error: str = ""
        self.archive_error_t: float = 0.0
        self.archive_morph = DampedSpring(0.0, tau=0.20, zeta=1.08, eps=0.004)
        self.archive_progress_spring = DampedSpring(0.0, tau=0.14, zeta=1.10, eps=0.004)

        # Estado de interação / hover
        self.hovered_card: int = -1          # índice no leque (modo fan)
        self.hovered_row: int = -1           # índice na lista (modo hybrid)
        self.hovered_row_remove: int = -1    # botão × da linha
        self.hovered_batch: bool = False     # botão "Arrastar lote" / bandeja superior
        self.hovered_clear: bool = False     # botão "Limpar"
        self.hovered_dot: int = -1           # 0 = bolinha Leque, 1 = bolinha Híbrido
        self.hovered_mode_rail: bool = False # faixa lateral de hover+scroll das bolinhas
        self.hovered_zip_btn: bool = False   # botão compacto de comprimir (rodapé/cabeçalho)
        self.hovered_fmt_idx: int = -1       # 0 = ZIP, 1 = TAR.GZ no pick_format
        self.hovered_archive_confirm: bool = False
        self.hovered_archive_cancel: bool = False
        self.drop_active: bool = False       # drag externo passando por cima do cartão
        self.max_scroll: float = 0.0

    # --- Gestão de arquivos ---

    def add_items(self, new_items: Iterable[TrayItem], animate: bool = True) -> list[TrayItem]:
        existing = {it.key for it in self.items}
        added: list[TrayItem] = []
        for item in new_items:
            if item.key in existing:
                continue
            existing.add(item.key)
            self.items.append(item)
            added.append(item)
        if added:
            # Novo item entrando cancela eventual saída de limpeza em andamento
            self.clear_anim_t = 1.0
            self.clear_snapshot.clear()
            if animate and self.animated:
                self.enter_pop.snap(0.76)
                self.enter_pop.set(1.0, animate=True)
            else:
                self.enter_pop.snap(1.0)
        return added

    def add_paths(self, paths: Iterable[str], animate: bool = True) -> list[TrayItem]:
        built = [item_from_path(p) for p in paths if str(p).strip()]
        return self.add_items(built, animate=animate)

    def remove_path(self, path: str) -> bool:
        key = norm_key(path)
        before = len(self.items)
        self.items = [it for it in self.items if it.key != key]
        self.selected_keys.discard(key)
        self._clamp_scroll()
        return len(self.items) != before

    def remove_at(self, index: int) -> bool:
        if 0 <= index < len(self.items):
            key = self.items[index].key
            del self.items[index]
            self.selected_keys.discard(key)
            self._clamp_scroll()
            return True
        return False

    def remove_selected(self) -> int:
        if not self.selected_keys:
            return 0
        before = len(self.items)
        self.items = [it for it in self.items if it.key not in self.selected_keys]
        self.selected_keys.clear()
        self._clamp_scroll()
        return before - len(self.items)

    def clear(self, animate: bool = True) -> bool:
        if not self.items:
            return False
        if animate and self.animated:
            self.clear_snapshot = list(self.items)
            self.clear_snapshot_mode = self.view_mode
            self.clear_snapshot_selected = set(self.selected_keys)
            self.clear_anim_t = 0.0
        else:
            self.clear_snapshot.clear()
            self.clear_anim_t = 1.0
        self.items.clear()
        self.selected_keys.clear()
        self.hovered_card = -1
        self.hovered_row = -1
        self.hovered_row_remove = -1
        self.hovered_batch = False
        self.hovered_clear = False
        self.hovered_mode_rail = False
        self.hovered_zip_btn = False
        self.hovered_fmt_idx = -1
        self.hovered_archive_confirm = False
        self.hovered_archive_cancel = False
        self.archive_phase = ARCHIVE_IDLE
        self.archive_progress = 0.0
        self.archive_error = ""
        self.archive_error_t = 0.0
        self.archive_morph.snap(0.0)
        self.archive_progress_spring.snap(0.0)
        for sp in self.card_hover:
            sp.set(0.0, animate=False)
        self.tray_hover.set(0.0, animate=False)
        self.scroll.snap(0.0)
        return True

    def is_clearing(self) -> bool:
        return bool(self.clear_snapshot) and self.clear_anim_t < 1.0

    def refresh_missing_flags(self):
        for item in self.items:
            item.missing = not os.path.exists(item.path)

    def serialize_paths(self) -> list[str]:
        return [it.path for it in self.items]

    # --- Máquina de estados de compressão inline ---

    def is_archive_active(self) -> bool:
        return self.archive_phase != ARCHIVE_IDLE

    def begin_archive_pick(self) -> bool:
        if not self.items or self.archive_phase == ARCHIVE_COMPRESSING:
            return False
        self.archive_error = ""
        self.archive_error_t = 0.0
        self.archive_phase = ARCHIVE_PICK_FORMAT
        self.archive_morph.set(1.0, animate=self.animated)
        self.hovered_zip_btn = False
        self.hovered_batch = False
        return True

    def select_archive_format(self, fmt: str) -> bool:
        if fmt not in SUPPORTED_ARCHIVE_FORMATS or self.archive_phase == ARCHIVE_COMPRESSING:
            return False
        self.archive_error = ""
        self.archive_error_t = 0.0
        self.archive_format = fmt
        self.archive_phase = ARCHIVE_NAMING
        self.archive_morph.set(1.0, animate=self.animated)
        self.hovered_fmt_idx = -1
        return True

    def begin_archive_compressing(self):
        self.archive_error = ""
        self.archive_error_t = 0.0
        self.archive_phase = ARCHIVE_COMPRESSING
        self.archive_progress = 0.0
        self.archive_progress_spring.snap(0.0)
        self.archive_morph.set(1.0, animate=self.animated)
        self.hovered_archive_confirm = False
        self.hovered_fmt_idx = -1

    def set_archive_progress(self, frac: float):
        clamped = max(0.0, min(1.0, float(frac)))
        self.archive_progress = clamped
        self.archive_progress_spring.set(clamped, animate=self.animated)

    def finish_archive_flow(self):
        self.archive_phase = ARCHIVE_IDLE
        self.archive_progress = 0.0
        self.archive_progress_spring.snap(0.0)
        self.archive_morph.set(0.0, animate=self.animated)
        self.hovered_fmt_idx = -1
        self.hovered_archive_confirm = False
        self.hovered_archive_cancel = False

    def set_archive_error(self, message: str, duration_s: float = 2.6):
        self.finish_archive_flow()
        self.archive_error = str(message or "").strip()
        self.archive_error_t = max(0.5, float(duration_s)) if self.archive_error else 0.0

    def replace_items_with_archive(
        self,
        source_keys: Iterable[str],
        archive_path: str,
        animate: bool = True,
    ) -> TrayItem:
        """
        Substitui apenas os itens compactados (`source_keys`) pelo arquivo gerado,
        mantendo intactos quaisquer arquivos não selecionados na bandeja.
        """
        remove_set = {str(k) for k in source_keys}
        archive_item = item_from_path(archive_path, is_generated_archive=True)

        insert_idx: Optional[int] = None
        kept: list[TrayItem] = []
        for it in self.items:
            if it.key in remove_set or it.key == archive_item.key:
                if insert_idx is None:
                    insert_idx = len(kept)
                continue
            kept.append(it)

        if insert_idx is None:
            kept.append(archive_item)
        else:
            kept.insert(insert_idx, archive_item)

        self.items = kept
        self.selected_keys = {archive_item.key} if len(self.items) > 1 else set()
        self._clamp_scroll()
        if animate and self.animated:
            self.enter_pop.snap(0.78)
            self.enter_pop.set(1.0, animate=True)
        else:
            self.enter_pop.snap(1.0)
        return archive_item

    # --- Seleção ---

    def is_selected(self, item: TrayItem) -> bool:
        return item.key in self.selected_keys

    def toggle_select(self, item: TrayItem):
        key = item.key
        if key in self.selected_keys:
            self.selected_keys.remove(key)
        else:
            self.selected_keys.add(key)

    def is_group_selected(self, group: ExtGroup) -> bool:
        return bool(group.items) and all(it.key in self.selected_keys for it in group.items)

    def toggle_group_select(self, group: ExtGroup):
        if self.is_group_selected(group):
            for it in group.items:
                self.selected_keys.discard(it.key)
        else:
            for it in group.items:
                self.selected_keys.add(it.key)

    def select_all(self):
        self.selected_keys = {it.key for it in self.items}

    def clear_selection(self):
        self.selected_keys.clear()

    def all_selected(self) -> bool:
        return bool(self.items) and len(self.selected_keys) >= len(self.items)

    def selected_items(self) -> list[TrayItem]:
        if not self.selected_keys:
            return []
        return [it for it in self.items if it.key in self.selected_keys]

    def active_drag_items(self) -> list[TrayItem]:
        """Itens prontos para arraste em lote: os selecionados, ou todos caso nenhum esteja marcado."""
        chosen = self.selected_items() or list(self.items)
        return [it for it in chosen if not it.missing] or chosen

    def total_bytes(self, items: Optional[list[TrayItem]] = None) -> int:
        src = self.items if items is None else items
        return sum(max(0, it.size_bytes) for it in src)

    # --- Modo de exibição (Leque Vivo <-> Híbrido) ---

    def set_view_mode(self, mode: str, animate: bool = True) -> bool:
        target_mode = VIEW_HYBRID if mode == VIEW_HYBRID else VIEW_FAN
        if target_mode == self.view_mode:
            return False
        self.view_mode = target_mode
        self.mode_blend.set(1.0 if target_mode == VIEW_HYBRID else 0.0, animate=animate and self.animated)
        return True

    def toggle_view_mode(self, animate: bool = True) -> str:
        nxt = VIEW_HYBRID if self.view_mode == VIEW_FAN else VIEW_FAN
        self.set_view_mode(nxt, animate=animate)
        return self.view_mode

    def set_hovered(self, hovered: bool):
        self.hover_spread.set(1.0 if hovered else 0.0, animate=self.animated)

    def set_hovered_card(self, index: int):
        self.hovered_card = int(index)
        for i, sp in enumerate(self.card_hover):
            sp.set(1.0 if i == self.hovered_card else 0.0, animate=self.animated)

    def set_hovered_batch(self, hovered: bool):
        self.hovered_batch = bool(hovered)
        self.tray_hover.set(1.0 if self.hovered_batch else 0.0, animate=self.animated)

    def set_drop_active(self, active: bool):
        self.drop_active = bool(active)
        self.drop_glow.set(1.0 if self.drop_active else 0.0, animate=self.animated)

    # --- Rolagem da lista (limitada aos extremos, sem wrap-around) ---

    def scroll_by(self, delta_px: float) -> bool:
        """Move o alvo de rolagem dentro de `[0, max_scroll]`; retorna True se houve deslocamento."""
        if self.max_scroll <= 0.5:
            return False
        cur = self.scroll.target
        clamped = max(0.0, min(self.max_scroll, float(cur + delta_px)))
        if abs(clamped - cur) <= 1e-4:
            return False
        self.scroll.set(clamped, animate=self.animated)
        return True

    def set_scroll_target(self, target: float):
        clamped = max(0.0, min(self.max_scroll, float(target)))
        self.scroll.set(clamped, animate=self.animated)

    def _clamp_scroll(self):
        if self.scroll.target > self.max_scroll:
            self.scroll.set(self.max_scroll, animate=self.animated)

    # --- Relógio ---

    def busy(self) -> bool:
        return (
            self.mode_blend.active()
            or self.hover_spread.active()
            or self.drop_glow.active()
            or self.enter_pop.active()
            or self.scroll.active()
            or self.tray_hover.active()
            or self.archive_morph.active()
            or self.archive_progress_spring.active()
            or self.archive_error_t > 0.0
            or any(sp.active() for sp in self.card_hover)
            or self.is_clearing()
        )

    def step(self, dt: float):
        if not self.busy():
            return
        dt = max(0.0, min(0.05, float(dt)))
        self.mode_blend.step(dt)
        self.hover_spread.step(dt)
        self.drop_glow.step(dt)
        self.enter_pop.step(dt)
        self.scroll.step(dt)
        self.tray_hover.step(dt)
        self.archive_morph.step(dt)
        self.archive_progress_spring.step(dt)
        for sp in self.card_hover:
            sp.step(dt)
        if self.archive_error_t > 0.0:
            self.archive_error_t = max(0.0, self.archive_error_t - dt)
            if self.archive_error_t <= 0.0:
                self.archive_error = ""
        if self.is_clearing():
            self.clear_anim_t += dt / max(0.05, self.clear_anim_dur)
            if self.clear_anim_t >= 1.0:
                self.clear_anim_t = 1.0
                self.clear_snapshot.clear()
                self.clear_snapshot_selected.clear()
