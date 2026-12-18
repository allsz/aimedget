"""
Renderização QPainter da Bandeja de Arquivos (File Tray Widget) + peça compartilhada `paint_doc_card`.

- Segue rigorosamente a regra de cor dos widgets (`theme.widget_bg` e `theme.widget_inset`).
- Dois modos integrados com morph suave (`state.mode_blend` 0→1):
  1. Leque Vivo (Referência): mini-cards agrupados por extensão em arco tátil com contador circular
     no canto superior esquerdo (100% visível, nunca coberto pelo card vizinho).
  2. Híbrido (`Ctrl + Scroll`): bandeja superior com os itens selecionados (ou todos) em mini-cards
     na proporção real dos cards em órbita aparecendo pela metade na borda inferior da bandeja, e
     lista rolável abaixo com seleção múltipla, drag individual e remoção rápida (×).
- Adapta-se ao redimensionamento livre (`square`, `horizontal`, `vertical`, `compact`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen

from app.core.i18n import t
from app.core.typography import APP_FONT_FAMILY
from app.hub.theme import (
    FAMILY_THEMES,
    HubTheme,
    THEME_DARK,
    THEME_LIGHT,
    THEME_TRUE_DARK,
    resolve_theme,
)
from app.widgets.file_tray.tray_state import (
    ExtGroup,
    FileTrayState,
    ext_accent_hex,
    format_size,
    group_items,
)

RADIUS = 27.0
DOC_ASPECT = 76.0 / 58.0   # proporção exata dos mini-cards em órbita (58 x 76)
ROW_H = 30.0
ROW_GAP = 4.0


@dataclass(frozen=True)
class TrayPalette:
    surface: QColor
    inset: QColor
    panel2: QColor
    border: QColor
    text: QColor
    body: QColor
    mute: QColor
    accent: QColor
    ink: QColor
    card_surface: QColor
    card_badge: QColor
    card_line: QColor
    card_border: QColor
    shadow: QColor
    is_dark: bool


def palette_for(theme: HubTheme) -> TrayPalette:
    """Resolve as cores do widget a partir de `HubTheme` respeitando `widget_bg`/`widget_inset`."""
    surface = QColor(theme.widget_bg)
    inset = QColor(theme.widget_inset)
    panel2 = QColor(theme.panel2)
    border = QColor(theme.line)
    is_dark = bool(theme.is_dark)

    if is_dark:
        if theme.mode.endswith("oled") or theme.mode == "true_dark":
            card_surface = QColor("#151518")
            card_badge = QColor("#242429")
            card_line = QColor("#2A2A30")
            card_border = QColor(255, 255, 255, 32)
            shadow = QColor(0, 0, 0, 145)
        else:
            card_surface = QColor("#242426")
            card_badge = QColor("#323236")
            card_line = QColor("#38383E")
            card_border = QColor(255, 255, 255, 28)
            shadow = QColor(0, 0, 0, 105)
    else:
        card_surface = QColor("#FFFFFF")
        card_badge = QColor("#ECEAE4")
        card_line = QColor("#E2E0D9")
        card_border = QColor(31, 30, 29, 32)
        shadow = QColor(31, 30, 29, 34)

    return TrayPalette(
        surface=surface,
        inset=inset,
        panel2=panel2,
        border=border,
        text=QColor(theme.text),
        body=QColor(theme.body),
        mute=QColor(theme.mute),
        accent=QColor(theme.accent),
        ink=QColor(theme.ink),
        card_surface=card_surface,
        card_badge=card_badge,
        card_line=card_line,
        card_border=card_border,
        shadow=shadow,
        is_dark=is_dark,
    )


_FAMILY_BY_MODE: dict[str, HubTheme] = {hub.mode: hub for hub in FAMILY_THEMES}

PALETTES: dict[str, TrayPalette] = {
    **{hub.mode: palette_for(hub) for hub in FAMILY_THEMES},
    "light": palette_for(THEME_LIGHT),
    "dark": palette_for(THEME_DARK),
    "true_dark": palette_for(THEME_TRUE_DARK),
}


def resolve_tray_theme(theme: Optional[HubTheme | str] = None) -> HubTheme:
    if isinstance(theme, HubTheme):
        return theme
    if isinstance(theme, str) and theme:
        if theme in _FAMILY_BY_MODE:
            return _FAMILY_BY_MODE[theme]
        return resolve_theme(theme)
    return THEME_DARK


def card_radius_for(w: float, h: float) -> float:
    return min(RADIUS, max(16.0, min(w, h) * 0.28))


def layout_band(w: float, h: float) -> str:
    ratio = w / max(1.0, h)
    if (h <= 116.0 and w >= 220.0) or ratio >= 1.65:
        return "horizontal"
    if (w <= 185.0 and h >= 210.0) or ratio <= 0.68:
        return "vertical"
    if w <= 205.0 and h <= 205.0:
        return "compact"
    return "square"


def _font(px: float, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont(APP_FONT_FAMILY)
    f.setPixelSize(max(7, int(round(px))))
    f.setWeight(weight)
    return f


@dataclass
class CardSlot:
    index: int
    group: ExtGroup
    cx: float
    cy: float
    w: float
    h: float
    angle_deg: float
    hit_rect: QRectF


@dataclass
class RowSlot:
    index: int
    rect: QRectF
    remove_rect: QRectF


@dataclass
class TrayLayout:
    band: str
    header_rect: QRectF
    mode_dot_rects: tuple[QRectF, QRectF]
    clear_btn_rect: QRectF
    batch_btn_rect: QRectF
    drag_tray_rect: QRectF
    list_viewport: QRectF
    fan_cards: list[CardSlot] = field(default_factory=list)
    tray_cards: list[CardSlot] = field(default_factory=list)
    rows: list[RowSlot] = field(default_factory=list)
    max_scroll: float = 0.0


def badge_rect_for_card(cx: float, cy: float, w: float, h: float, angle_deg: float = 0.0) -> QRectF:
    """Retângulo do contador circular no canto superior esquerdo do mini-card (em coordenadas do pai)."""
    scale_k = min(w / 58.0, h / 76.0)
    r = max(7.5, 9.2 * scale_k)
    lx = -w * 0.5 + 3.0 * scale_k
    ly = -h * 0.5 + 1.0 * scale_k
    rad = math.radians(angle_deg)
    rx = lx * math.cos(rad) - ly * math.sin(rad)
    ry = lx * math.sin(rad) + ly * math.cos(rad)
    return QRectF(cx + rx - r, cy + ry - r, 2.0 * r, 2.0 * r)


def paint_doc_card(
    p: QPainter,
    cx: float,
    cy: float,
    w: float,
    h: float,
    group: ExtGroup,
    pal: TrayPalette,
    angle_deg: float = 0.0,
    selected: bool = False,
    hovered: bool = False,
    hover_progress: float = 0.0,
    opacity: float = 1.0,
    show_lines: bool = True,
    show_size: bool = True,
    paint_badge: bool = True,
):
    """
    Desenha um mini-card de tipo de arquivo no estilo da referência (FIG / PNG / PDF / MP4).
    Usado tanto no widget (Leque Vivo e Híbrido) quanto no overlay de arraste em órbita.
    """
    if opacity <= 0.01:
        return

    h_prog = max(0.0, min(1.0, 1.0 if (hovered and hover_progress <= 0.0) else float(hover_progress)))
    scale_k = max(0.55, min(1.35, min(w / 58.0, h / 76.0)))
    radius = min(13.0 * scale_k, w * 0.24)

    p.save()
    p.setOpacity(p.opacity() * max(0.0, min(1.0, opacity)))
    p.translate(cx, cy)
    if abs(angle_deg) > 0.01:
        p.rotate(angle_deg)

    rect = QRectF(-w * 0.5, -h * 0.5, w, h)

    # Sombra suave (aprofunda levemente no foco)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(pal.shadow)
    p.drawRoundedRect(rect.translated(0.0, (3.5 + 2.2 * h_prog) * scale_k), radius, radius)

    # Corpo do mini-card: no foco, interpola suavemente para borda branca nítida (OLED/Escuro) ou carvão (Claro)
    focus_border = QColor(255, 255, 255, 225) if pal.is_dark else QColor(31, 30, 29, 175)
    if selected:
        border_col = pal.accent
        pen_w = 1.5
    elif h_prog > 0.005:
        border_col = _lerp_color(pal.card_border, focus_border, h_prog)
        pen_w = 1.0 + 0.5 * h_prog
    else:
        border_col = pal.card_border
        pen_w = 1.0
    p.setBrush(pal.card_surface)
    p.setPen(QPen(border_col, pen_w))
    p.drawRoundedRect(rect, radius, radius)

    pad_x = 6.5 * scale_k
    top_pad = 10.5 * scale_k   # espaço livre para o badge circular do canto superior esquerdo
    bot_pad = 6.0 * scale_k

    # Pílula de extensão (com ponto colorido)
    ext_f = _font(9.5 * scale_k, QFont.Weight.DemiBold)
    p.setFont(ext_f)
    fm = QFontMetricsF(ext_f)
    ext_txt = group.ext
    dot_d = 0.0 if group.is_overflow else 4.5 * scale_k
    dot_gap = 0.0 if group.is_overflow else 3.5 * scale_k
    pill_w = min(w - 2.0 * pad_x, fm.horizontalAdvance(ext_txt) + dot_d + dot_gap + 9.0 * scale_k)
    pill_h = max(13.5 * scale_k, fm.height() + 2.5 * scale_k)
    pill_rect = QRectF(rect.left() + pad_x, rect.top() + top_pad, pill_w, pill_h)

    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(pal.card_badge)
    p.drawRoundedRect(pill_rect, 5.5 * scale_k, 5.5 * scale_k)

    text_x = pill_rect.left() + 4.5 * scale_k
    if not group.is_overflow:
        p.setBrush(QColor(ext_accent_hex(group.ext)))
        p.drawEllipse(QPointF(text_x + dot_d * 0.5, pill_rect.center().y()), dot_d * 0.5, dot_d * 0.5)
        text_x += dot_d + dot_gap

    p.setPen(pal.accent if group.is_overflow else pal.text)
    txt_rect = QRectF(text_x, pill_rect.top(), pill_rect.right() - text_x - 2.0 * scale_k, pill_rect.height())
    p.drawText(txt_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, ext_txt)

    # 3 linhas sutis representando documento (como na imagem de referência)
    if show_lines and h >= 50.0:
        line_top = pill_rect.bottom() + 6.0 * scale_k
        line_h = max(2.2, 2.8 * scale_k)
        line_gap = max(4.8, 6.2 * scale_k)
        avail_w = w - 2.0 * pad_x
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pal.card_line)
        for idx, frac in enumerate((1.0, 0.84, 0.62)):
            ly = line_top + idx * line_gap
            if show_size and ly + line_h > rect.bottom() - bot_pad - 12.0 * scale_k:
                break
            if ly + line_h > rect.bottom() - 4.0:
                break
            p.drawRoundedRect(QRectF(rect.left() + pad_x, ly, avail_w * frac, line_h), line_h * 0.5, line_h * 0.5)

    # Tamanho somado na base
    if show_size and h >= 54.0:
        sz_f = _font(9.2 * scale_k, QFont.Weight.Medium)
        p.setFont(sz_f)
        p.setPen(pal.mute)
        sz_txt = format_size(group.total_bytes, is_dir=(group.ext == "DIR" and group.total_bytes == 0))
        sz_rect = QRectF(rect.left() + pad_x, rect.bottom() - bot_pad - 12.5 * scale_k, w - 2.0 * pad_x, 12.5 * scale_k)
        p.drawText(sz_rect, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft, sz_txt)

    # Contador circular no canto superior esquerdo (100% visível mesmo em leque sobreposto!)
    if paint_badge and group.count > 1:
        r = max(7.5, 9.2 * scale_k)
        bx = rect.left() + 3.0 * scale_k
        by = rect.top() + 1.0 * scale_k
        badge_txt = str(group.count) if group.count < 100 else "99+"
        bf = _font(9.2 * scale_k, QFont.Weight.Bold)
        p.setFont(bf)
        bfm = QFontMetricsF(bf)
        bw = max(2.0 * r, bfm.horizontalAdvance(badge_txt) + 8.0 * scale_k)
        bh = 2.0 * r
        brect = QRectF(bx - r, by - r, bw, bh)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 100 if pal.is_dark else 45))
        p.drawRoundedRect(brect.translated(0.0, 1.5), r, r)

        p.setBrush(pal.accent)
        p.drawRoundedRect(brect, r, r)

        p.setPen(pal.ink)
        p.drawText(brect, Qt.AlignmentFlag.AlignCenter, badge_txt)

    p.restore()


def _mode_dot_rects(w: float, h: float, edge_side: str) -> tuple[QRectF, QRectF]:
    """Duas bolinhas verticais encostadas na lateral mais próxima da borda da tela (0=Leque, 1=Híbrido)."""
    cx = 8.5 if edge_side == "left" else (w - 8.5)
    cy = h * 0.5
    hit_w, hit_h = 16.0, 14.0
    top_r = QRectF(cx - hit_w * 0.5, cy - 13.5, hit_w, hit_h)
    bot_r = QRectF(cx - hit_w * 0.5, cy - 0.5, hit_w, hit_h)
    return top_r, bot_r


def compute_layout(w: float, h: float, state: FileTrayState, items_override=None) -> TrayLayout:
    """Calcula a geometria unificada para pintura e hit-testing em qualquer formato livre (w x h)."""
    items = state.items if items_override is None else items_override
    band = layout_band(w, h)
    pad = 12.0 if band != "horizontal" else 10.0
    dot_rects = _mode_dot_rects(w, h, state.edge_side)
    left_pad = pad + (6.0 if state.edge_side == "left" else 0.0)
    right_pad = pad + (6.0 if state.edge_side == "right" else 0.0)

    # --- Barra horizontal ---
    if band == "horizontal":
        clear_s = min(28.0, h - 20.0)
        clear_rect = QRectF(w - right_pad - clear_s, (h - clear_s) * 0.5, clear_s, clear_s)
        batch_w = max(56.0, min(86.0, w * 0.19))
        batch_h = min(34.0, h - 18.0)
        batch_rect = QRectF(clear_rect.left() - 6.0 - batch_w, (h - batch_h) * 0.5, batch_w, batch_h)
        header_rect = QRectF(0.0, 0.0, left_pad + 14.0, h)   # borda esquerda move o widget na barra horizontal

        content_left = left_pad + 14.0
        content_right = batch_rect.left() - 10.0
        avail_w = max(40.0, content_right - content_left)

        groups = group_items(items, max_cards=4)
        fan_cards: list[CardSlot] = []
        if groups:
            card_h = min(74.0, max(44.0, h - 18.0))
            card_w = min(68.0, card_h / DOC_ASPECT if card_h >= 60.0 else 58.0)
            gap = 8.0
            total_w = len(groups) * card_w + max(0, len(groups) - 1) * gap
            step = card_w + gap if total_w <= avail_w else max(28.0, (avail_w - card_w) / max(1, len(groups) - 1))
            start_x = content_left + card_w * 0.5 + 4.0
            cy = h * 0.5 + 2.0
            for i, grp in enumerate(groups):
                cx = start_x + i * step
                hr = QRectF(cx - card_w * 0.5, cy - card_h * 0.5, card_w, card_h)
                fan_cards.append(CardSlot(i, grp, cx, cy, card_w, card_h, 0.0, hr))

        # No modo híbrido horizontal: bandeja à esquerda + lista em linha/chips à direita
        tray_w = min(136.0, max(92.0, avail_w * 0.36))
        tray_rect = QRectF(content_left, 8.0, tray_w, h - 16.0)
        tray_cards = _compute_peeking_tray_cards(tray_rect, state, right_text_w=0.0, items_override=items_override)
        list_vp = QRectF(tray_rect.right() + 8.0, 8.0, max(20.0, content_right - tray_rect.right() - 8.0), h - 16.0)
        rows, max_sc = _compute_list_rows(list_vp, state, items_override=items_override)

        return TrayLayout(
            band=band,
            header_rect=header_rect,
            mode_dot_rects=dot_rects,
            clear_btn_rect=clear_rect,
            batch_btn_rect=batch_rect,
            drag_tray_rect=tray_rect,
            list_viewport=list_vp,
            fan_cards=fan_cards,
            tray_cards=tray_cards,
            rows=rows,
            max_scroll=max_sc,
        )

    # --- Quadrado / Compacto / Vertical ---
    header_h = 30.0
    header_rect = QRectF(0.0, 0.0, w, header_h)

    clear_w = 50.0 if w >= 185.0 else 24.0
    clear_h = 20.0
    clear_rect = QRectF(w - pad - clear_w, 8.0, clear_w, clear_h)

    # Rodapé do modo Leque Vivo
    footer_h = 34.0
    batch_rect = QRectF(left_pad, h - pad - footer_h, w - left_pad - right_pad, footer_h)

    # Cards do Leque Vivo
    groups = group_items(items, max_cards=4)
    fan_cards = []
    if groups:
        fan_top = header_h + 6.0
        fan_bot = batch_rect.top() - 8.0
        fan_h = max(60.0, fan_bot - fan_top)
        fan_w = max(80.0, w - left_pad - right_pad)
        fan_cx = w * 0.5 if (band in ("square", "compact") and len(groups) <= 2) else (left_pad + fan_w * 0.5)

        if band == "vertical":
            card_w = min(110.0, fan_w - 10.0)
            card_h = min(72.0, max(52.0, (fan_h - 10.0) / max(1, len(groups)) - 6.0))
            step_y = card_h + 7.0
            total_h = card_h + (len(groups) - 1) * step_y
            start_y = fan_top + max(card_h * 0.5 + 4.0, (fan_h - total_h) * 0.5 + card_h * 0.5)
            for i, grp in enumerate(groups):
                cx = fan_cx
                cy = start_y + i * step_y
                fan_cards.append(CardSlot(i, grp, cx, cy, card_w, card_h, 0.0, QRectF(cx - card_w * 0.5, cy - card_h * 0.5, card_w, card_h)))
        else:
            # Arco tátil (Leque Vivo — referência!)
            compact = band == "compact"
            card_h = min(92.0, max(58.0, fan_h * (0.68 if not compact else 0.72)))
            card_w = card_h / DOC_ASPECT
            spread = 1.0 + 0.14 * state.hover_spread.x
            n = len(groups)
            max_span = max(20.0, fan_w - card_w - 14.0)
            step_x = min(card_w * 0.72 * spread, max_span / max(1, n - 1)) if n > 1 else 0.0
            mid = (n - 1) * 0.5
            base_cy = fan_top + fan_h * 0.52
            for i, grp in enumerate(groups):
                off = i - mid
                cx = fan_cx + off * step_x
                cy = base_cy + abs(off) * (5.5 + 1.5 * state.hover_spread.x)
                ang = off * (6.6 + 2.2 * state.hover_spread.x)
                hit_r = QRectF(cx - card_w * 0.5, cy - card_h * 0.5, card_w, card_h)
                fan_cards.append(CardSlot(i, grp, cx, cy, card_w, card_h, ang, hit_r))

    # --- Híbrido: bandeja superior (cards pela metade na proporção real) + lista rolável abaixo ---
    tray_h = max(62.0, min(78.0, h * 0.30))
    tray_rect = QRectF(left_pad, header_h + 2.0, w - left_pad - right_pad, tray_h)
    right_info_w = 80.0 if tray_rect.width() >= 215.0 else 0.0
    tray_cards = _compute_peeking_tray_cards(tray_rect, state, right_text_w=right_info_w, items_override=items_override)

    list_top = tray_rect.bottom() + 8.0
    list_vp = QRectF(left_pad, list_top, w - left_pad - right_pad, max(32.0, h - pad - list_top))
    rows, max_sc = _compute_list_rows(list_vp, state, items_override=items_override)

    return TrayLayout(
        band=band,
        header_rect=header_rect,
        mode_dot_rects=dot_rects,
        clear_btn_rect=clear_rect,
        batch_btn_rect=batch_rect,
        drag_tray_rect=tray_rect,
        list_viewport=list_vp,
        fan_cards=fan_cards,
        tray_cards=tray_cards,
        rows=rows,
        max_scroll=max_sc,
    )


def _compute_peeking_tray_cards(
    tray_rect: QRectF,
    state: FileTrayState,
    right_text_w: float,
    items_override=None,
) -> list[CardSlot]:
    """
    Posiciona os mini-cards na bandeja superior do Híbrido:
    - Mantém a proporção EXATA dos cards em órbita (`58:76`).
    - Ficam "pela metade" saindo da borda inferior da bandeja para ficarem grandes e legíveis,
      com folga esquerda/direita garantindo que nenhum card seja cortado nas laterais!
    """
    drag_items = state.active_drag_items() if items_override is None else list(items_override)
    groups = group_items(drag_items, max_cards=4)
    if not groups:
        return []

    left_pad = 14.0
    right_pad = 10.0 + right_text_w
    avail_w = max(56.0, tray_rect.width() - left_pad - right_pad)
    card_w = min(56.0, max(44.0, tray_rect.height() * 0.74))
    card_h = card_w * DOC_ASPECT
    n = len(groups)
    ideal_step = card_w * 0.72
    if n > 1:
        max_step = max(20.0, (avail_w - card_w - 4.0) / (n - 1))
        step_x = min(ideal_step, max_step)
    else:
        step_x = 0.0

    cluster_w = card_w + (n - 1) * step_x
    start_cx = tray_rect.left() + left_pad + max(0.0, (avail_w - cluster_w) * 0.5) + card_w * 0.5
    top_y = tray_rect.top() + 13.0
    mid = (n - 1) * 0.5

    slots: list[CardSlot] = []
    for i, grp in enumerate(groups):
        off = i - mid
        cx = start_cx + i * step_x
        cy = top_y + card_h * 0.5 + abs(off) * 2.5
        ang = off * 5.2
        hit = QRectF(cx - card_w * 0.5, tray_rect.top(), card_w, tray_rect.height())
        slots.append(CardSlot(i, grp, cx, cy, card_w, card_h, ang, hit))
    return slots


def _compute_list_rows(vp: QRectF, state: FileTrayState, items_override=None) -> tuple[list[RowSlot], float]:
    items = state.items if items_override is None else items_override
    n = len(items)
    total_h = n * ROW_H + max(0, n - 1) * ROW_GAP
    max_sc = max(0.0, total_h - vp.height())
    scroll_y = max(0.0, min(max_sc, state.scroll.x))
    rows: list[RowSlot] = []
    for i in range(n):
        y = vp.top() + i * (ROW_H + ROW_GAP) - scroll_y
        if y + ROW_H < vp.top() - 4.0 or y > vp.bottom() + 4.0:
            continue
        r = QRectF(vp.left(), y, vp.width(), ROW_H)
        rm = QRectF(r.right() - 24.0, r.top() + (ROW_H - 20.0) * 0.5, 20.0, 20.0)
        rows.append(RowSlot(i, r, rm))
    return rows, max_sc


# --- Pintura completa do cartão ---

def paint_file_tray_card(
    p: QPainter,
    rect: QRectF,
    state: FileTrayState,
    theme: Optional[HubTheme | str] = None,
):
    """Desenha o cartão completo da Bandeja de Arquivos dentro de `rect`."""
    hub_theme = resolve_tray_theme(theme)
    pal = palette_for(hub_theme)
    w, h = rect.width(), rect.height()
    if w <= 1.0 or h <= 1.0:
        return

    layout = compute_layout(w, h, state)
    state.max_scroll = layout.max_scroll
    rad = card_radius_for(w, h)

    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.translate(rect.topLeft())

    # Fundo principal: OBRIGATORIAMENTE `theme.widget_bg`
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0.0, 0.0, w, h), rad, rad)
    p.setClipPath(clip)

    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(pal.surface)
    p.drawRoundedRect(QRectF(0.0, 0.0, w, h), rad, rad)

    # Realce suave quando um arquivo externo está sobre o widget (drop-in)
    glow = state.drop_glow.x
    if glow > 0.01:
        tint = QColor(pal.accent)
        tint.setAlpha(int(18 * glow))
        p.setBrush(tint)
        p.drawRoundedRect(QRectF(0.0, 0.0, w, h), rad, rad)

    if state.is_clearing():
        _paint_clear_choreography(p, w, h, state, pal, glow)
    elif not state.items:
        _paint_empty_state(p, w, h, layout.band, pal, glow)
    else:
        blend = max(0.0, min(1.0, state.mode_blend.x))
        if layout.band != "horizontal":
            _paint_header(p, layout, state, pal)

        # Leque Vivo (blend -> 0)
        if blend < 0.99:
            p.save()
            p.setOpacity(1.0 - blend)
            if blend > 0.005:
                p.translate(0.0, -8.0 * blend)
            _paint_fan_mode(p, layout, state, pal)
            p.restore()

        # Híbrido (blend -> 1)
        if blend > 0.01:
            p.save()
            p.setOpacity(blend)
            if blend < 0.995:
                p.translate(0.0, 8.0 * (1.0 - blend))
            _paint_hybrid_mode(p, layout, state, pal)
            p.restore()

        # Duas bolinhas verticais encostadas na borda mais próxima (substituem o chip textual)
        _paint_mode_dots(p, layout, state, pal)

    # Borda fina do cartão (acento ao arrastar arquivo para dentro)
    border_col = _lerp_color(pal.border, pal.accent, glow)
    p.setClipping(False)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(border_col, 1.0 + 1.0 * glow))
    p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), rad, rad)

    p.restore()


def _lerp_color(a: QColor, b: QColor, t_val: float) -> QColor:
    u = max(0.0, min(1.0, float(t_val)))
    return QColor(
        int(round(a.red() + (b.red() - a.red()) * u)),
        int(round(a.green() + (b.green() - a.green()) * u)),
        int(round(a.blue() + (b.blue() - a.blue()) * u)),
        int(round(a.alpha() + (b.alpha() - a.alpha()) * u)),
    )


def _paint_empty_state(p: QPainter, w: float, h: float, band: str, pal: TrayPalette, glow: float):
    icon_col = _lerp_color(pal.mute, pal.accent, glow)
    if band == "horizontal":
        box = QRectF(16.0, (h - 32.0) * 0.5, 32.0, 32.0)
        p.setBrush(pal.inset)
        p.setPen(QPen(icon_col, 1.2, Qt.PenStyle.DashLine))
        p.drawRoundedRect(box, 10.0, 10.0)
        _paint_plus_icon(p, box.center(), 6.5, icon_col)

        p.setFont(_font(12.0, QFont.Weight.DemiBold))
        p.setPen(pal.text)
        title = t("file_tray_drop_release") if glow > 0.4 else t("file_tray_empty_title")
        p.drawText(QRectF(box.right() + 12.0, 0.0, w - box.right() - 28.0, h), Qt.AlignmentFlag.AlignVCenter, title)
        return

    box_s = 44.0 if h >= 180.0 else 34.0
    title_f = _font(12.5, QFont.Weight.DemiBold)
    sub_f = _font(10.5)
    title_h = QFontMetricsF(title_f).height()
    gap1 = 11.0
    show_sub = h >= 170.0
    sub_w = max(40.0, w - 36.0)
    sub_text = t("file_tray_empty_sub")
    sub_h = 0.0
    if show_sub:
        sub_bounds = QFontMetricsF(sub_f).boundingRect(
            QRectF(0.0, 0.0, sub_w, 60.0),
            Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap,
            sub_text,
        )
        sub_h = sub_bounds.height()
    gap2 = 6.0 if show_sub else 0.0

    block_h = box_s + gap1 + title_h + gap2 + sub_h
    top_y = (h - block_h) * 0.5
    cx = w * 0.5

    box = QRectF(cx - box_s * 0.5, top_y, box_s, box_s)
    p.setBrush(pal.inset)
    p.setPen(QPen(icon_col, 1.3, Qt.PenStyle.DashLine))
    p.drawRoundedRect(box, 14.0, 14.0)
    _paint_plus_icon(p, box.center(), 7.5, icon_col)

    title_y = box.bottom() + gap1
    p.setFont(title_f)
    p.setPen(pal.text)
    title = t("file_tray_drop_release") if glow > 0.4 else t("file_tray_empty_title")
    p.drawText(QRectF(16.0, title_y, w - 32.0, title_h + 2.0), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter, title)

    if show_sub:
        p.setFont(sub_f)
        p.setPen(pal.mute)
        p.drawText(
            QRectF(18.0, title_y + title_h + gap2, sub_w, sub_h + 4.0),
            Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap,
            sub_text,
        )


def _paint_plus_icon(p: QPainter, center: QPointF, arm: float, color: QColor):
    p.save()
    p.setPen(QPen(color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(center.x() - arm, center.y()), QPointF(center.x() + arm, center.y()))
    p.drawLine(QPointF(center.x(), center.y() - arm), QPointF(center.x(), center.y() + arm))
    p.restore()


def _clear_body_transform(t_val: float) -> tuple[float, float, float]:
    """
    Coreografia estilo KeyLock para os arquivos e cabeçalho ao limpar:
    - 0.00..0.28: leve crescimento e subida (antecipação).
    - 0.28..0.84: descida suave + encolhimento + fade quad-in.
    Retorna `(dy, scale, opacity)`.
    """
    u = max(0.0, min(1.0, float(t_val)))
    if u < 0.28:
        a = u / 0.28
        s = math.sin(a * math.pi * 0.5)
        return -7.0 * s, 1.0 + 0.045 * s, 1.0
    if u < 0.84:
        b = (u - 0.28) / 0.56
        e = b * b
        return -7.0 + 32.0 * e, 1.045 - 0.22 * e, max(0.0, 1.0 - e)
    return 25.0, 0.825, 0.0


def _paint_clear_choreography(p: QPainter, w: float, h: float, state: FileTrayState, pal: TrayPalette, glow: float):
    t_val = max(0.0, min(1.0, state.clear_anim_t))
    snap = state.clear_snapshot
    snap_layout = compute_layout(w, h, state, items_override=snap)
    dy, sc, op = _clear_body_transform(t_val)

    # 1. Cabeçalho + informações descendo no mesmo ritmo dos arquivos
    if op > 0.01 and snap_layout.band != "horizontal":
        p.save()
        p.setOpacity(op)
        p.translate(0.0, dy * 0.65)
        _paint_header(p, snap_layout, state, pal, items_override=snap)
        p.restore()

    # 2. Conteúdo central (leque ou híbrido) sobe levemente e desce em fade
    if op > 0.01:
        p.save()
        p.setOpacity(op)
        cx, cy = w * 0.5, h * 0.48
        p.translate(cx, cy + dy)
        p.scale(sc, sc)
        p.translate(-cx, -cy)
        if state.clear_snapshot_mode == "hybrid":
            _paint_hybrid_mode(p, snap_layout, state, pal, items_override=snap, paint_horiz_actions=False)
        else:
            _paint_fan_cards_only(p, snap_layout, state, pal, interactive=False)
        p.restore()

    # 3. Botão laranja encolhe horizontalmente até se encontrar no centro e sumir
    if state.clear_snapshot_mode != "hybrid" or snap_layout.band == "horizontal":
        u_btn = min(1.0, t_val / 0.62)
        e_btn = u_btn * u_btn
        if e_btn < 0.995:
            btn = snap_layout.batch_btn_rect
            cur_w = max(0.0, btn.width() * (1.0 - e_btn))
            cur_h = btn.height() * (1.0 - 0.35 * e_btn)
            shrink_r = QRectF(btn.center().x() - cur_w * 0.5, btn.center().y() - cur_h * 0.5, cur_w, cur_h)
            p.save()
            p.setOpacity(max(0.0, 1.0 - e_btn))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(pal.accent)
            rad = min(12.0, cur_h * 0.5, cur_w * 0.5)
            p.drawRoundedRect(shrink_r, rad, rad)
            txt_op = max(0.0, 1.0 - t_val / 0.22)
            if txt_op > 0.02 and cur_w > 32.0:
                p.setOpacity(txt_op)
                p.setFont(_font(11.0, QFont.Weight.DemiBold))
                p.setPen(pal.ink)
                lbl = f"{len(snap)} ↗" if (snap_layout.band == "horizontal" or btn.width() < 155.0) else t("file_tray_drag_all", count=len(snap))
                p.drawText(btn, Qt.AlignmentFlag.AlignCenter, lbl)
            p.restore()

    # 4. Estado vazio entra suave na reta final (sem flash preto nem corte seco)
    if t_val > 0.58:
        u_in = (t_val - 0.58) / 0.42
        e_in = 1.0 - (1.0 - u_in) ** 3
        p.save()
        p.setOpacity(e_in)
        cx, cy = w * 0.5, h * 0.5
        p.translate(cx, cy + (1.0 - e_in) * 10.0)
        sc_in = 0.94 + 0.06 * e_in
        p.scale(sc_in, sc_in)
        p.translate(-cx, -cy)
        _paint_empty_state(p, w, h, snap_layout.band, pal, glow)
        p.restore()


def _paint_mode_dots(p: QPainter, layout: TrayLayout, state: FileTrayState, pal: TrayPalette):
    """Duas bolinhas verticais sutis na lateral mais próxima da borda (0=Leque, 1=Híbrido)."""
    blend = max(0.0, min(1.0, state.mode_blend.x))
    weights = (1.0 - blend, blend)
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    for idx, r in enumerate(layout.mode_dot_rects):
        act = weights[idx]
        hov = state.hovered_dot == idx
        dot_w = 4.2 + (0.6 if hov else 0.0)
        dot_h = 4.2 + 6.0 * act
        dot_r = QRectF(r.center().x() - dot_w * 0.5, r.center().y() - dot_h * 0.5, dot_w, dot_h)
        if hov:
            col = QColor(pal.accent)
        else:
            inactive = QColor(pal.mute)
            inactive.setAlpha(115 if pal.is_dark else 135)
            active = QColor(pal.text)
            active.setAlpha(230)
            col = _lerp_color(inactive, active, act)
        p.setBrush(col)
        p.drawRoundedRect(dot_r, dot_w * 0.5, dot_w * 0.5)
    p.restore()


def _paint_header(p: QPainter, layout: TrayLayout, state: FileTrayState, pal: TrayPalette, items_override=None):
    items = state.items if items_override is None else items_override

    # Texto de resumo no topo
    sel_n = len(state.clear_snapshot_selected if items_override is not None else state.selected_keys)
    total_n = len(items)
    if sel_n > 0:
        lbl = t("file_tray_selected_count", count=sel_n)
    else:
        lbl = f"{total_n} · {format_size(state.total_bytes(items))}"

    left_x = 16.0
    right_edge = layout.clear_btn_rect.left() - 6.0
    p.setFont(_font(10.8, QFont.Weight.Medium))
    p.setPen(pal.accent if sel_n > 0 else pal.mute)
    p.drawText(
        QRectF(left_x, 8.0, max(20.0, right_edge - left_x), 20.0),
        Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
        lbl,
    )

    # Botão Limpar
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(pal.panel2)
    p.drawRoundedRect(layout.clear_btn_rect, 7.0, 7.0)
    p.setFont(_font(9.8, QFont.Weight.Medium))
    p.setPen(pal.text if state.hovered_clear else pal.mute)
    clear_lbl = t("file_tray_clear") if layout.clear_btn_rect.width() >= 36.0 else "×"
    p.drawText(layout.clear_btn_rect, Qt.AlignmentFlag.AlignCenter, clear_lbl)


def _paint_fan_cards_only(p: QPainter, layout: TrayLayout, state: FileTrayState, pal: TrayPalette, interactive: bool = True):
    pop = state.enter_pop.x

    # Desenha em ordem natural, mas o card focado (hover_progress > 0.35) sobe para frente com borda inteira visível
    ordered = sorted(
        layout.fan_cards,
        key=lambda sl: (1 if (interactive and sl.index < len(state.card_hover) and state.card_hover[sl.index].x > 0.35) else 0, sl.index),
    )
    for slot in ordered:
        sel = interactive and state.is_group_selected(slot.group)
        h_val = state.card_hover[slot.index].x if (interactive and slot.index < len(state.card_hover)) else 0.0
        scale = pop * (1.0 + 0.075 * h_val)
        lift = -6.5 * h_val
        paint_doc_card(
            p,
            slot.cx,
            slot.cy + lift,
            slot.w * scale,
            slot.h * scale,
            slot.group,
            pal,
            angle_deg=slot.angle_deg,
            selected=sel,
            hover_progress=h_val,
            show_lines=(slot.h >= 58.0),
            show_size=(slot.h >= 54.0),
        )


def _paint_fan_mode(p: QPainter, layout: TrayLayout, state: FileTrayState, pal: TrayPalette):
    _paint_fan_cards_only(p, layout, state, pal, interactive=True)

    # Botão principal de arrastar lote
    drag_items = state.active_drag_items()
    btn = layout.batch_btn_rect
    p.setPen(Qt.PenStyle.NoPen)
    bg = pal.accent.lighter(108) if state.hovered_batch else pal.accent
    p.setBrush(bg)
    p.drawRoundedRect(btn, min(12.0, btn.height() * 0.36), min(12.0, btn.height() * 0.36))

    p.setFont(_font(11.0, QFont.Weight.DemiBold))
    p.setPen(pal.ink)
    if layout.band == "horizontal" or btn.width() < 155.0:
        btn_txt = f"{len(drag_items)} ↗"
    elif state.selected_keys:
        btn_txt = t("file_tray_drag_selected", count=len(drag_items))
    else:
        btn_txt = t("file_tray_drag_all", count=len(drag_items))
    p.drawText(btn, Qt.AlignmentFlag.AlignCenter, btn_txt)

    if layout.band == "horizontal":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pal.panel2)
        p.drawRoundedRect(layout.clear_btn_rect, 9.0, 9.0)
        p.setFont(_font(12.0, QFont.Weight.Medium))
        p.setPen(pal.text if state.hovered_clear else pal.mute)
        p.drawText(layout.clear_btn_rect, Qt.AlignmentFlag.AlignCenter, "×")


def _paint_hybrid_mode(
    p: QPainter,
    layout: TrayLayout,
    state: FileTrayState,
    pal: TrayPalette,
    items_override=None,
    paint_horiz_actions: bool = True,
):
    items = state.items if items_override is None else items_override
    tray = layout.drag_tray_rect
    drag_items = state.active_drag_items() if items_override is None else list(items)
    has_sel = bool(state.selected_keys) if items_override is None else bool(state.clear_snapshot_selected)
    th = state.tray_hover.x if items_override is None else 0.0

    # 1. Bandeja superior rebaixada (`widget_inset`) com cards na proporção real saindo pela metade!
    tray_rad = 16.0
    p.setBrush(pal.inset)
    border_c = pal.accent if has_sel else _lerp_color(pal.border, pal.accent, th)
    p.setPen(QPen(border_c, 1.0 + 0.35 * (1.0 if has_sel else th)))
    p.drawRoundedRect(tray, tray_rad, tray_rad)

    # Clip interno na borda da bandeja: corta APENAS a parte inferior dos cards ("pela metade")!
    p.save()
    tray_clip = QPainterPath()
    tray_clip.addRoundedRect(tray.adjusted(0.8, 0.8, -0.8, -0.8), tray_rad - 0.5, tray_rad - 0.5)
    p.setClipPath(tray_clip)

    pop = state.enter_pop.x
    for slot in layout.tray_cards:
        lift = -4.2 * th
        sc = pop * (1.0 + 0.045 * th)
        paint_doc_card(
            p,
            slot.cx,
            slot.cy + lift,
            slot.w * sc,
            slot.h * sc,
            slot.group,
            pal,
            angle_deg=slot.angle_deg,
            selected=has_sel,
            hover_progress=th,
            show_lines=True,
            show_size=False,
        )

    # Texto de resumo à direita da bandeja (quando há largura suficiente)
    if tray.width() >= 210.0 and layout.band != "horizontal":
        info_rect = QRectF(tray.right() - 84.0, tray.top() + 8.0, 74.0, tray.height() - 16.0)
        p.setFont(_font(11.5, QFont.Weight.DemiBold))
        p.setPen(pal.text)
        cnt_lbl = t("file_tray_items_count", count=len(drag_items))
        p.drawText(
            QRectF(info_rect.left(), info_rect.top(), info_rect.width(), info_rect.height() * 0.52),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom,
            cnt_lbl,
        )
        p.setFont(_font(10.0, QFont.Weight.DemiBold))
        p.setPen(pal.accent)
        p.drawText(
            QRectF(info_rect.left(), info_rect.center().y() + 1.0, info_rect.width(), info_rect.height() * 0.48),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop,
            f"{t('file_tray_pull')} · {format_size(state.total_bytes(drag_items))}",
        )
    p.restore()

    # 2. Lista rolável de arquivos individuais abaixo (ou à direita no horizontal)
    vp = layout.list_viewport
    p.save()
    p.setClipRect(vp)
    row_f = _font(11.0, QFont.Weight.Normal)
    sz_f = _font(9.8, QFont.Weight.Normal)
    fm = QFontMetricsF(row_f)

    for rslot in layout.rows:
        item = items[rslot.index]
        sel = (items_override is None and state.is_selected(item)) or (items_override is not None and item.key in state.clear_snapshot_selected)
        hov = items_override is None and state.hovered_row == rslot.index
        r = rslot.rect

        # Fundo da linha
        if sel:
            bg = QColor(pal.accent)
            bg.setAlpha(34 if pal.is_dark else 28)
            p.setBrush(bg)
            p.setPen(QPen(pal.accent, 1.0))
        elif hov:
            p.setBrush(pal.panel2)
            p.setPen(QPen(pal.border, 1.0))
        else:
            p.setBrush(pal.inset)
            p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(r, 9.0, 9.0)

        # Círculo de seleção
        chk_r = 5.5
        chk_c = QPointF(r.left() + 13.0, r.center().y())
        if sel:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(pal.accent)
            p.drawEllipse(chk_c, chk_r, chk_r)
            p.setPen(QPen(pal.ink, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawLine(QPointF(chk_c.x() - 2.4, chk_c.y() + 0.1), QPointF(chk_c.x() - 0.6, chk_c.y() + 2.1))
            p.drawLine(QPointF(chk_c.x() - 0.6, chk_c.y() + 2.1), QPointF(chk_c.x() + 2.7, chk_c.y() - 2.0))
        else:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(pal.mute, 1.1))
            p.drawEllipse(chk_c, chk_r, chk_r)

        # Ponto colorido da extensão
        dot_c = QPointF(chk_c.x() + 13.0, r.center().y())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(ext_accent_hex(item.ext)))
        p.drawEllipse(dot_c, 2.7, 2.7)

        # Botão × no hover ou tamanho à direita
        right_limit = r.right() - 8.0
        if hov:
            rm = rslot.remove_rect
            if state.hovered_row_remove == rslot.index:
                p.setBrush(pal.card_badge)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(rm.center(), 8.5, 8.5)
            p.setFont(_font(12.0, QFont.Weight.Medium))
            p.setPen(pal.text if state.hovered_row_remove == rslot.index else pal.mute)
            p.drawText(rm, Qt.AlignmentFlag.AlignCenter, "×")
            right_limit = rm.left() - 4.0
        elif r.width() >= 150.0:
            sz_txt = t("file_tray_missing") if item.missing else format_size(item.size_bytes, is_dir=item.is_dir)
            p.setFont(sz_f)
            sz_w = QFontMetricsF(sz_f).horizontalAdvance(sz_txt)
            p.setPen(QColor("#EF5350") if item.missing else pal.mute)
            p.drawText(QRectF(r.right() - 8.0 - sz_w, r.top(), sz_w + 2.0, r.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, sz_txt)
            right_limit = r.right() - 14.0 - sz_w

        # Nome truncado
        name_x = dot_c.x() + 8.0
        name_w = max(16.0, right_limit - name_x)
        p.setFont(row_f)
        p.setPen(pal.mute if item.missing else pal.text)
        elided = fm.elidedText(item.name, Qt.TextElideMode.ElideMiddle, name_w)
        p.drawText(QRectF(name_x, r.top(), name_w, r.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)

    p.restore()

    if layout.band == "horizontal" and paint_horiz_actions:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pal.accent)
        p.drawRoundedRect(layout.batch_btn_rect, 10.0, 10.0)
        p.setFont(_font(11.0, QFont.Weight.DemiBold))
        p.setPen(pal.ink)
        p.drawText(layout.batch_btn_rect, Qt.AlignmentFlag.AlignCenter, f"{len(drag_items)} ↗")

        p.setBrush(pal.panel2)
        p.drawRoundedRect(layout.clear_btn_rect, 9.0, 9.0)
        p.setFont(_font(12.0, QFont.Weight.Medium))
        p.setPen(pal.text if state.hovered_clear else pal.mute)
        p.drawText(layout.clear_btn_rect, Qt.AlignmentFlag.AlignCenter, "×")


# --- Hit-testing puro (usa o mesmo `compute_layout`) ---

def hit_test_mode_dot(layout: TrayLayout, pos: QPointF) -> int:
    """Retorna 0 (Leque), 1 (Híbrido) ou -1."""
    for idx, r in enumerate(layout.mode_dot_rects):
        if r.contains(pos):
            return idx
    return -1

def hit_test_fan_card(layout: TrayLayout, pos: QPointF) -> int:
    # Testa em ordem reversa de pintura (card da direita fica por cima)
    for slot in reversed(layout.fan_cards):
        if slot.hit_rect.contains(pos):
            return slot.index
    return -1


def hit_test_list_row(layout: TrayLayout, pos: QPointF) -> tuple[int, bool]:
    """Retorna `(row_index, is_remove_btn)` ou `(-1, False)`."""
    if not layout.list_viewport.contains(pos):
        return -1, False
    for rslot in layout.rows:
        if rslot.rect.contains(pos):
            return rslot.index, rslot.remove_rect.contains(pos)
    return -1, False
