"""
Pintura do Battery Widget (QPainter), no estilo do protótipo do Figma: anéis grossos (9,5% do diâmetro), ícone ou
porcentagem centralizados, nome abaixo. Desenha em coordenadas do cartão (W x H do layout); o chamador dá o retângulo
já em pixels de tela.

Tipografia (passe do Impeccable, fonte do app): título 16 px Medium no topo 24 / linha 22, igual ao nome do lugar no
Clima, para os dois cartões alinharem lado a lado; contador 12 px Regular, cor fraca, alinhado à direita na mesma
linha de base; nomes 11-13 px acompanhando o anel; porcentagem 24% do anel, Medium, algarismos tabulares. Contraste
dos textos >= 4,5:1 nos três temas.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer

from app.core.i18n import i18n, t
from app.core.typography import card_font
from app.hub.theme import (
    FAMILY_THEMES,
    THEME_DARK as HUB_DARK,
    THEME_LIGHT as HUB_LIGHT,
    THEME_TRUE_DARK as HUB_TRUE_DARK,
    HubTheme,
)
from app.services.battery.models import (
    KIND_CONTROLLER,
    KIND_HEADSET,
    KIND_KEYBOARD,
    KIND_MOUSE,
    KIND_PHONE,
)
from app.widgets.battery import layout as lay
from app.widgets.battery.card_state import LABEL_TYPE, BatteryState

RADIUS = 27.0
PAD = 24.0
COUNT_FADE = 28.0      # px de largura em que "N dispositivos" esmaece quando o título encosta
HEAD_TOP, HEAD_LH = 24.0, 22.0
STROKE = 0.095            # espessura do anel em fração do diâmetro
LOW_PCT = 20.0
PULSE_S = 1.8             # período da bolinha de carregando
HEAD_RISE = 4.0           # o título aparece subindo estes px ("Anéis primeiro")
NAME_RISE = 4.0           # cada letra do nome sobe estes px ("Letra a letra")
NAME_SPREAD = 0.5         # defasagem da onda pelas letras, em fração do tempo

THEME_DARK = "dark"
THEME_LIGHT = "light"
THEME_BLACK = "black"


@dataclass(frozen=True)
class Palette:
    surface: QColor
    text: QColor
    label: QColor
    muted: QColor
    track: QColor
    ok: QColor
    low: QColor



def _hub_palette(hub: HubTheme) -> Palette:
    """Outono, Sálvia e Lavanda."""
    if not hub.backdrop:
        ok, low = ("#3fc46b", "#d9a441") if hub.is_dark else ("#1f7a3a", "#8a4f0c")
        return Palette(QColor(hub.widget_bg), QColor(hub.text), QColor(hub.body), QColor(hub.nav or hub.mute), QColor(hub.line),
                       QColor(ok), QColor(low))
    ok, low = ("#14c414", "#d9922a") if hub.is_dark else ("#10b010", "#a8620f")
    return Palette(QColor(hub.widget_bg), QColor(hub.text), QColor(hub.body), QColor(hub.mute), QColor(hub.line),
                   QColor(ok), QColor(low))


PALETTES = {
    **{hub.mode: _hub_palette(hub) for hub in FAMILY_THEMES},
    THEME_DARK: Palette(QColor(HUB_DARK.widget_bg), QColor("#ffffff"), QColor(255, 255, 255, 199), QColor("#8f8f8f"),
                        QColor("#3c3d3c"), QColor("#14c414"), QColor("#d9922a")),
    THEME_LIGHT: Palette(QColor(HUB_LIGHT.widget_bg), QColor("#161616"), QColor("#55544f"), QColor("#66655f"),
                         QColor("#dcddd6"), QColor("#10b010"), QColor("#a8620f")),
    THEME_BLACK: Palette(QColor(HUB_TRUE_DARK.widget_bg), QColor("#ffffff"), QColor(255, 255, 255, 199), QColor("#8f8f8f"),
                         QColor("#2c2d2c"), QColor("#14c414"), QColor("#d9922a")),
}

# Bateria fraca com "Seguir cor de destaque": vermelho, legível no fundo de cada tema
LOW_RED = {**{hub.mode: "#ff5a4f" if hub.is_dark else "#d93a2f" for hub in FAMILY_THEMES},
           THEME_DARK: "#ff5a4f", THEME_LIGHT: "#d93a2f", THEME_BLACK: "#ff5a4f"}

_ICON_PATHS = {
    KIND_MOUSE: '<rect x="4.5" y="1.5" width="7" height="13" rx="3.5"/><path d="M8 4.5v2.5"/>',
    KIND_KEYBOARD: '<rect x="1.5" y="3.5" width="13" height="9" rx="2"/>'
                   '<path d="M4.5 7h1M7.5 7h1M10.5 7h1M5 10h6"/>',
    # Só o contorno, no desenho do DualSense: ombros largos e retos em cima, empunhaduras que descem e abrem, vão no
    # meio embaixo. Sem botões por dentro: a 14 px eles viram borrão.
    KIND_CONTROLLER: '<path d="M5.2 3.6h5.6c1.5 0 2.5.9 3.1 2.4l.9 4.8c.3 1.5-.4 2.7-1.7 2.7-1 0-1.6-.6-2.1-1.6'
                     '-.5-1-1.2-1.4-2.2-1.4H6.2c-1 0-1.7.4-2.2 1.4-.5 1-1.1 1.6-2.1 1.6-1.3 0-2-1.2-1.7-2.7L1.1 6'
                     'c.6-1.5 1.6-2.4 3.1-2.4Z"/>',
    KIND_HEADSET: '<path d="M2.5 10V8a5.5 5.5 0 0 1 11 0v2"/><rect x="2" y="9.5" width="3" height="4.5" rx="1.2"/>'
                  '<rect x="11" y="9.5" width="3" height="4.5" rx="1.2"/>',
    KIND_PHONE: '<rect x="4.5" y="1.5" width="7" height="13" rx="1.8"/><path d="M7 12.5h2"/>',
}
_ICON_OTHER = '<rect x="1.5" y="5" width="11.5" height="6" rx="1.5"/><path d="M14.5 7v2"/>'
_renderers: dict = {}


def _icon(kind: str, color: QColor) -> QSvgRenderer:
    key = (kind, color.name(QColor.NameFormat.HexArgb))
    r = _renderers.get(key)
    if r is None:
        body = _ICON_PATHS.get(kind, _ICON_OTHER)
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" stroke="{color.name()}" '
               f'stroke-opacity="{color.alphaF():.3f}" stroke-width="1.5" stroke-linecap="round" '
               f'stroke-linejoin="round">{body}</svg>')
        r = _renderers[key] = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    return r


def _font(px: float, weight: QFont.Weight = QFont.Weight.Normal, tabular: bool = False) -> QFont:
    return card_font(px, weight, tabular, min_px=6)


def _baseline(top: float, h: float, fm: QFontMetricsF) -> float:
    return top + (h - (fm.ascent() + fm.descent())) / 2.0 + fm.ascent()


def kind_label(kind: str) -> str:
    return t(f"battery_kind_{kind}") if kind else t("battery_kind_other")


def count_label(n: int) -> str:
    return t("battery_count_one") if n == 1 else t("battery_count").format(n=n)


def _srgb_to_lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _lin_to_srgb(c: float) -> float:
    v = max(0.0, min(1.0, c))
    return 12.92 * v if v <= 0.0031308 else 1.055 * (v ** (1.0 / 2.4)) - 0.055


def _qcolor_to_oklab(c: QColor) -> tuple[float, float, float]:
    lr, lg, lb = _srgb_to_lin(c.redF()), _srgb_to_lin(c.greenF()), _srgb_to_lin(c.blueF())
    l_ = math.cbrt(0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb)
    m_ = math.cbrt(0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb)
    s_ = math.cbrt(0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb)
    return (
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_,
    )


def mix_oklab(a: QColor, b: QColor, t_val: float) -> QColor:
    """Interpolação perceptual em Oklab: evita o cinza apagado no meio da troca entre verde e destaque."""
    if t_val <= 0.0:
        return QColor(a)
    if t_val >= 1.0:
        return QColor(b)
    la, aa, ba = _qcolor_to_oklab(a)
    lb, ab, bb = _qcolor_to_oklab(b)
    L = la + (lb - la) * t_val
    ca = aa + (ab - aa) * t_val
    cb = ba + (bb - ba) * t_val
    l_ = L + 0.3963377774 * ca + 0.2158037573 * cb
    m_ = L - 0.1055613458 * ca - 0.0638541728 * cb
    s_ = L - 0.0894841775 * ca - 1.2914855480 * cb
    l3, m3, s3 = l_ ** 3, m_ ** 3, s_ ** 3
    r = _lin_to_srgb(+4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3)
    g = _lin_to_srgb(-1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3)
    bl = _lin_to_srgb(-0.0041960863 * l3 - 0.7034186147 * m3 + 1.7076147010 * s3)
    return QColor.fromRgbF(r, g, bl, a.alphaF() + (b.alphaF() - a.alphaF()) * t_val)


def _cell_wave(t_raw: float, col: int, row: int, cols: int, rows: int) -> tuple[float, float]:
    """Onda diagonal (topo-esq -> base-dir): retorna (progresso easeOutCubic, respiro de escala 1..1.045)."""
    if t_raw >= 1.0:
        return 1.0, 1.0
    max_diag = max(0, (cols - 1) + (rows - 1))
    if max_diag == 0:
        local = max(0.0, min(1.0, t_raw))
    else:
        step = min(0.14, 0.50 / max_diag)
        span = 1.0 - max_diag * step
        local = max(0.0, min(1.0, (t_raw - (col + row) * step) / span))
    e = 1.0 - (1.0 - local) ** 3
    breath = 1.0 + 0.045 * math.sin(math.pi * local)
    return e, breath


def ring_colors(theme: str = THEME_DARK, accent: QColor | None = None) -> tuple[str, str]:
    """Retorna (ok_hex, low_hex) ativos para o tema e cor de destaque atuais."""
    pal = PALETTES.get(theme, PALETTES[THEME_DARK])
    if accent is not None:
        return QColor(accent).name(), LOW_RED.get(theme, LOW_RED[THEME_DARK])
    return pal.ok.name(), pal.low.name()


def _paint_pulse_dot(p: QPainter, dot_x: float, dot_y: float, dot: float, alpha_names: float, charge: float,
                     color: QColor, pulse: float):
    k = (1.0 - 0.3 * pulse) * (0.35 + 0.65 * charge)
    rr = dot / 2.0 * k
    p.setOpacity(alpha_names)
    p.setPen(Qt.PenStyle.NoPen)
    c = QColor(color)
    c.setAlphaF((1.0 - 0.6 * pulse) * charge)
    p.setBrush(c)
    p.drawEllipse(QPointF(dot_x, dot_y), rr, rr)


def _paint_battery_body(p: QPainter, rect: QRectF, state: BatteryState, pal: Palette, pulse: float,
                        collect_dots: list | None = None):
    W, H = max(1.0, state.W.x), max(1.0, state.H.x)
    s = rect.width() / W

    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.translate(rect.topLeft())
    p.scale(s, s)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0.0, 0.0, W, H), RADIUS, RADIUS)
    p.setClipPath(clip)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(pal.surface)
    p.drawRect(QRectF(0.0, 0.0, W, H))

    head = max(0.0, min(1.0, state.head.x))
    if head > 0.003:
        _paint_header(p, pal, W, len(state.order), max(0.0, min(1.0, state.count_alpha.x)), head)

    if not state.order and not any(c.leaving for c in state.cells.values()):
        _paint_empty(p, pal, W, H, state.layout_header, state.scanned)
    else:
        d = max(8.0, state.D.x)
        ty = lay.typo(d, True)      # os nomes ficam no lugar deles enquanto aparecem e somem
        lw = d + min((state.layout.gap_x if state.layout else 20.0) * 0.8, 56.0)
        wave_active = state.accent_t < 1.0 and state.accent_from is not None
        from_ok = QColor(state.accent_from[0]) if wave_active else None
        from_low = QColor(state.accent_from[1]) if wave_active else None
        cols = state.layout.cols if (state.layout and state.layout.cols > 0) else 1
        rows = state.layout.rows if (state.layout and state.layout.rows > 0) else 1
        order_idx = {dev_id: i for i, dev_id in enumerate(state.order)}
        for cell in state.visible_cells():
            cell_pal = pal
            breath = 1.0
            if wave_active:
                idx = order_idx.get(cell.device.id)
                if idx is not None:
                    e, breath = _cell_wave(state.accent_t, idx % cols, idx // cols, cols, rows)
                else:
                    e = 1.0 - (1.0 - max(0.0, min(1.0, state.accent_t))) ** 3
                cell_pal = replace(pal, ok=mix_oklab(from_ok, pal.ok, e), low=mix_oklab(from_low, pal.low, e))
            _paint_cell(p, cell_pal, state, cell, d, ty, lw, pulse, breath=breath, collect_dots=collect_dots)
    p.restore()


def paint_battery_card(p: QPainter, rect: QRectF, state: BatteryState, theme: str = THEME_DARK, now: float = 0.0,
                       accent: QColor | None = None, cache: dict | None = None):
    """`accent`: "Seguir cor de destaque" ligado: o anel e a bolinha de carga usam a cor do app em vez do verde
    (bateria fraca vira vermelho: o âmbar de alerta se confundiria com destaques quentes, como o laranja padrão).
    `cache`: quando o cartão está assentado (só a bolinha de carga pulsa a 30 FPS), reutiliza a foto do cartão estático
    e desenha apenas a bolinha por cima."""
    pal = PALETTES.get(theme, PALETTES[THEME_DARK])
    if accent is not None:
        pal = replace(pal, ok=QColor(accent), low=QColor(LOW_RED.get(theme, LOW_RED[THEME_DARK])))
    pulse = 0.5 - 0.5 * math.cos(2.0 * math.pi * ((now % PULSE_S) / PULSE_S)) if state.animated else 0.0

    if cache is not None and not state.busy() and rect.width() > 1.0 and rect.height() > 1.0:
        dpr = float(p.device().devicePixelRatioF() or 1.0) if p.device() is not None else 1.0
        pw = max(1, int(math.ceil(rect.width() * dpr)))
        ph = max(1, int(math.ceil(rect.height() * dpr)))
        visible = state.visible_cells()
        key = (
            pw, ph, round(dpr, 3), theme, accent.name() if accent is not None else "",
            i18n.current_language, state.scanned, state.hovered, state.options,
            round(state.W.x, 2), round(state.H.x, 2), round(state.D.x, 2),
            tuple(
                (c.device.id, c.device.name, c.device.kind, c.device.percent, c.device.charging,
                 round(c.x.x, 2), round(c.y.x, 2), round(c.fill.x, 2), round(c.charge.x, 3))
                for c in visible
            ),
        )
        if cache.get("key") != key:
            pm = QPixmap(pw, ph)
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            dots: list = []
            q = QPainter(pm)
            try:
                _paint_battery_body(q, QRectF(0.0, 0.0, rect.width(), rect.height()), state, pal, 0.0,
                                    collect_dots=dots)
            finally:
                q.end()
            cache["key"] = key
            cache["pm"] = pm
            cache["dots"] = dots
        p.drawPixmap(rect.topLeft(), cache["pm"])
        dots = cache.get("dots")
        if dots:
            W = max(1.0, state.W.x)
            s = rect.width() / W
            p.save()
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.translate(rect.topLeft())
            p.scale(s, s)
            for dot_x, dot_y, dot_sz, alpha_names, charge, color in dots:
                _paint_pulse_dot(p, dot_x, dot_y, dot_sz, alpha_names, charge, color, pulse)
            p.restore()
        return

    if cache is not None:
        cache.clear()
    _paint_battery_body(p, rect, state, pal, pulse)


def count_fit(slack: float) -> float:
    """Opacidade da contagem pela folga (px) que sobra ao lado do título: 0 sem folga, 1 com COUNT_FADE ou mais."""
    return max(0.0, min(1.0, slack / COUNT_FADE))


def _paint_header(p: QPainter, pal: Palette, W: float, n: int, count_alpha: float = 1.0, vis: float = 1.0):
    """`vis` (0..1): o título aparece subindo HEAD_RISE px ("Anéis primeiro"; a contagem vai junto)."""
    f_title = _font(16.0, QFont.Weight.Medium)
    fm_t = QFontMetricsF(f_title)
    base = _baseline(HEAD_TOP, HEAD_LH, fm_t) + HEAD_RISE * (1.0 - vis)
    p.save()
    p.setOpacity(p.opacity() * vis)
    title = t("battery_title")
    count = count_label(n) if (n and count_alpha > 0.003) else ""
    f_count = _font(12.0, QFont.Weight.Normal, tabular=True)
    fm_c = QFontMetricsF(f_count)
    count_w = fm_c.horizontalAdvance(count) if count else 0.0
    room = W - 2 * PAD
    # Sem espaço para título + contagem, a contagem esmaece ao longo de COUNT_FADE px de largura em vez de sumir no
    # corte: ao arrastar o canto ela acompanha o ponteiro
    fit = count_fit(room - (fm_t.horizontalAdvance(title) + 12.0 + count_w))
    show_count = bool(count) and fit > 0.0
    p.setFont(f_title)
    p.setPen(pal.text)
    title_room = room - ((count_w + 12.0) if show_count else 0.0)
    p.drawText(QPointF(PAD, base), fm_t.elidedText(title, Qt.TextElideMode.ElideRight, max(10.0, title_room)))
    if show_count:
        p.save()
        p.setOpacity(p.opacity() * count_alpha * fit)     # aparece/some com movimento (opção e largura)
        p.setFont(f_count)
        p.setPen(pal.muted)
        p.drawText(QPointF(W - PAD - count_w, base), count)
        p.restore()
    p.restore()


def _paint_empty(p: QPainter, pal: Palette, W: float, H: float, header: bool, scanned: bool):
    top = lay.HEAD_H if header else 0.0
    f = _font(12.5)
    fm = QFontMetricsF(f)
    text = t("battery_empty") if scanned else t("battery_scanning")
    text = fm.elidedText(text, Qt.TextElideMode.ElideRight, max(20.0, W - 2 * PAD))
    p.setFont(f)
    p.setPen(pal.muted)
    y = _baseline(top, H - top - (PAD if header else 0.0), fm)
    p.drawText(QPointF((W - fm.horizontalAdvance(text)) / 2.0, y), text)


def _paint_cell(p: QPainter, pal: Palette, state: BatteryState, cell, d: float, ty: lay.Typo, lw: float, pulse: float,
                breath: float = 1.0, collect_dots: list | None = None):
    dev = cell.device
    alpha = max(0.0, min(1.0, cell.alpha.x))
    if alpha <= 0.003:
        return
    sc = cell.scale.x * breath
    cx, cy = cell.x.x + d / 2.0, cell.y.x + d / 2.0
    p.save()
    p.setOpacity(alpha)
    p.translate(cx, cy)
    p.scale(sc, sc)

    # Anel: trilho + arco (de cima, sentido horário, pontas redondas)
    sw = d * STROKE
    r = (d - sw) / 2.0
    ring = QRectF(-r, -r, 2 * r, 2 * r)
    known = dev.percent is not None
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(pal.track, sw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
    p.drawEllipse(ring)
    fill = max(0.0, min(100.0, cell.fill.x)) if known else 0.0
    if fill > 0.4:
        low = known and dev.percent <= LOW_PCT and not dev.charging
        p.setPen(QPen(pal.low if low else pal.ok, sw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(ring, 90 * 16, -int(round(fill / 100.0 * 360.0 * 16)))

    # Face: ícone <-> porcentagem (ou os dois), centralizados no anel
    f_pct, both = state.face_pct.x, state.face_both.x
    icon_a = max(both, 1.0 - f_pct)
    pct_a = max(both, f_pct)
    if icon_a > 0.01:
        isz = d * 0.30 * (1.0 - 0.1 * f_pct * (1.0 - both)) * (1.0 - 0.22 * both)
        iy = -0.14 * d * both
        p.save()
        p.setOpacity(alpha * icon_a * (1.0 if known else 0.55))
        _icon(dev.kind, pal.text).render(p, QRectF(-isz / 2.0, iy - isz / 2.0, isz, isz))
        p.restore()
    if pct_a > 0.01:
        px = d * (0.24 * (1.0 - both) + 0.20 * both)
        f = _font(px, QFont.Weight.Medium, tabular=True)
        fm = QFontMetricsF(f)
        sv = max(0.0, min(1.0, state.pct_sign_t.x))
        k = 0.9 + 0.1 * pct_a
        base_y = (fm.ascent() - fm.descent()) / 2.0
        p.save()
        p.setOpacity(alpha * pct_a)
        p.translate(0.0, 0.15 * d * both)
        p.scale(k, k)
        p.setFont(f)
        p.setPen(pal.text)
        if not known:
            tw = fm.horizontalAdvance("–")
            p.drawText(QPointF(-tw / 2.0, base_y), "–")          # sem "~": não cabe no anel
        elif sv >= 0.997:
            text = f"{int(round(dev.percent))}%"
            p.drawText(QPointF(-fm.horizontalAdvance(text) / 2.0, base_y), text)
        elif sv <= 0.003:
            text = str(int(round(dev.percent)))
            p.drawText(QPointF(-fm.horizontalAdvance(text) / 2.0, base_y), text)
        else:
            # Mesma entrada/saída do título "Baterias": sobe HEAD_RISE px + fade; o número desliza p/ manter o centro
            num = str(int(round(dev.percent)))
            nw = fm.horizontalAdvance(num)
            pw = fm.horizontalAdvance("%")
            x0 = -(nw + pw * sv) / 2.0
            p.drawText(QPointF(x0, base_y), num)
            p.setOpacity(alpha * pct_a * sv)
            p.drawText(QPointF(x0 + nw, base_y + HEAD_RISE * (1.0 - sv)), "%")
        p.restore()
    p.restore()

    # Nome (fora da escala do anel para o texto não "respirar" ao entrar)
    names_v = max(0.0, min(1.0, state.names_t.x))
    if names_v > 0.003 and ty.lh > 0:
        text = _label_text(dev, state.options.label)
        f = _font(ty.fs)
        fm = QFontMetricsF(f)
        charge = max(0.0, min(1.0, cell.charge.x))
        dot = ty.dot
        slot = dot * 1.8 * charge                 # bolinha + vão: abre/fecha com a mola, o nome desliza junto
        # Corta o nome pelo espaço FINAL (o texto não troca de reticências no meio do movimento)
        final_slot = dot * 1.8 if dev.charging else 0.0
        room = max(10.0, lw - final_slot)
        text = fm.elidedText(text, Qt.TextElideMode.ElideRight, room)
        tw = fm.horizontalAdvance(text)
        swap = None
        if not state.label_t.settled() and state.label_from != state.options.label:
            # "Morph de largura": a caixa vai da largura antiga à nova (mola MORPH) e os textos se cruzam dentro dela
            old = fm.elidedText(_label_text(dev, state.label_from), Qt.TextElideMode.ElideRight, room)
            e = state.label_t.x
            wo = fm.horizontalAdvance(old)
            tw_box = wo + (tw - wo) * e
            swap = (old, e, tw_box)
            tw = tw_box
        x0 = cx - (slot + tw) / 2.0
        top = cell.y.x + d + ty.gap
        base = _baseline(top, ty.lh, fm)
        p.save()
        p.setOpacity(alpha * names_v)
        if charge > 0.003:
            # Bolinha à esquerda do nome, apoiada na linha de base, menor que a altura da maiúscula; entra crescendo
            # e acendendo a partir do centro do próprio espaço
            dot_x = x0 + dot / 2.0 * charge
            dot_y = base - dot / 2.0
            if collect_dots is not None:
                collect_dots.append((dot_x, dot_y, dot, alpha * names_v, charge, QColor(pal.ok)))
            else:
                _paint_pulse_dot(p, dot_x, dot_y, dot, alpha * names_v, charge, pal.ok, pulse)
        p.setFont(f)
        p.setPen(pal.label if dev.percent is not None else pal.muted)
        p.setOpacity(alpha)
        if swap is not None:
            old, e, box = swap
            p.setClipRect(QRectF(x0 + slot - 1.0, base - ty.fs * 1.4, box + 2.0, ty.fs * 2.0),
                          Qt.ClipOperation.IntersectClip)
            p.setOpacity(alpha * names_v * (1.0 - max(0.0, min(1.0, e * 1.6))))
            p.drawText(QPointF(x0 + slot, base), old)
            p.setOpacity(alpha * names_v * max(0.0, min(1.0, (e - 0.25) / 0.75)))
            p.drawText(QPointF(x0 + slot, base), text)
        elif names_v < 1.0:
            # "Letra a letra": uma onda da esquerda para a direita; cada letra sobe NAME_RISE px enquanto aparece
            n = len(text)
            for i, ch in enumerate(text):
                vi = max(0.0, min(1.0, names_v * (1.0 + NAME_SPREAD) - NAME_SPREAD * i / max(1, n - 1)))
                if vi <= 0.003:
                    continue
                p.setOpacity(alpha * vi)
                p.drawText(QPointF(x0 + slot + fm.horizontalAdvance(text[:i]), base + NAME_RISE * (1.0 - vi)), ch)
        else:
            p.drawText(QPointF(x0 + slot, base), text)
        p.restore()


def _label_text(dev, label: str) -> str:
    return kind_label(dev.kind) if label == LABEL_TYPE else dev.name
