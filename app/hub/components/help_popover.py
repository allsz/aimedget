"""
Balão do "?" (HelpBadge): cartão arredondado com seta apontando para o "?", palco com a cena animada (opcional),
título, texto e rodapé "pilha de apps" (opcional). Protótipo aprovado: `mockups/help-popover-gallery.html`.

- Abre só no clique (Esc ou clique fora fecha). Fundo: "Escurecer leve" (sem blur).
- Entrada "05 Foco": blur 8 → 0, escala .96 → 1 a partir da ponta da seta e opacidade 0 → 1, 320 ms, ease-out.
  Saída: o caminho de volta, 200 ms.
- A cena toca 2 vezes e para no quadro final (parado = zero quadros); clicar no palco toca de novo.
- Sem animações do Windows: abre e fecha na hora e a cena mostra o quadro final.

Tudo é pintado num só widget-filho da janela (como o modal do QR): nada de janela nova.
"""

from __future__ import annotations

import time
from typing import List, Optional

from PySide6.QtCore import QByteArray, QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor, QFont, QKeyEvent, QPainter, QPainterPath, QPen, QPixmap, QTextDocument,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QWidget

from app.core.frame_clock import FrameTimer
from app.core.i18n import i18n, t
from app.core.refresh_rate import FRAME_MS, refresh_interval_ms
from app.core.widget_animator import animations_enabled
from app.hub.components.help_scene_art import GLYPHS, build_scene, glyph_svg
from app.hub.components.help_scene_kit import STAGE_H, ScenePlayer, mix
from app.hub.components.help_scenes import HelpEntry
from app.hub.components.qr_poster_overlay import _blur_pixmap
from app.hub.theme import HubTheme, THEME_LIGHT
from app.widgets.weather.motion import cubic_bezier

# --- medidas (as da galeria) ---
CARD_W = 380.0
RADIUS = 16.0
NUB_W, NUB_H = 20.0, 10.0
NUB_X = 28.0              # borda esquerda da seta, a partir da borda do cartão (centro em 38)
GAP_TO_BADGE = 4.0        # da borda do "?" até a ponta da seta
SCREEN_MARGIN = 12.0      # o cartão nunca encosta na borda da janela
PAD_X, PAD_TOP, PAD_BOTTOM = 20.0, 16.0, 16.0
TITLE_GAP, PARA_GAP = 6.0, 6.0
FOOT_PAD_TOP, FOOT_PAD_BOTTOM, FOOT_GAP = 12.0, 14.0, 12.0
AV_SIZE, AV_OVERLAP, AV_RING = 30.0, 8.0, 2.0
BODY_PX = 14
BODY_LINE = 21          # 1.5 x 14, como no CSS (o percentual do Qt multiplica a altura da fonte, não o tamanho)
FOOT_LINE = 19
SHADOW_MARGIN = 48

# --- movimento ---
ENTER_MS = 320
EXIT_MS = 200
SCENE_DELAY_MS = 200      # a cena começa quando o cartão já está quase assentado
SCENE_PASSES = 2
BLUR_RADIUS = 18.0        # ≈ blur(8px) do CSS
EASE_OUT = cubic_bezier(0.22, 1.0, 0.36, 1.0)
EASE_IN = cubic_bezier(0.4, 0.0, 1.0, 1.0)
DIM_LIGHT, DIM_DARK = 0.18, 0.30   # "Escurecer leve"

FONT_FAMILIES = ["Inter", "Segoe UI Variable", "Segoe UI"]

# a seta (viewBox 20 x 10): ponta arredondada, base aberta
_NUB = [(0.0, 10.5), (8.6, 1.2), (10.0, -0.2), (11.4, 1.2), (20.0, 10.5)]


def _font(px: float, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont()
    f.setFamilies(FONT_FAMILIES)
    f.setPixelSize(int(px))
    f.setWeight(weight)
    return f


def _doc(html: str, px: float, width: float, weight: QFont.Weight = QFont.Weight.Normal) -> QTextDocument:
    doc = QTextDocument()
    doc.setDocumentMargin(0)
    doc.setDefaultFont(_font(px, weight))
    doc.setTextWidth(width)
    doc.setHtml(html)
    return doc


def _esc(s: str) -> str:
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    # a alça de arrastar (⠿) não existe no Inter: vem da fonte de símbolos do Windows
    return s.replace("⠿", "<span style=\"font-family:'Segoe UI Symbol'\">⠿</span>")


class HelpCard:
    """O cartão do balão sem janela: mede e pinta título, texto, rodapé e o palco da cena num retângulo qualquer.
    Usado pelo balão aberto (`HelpPopover`) e pelo mural das Novidades (`whats_new_stages.HelpMural`)."""

    def __init__(self, entry: Optional[HelpEntry], theme: HubTheme, body: str = "", lang: Optional[str] = None):
        self.entry = entry
        self._fallback_body = body
        self.theme = theme
        self.lang = lang or i18n.current_language
        self.player: Optional[ScenePlayer] = None
        self.width = CARD_W
        self._build_content()

    def _texts(self):
        e = self.entry
        if e is None:
            return "", self._fallback_body, ""
        title = t(e.title_key, default="")
        title = "" if title == e.title_key else title
        body = t(e.body_key, default=self._fallback_body)
        foot = t(e.foot_key, default="") if e.foot_icons else ""
        foot = "" if foot == e.foot_key else foot
        return title, body, foot

    def _build_content(self):
        th = self.theme
        self._title, body, self._foot = self._texts()
        self._paras: List[str] = [p.strip() for p in body.split("\n\n") if p.strip()]
        self.player = None
        if self.entry is not None and self.entry.scene:
            self.player = ScenePlayer(build_scene(self.entry.scene, self.lang), th)
        self._make_glyphs()

    def _make_glyphs(self):
        self._glyphs = [QSvgRenderer(QByteArray(glyph_svg(n, self.theme.text))) for n in
                        (self.entry.foot_icons if self.entry and self._foot else ()) if n in GLYPHS]

    def set_theme(self, theme: HubTheme):
        self.theme = theme
        if self.player:
            self.player.set_theme(theme)
        self._make_glyphs()
        self.layout(self.width)

    def layout(self, width: float):
        """Mede o cartão para a largura dada (o texto quebra nela)."""
        th = self.theme
        self.width = w = width
        text_w = w - 2 * PAD_X
        body_color = mix(th.body, th.menu_bg, 0.86)
        self._title_doc = (_doc(f'<span style="color:{th.text}">{_esc(self._title)}</span>', BODY_PX + 3, text_w,
                                QFont.Weight.DemiBold) if self._title else None)
        self._para_docs = [_doc(f'<p style="line-height:{BODY_LINE}px; margin:0; color:{body_color}">{_esc(p)}</p>',
                                BODY_PX, text_w) for p in self._paras]
        self._foot_doc = None
        self._av_w = 0.0
        if self._foot:
            foot_html = self._foot.replace("<b>", f'<b style="color:{th.text}; font-weight:600">')
            av_w = AV_SIZE + (len(self._glyphs) - 1) * (AV_SIZE - AV_OVERLAP) if self._glyphs else 0
            self._foot_doc = _doc(f'<p style="line-height:{FOOT_LINE}px; margin:0; color:{th.mute}">{foot_html}</p>',
                                  BODY_PX - 1, text_w - av_w - (FOOT_GAP if av_w else 0))
            self._av_w = av_w

        y = STAGE_H if self.player else 0.0
        self.stage_h = y
        y += PAD_TOP
        self._title_y = y
        if self._title_doc:
            y += self._title_doc.size().height() + TITLE_GAP
        self._para_y = []
        for i, d in enumerate(self._para_docs):
            if i:
                y += PARA_GAP
            self._para_y.append(y)
            y += d.size().height()
        y += PAD_BOTTOM
        self._text_bottom = y
        if self._foot_doc:
            fh = max(AV_SIZE, self._foot_doc.size().height())
            self._foot_top = y
            y += FOOT_PAD_TOP + fh + FOOT_PAD_BOTTOM
        self.height = y
        return self

    # --- pintura ----------------------------------------------------------------------------------------------

    @staticmethod
    def nub_path(card: QRectF, nub_x: float, below: bool, closed: bool = True) -> QPainterPath:
        """A seta, em cima do cartão (`below`) ou, virada, embaixo dele."""
        x0 = card.x() + nub_x
        if below:
            base = card.y() - NUB_H + 1
            pts = [QPointF(x0 + px, base + py) for px, py in _NUB]
        else:
            base = card.bottom() + NUB_H - 1
            pts = [QPointF(x0 + px, base - py) for px, py in _NUB]
        path = QPainterPath(pts[0])
        path.lineTo(pts[1])
        path.quadTo(pts[2], pts[3])
        path.lineTo(pts[4])
        if closed:
            path.closeSubpath()
        return path

    def stage_rect(self, card: QRectF) -> QRectF:
        return QRectF(card.x(), card.y(), card.width(), self.stage_h)

    def paint_stage(self, p: QPainter, card: QRectF, scene_t: float):
        """Só o palco (fundo + cena), recortado pelos cantos do cartão."""
        if not self.player:
            return
        path = QPainterPath()
        path.addRoundedRect(card, RADIUS, RADIUS)
        p.save()
        p.setClipPath(path, Qt.ClipOperation.IntersectClip)
        sr = self.stage_rect(card)
        p.fillRect(sr, QColor(self.theme.stage_bg))
        p.setClipRect(sr, Qt.ClipOperation.IntersectClip)
        self.player.render(p, sr, scene_t)
        p.restore()

    def paint(self, p: QPainter, card: QRectF, scene_t: float, nub_x: float = NUB_X, below: bool = True):
        th = self.theme
        menu = QColor(th.menu_bg)
        line = QColor(th.line)
        stage = QColor(th.stage_bg)
        card_path = QPainterPath()
        card_path.addRoundedRect(card, RADIUS, RADIUS)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(menu)
        p.drawPath(card_path)

        # palco com a cena
        if self.player:
            self.paint_stage(p, card, scene_t)
            sr = self.stage_rect(card)
            p.setPen(QPen(line, 1.0))
            p.drawLine(QPointF(card.x(), sr.bottom() - 0.5), QPointF(card.right(), sr.bottom() - 0.5))

        # textos
        x = card.x() + PAD_X
        if self._title_doc:
            p.save()
            p.translate(x, card.y() + self._title_y)
            self._title_doc.drawContents(p)
            p.restore()
        for d, y in zip(self._para_docs, self._para_y):
            p.save()
            p.translate(x, card.y() + y)
            d.drawContents(p)
            p.restore()

        # rodapé "pilha de apps"
        if self._foot_doc:
            top = card.y() + self._foot_top
            p.setPen(QPen(line, 1.0))
            p.drawLine(QPointF(card.x(), top + 0.5), QPointF(card.right(), top + 0.5))
            fh = max(AV_SIZE, self._foot_doc.size().height())
            row_y = top + FOOT_PAD_TOP
            av_y = row_y + (fh - AV_SIZE) / 2
            for i, r in enumerate(self._glyphs):
                ax = x + i * (AV_SIZE - AV_OVERLAP)
                p.setPen(QPen(menu, AV_RING))
                p.setBrush(QColor(th.panel2))
                p.drawEllipse(QRectF(ax, av_y, AV_SIZE, AV_SIZE))
                r.render(p, QRectF(ax + 6, av_y + 6, 18, 18))
            p.save()
            p.translate(x + (self._av_w + FOOT_GAP if self._glyphs else 0),
                        row_y + (fh - self._foot_doc.size().height()) / 2)
            self._foot_doc.drawContents(p)
            p.restore()

        # borda e seta (a seta cobre a borda na base dela)
        p.setPen(QPen(line, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(card_path)
        nub = self.nub_path(card, nub_x, below)
        bleed = below and self.player is not None and self.entry is not None and self.entry.bleed
        fill = stage if (below and self.player) else menu
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawPath(nub)
        if bleed:
            # a seta continua o desenho do palco (a rua do mapa segue até a ponta, sem corte)
            p.save()
            p.setClipPath(nub)
            self.player.render(p, self.stage_rect(card), scene_t)
            p.restore()
        else:
            p.setPen(QPen(line, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(self.nub_path(card, nub_x, below, closed=False))


class HelpPopover(QWidget):
    """O balão aberto. Cobre a janela (para escurecer e fechar no clique fora) e pinta o cartão perto do "?"."""

    closed = Signal()

    def __init__(self, host: QWidget, badge: QWidget, entry: Optional[HelpEntry], body: str = "",
                 theme: HubTheme = THEME_LIGHT):
        super().__init__(host)
        self._host = host
        self._badge = badge
        self._entry = entry
        self._theme = theme

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setGeometry(host.rect())
        host.installEventFilter(self)

        self._timer = FrameTimer(self)
        self._timer.timeout.connect(self._tick)

        self._progress = 0.0          # 0 = fechado, 1 = aberto (já com a curva)
        self._opening = True
        self._anim_t0: Optional[float] = None
        self._scene_t0: Optional[float] = None   # None = cena parada
        self._scene_t = 0.0
        self._blurred: Optional[QPixmap] = None
        self._sharp: Optional[QPixmap] = None
        self._sharp_at = QPointF()
        self._sharp_scene_t: Optional[float] = None
        self._shadow: Optional[QPixmap] = None
        self._closing_done = False

        self._content = HelpCard(entry, theme, body)
        self._player: Optional[ScenePlayer] = self._content.player
        if self._player:
            self._scene_t = 0.0 if animations_enabled() else self._player.dur
        self._relayout()

    # --- conteúdo ---------------------------------------------------------------------------------------------

    @property
    def entry(self) -> Optional[HelpEntry]:
        return self._entry

    @property
    def player(self) -> Optional[ScenePlayer]:
        return self._player

    def _relayout(self):
        """Mede o cartão e acha onde ele cabe (embaixo do "?"; sem espaço, em cima)."""
        w = min(CARD_W, max(260.0, self.width() - 2 * SCREEN_MARGIN))
        self._card_w = w
        self._content.layout(w)
        self._stage_h = self._content.stage_h
        self._card_h = self._content.height
        self._place()
        self._blurred = None
        self._sharp = None
        self._sharp_scene_t = None
        self._shadow = None

    def _place(self):
        host_w, host_h = float(self.width()), float(self.height())
        tl = self._badge.mapTo(self._host, self._badge.rect().topLeft())
        bx = tl.x() + self._badge.width() / 2.0
        top, bottom = float(tl.y()), float(tl.y() + self._badge.height())
        if host_w >= self._card_w + 2 * SCREEN_MARGIN:
            x = min(max(SCREEN_MARGIN, bx - NUB_X - NUB_W / 2), host_w - self._card_w - SCREEN_MARGIN)
        else:
            x = max(0.0, (host_w - self._card_w) / 2)
        below_top = bottom + GAP_TO_BADGE + NUB_H - 1
        self._below = below_top + self._card_h <= host_h - SCREEN_MARGIN or top - GAP_TO_BADGE - NUB_H - self._card_h < 0
        y = below_top if self._below else top - GAP_TO_BADGE - NUB_H + 1 - self._card_h
        self._card = QRectF(x, y, self._card_w, self._card_h)
        self._nub_x = min(max(RADIUS, bx - x - NUB_W / 2), self._card_w - RADIUS - NUB_W)
        tip_y = y - NUB_H + 1 if self._below else y + self._card_h + NUB_H - 1
        self._origin = QPointF(x + self._nub_x + NUB_W / 2, tip_y)

    def card_rect(self) -> QRectF:
        return QRectF(self._card)

    def stage_rect(self) -> QRectF:
        return QRectF(self._card.x(), self._card.y(), self._card_w, self._stage_h)

    def is_below(self) -> bool:
        return self._below

    # --- abrir / fechar ---------------------------------------------------------------------------------------

    def open_animated(self):
        self.setGeometry(self._host.rect())
        self._relayout()
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.PopupFocusReason)
        self._opening = True
        if not animations_enabled():
            self._progress = 1.0
            if self._player:
                self._scene_t = self._player.dur
            self.update()
            return
        self._progress = 0.0
        self._anim_t0 = time.perf_counter()
        self._scene_t0 = self._anim_t0 + SCENE_DELAY_MS / 1000.0 if self._player else None
        self._scene_t = 0.0
        self._start_timer()
        self.update()

    def dismiss(self):
        if self._closing_done or (not self._opening and self._anim_t0 is not None):
            return
        self._opening = False
        if not animations_enabled() or not self.isVisible():
            self._finish_close()
            return
        self._from = self._progress
        self._blurred = None
        self._sharp = None
        self._sharp_scene_t = None
        self._anim_t0 = time.perf_counter()
        self._start_timer()

    def is_open(self) -> bool:
        return self.isVisible() and self._opening

    def is_animating(self) -> bool:
        return self._timer.isActive()

    def scene_playing(self) -> bool:
        return self._scene_t0 is not None

    def replay(self):
        """Clique no palco: toca a cena de novo (2 vezes)."""
        if not self._player:
            return
        if not animations_enabled():
            self._scene_t = self._player.dur
            self.update()
            return
        self._scene_t0 = time.perf_counter()
        self._scene_t = 0.0
        self._start_timer()

    def _start_timer(self):
        if not self._timer.isActive():
            self._timer.setInterval(refresh_interval_ms(self) or FRAME_MS)
            self._timer.start()

    def _tick(self):
        now = time.perf_counter()
        busy = False
        if self._anim_t0 is not None:
            dur = ENTER_MS if self._opening else EXIT_MS
            raw = min(1.0, (now - self._anim_t0) * 1000.0 / dur)
            if self._opening:
                self._progress = EASE_OUT(raw)
            else:
                self._progress = self._from * (1.0 - EASE_IN(raw))
            if raw >= 1.0:
                self._anim_t0 = None
                if not self._opening:
                    self._finish_close()
                    return
            else:
                busy = True
        if self._scene_t0 is not None and self._player:
            el = (now - self._scene_t0) * 1000.0
            if el >= self._player.dur * SCENE_PASSES:
                self._scene_t = self._player.dur      # para no quadro final
                self._scene_t0 = None
            else:
                self._scene_t = max(0.0, el) % self._player.dur
                busy = True
        self.update()
        if not busy:
            self._timer.stop()

    def _finish_close(self):
        if self._closing_done:
            return
        self._closing_done = True
        self._timer.stop()
        if self._host is not None:
            self._host.removeEventFilter(self)
        self.hide()
        self.closed.emit()
        self.deleteLater()

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self._content.set_theme(theme)
        self._relayout()
        self.update()

    # --- eventos ----------------------------------------------------------------------------------------------

    def eventFilter(self, obj, event):
        if obj is self._host and event.type() == QEvent.Type.Resize:
            self.setGeometry(self._host.rect())
            self._relayout()
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event):
        pos = event.position()
        if not self._card.contains(pos):
            self.dismiss()
        elif self._player and self.stage_rect().contains(pos):
            self.replay()
        event.accept()

    def mouseMoveEvent(self, event):
        on_stage = self._player is not None and self.stage_rect().contains(event.position())
        self.setCursor(Qt.CursorShape.PointingHandCursor if on_stage else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def wheelEvent(self, event):
        event.accept()        # a página atrás não rola com o balão aberto

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key.Key_Escape:
            self.dismiss()
            event.accept()
            return
        super().keyPressEvent(event)

    # --- pintura ----------------------------------------------------------------------------------------------

    def _card_path(self) -> QPainterPath:
        path = QPainterPath()
        path.addRoundedRect(self._card, RADIUS, RADIUS)
        return path

    def _nub_path(self, closed: bool = True) -> QPainterPath:
        """A seta, em coordenadas da janela (em cima ou, virada, embaixo do cartão)."""
        return HelpCard.nub_path(self._card, self._nub_x, self._below, closed)

    def _shadow_pixmap(self) -> QPixmap:
        if self._shadow is None:
            dpr = self.devicePixelRatioF() or 1.0
            m = SHADOW_MARGIN
            w, h = self._card_w + 2 * m, self._card_h + 2 * m
            pm = QPixmap(int(w * dpr), int(h * dpr))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            alpha = 0.10 + (0.30 if self._theme.is_dark else 0.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, int(255 * alpha)))
            p.drawRoundedRect(QRectF(m, m + 18, self._card_w, self._card_h), RADIUS, RADIUS)
            p.end()
            self._shadow = _blur_pixmap(pm, radius=40.0)
        return self._shadow

    def _paint_card(self, p: QPainter):
        self._content.paint(p, self._card, self._scene_t, self._nub_x, self._below)

    def _sharp_card(self) -> QPixmap:
        """Foto nítida do cartão em escala 1:1 (DPR): escalar o QPixmap de 0,96→1,0 evita o 'respirar' do font hinting."""
        if self._sharp is None:
            dpr = self.devicePixelRatioF() or 1.0
            m = SHADOW_MARGIN / 2
            r = self._card.adjusted(-m, -m - NUB_H, m, m + NUB_H)
            pm = QPixmap(max(1, int(round(r.width() * dpr))), max(1, int(round(r.height() * dpr))))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            p.translate(-r.x(), -r.y())
            self._paint_card(p)
            p.end()
            self._sharp = pm
            self._sharp_at = r.topLeft()
            self._sharp_scene_t = self._scene_t
        return self._sharp

    def _blurred_card(self) -> QPixmap:
        """O cartão desfocado (a entrada "Foco" cruza dele para o nítido). Derivado da foto 1:1 uma vez ao abrir."""
        if self._blurred is None:
            sharp = self._sharp_card()
            self._blurred = _blur_pixmap(sharp, radius=BLUR_RADIUS)
            self._blurred_at = self._sharp_at
        return self._blurred

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        a = max(0.0, min(1.0, self._progress))

        dim = QColor(10, 10, 12)
        dim.setAlphaF((DIM_DARK if self._theme.is_dark else DIM_LIGHT) * a)
        p.fillRect(self.rect(), dim)
        if a <= 0.0:
            p.end()
            return

        scale = 0.96 + 0.04 * a
        p.translate(self._origin)
        p.scale(scale, scale)
        p.translate(-self._origin)

        # sombra
        sh = self._shadow_pixmap()
        p.setOpacity(a)
        p.drawPixmap(QPointF(self._card.x() - SHADOW_MARGIN, self._card.y() - SHADOW_MARGIN), sh)

        if a < 1.0:
            # nítido em foto 1:1 por cima do desfocado: letras crescem continuamente sem saltos de hinting
            blurred = self._blurred_card()
            sharp = self._sharp_card()
            p.setOpacity(a / (1.0 + a))
            p.drawPixmap(self._blurred_at, blurred)
            p.setOpacity(a * a)
            p.drawPixmap(self._sharp_at, sharp)
            if self._player is not None and self._scene_t != self._sharp_scene_t:
                self._content.paint_stage(p, self._card, self._scene_t)
        else:
            p.setOpacity(1.0)
            self._paint_card(p)
        p.end()
