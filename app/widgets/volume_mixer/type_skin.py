"""
Visual "Mínima" do Mixer: o layout "type" (só texto). Protótipo: mockups/minimal-mixer.html, ideia 09 "Tipografia".

Da linha das skins mínimas (Clima e Desempenho): cartão de raio 27 no `widget_bg`, Segoe UI Variable (Display no
número), nada de trilho, ícone ou botão à vista.

- Cada canal é uma linha: nome à esquerda (apagado), número à direita. O volume principal tem o número grande.
- O número fica mais apagado quanto mais baixo o volume (opacidade 0,32 + 0,68 x volume).
- Arrastar para os lados sobre a linha muda o volume (0,5 ponto por px); enquanto arrasta, o número ganha a cor de
  destaque. Clique no nome = mudo; mudo risca o número (o traço corre da esquerda na curva da SLIDE) e, no volume
  principal, o nome "Volume" se dissolve em "Mutado" no mesmo lugar, junto com o traço (protótipo
  mockups/minimal-mixer-mute.html, estilo 01 "Dissolver"). Nos apps o nome fica: é ele que diz qual app está mudo.
- Roda do mouse sobre a linha: +-2. Botão direito: a gaveta de dispositivos (no volume principal, a do sistema).
- A seta de abrir a lista fica no canto de baixo e só aparece com o mouse no cartão (como a cidade do Clima).
- Abrir a lista: as linhas sobem e aparecem uma depois da outra ("Unfold and rise") na mesma linha do tempo da
  altura do cartão, então nada pula.

As linhas dos apps têm a mesma altura das do visual original (`AppVolumeRow.ROW_PITCH`), então as gavetas de
dispositivo, a rolagem e a barra de rolagem são as mesmas. Quem pinta e trata o mouse é o `VolumeMixerFlyout`; aqui
ficam as medidas, o desenho e a interação das linhas.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen

from app.core.i18n import t
from app.core.minimal_motion import SLIDE_CURVE, Tween, clamp, lerp, smoothstep
from app.core.theme_crossfade import ease_out_cubic
from app.ui_components.minimal_type import MinFont, min_font
from app.widgets.volume_mixer.app_volume_row import AppVolumeRow
from app.widgets.volume_mixer.skin_transition import mix_color

RADIUS = 27.0               # o cartão das skins mínimas
PAD_X = 20.0                # respiro lateral do texto
MASTER_TOP = 14.0           # do topo do cartão à caixa da linha do volume principal
MASTER_PX = 56.0            # número do volume principal
MASTER_LINE = MASTER_PX * 1.05
ROW_PX = 22.0               # número das linhas dos apps
LABEL_PX = 12.5             # nomes
HEADER_H = 80.0             # linha do volume principal (a gaveta do sistema abre logo abaixo)
BOTTOM_PAD = 22.0           # faixa de baixo, onde fica a seta (com a lista fechada)
ROWS_GAP = 2.0              # da linha do volume principal à primeira linha de app
ROW_PITCH = AppVolumeRow.ROW_PITCH

DIM = 0.32                  # opacidade do número em 0% (e mudo)
SCRUB_GAIN = 0.5            # pontos de volume por px arrastado
DRAG_SLOP = 3.0             # px até um clique virar arrasto
STRIKE_S = 0.32             # o traço do mudo
WORD_S = 0.42               # "Volume" dissolvendo em "Mutado" (e de volta), junto com o traço
TINT_S = 0.18               # a cor de destaque ao arrastar
HOVER_S = 0.28              # a seta aparecendo (a mesma duração do hover do Clima)
FOLD_STAGGER = 0.09         # atraso entre linhas ao abrir (fração da abertura)
FOLD_SPAN = 0.6             # quanto da abertura cada linha leva para aparecer
FOLD_RISE = 8.0             # px que a linha sobe ao aparecer

CHEVRON_W, CHEVRON_H = 22.0, 18.0
CHEVRON_RIGHT, CHEVRON_BOTTOM = 12.0, 9.0

MASTER_KEY = "__master__"

# Medidas do flyout neste layout (ver VolumeMixerFlyout._apply_layout_metrics)
METRICS = {
    "HEADER_H": HEADER_H,
    "COLLAPSED_H": HEADER_H + BOTTOM_PAD,
    "FIRST_ROW_OFFSET_Y": HEADER_H + ROWS_GAP + ROW_PITCH * 0.5,
    "LIST_BOTTOM_PAD": BOTTOM_PAD + ROWS_GAP,
    "LIST_TAIL": BOTTOM_PAD - 4.0,
}


def _slide_ease(p: float) -> float:
    return SLIDE_CURVE.at(p * SLIDE_CURVE.duration)


def master_font() -> MinFont:
    return min_font(MASTER_PX, 500, display=True, tabular=True, spacing_em=-0.02)


def row_font() -> MinFont:
    return min_font(ROW_PX, 500, display=True, tabular=True)


def label_font(master: bool) -> MinFont:
    return min_font(LABEL_PX, 600 if master else 400)


def _elide(f: MinFont, text: str, width: float) -> str:
    if width <= 0.0:
        return ""
    return f._fm.elidedText(text, Qt.TextElideMode.ElideRight, width / f.k)


class TypeFx:
    """Os movimentos pequenos deste visual: traço do mudo e cor de arrasto por canal, a seta no hover."""

    def __init__(self):
        self._strike: dict[str, Tween] = {}
        self._tint: dict[str, Tween] = {}
        self.word: Tween | None = None   # 0 = "Volume", 1 = "Mutado" (volume principal); nasce no estado do mudo
        self.hover = Tween(0.0, HOVER_S, ease_out_cubic)      # mouse no cartão: a seta aparece
        self.chevron = Tween(0.0, HOVER_S, ease_out_cubic)    # mouse na seta: ela acende

    @staticmethod
    def _get(store: dict[str, Tween], key: str, on: bool, duration: float, ease, now: float, animate: bool) -> float:
        tw = store.get(key)
        if tw is None:   # canal novo: já nasce no estado dele, sem animar
            tw = store[key] = Tween(1.0 if on else 0.0, duration, ease)
        tw.set(1.0 if on else 0.0, now, animate)
        return tw.value(now)

    def strike(self, key: str, muted: bool, now: float, animate: bool) -> float:
        return self._get(self._strike, key, muted, STRIKE_S, _slide_ease, now, animate)

    def master_word(self, muted: bool, now: float, animate: bool) -> float:
        if self.word is None:
            self.word = Tween(1.0 if muted else 0.0, WORD_S, ease_out_cubic)
        self.word.set(1.0 if muted else 0.0, now, animate)
        return self.word.value(now)

    def tint(self, key: str, on: bool, now: float, animate: bool) -> float:
        return self._get(self._tint, key, on, TINT_S, ease_out_cubic, now, animate)

    def busy(self, now: float) -> bool:
        return (self.hover.busy(now) or self.chevron.busy(now)
                or (self.word is not None and self.word.busy(now))
                or any(tw.busy(now) for tw in self._strike.values())
                or any(tw.busy(now) for tw in self._tint.values()))

    def forget(self, keep: set[str]):
        """Esquece os canais que saíram (apps fechados)."""
        for store in (self._strike, self._tint):
            for key in [k for k in store if k not in keep and k != MASTER_KEY]:
                del store[key]


@dataclass
class Scrub:
    """Arrasto para os lados sobre uma linha (`row` None = volume principal)."""
    row: AppVolumeRow | None
    start_x: float
    start_value: int
    on_label: bool
    moved: bool = False

    @property
    def key(self) -> str:
        return self.row.app_id if self.row is not None else MASTER_KEY


# --- Geometria ---

def chevron_rect(card: QRectF) -> QRectF:
    return QRectF(card.right() - CHEVRON_RIGHT - CHEVRON_W, card.bottom() - CHEVRON_BOTTOM - CHEVRON_H,
                  CHEVRON_W, CHEVRON_H)


def master_line_rect(card: QRectF) -> QRectF:
    return QRectF(card.left(), card.top(), card.width(), HEADER_H)


def _label_rect(f: MinFont, text: str, left: float, top: float, line_h: float, avail: float) -> QRectF:
    w = min(f.width(text), avail) if avail > 0.0 else 0.0
    return QRectF(left - 4.0, top, w + 8.0, line_h)


def master_label(muted: bool) -> str:
    return t("volume_type_muted") if muted else t("volume_type_master")


def master_label_rect(fly, card: QRectF) -> QRectF:
    """Onde o clique no nome do volume principal vale: cobre "Volume" e "Mutado" (a palavra troca com o mudo)."""
    nf, lf = master_font(), label_font(True)
    avail = card.width() - 2 * PAD_X - nf.width(str(fly.master_slider.display_value())) - 12.0
    text = max((master_label(False), master_label(True)), key=lf.width)
    return _label_rect(lf, text, card.left() + PAD_X, card.top() + MASTER_TOP, MASTER_LINE, avail)


def row_label_rect(row: AppVolumeRow, card: QRectF, y_top: float) -> QRectF:
    avail = card.width() - 2 * PAD_X - row_font().width(str(row.slider.display_value())) - 12.0
    return _label_rect(label_font(False), row.display_name(), card.left() + PAD_X, y_top, ROW_PITCH, avail)


def rows_with_top(fly, card: QRectF):
    """(linha, topo) de cada app visível na lista aberta (já com a rolagem)."""
    if fly._expand_t <= 0.5:
        return
    list_top = card.top() + fly._list_top()
    y = fly._list_rows_top(card.top())
    for row in fly._rows:
        h = row.get_total_height()
        if y + h >= list_top and y <= card.bottom():
            yield row, y
        y += h


def row_at(fly, pt: QPointF, card: QRectF) -> AppVolumeRow | None:
    """A linha de app (só a linha, não a gaveta dela) sob `pt`; a roda e o arrasto valem nela."""
    if pt.y() <= card.top() + fly._list_top() or pt.y() >= card.bottom():
        return None
    for row, y in rows_with_top(fly, card):
        if y <= pt.y() < y + ROW_PITCH:
            return row
    return None


# --- Pintura ---

def _paint_line(p: QPainter, label: str, lf: MinFont, value: int, nf: MinFont, left: float, right: float,
                top: float, line_h: float, ink: QColor, dim_ink: QColor, accent: QColor, strike: float, tint: float,
                alt_label: str = "", swap: float = 0.0):
    """Uma linha. Com `alt_label`, o nome se dissolve nele conforme `swap` (0 = `label`, 1 = `alt_label`)."""
    base = p.opacity()
    num = str(value)
    baseline = nf.baseline_in_box(top, line_h)
    nw = nf.width(num)
    nx = right - nw
    p.setPen(dim_ink)
    room = nx - 12.0 - left
    if not alt_label or swap <= 0.0:
        lf.draw(p, _elide(lf, label, room), left, baseline)
    elif swap >= 1.0:
        lf.draw(p, _elide(lf, alt_label, room), left, baseline)
    else:   # as duas palavras no mesmo lugar e na mesma linha de base, uma some enquanto a outra aparece
        p.setOpacity(base * (1.0 - swap))
        lf.draw(p, _elide(lf, label, room), left, baseline)
        p.setOpacity(base * swap)
        lf.draw(p, _elide(lf, alt_label, room), left, baseline)
        p.setOpacity(base)

    level = clamp(value / 100.0, 0.0, 1.0)
    color = mix_color(ink, accent, tint)
    p.setOpacity(base * lerp(DIM + (1.0 - DIM) * level, DIM, strike))
    p.setPen(color)
    nf.draw(p, num, nx, baseline)
    if strike > 0.002:
        y = baseline - nf.cap * 0.5
        x1, x2 = nx - 3.0, nx + nw + 3.0
        pen = QPen(color, 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(x1, y), QPointF(x1 + (x2 - x1) * min(1.0, strike), y))
    p.setOpacity(base)


def fold_amount(expand_t: float, index: int) -> float:
    """0..1 de cada linha ao abrir a lista: sobem e aparecem uma depois da outra, na linha do tempo da abertura."""
    return smoothstep(clamp((expand_t - FOLD_STAGGER * min(index, 5)) / FOLD_SPAN, 0.0, 1.0))


def paint(fly, p: QPainter, card: QRectF, bg_rect: QRectF, radius: float, now: float, animate: bool):
    """O conteúdo do cartão (o fundo, a sombra e a arte já foram pintados pelo flyout)."""
    th = fly.theme
    fx: TypeFx = fly._type_fx
    scrub: Scrub | None = fly._scrub
    x0, y0 = card.left(), card.top()
    left, right = x0 + PAD_X, card.right() - PAD_X
    base = p.opacity()

    def dragging(key: str) -> bool:
        return scrub is not None and scrub.moved and scrub.key == key

    _paint_line(p, t("volume_type_master"), label_font(True), fly.master_slider.display_value(), master_font(),
                left, right, y0 + MASTER_TOP, MASTER_LINE, th.text, th.muted_text, th.accent,
                fx.strike(MASTER_KEY, fly.master_muted, now, animate),
                fx.tint(MASTER_KEY, dragging(MASTER_KEY), now, animate),
                alt_label=master_label(True), swap=fx.master_word(fly.master_muted, now, animate))

    if fly._expand_t > 0.01:
        p.save()
        clip = QPainterPath()
        clip.addRoundedRect(bg_rect, radius, radius)
        p.setClipPath(clip)
        list_top = y0 + fly._list_top()
        p.setClipRect(QRectF(x0, list_top, card.width(), card.bottom() - list_top - (BOTTOM_PAD - 6.0)),
                      Qt.ClipOperation.IntersectClip)
        y = fly._list_rows_top(y0)
        lf, nf = label_font(False), row_font()
        for i, row in enumerate(fly._rows):
            h = row.get_total_height()
            if y + h >= list_top and y <= card.bottom():
                a = fold_amount(fly._expand_t, i)
                if a > 0.003:
                    dy = (1.0 - a) * FOLD_RISE
                    p.setOpacity(base * a)
                    _paint_line(p, row.display_name(), lf, row.slider.display_value(), nf, left, right, y + dy,
                                ROW_PITCH, th.text, th.muted_text, th.accent,
                                fx.strike(row.app_id, row.is_muted, now, animate),
                                fx.tint(row.app_id, dragging(row.app_id), now, animate))
                    row.last_x0, row.last_y_top = x0, y
                    if row._expand_t > 0.01:
                        row._draw_inline_drawer(p, x0, y)
            y += h
        p.setOpacity(base)
        fly._draw_scrollbar(p, x0, y0, card.height())
        p.restore()

    _paint_chevron(fly, p, card, now)
    if fx.busy(now):
        fly._start_anim_timer()   # uma troca de estado vinda de fora (mudo pelo teclado) também anima


def _paint_chevron(fly, p: QPainter, card: QRectF, now: float):
    fx: TypeFx = fly._type_fx
    shown = fx.hover.value(now)
    if shown <= 0.003:
        return
    th = fly.theme
    r = chevron_rect(card)
    cx, cy = r.center().x(), r.center().y() + 1.0 - (1.0 - shown) * 3.0
    dy = -2.1 + 4.2 * fly._expand_t   # ^ fechado (a lista abre para cima), v aberto
    if fly._vertical() == "top":
        dy = -dy
    color = mix_color(th.muted_text, th.text, fx.chevron.value(now))
    base = p.opacity()
    p.setOpacity(base * shown)
    pen = QPen(color, 1.8)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath()
    path.moveTo(cx - 3.5, cy - dy)
    path.lineTo(cx, cy + dy)
    path.lineTo(cx + 3.5, cy - dy)
    p.drawPath(path)
    p.setOpacity(base)


# --- Mouse ---

def press(fly, button, pt: QPointF, card: QRectF):
    """Botão apertado no cartão (pt no sistema do card)."""
    x0, y0 = card.left(), card.top()
    left_b = button == Qt.MouseButton.LeftButton
    md = fly._master_drawer
    if md.is_routing_open and y0 + fly.HEADER_H < pt.y() <= y0 + fly._list_top():
        if left_b and md.handle_drawer_press(pt, x0, y0 + fly.HEADER_H):
            fly._after_drawer_change()
        return
    if left_b and fly._type_fx.hover.target > 0.5 and chevron_rect(card).contains(pt):
        fly._chevron_pressed = True
        fly.update()
        return
    if master_line_rect(card).contains(pt):
        if button == Qt.MouseButton.RightButton:
            fly.toggle_master_drawer()
        elif left_b:
            _begin(fly, None, pt, master_label_rect(fly, card).contains(pt))
        return
    if fly._expand_t <= 0.5 or pt.y() <= y0 + fly._list_top():
        return
    if left_b and fly._press_scrollbar(pt, card):
        return
    for row, y in rows_with_top(fly, card):
        if y <= pt.y() < y + ROW_PITCH:
            if button == Qt.MouseButton.RightButton:
                fly._toggle_row_routing(row)
            elif left_b:
                _begin(fly, row, pt, row_label_rect(row, card, y).contains(pt))
            return
        if left_b and row.is_routing_open and row.handle_mouse_press(pt, Qt.MouseButton.LeftButton, x0, y):
            fly._after_row_drawer_change(row)
            return


def _begin(fly, row: AppVolumeRow | None, pt: QPointF, on_label: bool):
    slider = row.slider if row is not None else fly.master_slider
    fly._scrub = Scrub(row, pt.x(), int(slider.value), on_label)
    slider.is_dragging = True   # o volume que chega de fora não desliza por cima do arrasto
    if row is not None:
        fly._active_drag_row = row
    fly._start_anim_timer()
    fly.update()


def drag(fly, pt: QPointF) -> bool:
    """Mouse andando com um arrasto em curso: muda o volume. Devolve se havia arrasto."""
    s: Scrub | None = fly._scrub
    if s is None:
        return False
    dx = pt.x() - s.start_x
    if not s.moved:
        if abs(dx) < DRAG_SLOP:
            return True
        s.moved = True
        muted = s.row.is_muted if s.row is not None else fly.master_muted
        if muted:   # mexer no volume tira o mudo
            if s.row is not None:
                fly.app_mute_toggled.emit(s.row.app_id)
            else:
                fly.master_mute_toggled.emit()
        fly._start_anim_timer()
    value = int(round(clamp(s.start_value + dx * SCRUB_GAIN, 0.0, 100.0)))
    if s.row is not None:
        if value != s.row.slider.value:
            s.row.slider.value = value
            s.row.volume = value
            fly.app_volume_dragged.emit(s.row.app_id, value)
    elif value != fly.master_slider.value:
        fly.master_slider.value = value
        fly.master_volume_dragged.emit(value)
    fly.update()
    return True


def release(fly):
    """Botão solto: um clique (sem arrasto) no nome é mudo. O flyout solta os sliders depois."""
    s: Scrub | None = fly._scrub
    fly._scrub = None
    if s is None:
        return
    if not s.moved and s.on_label:
        if s.row is not None:
            fly.app_mute_toggled.emit(s.row.app_id)
        else:
            fly.master_mute_toggled.emit()
    fly._start_anim_timer()   # a cor de destaque sai
    fly.update()


def hover(fly, pt: QPointF, card: QRectF, now: float, animate: bool) -> bool:
    """Mouse andando sem arrasto: a seta, o cursor e o realce das gavetas. Devolve se algo mudou."""
    fx: TypeFx = fly._type_fx
    inside = card.contains(pt)
    on_chev = inside and chevron_rect(card).contains(pt)
    before = (fx.hover.target, fx.chevron.target)
    fx.hover.set(1.0 if inside else 0.0, now, animate)
    fx.chevron.set(1.0 if on_chev else 0.0, now, animate)
    on_line = master_line_rect(card).contains(pt) or row_at(fly, pt, card) is not None
    if on_chev:
        fly.setCursor(Qt.CursorShape.PointingHandCursor)
    elif on_line:
        fly.setCursor(Qt.CursorShape.SizeHorCursor)
    else:
        fly.unsetCursor()
    changed = before != (fx.hover.target, fx.chevron.target)
    md = fly._master_drawer
    if md.is_routing_open and md.handle_drawer_move(pt, card.left(), card.top() + fly.HEADER_H):
        changed = True
    for row, y in rows_with_top(fly, card):
        if row.is_routing_open and row.handle_mouse_move(pt, card.left(), y):
            changed = True
    return changed
