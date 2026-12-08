"""
Modal "Novidades": aparece uma vez depois de atualizar o Aimedget, com os destaques da versão. Protótipo aprovado:
`mockups/whats-new-modal.html` (as sugestões S1-S8 de lá foram aceitas). Dados em `app/hub/whats_new_notes.py`.

- Cartão central (580 px, altura fixa) sobre a janela do Hub, com o mesmo "Escurecer leve" do balão do "?".
- Entrada "05 Foco" (desfoque 8 → 0, escala .96 → 1, 320 ms) e as seções sobem em cascata (60 ms entre elas).
  Saída: o caminho de volta, 200 ms.
- Destaques com palco (`whats_new_stages.py`); o que não tem visual vira linha compacta em "Também nesta versão".
- "Ver todas as mudanças" desliza para a lista completa dentro do próprio modal (mola SLIDE), com "‹ Novidades" para
  voltar. A altura do cartão não muda na troca.
- Rolagem própria com mola; os palcos só tocam quando estão visíveis. Parado (nada visível animando), zero quadros.
- Esc, ×, Continuar ou clique fora fecham. Sem animações do Windows: tudo acontece na hora e os palcos mostram o
  quadro final.

Tudo é pintado num só widget-filho da janela (como o balão do "?"): nada de janela nova.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QKeyEvent, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from app.core.frame_clock import FrameTimer
from app.core.i18n import t
from app.core.minimal_motion import SLIDE, SLIDE_CURVE, Spring, Tween
from app.core.refresh_rate import FRAME_MS, refresh_interval_ms
from app.core.widget_animator import animations_enabled
from app.hub.components.help_popover import _blur_pixmap, _doc, _esc, _font
from app.hub.components.help_scene_kit import mix
from app.hub.components.whats_new_stages import Stage, make_stage, stage_color
from app.hub.theme import HubTheme, THEME_LIGHT
from app.hub.whats_new_notes import Release
from app.widgets.weather.motion import cubic_bezier

# --- medidas (as do protótipo) ---
CARD_W = 580.0
CARD_MAX_H = 660.0
WINDOW_MARGIN_X = 24.0
WINDOW_MARGIN_Y = 32.0
RADIUS = 18.0
PAD_X = 24.0
HEAD_TOP = 20.0
META_H = 20.0
META_GAP = 6.0
TITLE_PX = 22
TITLE_LINE = 29.0
HEAD_BOTTOM = 12.0
CLOSE_SIZE, CLOSE_INSET = 30.0, 16.0
BODY_TOP, BODY_BOTTOM = 6.0, 8.0
STAGE_RADIUS = 14.0
FEAT_TITLE_GAP, FEAT_TEXT_GAP, FEAT_GAP = 14.0, 4.0, 24.0
FEAT_TITLE_PX = 16.5
BODY_PX = 14
BODY_LINE = 21
ALSO_PX = 12
ROW_PAD = 10.0
ICON_BOX, ICON_RADIUS, ICON_GLYPH = 34.0, 10.0, 18.0
ROW_GAP_X = 14.0
ROW_TITLE_PX = 14
ROW_TEXT_PX = 13.5
FOOT_PAD_Y = 14.0
BTN_H, BTN_PAD_X, BTN_RADIUS = 38.0, 18.0, 10.0
LINK_PX = 13.5
CHEVRON = 14.0
BACK_GAP = 8.0
CL_GROUP_GAP, CL_FIRST_GAP, CL_HEAD_GAP = 16.0, 4.0, 6.0
CL_ITEM_GAP = 3.0
CL_BULLET_X, CL_TEXT_X = 6.0, 18.0
SHADOW_MARGIN = 56
SCROLL_STEP = 64.0
SCROLLBAR_W = 4.0

# --- movimento ---
ENTER_MS = 320
EXIT_MS = 200
CASCADE_DELAY_MS, CASCADE_STEP_MS, CASCADE_MS = 80, 60, 360
CASCADE_RISE = 10.0
HOVER_S = 0.2
PRESS_S = 0.12
THUMB_LINGER_S = 0.8
BLUR_RADIUS = 18.0
EASE_OUT = cubic_bezier(0.22, 1.0, 0.36, 1.0)
EASE_IN = cubic_bezier(0.4, 0.0, 1.0, 1.0)
EASE_HOVER = cubic_bezier(0.2, 0.8, 0.2, 1.0)
DIM_LIGHT, DIM_DARK = 0.18, 0.30   # "Escurecer leve", o mesmo do balão do "?"
SCROLL_KC = (420.0, 42.0)          # amortecimento crítico (c ≈ 2√k): macio na mola, 0 px de rebote/overshoot


def _lin(u: float) -> float:
    return u


def _single_line_w(font: QFont, text: str) -> float:
    return QFontMetricsF(font).horizontalAdvance(text)


# --- ícones das linhas compactas (desenhados; viewBox 24) ----------------------------------------------------------


def paint_icon(p: QPainter, name: str, box: QRectF, ink: QColor, accent: QColor):
    p.save()
    p.translate(box.topLeft())
    p.scale(box.width() / 24.0, box.height() / 24.0)
    pen = QPen(ink, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    if name == "bolt":
        # raio cheio (sem o miolo vazado): preenchido e contornado na mesma cor, para os cantos ficarem macios
        path = QPainterPath(QPointF(13.0, 2.0))
        for x, y in ((4.5, 13.5), (12.0, 13.5), (11.0, 22.0), (19.5, 10.5), (12.0, 10.5)):
            path.lineTo(QPointF(x, y))
        path.closeSubpath()
        p.setPen(pen)
        p.setBrush(ink)
        p.drawPath(path)
    elif name == "phone_check":
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(7.0, 2.5, 10.0, 19.0), 2.5, 2.5)
        p.drawLine(QPointF(11.0, 18.5), QPointF(13.0, 18.5))
        check = QPainterPath(QPointF(9.5, 10.5))
        check.lineTo(QPointF(11.5, 12.5))
        check.lineTo(QPointF(15.0, 8.5))
        p.setPen(QPen(accent, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(check)
    p.restore()


def _chevron(p: QPainter, x: float, cy: float, color: QColor, left: bool = False):
    """Chevron de 14 px (viewBox 14): "›" ou "‹"."""
    pen = QPen(color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath()
    if left:
        path.moveTo(x + 9.0, cy - 4.5)
        path.lineTo(x + 4.5, cy)
        path.lineTo(x + 9.0, cy + 4.5)
    else:
        path.moveTo(x + 5.0, cy - 4.5)
        path.lineTo(x + 9.5, cy)
        path.lineTo(x + 5.0, cy + 4.5)
    p.drawPath(path)


# --- blocos do corpo ------------------------------------------------------------------------------------------------


class Block:
    """Um pedaço do corpo rolável. `layout(w)` mede; `paint(p, x, y, w)` pinta com o topo em y."""

    height = 0.0
    gap_after = 0.0

    def layout(self, w: float, theme: HubTheme):
        raise NotImplementedError

    def paint(self, p: QPainter, x: float, y: float, w: float, theme: HubTheme, dirty: Optional[QRectF] = None):
        raise NotImplementedError


class FeatureBlock(Block):
    """Destaque: palco + título + uma frase."""

    gap_after = FEAT_GAP

    def __init__(self, stage: Stage, title: str, body: str):
        self.stage = stage
        self.title = title
        self.body = body

    def layout(self, w: float, theme: HubTheme):
        self._title_doc = _doc(f'<span style="color:{theme.text}">{_esc(self.title)}</span>', FEAT_TITLE_PX, w,
                               QFont.Weight.DemiBold)
        color = mix(theme.body, theme.menu_bg, 0.86)
        self._body_doc = _doc(f'<p style="line-height:{BODY_LINE}px; margin:0; color:{color}">{_esc(self.body)}</p>',
                              BODY_PX, w)
        self.height = (self.stage.height + FEAT_TITLE_GAP + self._title_doc.size().height() + FEAT_TEXT_GAP
                       + self._body_doc.size().height())

    def stage_rect(self, x: float, y: float, w: float) -> QRectF:
        return QRectF(x, y, w, self.stage.height)

    def paint(self, p: QPainter, x: float, y: float, w: float, theme: HubTheme, dirty: Optional[QRectF] = None):
        sr = self.stage_rect(x, y, w)
        if dirty is None or dirty.intersects(sr):
            path = QPainterPath()
            path.addRoundedRect(sr, STAGE_RADIUS, STAGE_RADIUS)
            p.save()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(stage_color(theme))
            p.drawPath(path)
            p.setClipPath(path, Qt.ClipOperation.IntersectClip)
            self.stage.paint(p, sr)
            p.restore()
            p.setPen(QPen(QColor(theme.line), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(sr.adjusted(0.5, 0.5, -0.5, -0.5), STAGE_RADIUS, STAGE_RADIUS)
        ty = sr.bottom() + FEAT_TITLE_GAP
        if dirty is not None and dirty.bottom() < ty:
            return
        p.save()
        p.translate(x, ty)
        self._title_doc.drawContents(p)
        p.translate(0, self._title_doc.size().height() + FEAT_TEXT_GAP)
        self._body_doc.drawContents(p)
        p.restore()


class ExtrasBlock(Block):
    """ "Também nesta versão": linhas compactas com ícone, título e uma frase."""

    gap_after = 12.0

    def __init__(self, heading: str, rows: List[Tuple[str, str, str]]):
        self.heading = heading
        self.rows = rows

    def layout(self, w: float, theme: HubTheme):
        self._head_font = _font(ALSO_PX, QFont.Weight.Bold)
        self._head_font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 106)
        self._head_h = 16.0 + 10.0
        text_w = w - ICON_BOX - ROW_GAP_X
        color = mix(theme.body, theme.menu_bg, 0.82)
        self._docs = []
        y = self._head_h
        self._row_y = []
        for _icon, title, body in self.rows:
            td = _doc(f'<span style="color:{theme.text}">{_esc(title)}</span>', ROW_TITLE_PX, text_w,
                      QFont.Weight.DemiBold)
            bd = _doc(f'<span style="color:{color}">{_esc(body)}</span>', ROW_TEXT_PX, text_w)
            self._docs.append((td, bd))
            self._row_y.append(y)
            h = max(ICON_BOX, td.size().height() + 1.0 + bd.size().height())
            y += ROW_PAD * 2 + h
        self.height = y

    def paint(self, p: QPainter, x: float, y: float, w: float, theme: HubTheme, dirty: Optional[QRectF] = None):
        p.setFont(self._head_font)
        p.setPen(QColor(theme.mute))
        p.drawText(QRectF(x, y, w, 16.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self.heading.upper())
        ink, acc = QColor(theme.text), QColor(theme.accent)
        for i, ((icon, _t, _b), (td, bd), ry) in enumerate(zip(self.rows, self._docs, self._row_y)):
            top = y + ry
            if i:
                p.setPen(QPen(QColor(theme.line), 1.0))
                p.drawLine(QPointF(x, top + 0.5), QPointF(x + w, top + 0.5))
            box = QRectF(x, top + ROW_PAD, ICON_BOX, ICON_BOX)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.panel2))
            p.drawRoundedRect(box, ICON_RADIUS, ICON_RADIUS)
            g = (ICON_BOX - ICON_GLYPH) / 2.0
            paint_icon(p, icon, box.adjusted(g, g, -g, -g), ink, acc)
            p.save()
            p.translate(x + ICON_BOX + ROW_GAP_X, top + ROW_PAD)
            td.drawContents(p)
            p.translate(0, td.size().height() + 1.0)
            bd.drawContents(p)
            p.restore()


class ChangelogBlock(Block):
    """Um grupo da lista completa: título em versalete e itens com marcador na cor de destaque."""

    def __init__(self, heading: str, items: List[str], first: bool):
        self.heading = heading
        self.items = items
        self.first = first

    def layout(self, w: float, theme: HubTheme):
        self._head_font = _font(ALSO_PX, QFont.Weight.Bold)
        self._head_font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 106)
        self._top = CL_FIRST_GAP if self.first else CL_GROUP_GAP
        y = self._top + 16.0 + CL_HEAD_GAP
        self._docs = []
        for it in self.items:
            d = _doc(f'<p style="line-height:{BODY_LINE}px; margin:0; color:{theme.body}">{_esc(it)}</p>',
                     ROW_TEXT_PX, w - CL_TEXT_X)
            self._docs.append((y, d))
            y += d.size().height() + CL_ITEM_GAP
        self.height = y

    def paint(self, p: QPainter, x: float, y: float, w: float, theme: HubTheme, dirty: Optional[QRectF] = None):
        p.setFont(self._head_font)
        p.setPen(QColor(theme.mute))
        p.drawText(QRectF(x, y + self._top, w, 16.0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   self.heading.upper())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.accent))
        for dy, d in self._docs:
            p.drawEllipse(QPointF(x + CL_BULLET_X, y + dy + BODY_LINE / 2.0), 2.4, 2.4)
            p.save()
            p.translate(x + CL_TEXT_X, y + dy)
            d.drawContents(p)
            p.restore()


@dataclass
class _View:
    blocks: List[Block]
    scroll: Spring = field(default_factory=lambda: Spring(0.0, SCROLL_KC))
    content_h: float = 0.0
    header_h: float = 0.0
    thumb: Tween = field(default_factory=lambda: Tween(0.0, 0.2, _lin))
    last_scroll: float = -1e9


# --- o modal --------------------------------------------------------------------------------------------------------


class WhatsNewModal(QWidget):
    """O modal aberto. Cobre a janela (para escurecer e fechar no clique fora) e pinta o cartão no centro."""

    closed = Signal()

    def __init__(self, host: QWidget, release: Release, theme: HubTheme = THEME_LIGHT):
        super().__init__(host)
        self._host = host
        self._release = release
        self._theme = theme
        self._animated = animations_enabled()

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setGeometry(host.rect())
        host.installEventFilter(self)

        self._timer = FrameTimer(self)
        self._timer.timeout.connect(self._tick)
        self._thumb_timer = QTimer(self)
        self._thumb_timer.setSingleShot(True)
        self._thumb_timer.timeout.connect(self._on_thumb_linger)

        self._progress = 0.0          # 0 = fechado, 1 = aberto (já com a curva)
        self._opening = True
        self._anim_t0: Optional[float] = None
        self._open_t0: Optional[float] = None    # início da cascata das seções
        self._from = 1.0
        self._closing_done = False
        self._blurred: Optional[QPixmap] = None
        self._blurred_at = QPointF()
        self._sharp_chrome: Optional[QPixmap] = None
        self._sharp_at = QPointF()
        self._exit_sharp: Optional[QPixmap] = None
        self._body_buf: Optional[QPixmap] = None
        self._shadow: Optional[QPixmap] = None
        self._backdrop: Optional[QPixmap] = None       # foto do Hub atrás do modal (evita repintar ~80 widgets/frame)
        self._settled_bg: Optional[QPixmap] = None     # foto do Hub + dim final + sombra já pré-compostos (a == 1)

        # 0 = destaques, 1 = lista completa
        self._view_from = 0.0
        self._view_to = 0.0
        self._view_t0 = -1e9
        self._view_pos = 0.0

        self._hover_key: Optional[str] = None
        self._pressed_key: Optional[str] = None
        self._hover: Dict[str, Tween] = {}
        self._press = Tween(0.0, PRESS_S, EASE_HOVER)

        self._stages: List[Stage] = []
        self._build_views()
        self._relayout()

    # --- conteúdo ---------------------------------------------------------------------------------------------

    @property
    def release(self) -> Release:
        return self._release

    @property
    def stages(self) -> List[Stage]:
        return list(self._stages)

    def _build_views(self):
        rel = self._release
        dpr = self.devicePixelRatioF() or 1.0
        main: List[Block] = []
        self._stages = []
        for h in rel.highlights:
            st = make_stage(h.stage, self._theme, self._animated, dpr)
            self._stages.append(st)
            main.append(FeatureBlock(st, t(h.title_key), t(h.body_key)))
        if rel.extras:
            main.append(ExtrasBlock(t("wn_also"), [(e.icon, t(e.title_key), t(e.body_key)) for e in rel.extras]))
        log: List[Block] = [ChangelogBlock(t(g), [t(k) for k in items], i == 0)
                            for i, (g, items) in enumerate(rel.changelog)]
        self._views = [_View(main), _View(log)]

    def _relayout(self):
        th = self._theme
        host_w, host_h = float(self.width()), float(self.height())
        w = min(CARD_W, max(360.0, host_w - 2 * WINDOW_MARGIN_X))
        h = min(CARD_MAX_H, max(320.0, host_h - 2 * WINDOW_MARGIN_Y))
        self._card = QRectF((host_w - w) / 2.0, (host_h - h) / 2.0, w, h)
        content_w = w - 2 * PAD_X

        # cabeçalhos e rodapés (iguais nas duas vistas, exceto o "‹ Novidades")
        self._title_font = _font(TITLE_PX, QFont.Weight.Bold)
        self._pill_font = _font(11.5, QFont.Weight.DemiBold)
        self._meta_font = _font(12)
        self._link_font = _font(LINK_PX)
        self._back_font = _font(13)
        self._btn_font = _font(14, QFont.Weight.DemiBold)
        # Métricas fixas do cabeçalho/rodapé: calculadas uma vez no relayout em vez de 6x/frame no paintEvent
        self._pill_text = t("wn_version", version=self._release.key)
        self._pill_w = _single_line_w(self._pill_font, self._pill_text) + 18.0
        self._btn_w = _single_line_w(self._btn_font, t("wn_continue")) + 2 * BTN_PAD_X
        self._all_text_w = _single_line_w(self._link_font, t("wn_all_changes"))
        self._all_w = self._all_text_w + 4.0 + CHEVRON
        self._back_w = CHEVRON + 2.0 + _single_line_w(self._back_font, t("wn_back"))
        self._views[0].header_h = HEAD_TOP + META_H + META_GAP + TITLE_LINE + HEAD_BOTTOM
        self._views[1].header_h = HEAD_TOP + 20.0 + BACK_GAP + TITLE_LINE + HEAD_BOTTOM
        self._foot_h = FOOT_PAD_Y * 2 + BTN_H
        for v in self._views:
            y = BODY_TOP
            for b in v.blocks:
                b.layout(content_w, th)
                y += b.height + b.gap_after
            v.content_h = y - (v.blocks[-1].gap_after if v.blocks else 0.0) + BODY_BOTTOM
            v.scroll.t = min(v.scroll.t, self._max_scroll(v))
            v.scroll.snap(min(v.scroll.x, self._max_scroll(v)))
        self._blurred = None
        self._sharp_chrome = None
        self._exit_sharp = None
        self._body_buf = None
        self._shadow = None
        self._settled_bg = None
        self._update_live()

    def _viewport_h(self, v: _View) -> float:
        return self._card.height() - v.header_h - self._foot_h

    def _max_scroll(self, v: _View) -> float:
        return max(0.0, v.content_h - self._viewport_h(v))

    # --- geometria (coordenadas do cartão, por vista) ----------------------------------------------------------

    def _view_origin(self, i: int) -> QPointF:
        return QPointF(self._card.x() + (i - self._view_pos) * self._card.width(), self._card.y())

    def _viewport(self, i: int) -> QRectF:
        o = self._view_origin(i)
        v = self._views[i]
        return QRectF(o.x(), o.y() + v.header_h, self._card.width(), self._viewport_h(v))

    def _hit_rects(self, i: int) -> Dict[str, QRectF]:
        o = self._view_origin(i)
        w, h = self._card.width(), self._card.height()
        rects = {f"close{i}": QRectF(o.x() + w - CLOSE_INSET - CLOSE_SIZE, o.y() + CLOSE_INSET, CLOSE_SIZE, CLOSE_SIZE)}
        foot_y = o.y() + h - self._foot_h
        rects[f"continue{i}"] = QRectF(o.x() + w - PAD_X - self._btn_w, foot_y + FOOT_PAD_Y, self._btn_w, BTN_H)
        if i == 0:
            rects["all"] = QRectF(o.x() + PAD_X, foot_y + FOOT_PAD_Y, self._all_w, BTN_H)
        else:
            rects["back"] = QRectF(o.x() + PAD_X - 4.0, o.y() + HEAD_TOP, self._back_w + 4.0, 20.0)
        return rects

    def _active_view(self) -> int:
        return 1 if self._view_to >= 0.5 else 0

    def _block_tops(self, i: int) -> List[float]:
        y = BODY_TOP
        out = []
        for b in self._views[i].blocks:
            out.append(y)
            y += b.height + b.gap_after
        return out

    def card_rect(self) -> QRectF:
        return QRectF(self._card)

    def stage_rects(self) -> List[QRectF]:
        """Onde cada palco está agora (coordenadas da janela)."""
        vp = self._viewport(0)
        v = self._views[0]
        dpr = self.devicePixelRatioF() or 1.0
        scroll_px = round(v.scroll.x * dpr) / dpr
        out = []
        for b, top in zip(v.blocks, self._block_tops(0)):
            if isinstance(b, FeatureBlock):
                out.append(b.stage_rect(vp.x() + PAD_X, vp.y() + top - scroll_px, vp.width() - 2 * PAD_X))
        return out

    # --- abrir / fechar ---------------------------------------------------------------------------------------

    def _capture_backdrop(self):
        """Fotografa o Hub atrás do modal antes de exibir: com WA_OpaquePaintEvent, zera as repinturas do Hub."""
        if (
            self._host is not None
            and self._host.isVisible()
            and self._host.width() > 0
            and self._host.height() > 0
            and not self.isVisible()
        ):
            self._backdrop = self._host.grab()
            self._settled_bg = None
            self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        else:
            self._clear_backdrop()

    def _clear_backdrop(self):
        self._backdrop = None
        self._settled_bg = None
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)

    def _settled_backdrop(self) -> Optional[QPixmap]:
        """Foto do Hub já com o véu `dim` final e a sombra do cartão pré-compostos (usada quando a == 1.0)."""
        if self._backdrop is None:
            return None
        if self._settled_bg is None:
            pm = self._backdrop.copy()
            p = QPainter(pm)
            dim = QColor(10, 10, 12)
            dim.setAlphaF(DIM_DARK if self._theme.is_dark else DIM_LIGHT)
            p.fillRect(self.rect(), dim)
            m = SHADOW_MARGIN
            p.drawPixmap(QPointF(self._card.x() - m, self._card.y() - m), self._shadow_pixmap())
            p.end()
            self._settled_bg = pm
        return self._settled_bg

    def open_animated(self):
        self.setGeometry(self._host.rect())
        self._relayout()
        self._capture_backdrop()
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.PopupFocusReason)
        self._opening = True
        if not self._animated:
            self._progress = 1.0
            self._open_t0 = None
            self._update_live()
            self.update()
            return
        self._progress = 0.0
        self._warm_caches()
        self._anim_t0 = self._open_t0 = time.perf_counter()
        self._start_timer()
        self.update()

    def _warm_caches(self):
        """Sombra, fundo congelado, cartão desfocado, blurs do mural e primeira foto de cada palco ANTES do relógio."""
        now = time.perf_counter()
        self._shadow_pixmap()
        self._settled_backdrop()
        self._blurred_card(now)
        dpr = self.devicePixelRatioF() or 1.0
        for st, r in zip(self._stages, self.stage_rects()):
            if hasattr(st, "warm_blurs"):
                st.warm_blurs()
            pm = QPixmap(max(1, int(r.width() * dpr)), max(1, int(r.height() * dpr)))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            st.paint(p, QRectF(0, 0, r.width(), r.height()))
            p.end()

    def dismiss(self):
        if self._closing_done or (not self._opening and self._anim_t0 is not None):
            return
        self._opening = False
        for s in self._stages:
            s.set_live(False)
        if not self._animated or not self.isVisible():
            self._finish_close()
            return
        self._from = self._progress
        # Na saída, congela o cartão inteiro em 1:1 (com o corpo rolado onde está) para encolher sem hinting snap
        self._exit_sharp = self._capture_full_card(time.perf_counter())
        self._blurred = _blur_pixmap(self._exit_sharp, radius=BLUR_RADIUS)
        self._blurred_at = self._sharp_at
        self._anim_t0 = time.perf_counter()
        self._start_timer()

    def is_open(self) -> bool:
        return self.isVisible() and self._opening

    def is_animating(self) -> bool:
        return self._timer.isActive()

    def show_all_changes(self):
        self._go_view(1)

    def show_highlights(self):
        self._go_view(0)

    def view_position(self) -> float:
        return self._view_pos

    def _go_view(self, to: int):
        if float(to) == self._view_to:
            return
        self._view_from = self._view_pos
        self._view_to = float(to)
        if not self._animated:
            self._view_pos = self._view_to
            self._update_live()
            self.update()
            return
        self._view_t0 = time.perf_counter()
        self._start_timer()

    def scroll_by(self, dy: float, view: Optional[int] = None):
        v = self._views[self._active_view() if view is None else view]
        v.scroll.t = max(0.0, min(self._max_scroll(v), v.scroll.t + dy))
        now = time.perf_counter()
        v.last_scroll = now
        v.thumb.set(1.0, now, self._animated)
        if not self._animated:
            v.scroll.snap(v.scroll.t)
            self._update_live()
            self.update()
            return
        self._start_timer()

    def scroll_offset(self, view: int = 0) -> float:
        return self._views[view].scroll.x

    def _start_timer(self):
        if not self._timer.isActive():
            self._last_tick = time.perf_counter()
            self._timer.setInterval(refresh_interval_ms(self) or FRAME_MS)
            self._timer.start()

    def _update_live(self):
        """Cada palco toca só se o modal está aberto, na vista dos destaques, e ele aparece na rolagem."""
        on = self._opening and self._progress > 0.0 and self._view_to < 0.5 and self._view_pos < 0.5
        vp = self._viewport(0)
        for st, r in zip(self._stages, self.stage_rects()):
            seen = r.intersected(vp)
            frac = (seen.height() / r.height()) if r.height() > 0 and not seen.isEmpty() else 0.0
            st.set_live(on and frac >= 0.15)

    def _on_thumb_linger(self):
        """Acorda uma única vez após THUMB_LINGER_S para fazer o fade-out da barrinha de rolagem."""
        if not self._closing_done and self.isVisible():
            self._start_timer()

    def _tick(self):
        now = time.perf_counter()
        window_dirty = False
        card_dirty = False
        scroll_dirty = False
        thumb_only_dirty = False
        head_line_dirty = False
        thumb_wait_ms: Optional[int] = None

        if self._anim_t0 is not None:
            dur = ENTER_MS if self._opening else EXIT_MS
            raw = min(1.0, (now - self._anim_t0) * 1000.0 / dur)
            self._progress = EASE_OUT(raw) if self._opening else self._from * (1.0 - EASE_IN(raw))
            if raw >= 1.0:
                self._anim_t0 = None
                self._body_buf = None
                if not self._opening:
                    self._finish_close()
                    return
                window_dirty = True
            else:
                window_dirty = True
        if self._open_t0 is not None:
            n = len(self._views[0].blocks)
            if (now - self._open_t0) * 1000.0 > CASCADE_DELAY_MS + n * CASCADE_STEP_MS + CASCADE_MS:
                self._open_t0 = None
            card_dirty = True
        if self._view_t0 > 0:
            q = SLIDE_CURVE.at(now - self._view_t0)
            self._view_pos = self._view_from + (self._view_to - self._view_from) * q
            if now - self._view_t0 >= SLIDE_CURVE.duration:
                self._view_pos = self._view_to
                self._view_t0 = -1e9
            card_dirty = True
        dt = 1.0 / 60.0 if not hasattr(self, "_last_tick") else max(0.0, min(0.05, now - self._last_tick))
        self._last_tick = now
        for v in self._views:
            if not v.scroll.settled():
                prev_x = v.scroll.x
                v.scroll.step(dt)
                # Mesmo piso do SmoothScroller do Hub (1 px/quadro): evita que a cauda exponencial fique
                # parada vários frames no último pixel e dê um "tick" atrasado de 1 px no final.
                rem_prev = v.scroll.t - prev_x
                if abs(v.scroll.x - prev_x) < 1.0 and rem_prev != 0.0:
                    floor = max(1.0, 60.0 * dt)
                    if abs(rem_prev) <= floor:
                        v.scroll.snap()
                    else:
                        v.scroll.x = prev_x + (floor if rem_prev > 0 else -floor)
                        v.scroll.v = (floor / dt if rem_prev > 0 else -floor / dt) if dt > 0 else 0.0
                if abs(v.scroll.t - v.scroll.x) < 0.4:
                    v.scroll.snap()
                scroll_dirty = True
                if prev_x <= 24.0 or v.scroll.x <= 24.0:
                    head_line_dirty = True
            if v.thumb.target > 0.0 and now - v.last_scroll > THUMB_LINGER_S:
                v.thumb.set(0.0, now)
            if v.thumb.busy(now):
                thumb_only_dirty = True
            elif v.thumb.target > 0.0:
                rem = max(16, int((THUMB_LINGER_S - (now - v.last_scroll)) * 1000.0) + 16)
                thumb_wait_ms = rem if thumb_wait_ms is None else min(thumb_wait_ms, rem)
        if any(tw.busy(now) for tw in self._hover.values()) or self._press.busy(now):
            card_dirty = True
        self._update_live()
        any_busy = window_dirty or card_dirty or scroll_dirty or thumb_only_dirty
        for st in self._stages:
            st.advance(now)
            any_busy = any_busy or st.busy()

        if window_dirty or self._progress < 1.0:
            self.update()
        elif card_dirty or (scroll_dirty and head_line_dirty):
            self.update(self._card.toAlignedRect())
        elif scroll_dirty:
            vp_inner = self._viewport(self._active_view()).adjusted(1.0, 0.0, -1.0, 0.0).toAlignedRect()
            self.update(vp_inner)
        else:
            vp = self._viewport(self._active_view())
            vp_aligned = vp.adjusted(1.0, 0.0, -1.0, 0.0).toAlignedRect()
            if thumb_only_dirty:
                # só a barrinha de 4 px mudando de opacidade
                bar = QRectF(vp.right() - 8.0 - SCROLLBAR_W, vp.y(), SCROLLBAR_W + 8.0, vp.height()).toAlignedRect()
                self.update(bar.intersected(vp_aligned))
            # só os palcos andam: repinta estritamente dentro do viewport (nunca encosta no cabeçalho/rodapé!)
            vp0 = self._viewport(0)
            vp0_aligned = vp0.adjusted(1.0, 0.0, -1.0, 0.0).toAlignedRect()
            for st, r in zip(self._stages, self.stage_rects()):
                if st.live and st.dirty:
                    st.dirty = False
                    dirty = r.intersected(vp0)
                    if not dirty.isEmpty():
                        self.update(dirty.toAlignedRect().intersected(vp0_aligned))
        if not any_busy:
            self._timer.stop()
            if thumb_wait_ms is not None:
                self._thumb_timer.start(thumb_wait_ms)

    def _finish_close(self):
        if self._closing_done:
            return
        self._closing_done = True
        self._timer.stop()
        self._thumb_timer.stop()
        for s in self._stages:
            s.set_live(False)
        if self._host is not None:
            self._host.removeEventFilter(self)
        self.hide()
        self.closed.emit()
        self.deleteLater()

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self._clear_backdrop()
        for s in self._stages:
            s.set_theme(theme)
        self._relayout()
        self.update()

    # --- eventos ----------------------------------------------------------------------------------------------

    def eventFilter(self, obj, event):
        if obj is self._host and event.type() == QEvent.Type.Resize:
            self._clear_backdrop()
            self.setGeometry(self._host.rect())
            self._relayout()
        return super().eventFilter(obj, event)

    def _key_at(self, pos: QPointF) -> Optional[str]:
        i = self._active_view()
        for k, r in self._hit_rects(i).items():
            if r.contains(pos):
                return k
        return None

    def _set_hover(self, key: Optional[str]):
        if key == self._hover_key:
            return
        now = time.perf_counter()
        for k in (self._hover_key, key):
            if k is not None and k not in self._hover:
                self._hover[k] = Tween(0.0, HOVER_S, EASE_HOVER)
        if self._hover_key is not None:
            self._hover[self._hover_key].set(0.0, now, self._animated)
        if key is not None:
            self._hover[key].set(1.0, now, self._animated)
        self._hover_key = key
        self.setCursor(Qt.CursorShape.PointingHandCursor if key else Qt.CursorShape.ArrowCursor)
        self._start_timer()
        self.update(self._card.toAlignedRect())

    def _hover_value(self, key: str, now: float) -> float:
        tw = self._hover.get(key)
        return tw.value(now) if tw is not None else 0.0

    def mouseMoveEvent(self, event):
        pos = event.position()
        self._set_hover(self._key_at(pos))
        vp = self._viewport(self._active_view())
        if vp.contains(pos) and self._max_scroll(self._views[self._active_view()]) > 0:
            v = self._views[self._active_view()]
            now = time.perf_counter()
            v.last_scroll = now
            if v.thumb.target < 1.0:
                v.thumb.set(1.0, now, self._animated)
                self._start_timer()
            elif not self._timer.isActive():
                self._thumb_timer.start(int(THUMB_LINGER_S * 1000) + 16)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._set_hover(None)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        pos = event.position()
        if not self._card.contains(pos):
            self.dismiss()
            event.accept()
            return
        key = self._key_at(pos)
        self._pressed_key = key
        if key and key.startswith("continue"):
            self._press.set(1.0, time.perf_counter(), self._animated)
            self._start_timer()
        event.accept()

    def mouseReleaseEvent(self, event):
        key = self._key_at(event.position())
        pressed, self._pressed_key = self._pressed_key, None
        self._press.set(0.0, time.perf_counter(), self._animated)
        self._start_timer()
        if key is None or key != pressed:
            return
        if key.startswith("close") or key.startswith("continue"):
            self.dismiss()
        elif key == "all":
            self.show_all_changes()
        elif key == "back":
            self.show_highlights()
        event.accept()

    def wheelEvent(self, event):
        dy = event.angleDelta().y()
        if dy:
            self.scroll_by(-dy / 120.0 * SCROLL_STEP)
        event.accept()        # a página atrás não rola com o modal aberto

    def keyPressEvent(self, event: QKeyEvent):
        k = event.key()
        vp_h = self._viewport_h(self._views[self._active_view()])
        if k == Qt.Key.Key_Escape:
            self.dismiss()
        elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.dismiss()
        elif k in (Qt.Key.Key_Backspace, Qt.Key.Key_Left) and self._active_view() == 1:
            self.show_highlights()
        elif k == Qt.Key.Key_Down:
            self.scroll_by(SCROLL_STEP)
        elif k == Qt.Key.Key_Up:
            self.scroll_by(-SCROLL_STEP)
        elif k in (Qt.Key.Key_PageDown, Qt.Key.Key_Space):
            self.scroll_by(vp_h * 0.85)
        elif k == Qt.Key.Key_PageUp:
            self.scroll_by(-vp_h * 0.85)
        elif k == Qt.Key.Key_Home:
            self.scroll_by(-1e6)
        elif k == Qt.Key.Key_End:
            self.scroll_by(1e6)
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    # --- pintura ----------------------------------------------------------------------------------------------

    def _card_path(self) -> QPainterPath:
        path = QPainterPath()
        path.addRoundedRect(self._card, RADIUS, RADIUS)
        return path

    def _shadow_pixmap(self) -> QPixmap:
        if self._shadow is None:
            dpr = self.devicePixelRatioF() or 1.0
            m = SHADOW_MARGIN
            w, h = self._card.width() + 2 * m, self._card.height() + 2 * m
            pm = QPixmap(int(w * dpr), int(h * dpr))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            alpha = 0.14 + (0.35 if self._theme.is_dark else 0.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, int(255 * min(1.0, alpha))))
            p.drawRoundedRect(QRectF(m, m + 20, self._card.width(), self._card.height()), RADIUS, RADIUS)
            p.end()
            self._shadow = _blur_pixmap(pm, radius=44.0)
        return self._shadow

    def _paint_chrome(self, p: QPainter, i: int, now: float):
        """Cabeçalho e rodapé de uma vista (fora da rolagem)."""
        th = self._theme
        o = self._view_origin(i)
        w, h = self._card.width(), self._card.height()
        x = o.x() + PAD_X
        ink, mute, acc = QColor(th.text), QColor(th.mute), QColor(th.accent)
        hits = self._hit_rects(i)
        if i == 0:
            # selo da versão + mês
            pill = QRectF(x, o.y() + HEAD_TOP, self._pill_w, META_H)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(mix(th.accent, th.menu_bg, 0.20)))
            p.drawRoundedRect(pill, META_H / 2, META_H / 2)
            p.setFont(self._pill_font)
            p.setPen(ink)
            p.drawText(pill, Qt.AlignmentFlag.AlignCenter, self._pill_text)
            p.setFont(self._meta_font)
            p.setPen(mute)
            p.drawText(QRectF(pill.right() + 8.0, pill.y(), w, META_H),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, t(self._release.date_key))
            title_y = pill.bottom() + META_GAP
            title = t("wn_title")
        else:
            back = hits["back"]
            hv = self._hover_value("back", now)
            c = QColor(mix(th.text, th.mute, hv))
            _chevron(p, back.x() + 4.0 - 4.0, back.center().y(), c, left=True)
            p.setFont(self._back_font)
            p.setPen(c)
            p.drawText(QRectF(back.x() + 4.0 + CHEVRON - 2.0, back.y(), back.width(), back.height()),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, t("wn_back"))
            title_y = o.y() + HEAD_TOP + 20.0 + BACK_GAP
            title = t("wn_all_title", version=self._release.key)
        p.setFont(self._title_font)
        p.setPen(ink)
        p.drawText(QRectF(x, title_y, w - 2 * PAD_X - CLOSE_SIZE, TITLE_LINE),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)

        # ×
        cr = hits[f"close{i}"]
        hv = self._hover_value(f"close{i}", now)
        if hv > 0.0:
            bg = QColor(th.panel2)
            bg.setAlphaF(hv)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(cr, 8.0, 8.0)
        xc = QColor(mix(th.text, th.mute, hv))
        p.setPen(QPen(xc, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        c = cr.center()
        p.drawLine(QPointF(c.x() - 5, c.y() - 5), QPointF(c.x() + 5, c.y() + 5))
        p.drawLine(QPointF(c.x() + 5, c.y() - 5), QPointF(c.x() - 5, c.y() + 5))

        # fio sob o cabeçalho: aparece conforme o corpo rola por baixo dele
        head_a = max(0.0, min(1.0, self._views[i].scroll.x / 16.0))
        if head_a > 0.0:
            hc = QColor(th.line)
            hc.setAlphaF(hc.alphaF() * head_a)
            hy = o.y() + self._views[i].header_h
            p.setPen(QPen(hc, 1.0))
            p.drawLine(QPointF(o.x(), hy - 0.5), QPointF(o.x() + w, hy - 0.5))

        # rodapé
        foot_y = o.y() + h - self._foot_h
        p.setPen(QPen(QColor(th.line), 1.0))
        p.drawLine(QPointF(o.x(), foot_y + 0.5), QPointF(o.x() + w, foot_y + 0.5))
        if i == 0:
            lr = hits["all"]
            hv = self._hover_value("all", now)
            c = QColor(mix(th.text, th.mute, hv))
            p.setFont(self._link_font)
            p.setPen(c)
            p.drawText(QRectF(lr.x(), lr.y(), self._all_text_w + 2, lr.height()),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, t("wn_all_changes"))
            _chevron(p, lr.x() + self._all_text_w + 4.0 + 2.0 * EASE_HOVER(hv) - 4.0, lr.center().y() + 0.5, c)
        br = hits[f"continue{i}"]
        press = self._press.value(now) if self._pressed_key == f"continue{i}" else 0.0
        s = 1.0 - 0.03 * press
        bc = br.center()
        btn = QRectF(bc.x() - br.width() * s / 2, bc.y() - br.height() * s / 2, br.width() * s, br.height() * s)
        hv = self._hover_value(f"continue{i}", now)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(mix(th.accent_hover or th.accent, th.accent, hv)))
        p.drawRoundedRect(btn, BTN_RADIUS, BTN_RADIUS)
        p.setFont(self._btn_font)
        p.setPen(QColor(th.ink))
        p.drawText(btn, Qt.AlignmentFlag.AlignCenter, t("wn_continue"))

    def _paint_body(self, p: QPainter, i: int, now: float):
        th = self._theme
        v = self._views[i]
        vp = self._viewport(i)
        p.save()
        p.setClipRect(vp, Qt.ClipOperation.IntersectClip)
        x = vp.x() + PAD_X
        w = vp.width() - 2 * PAD_X
        dpr = self.devicePixelRatioF() or 1.0
        scroll_px = round(v.scroll.x * dpr) / dpr
        base = vp.y() - scroll_px
        dirty = getattr(self, "_dirty", None)
        cascade = self._open_t0 is not None and i == 0
        for n, (b, top) in enumerate(zip(v.blocks, self._block_tops(i))):
            y = base + top
            if y > vp.bottom() or y + b.height < vp.top():
                continue
            if dirty is not None and (y > dirty.bottom() or y + b.height < dirty.top()):
                continue
            if cascade:
                raw = ((now - self._open_t0) * 1000.0 - CASCADE_DELAY_MS - n * CASCADE_STEP_MS) / CASCADE_MS
                e = EASE_OUT(max(0.0, min(1.0, raw)))
                if e <= 0.0:
                    continue
                p.save()
                p.setOpacity(p.opacity() * e)
                b.paint(p, x, y + CASCADE_RISE * (1.0 - e), w, th, dirty=dirty)
                p.restore()
            else:
                b.paint(p, x, y, w, th, dirty=dirty)
        # barra de rolagem fina, só enquanto rola ou o mouse está no corpo
        mx = self._max_scroll(v)
        ta = v.thumb.value(now)
        if mx > 0 and ta > 0.01:
            track = vp.height() - 12.0
            th_h = max(28.0, track * vp.height() / v.content_h)
            ty = vp.y() + 6.0 + (track - th_h) * (v.scroll.x / mx)
            c = QColor(th.mute)
            c.setAlphaF(0.45 * ta)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(QRectF(vp.right() - 4.0 - SCROLLBAR_W, ty, SCROLLBAR_W, th_h),
                              SCROLLBAR_W / 2, SCROLLBAR_W / 2)
        p.restore()

    def _paint_views(self, p: QPainter, now: float, with_body: bool = True):
        for i in range(len(self._views)):
            off = abs(i - self._view_pos)
            if off >= 1.0:
                continue
            p.save()
            p.setOpacity(p.opacity() * (1.0 - 0.4 * off))
            if with_body:
                self._paint_body(p, i, now)
            if self._chrome_dirty(i):
                self._paint_chrome(p, i, now)
            p.restore()

    def _chrome_dirty(self, i: int) -> bool:
        """Cabeçalho ou rodapé da vista i tocam a região que está sendo repintada?"""
        d = getattr(self, "_dirty", None)
        if d is None:
            return True
        o = self._view_origin(i)
        w, h = self._card.width(), self._card.height()
        head = QRectF(o.x(), o.y(), w, self._views[i].header_h)
        foot = QRectF(o.x(), o.y() + h - self._foot_h, w, self._foot_h)
        return d.intersects(head) or d.intersects(foot)

    def _paint_card(self, p: QPainter, now: float, with_body: bool = True):
        th = self._theme
        path = self._card_path()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(th.menu_bg))
        p.drawPath(path)
        p.save()
        p.setClipPath(path, Qt.ClipOperation.IntersectClip)
        self._paint_views(p, now, with_body)
        p.restore()
        p.setPen(QPen(QColor(th.line), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

    def _capture_full_card(self, now: float) -> QPixmap:
        """Fotografa o cartão inteiro em escala 1:1 (DPR) para animar entrada/saída sem saltos de font hinting."""
        dpr = self.devicePixelRatioF() or 1.0
        m = 24.0
        r = self._card.adjusted(-m, -m, m, m)
        pm = QPixmap(max(1, int(round(r.width() * dpr))), max(1, int(round(r.height() * dpr))))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(-r.x(), -r.y())
        old_dirty = getattr(self, "_dirty", None)
        self._dirty = None
        try:
            self._paint_card(p, now, with_body=True)
        finally:
            self._dirty = old_dirty
        p.end()
        self._sharp_at = r.topLeft()
        return pm

    def _sharp_chrome_card(self, now: float) -> QPixmap:
        """Cartão nítido sem corpo, em escala 1:1 (DPR), reutilizado na entrada e como fonte do blur."""
        if self._sharp_chrome is None:
            dpr = self.devicePixelRatioF() or 1.0
            m = 24.0
            r = self._card.adjusted(-m, -m, m, m)
            pm = QPixmap(max(1, int(round(r.width() * dpr))), max(1, int(round(r.height() * dpr))))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            p.translate(-r.x(), -r.y())
            old_dirty = getattr(self, "_dirty", None)
            self._dirty = None
            try:
                self._paint_card(p, now, with_body=False)
            finally:
                self._dirty = old_dirty
            p.end()
            self._sharp_chrome = pm
            self._sharp_at = r.topLeft()
        return self._sharp_chrome

    def _blurred_card(self, now: float) -> QPixmap:
        """O cartão desfocado, sem o corpo (as seções entram em cascata por cima). Feito uma vez, ao abrir."""
        if self._blurred is None:
            chrome = self._sharp_chrome_card(now)
            self._blurred = _blur_pixmap(chrome, radius=BLUR_RADIUS)
            self._blurred_at = self._sharp_at
        return self._blurred

    def _paint_body_1x(self, p: QPainter, now: float):
        """Renderiza o corpo em cascata em escala 1:1 num buffer reutilizável durante a entrada (a < 1.0)."""
        dpr = self.devicePixelRatioF() or 1.0
        vp = self._viewport(0)
        pw = max(1, int(round(vp.width() * dpr)))
        ph = max(1, int(round(vp.height() * dpr)))
        if self._body_buf is None or self._body_buf.width() != pw or self._body_buf.height() != ph:
            self._body_buf = QPixmap(pw, ph)
            self._body_buf.setDevicePixelRatio(dpr)
        self._body_buf.fill(Qt.GlobalColor.transparent)
        bp = QPainter(self._body_buf)
        bp.setRenderHint(QPainter.RenderHint.Antialiasing)
        bp.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        bp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        bp.translate(-vp.x(), -vp.y())
        old_dirty = getattr(self, "_dirty", None)
        self._dirty = None
        try:
            self._paint_body(bp, 0, now)
        finally:
            self._dirty = old_dirty
        bp.end()
        p.drawPixmap(vp.topLeft(), self._body_buf)

    def paintEvent(self, event):
        now = time.perf_counter()
        self._dirty = QRectF(event.rect())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        a = max(0.0, min(1.0, self._progress))

        # Caminho rápido em repouso (a == 1.0): se a região suja está 100% dentro da faixa retangular opaca do cartão
        # (scroll ou palcos), não precisa repintar fundo congelado nem sombra — só o miolo sujo do cartão!
        inner_opaque = QRectF(self._card.x() + 1.0, self._card.y() + RADIUS,
                              self._card.width() - 2.0, self._card.height() - 2.0 * RADIUS)
        if a >= 1.0 and inner_opaque.contains(self._dirty):
            p.fillRect(self._dirty, QColor(self._theme.menu_bg))
            self._paint_views(p, now)
            p.end()
            return

        if a >= 1.0:
            settled = self._settled_backdrop()
            if settled is not None:
                dpr = settled.devicePixelRatio() or 1.0
                src = QRectF(self._dirty.x() * dpr, self._dirty.y() * dpr,
                             self._dirty.width() * dpr, self._dirty.height() * dpr)
                p.drawPixmap(self._dirty, settled, src)
            else:
                dim = QColor(10, 10, 12)
                dim.setAlphaF(DIM_DARK if self._theme.is_dark else DIM_LIGHT)
                p.fillRect(self._dirty, dim)
                m = SHADOW_MARGIN
                p.drawPixmap(QPointF(self._card.x() - m, self._card.y() - m), self._shadow_pixmap())
            if self._dirty.intersects(self._card):
                self._paint_card(p, now)
            p.end()
            return

        # Entrada / saída (a < 1.0): usa foto congelada do Hub se disponível (zero repinturas do Hub atrás!)
        if self._backdrop is not None:
            dpr = self._backdrop.devicePixelRatio() or 1.0
            src = QRectF(self._dirty.x() * dpr, self._dirty.y() * dpr,
                         self._dirty.width() * dpr, self._dirty.height() * dpr)
            p.drawPixmap(self._dirty, self._backdrop, src)
        dim = QColor(10, 10, 12)
        dim.setAlphaF((DIM_DARK if self._theme.is_dark else DIM_LIGHT) * a)
        p.fillRect(self._dirty, dim)
        if a <= 0.0:
            p.end()
            return

        center = self._card.center()
        scale = 0.96 + 0.04 * a
        p.translate(center)
        p.scale(scale, scale)
        p.translate(-center)

        p.setOpacity(a)
        m = SHADOW_MARGIN
        p.drawPixmap(QPointF(self._card.x() - m, self._card.y() - m), self._shadow_pixmap())

        # nítido em escala 1:1 por cima do desfocado: evita saltos de font hinting durante 0,96 → 1,0
        blurred = self._blurred_card(now)
        p.setOpacity(a / (1.0 + a))
        p.drawPixmap(self._blurred_at, blurred)
        p.setOpacity(a * a)
        if not self._opening and self._exit_sharp is not None:
            p.drawPixmap(self._sharp_at, self._exit_sharp)
        else:
            p.drawPixmap(self._sharp_at, self._sharp_chrome_card(now))
            self._paint_body_1x(p, now)
        p.end()
