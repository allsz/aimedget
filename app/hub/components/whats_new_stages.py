"""
Palcos do modal "Novidades" (`whats_new_modal.py`). Protótipo aprovado: `mockups/whats-new-modal.html`.

Um palco não é um QWidget: o modal pinta tudo num widget só e pede a cada palco o quadro de agora. Cada palco tem o
PRÓPRIO relógio, que só anda enquanto ele está visível na rolagem e o modal está aberto (S3 do protótipo): fora disso
ele para onde estava e não pede quadro nenhum. Sem animações do Windows, mostra o quadro final e nada se move.

- `SkinsStage`: as skins mínimas de verdade (os mesmos pintores dos widgets) com dados de exemplo. Nada é clicável:
  o Clima liga e desliga o hover sozinho (com um cursor desenhado) e troca de tempo a cada volta; o Desempenho passa
  por CPU → GPU → RAM → VRAM → Todos; no Mixer, um cursor arrasta o número e clica no nome para silenciar (o roteiro
  começa quando ele chega ao centro). Com mais de duas skins, vira carrossel (mola SLIDE, pontos embaixo).
- `HelpMural`: os balões do "?" de verdade (`HelpCard`), em mural de 4 colunas a meia escala. Entram do centro para
  fora na entrada "Foco", cada vez mais rápido; os últimos caem nas bordas, cortados. Só os balões inteiros tocam a
  cena (uma vez); os cortados mostram o quadro final. Um contador sobe junto (1 → 13).
"""

from __future__ import annotations

import math
from functools import lru_cache
import random
import time
from dataclasses import dataclass, field
from typing import List, Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap

from app.core.contrast import contrast_ratio, lightness_diff, lightness_lstar
from app.core.i18n import t
from app.core.minimal_motion import SLIDE_CURVE
from app.hub.components.help_popover import CARD_W as BALLOON_W, NUB_H, NUB_X, HelpCard, _blur_pixmap, _font
from app.hub.components.help_scene_kit import mix
from app.hub.components.help_scenes import HELP_ENTRIES
from app.widgets.weather.motion import cubic_bezier

EASE_OUT = cubic_bezier(0.22, 1.0, 0.36, 1.0)
EASE_TEXT = cubic_bezier(0.2, 0.8, 0.2, 1.0)
EASE_CURSOR = cubic_bezier(0.3, 0.7, 0.2, 1.0)


# Palco claro: o `stage_bg` do tema escurecido com o texto do tema, o mínimo que separe dos balões (cartão =
# `menu_bg`, palco de dentro = `stage_bg`). Contraste medido como no WCAG.
LIGHT_STAGE_MIN_VS_CARD = 1.55
LIGHT_STAGE_MIN_VS_INNER = 1.30
LIGHT_STAGE_TEXT_SHARE = (0.12, 0.30)   # parte do texto na mistura: de 12% até no máximo 30%

# Palco escuro: no escuro não existe "mais escuro que #000000" (OLED), e descer abaixo do `bg` colapsa widgets em
# monitores de baixo contraste. Por isso o palco escuro SOBE em luminância perceptual (CIE L*) a partir do cartão,
# o mínimo para recortar tanto os widgets (`widget_bg`) quanto os balões/cartão do modal (`menu_bg`).
DARK_STAGE_MIN_VS_WIDGET = 12.0         # ΔL* mínimo contra `widget_bg` (com folga contra black crush)
DARK_STAGE_MIN_VS_CARD = 7.0            # ΔL* mínimo contra `menu_bg` (separa o palco do modal e dos balões)
DARK_STAGE_TEXT_SHARE = (0.06, 0.30)    # parte do texto na mistura: preserva o matiz do tema


def stage_color(theme) -> QColor:
    """O fundo dos palcos: separado perceptualmente do cartão do modal, dos widgets e dos balões."""
    if theme.is_dark:
        return QColor(_dark_stage(theme.panel, theme.menu_bg, theme.widget_bg, theme.text))
    return QColor(_light_stage(theme.stage_bg, theme.text, theme.menu_bg))


@lru_cache(maxsize=16)
def _dark_stage(panel: str, menu_bg: str, widget_bg: str, text: str) -> str:
    """Um degrau acima do cartão do modal, no mesmo matiz do tema, para widgets escuros/OLED e balões se destacarem."""
    base = panel if lightness_lstar(panel) >= lightness_lstar(menu_bg) else menu_bg
    lo, hi = DARK_STAGE_TEXT_SHARE
    share = lo
    while True:
        c = mix(base, text, 1.0 - share)
        if (lightness_diff(c, widget_bg) >= DARK_STAGE_MIN_VS_WIDGET
                and lightness_diff(c, menu_bg) >= DARK_STAGE_MIN_VS_CARD) or share >= hi:
            return c
        share = min(hi, round(share + 0.01, 2))


@lru_cache(maxsize=16)
def _light_stage(stage_bg: str, text: str, card: str) -> str:
    """Um degrau abaixo do `stage_bg` (o palco DENTRO dos balões), no mesmo tom do tema, fundo o bastante para o
    mural não se misturar com os balões."""
    lo, hi = LIGHT_STAGE_TEXT_SHARE
    share = lo
    while True:
        c = mix(stage_bg, text, 1.0 - share)
        if (contrast_ratio(c, card) >= LIGHT_STAGE_MIN_VS_CARD
                and contrast_ratio(c, stage_bg) >= LIGHT_STAGE_MIN_VS_INNER) or share >= hi:
            return c
        share = min(hi, round(share + 0.01, 2))


class Stage:
    """Base dos palcos: relógio próprio que só anda quando `live`."""

    height = 236.0

    def __init__(self, theme, animated: bool):
        self.theme = theme
        self.animated = animated
        self.clock = 0.0              # segundos do palco
        self._last: Optional[float] = None
        self.live = False
        self.dirty = True             # mudou algo na tela desde o último quadro (o modal só repinta se mudou)

    def set_live(self, live: bool):
        if live != self.live:
            self.live = live
            self._last = None

    def advance(self, now: float):
        """Avança o relógio do palco até `now` (tempo do app), só se ele estiver tocando."""
        if not self.live or not self.animated:
            self._last = now
            return
        if self._last is not None:
            self.clock += max(0.0, min(0.1, now - self._last))
        self._last = now
        self.tick()

    def tick(self):
        pass

    def busy(self) -> bool:
        """Quer o próximo quadro."""
        return False

    def set_theme(self, theme):
        self.theme = theme

    def paint(self, p: QPainter, rect: QRectF):
        raise NotImplementedError


# --- Skins mínimas -------------------------------------------------------------------------------------------------

# Cursor desenhado (seta, viewBox 14 x 20) que entra no cartão quando o hover liga
_CURSOR = [(1, 1), (1, 16), (5, 12.4), (7.6, 18.2), (10, 17.2), (7.5, 11.6), (13, 11.6)]

HOVER_ON_S = 2.0      # o hover fica ligado 2 s
HOVER_OFF_S = 1.5     # e desligado 1,5 s
SWAP_AFTER_S = 0.52   # o tempo troca logo depois que o hover apaga
PAGE_S = 2.4          # o Desempenho fica 2,4 s em cada métrica
ALL_PAGE_S = 3.2      # e um pouco mais na página "Todos"
CAROUSEL_S = 4.2      # carrossel: tempo em cada skin


class WeatherDemo:
    """A skin Mínima do Clima com um estado de exemplo. O hover liga e desliga sozinho."""

    label_key = "wn_stage_weather"
    SEQ = (("sunny", 22, "São Paulo"), ("rain", 17, "Curitiba"), ("cloudy", 19, "Porto Alegre"))

    def __init__(self, animated: bool):
        from app.widgets.weather.card_state import CardState
        from app.widgets.weather.minimal_painter import DEFAULT_SHAPE
        self.shape = DEFAULT_SHAPE
        self.state = CardState(animated=animated, skin_id="minimal")
        self.animated = animated
        self.step = 0
        self.hovered = False
        self.next_t = 0.9
        self.swap_at: Optional[float] = None
        self.cursor_t = -1e9
        self._set(0, 0.0, animate=False)
        if not animated:
            self.hovered = True
            self.state.hover.set(True, 0.0, False)

    def _set(self, i: int, now: float, animate: bool):
        from app.widgets.weather.card_state import DayView
        cond, temp, city = self.SEQ[i % len(self.SEQ)]
        day = DayView("", "", cond, temp, temp + 4, temp - 5)
        self.state.set_days(city, [day], {}, now, animate)

    def tick(self, now: float):
        if self.swap_at is not None and now >= self.swap_at:
            self.swap_at = None
            self.step += 1
            self._set(self.step, now, animate=True)
        if now < self.next_t:
            return
        self.hovered = not self.hovered
        self.state.hover.set(self.hovered, now, True)
        self.cursor_t = now
        if self.hovered:
            self.next_t = now + HOVER_ON_S
        else:
            self.next_t = now + HOVER_OFF_S
            self.swap_at = now + SWAP_AFTER_S

    def paint(self, p: QPainter, rect: QRectF, now: float, theme):
        from app.widgets.weather.minimal_painter import paint_minimal_card
        paint_minimal_card(p, rect, self.shape, self.state, now, theme)
        self._paint_cursor(p, rect, now)

    def _paint_cursor(self, p: QPainter, rect: QRectF, now: float):
        if not self.animated:
            return
        u = max(0.0, min(1.0, (now - self.cursor_t) / 0.6))
        a_u = max(0.0, min(1.0, (now - self.cursor_t) / 0.3))
        on = self.hovered
        e = EASE_CURSOR(u)
        # fora (180, 200) ↔ dentro (200, 150), em px do cartão de 280 x 252
        x0, y0, x1, y1 = (180.0, 200.0, 200.0, 150.0) if on else (200.0, 150.0, 180.0, 200.0)
        x, y = x0 + (x1 - x0) * e, y0 + (y1 - y0) * e
        alpha = 0.9 * (a_u if on else 1.0 - a_u)
        if alpha <= 0.01:
            return
        s = rect.width() / self.shape[0]
        path = QPainterPath(QPointF(*_CURSOR[0]))
        for pt in _CURSOR[1:]:
            path.lineTo(QPointF(*pt))
        path.closeSubpath()
        p.save()
        p.translate(rect.x() + x * s, rect.y() + y * s)
        p.scale(s, s)
        p.setOpacity(alpha)
        p.setPen(QPen(QColor("#111111"), 1.2))
        p.setBrush(QColor("#FFFFFF"))
        p.drawPath(path)
        p.restore()

    def frame_interval(self, now: float, px_scale: float) -> Optional[float]:
        """0 = todo quadro; >0 = a cada tantos segundos (o ícone anda poucos px/s); None = parado.
        Mesmas regras do widget de verdade (`WeatherCard._card_needs_frames`/`_ambient_interval_ms`)."""
        if not self.animated:
            return None
        if self.state.transitions_busy(now) or now - self.cursor_t < 0.6:
            return 0.0
        if self.state.hover.shown(now):
            from app.widgets.weather.minimal_icons import icon_speed, kind_for
            from app.widgets.weather.minimal_painter import ICON_SIZE
            speed = icon_speed(kind_for(self.state.icon.current)) * px_scale * ICON_SIZE / 24.0
            return 1.0 / max(1.0, min(60.0, speed)) if speed > 0 else None
        return None


class PerfDemo:
    """A skin Mínima do Desempenho com leituras de exemplo (uma por segundo), passando pelas páginas."""

    label_key = "wn_stage_performance"
    PAGES = ("cpu", "gpu", "ram", "vram", "all")
    MEANS = {"cpu": (34, 11, 0.22), "gpu": (58, 12, 0.18), "ram": (63, 2, 0.05), "vram": (47, 3, 0.06)}

    def __init__(self, animated: bool, seed: int = 7):
        from app.core.config_manager import config_manager
        from app.widgets.performance.card_state import PerformanceState, SKIN_MINIMAL
        from app.widgets.performance.minimal_skin import COLOR_MODES, DEFAULT_SHAPE, MinimalPerfView
        self.shape = DEFAULT_SHAPE
        self.rng = random.Random(seed)
        self.state = PerformanceState(selected="cpu", skin_id=SKIN_MINIMAL, animated=animated)
        mode = config_manager.get_performance("minimal_color", "blue")
        self.state.minimal_color = mode if mode in COLOR_MODES else "blue"
        self.state.minimal = MinimalPerfView()
        self.state.minimal.hovered = True          # os pontos de página ficam à vista
        self.vals = {m: float(v[0]) for m, v in self.MEANS.items()}
        for _ in range(40):
            self._sample()
        self.page = 0
        self.next_page = PAGE_S
        self.next_sample = 1.0

    def _sample(self):
        from app.services.performance_service import PerformanceSnapshot
        for m, (mean, vol, pull) in self.MEANS.items():
            v = self.vals[m] + (mean - self.vals[m]) * pull + self.rng.uniform(-vol, vol)
            if m == "cpu" and self.rng.random() < 0.1:
                v += 25 + self.rng.random() * 30
            self.vals[m] = max(3.0, min(100.0, v))
        self.state.push(PerformanceSnapshot(cpu_pct=self.vals["cpu"], gpu_pct=self.vals["gpu"],
                                            ram_pct=self.vals["ram"], ram_used_gb=self.vals["ram"] * 0.32,
                                            ram_total_gb=32.0, vram_pct=self.vals["vram"],
                                            vram_used_gb=self.vals["vram"] * 0.12, vram_total_gb=12.0))

    def tick(self, now: float):
        while now >= self.next_sample:
            self.next_sample += 1.0
            self._sample()
        if now >= self.next_page:
            self.page = (self.page + 1) % len(self.PAGES)
            page = self.PAGES[self.page]
            self.state.minimal_all = page == "all"
            if page != "all":
                self.state.selected = page
            self.next_page = now + (ALL_PAGE_S if page == "all" else PAGE_S)

    def paint(self, p: QPainter, rect: QRectF, now: float, theme):
        from app.widgets.performance.minimal_skin import paint_minimal
        paint_minimal(p, rect, self.state, now, theme, self.shape)

    def frame_interval(self, now: float, px_scale: float) -> Optional[float]:
        """Como o widget: transição = todo quadro; a linha só deslizando = um quadro por pixel andado."""
        from app.widgets.performance.minimal_skin import N, SAMPLE_S
        view = self.state.minimal
        if not self.state.animated or view is None:
            return None
        if view.busy(now):
            return 0.0
        if view.gliding():
            speed = self.shape[0] * px_scale / (N - 3) / SAMPLE_S
            return 1.0 / max(1.0, min(60.0, speed))
        return None


# Roteiro do Mixer (s desde que ele chega ao centro do carrossel; cabe num `CAROUSEL_S`)
MIX_ENTER = (0.55, 0.95)     # o cursor entra até o número do volume principal
MIX_SCRUB = (1.05, 2.05)     # arrasta para os lados: 64 → 40 → 72 (número na cor de destaque)
MIX_TO_LABEL = (2.15, 2.55)  # vai até o nome "Volume"
MIX_MUTE_AT = 2.65           # clique: mudo (traço + "Volume" vira "Mutado")
MIX_UNMUTE_AT = 3.55         # clique de novo: volta
MIX_LEAVE = (3.75, 4.15)     # o cursor sai
MIX_CYCLE = 4.6              # fora do carrossel, o roteiro se repete


class MixerDemo:
    """O visual Mínima do Mixer (lista aberta) com apps de exemplo. Um cursor desenhado arrasta o número do volume
    principal e clica no nome para silenciar. As linhas são as do widget (`type_skin._paint_line`)."""

    label_key = "wn_stage_mixer"
    APPS = (("Spotify", 72, False), ("Discord", 45, False), ("Chrome", 30, False))
    MASTER = 64
    CURSOR_NUM = (196.0, 50.0)   # sobre o número grande (px do cartão de 240 de largura)
    CURSOR_LABEL = (54.0, 48.0)  # sobre "Volume"
    CURSOR_OUT = (214.0, 170.0)

    def __init__(self, animated: bool):
        from app.widgets.volume_mixer import type_skin as ts
        self.ts = ts
        self.shape = (240.0, ts.HEADER_H + ts.ROWS_GAP + len(self.APPS) * ts.ROW_PITCH + ts.BOTTOM_PAD)
        self.animated = animated
        self.fx = ts.TypeFx()
        self.t0 = 0.0            # início do roteiro (relógio do palco)
        self.parked = False      # no carrossel, espera a vez (sem roteiro e sem quadros)
        self.loop = True         # sem carrossel, repete sozinho
        self.value = self.MASTER
        self.muted = False
        self.tinted = False
        self.cursor: Optional[tuple] = None   # (x, y, alpha) em px do cartão
        self.apps = list(self.APPS)
        if not animated:         # quadro final: um app mudo, para o traço aparecer
            self.apps[1] = ("Discord", 45, True)

    def park(self):
        self.parked = True
        self.loop = False

    def on_front(self, now: float):
        """Chegou ao centro do carrossel: o roteiro toca uma vez, a partir de agora."""
        self.parked = False
        self.loop = False
        self.t0 = now

    def _script(self, s: float):
        def seg(span):
            a, b = span
            return EASE_CURSOR(max(0.0, min(1.0, (s - a) / (b - a))))

        def lerp2(a, b, u):
            return a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u

        self.muted = MIX_MUTE_AT <= s < MIX_UNMUTE_AT
        self.tinted = MIX_SCRUB[0] <= s < MIX_SCRUB[1]
        # arrasto: o cursor anda dx px e o volume segue com o ganho do widget (0,5 ponto por px)
        u = max(0.0, min(1.0, (s - MIX_SCRUB[0]) / (MIX_SCRUB[1] - MIX_SCRUB[0])))
        lo, hi = 40 - self.MASTER, 72 - self.MASTER        # -24 e +8 pontos
        k = EASE_TEXT(u / 0.45) * lo if u < 0.45 else lo + EASE_TEXT((u - 0.45) / 0.55) * (hi - lo)
        dx = k / self.ts.SCRUB_GAIN
        self.value = int(round(self.MASTER + k)) if s >= MIX_SCRUB[0] else self.MASTER
        if s < MIX_ENTER[0] or s >= MIX_LEAVE[1]:
            self.cursor = None
            return
        if s < MIX_ENTER[1]:
            x, y = lerp2(self.CURSOR_OUT, self.CURSOR_NUM, seg(MIX_ENTER))
            a = seg((MIX_ENTER[0], MIX_ENTER[0] + 0.2))
        elif s < MIX_SCRUB[1]:
            x, y, a = self.CURSOR_NUM[0] + dx, self.CURSOR_NUM[1], 1.0
        elif s < MIX_LEAVE[0]:
            start = (self.CURSOR_NUM[0] + hi / self.ts.SCRUB_GAIN, self.CURSOR_NUM[1])
            x, y = lerp2(start, self.CURSOR_LABEL, seg(MIX_TO_LABEL))
            a = 1.0
        else:
            x, y = lerp2(self.CURSOR_LABEL, self.CURSOR_OUT, seg(MIX_LEAVE))
            a = 1.0 - seg((MIX_LEAVE[0] + 0.15, MIX_LEAVE[1]))
        self.cursor = (x, y, 0.9 * a)

    def tick(self, now: float):
        if not self.animated or self.parked:
            return
        s = now - self.t0
        if self.loop and s >= MIX_CYCLE:
            self.t0 = now
            s = 0.0
        self._script(s)

    def paint(self, p: QPainter, rect: QRectF, now: float, theme):
        from app.core.app_theme import minimal_mixer_theme_from_hub
        ts = self.ts
        th = minimal_mixer_theme_from_hub(theme)
        w, h = self.shape
        s = rect.width() / w
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.translate(rect.topLeft())
        p.scale(s, s)
        card = QRectF(0.0, 0.0, w, h)
        p.setBrush(th.card_bg)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(card, ts.RADIUS, ts.RADIUS)
        if th.border.alpha():
            inset = 0.5 / s
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(th.border, 1.0 / s))
            p.drawRoundedRect(card.adjusted(inset, inset, -inset, -inset), ts.RADIUS, ts.RADIUS)
        anim = self.animated
        left, right = ts.PAD_X, w - ts.PAD_X
        ts._paint_line(p, t("volume_type_master"), ts.label_font(True), self.value, ts.master_font(), left, right,
                       ts.MASTER_TOP, ts.MASTER_LINE, th.text, th.muted_text, th.accent,
                       self.fx.strike(ts.MASTER_KEY, self.muted, now, anim),
                       self.fx.tint(ts.MASTER_KEY, self.tinted, now, anim),
                       alt_label=ts.master_label(True), swap=self.fx.master_word(self.muted, now, anim))
        lf, nf = ts.label_font(False), ts.row_font()
        y = ts.HEADER_H + ts.ROWS_GAP
        for name, vol, muted in self.apps:
            ts._paint_line(p, name, lf, vol, nf, left, right, y, ts.ROW_PITCH, th.text, th.muted_text, th.accent,
                           self.fx.strike(name, muted, now, anim), 0.0)
            y += ts.ROW_PITCH
        self.fx.hover.set(1.0 if self.cursor is not None else 0.0, now, anim)
        shown = self.fx.hover.value(now)
        if shown > 0.003:   # a seta do canto aparece com o mouse no cartão, como no widget (lista aberta: v)
            r = ts.chevron_rect(card)
            cx, cy = r.center().x(), r.center().y() + 1.0 - (1.0 - shown) * 3.0
            pen = QPen(th.muted_text, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setOpacity(shown)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            chev = QPainterPath(QPointF(cx - 3.5, cy - 2.1))
            chev.lineTo(QPointF(cx, cy + 2.1))
            chev.lineTo(QPointF(cx + 3.5, cy - 2.1))
            p.drawPath(chev)
            p.setOpacity(1.0)
        if self.cursor is not None and self.cursor[2] > 0.01:
            x, cy_, alpha = self.cursor
            path = QPainterPath(QPointF(*_CURSOR[0]))
            for pt in _CURSOR[1:]:
                path.lineTo(QPointF(*pt))
            path.closeSubpath()
            p.translate(x, cy_)
            p.setOpacity(alpha)
            p.setPen(QPen(QColor("#111111"), 1.2))
            p.setBrush(QColor("#FFFFFF"))
            p.drawPath(path)
        p.restore()

    def frame_interval(self, now: float, px_scale: float) -> Optional[float]:
        if not self.animated or self.parked:
            return None
        s = now - self.t0
        if s < MIX_LEAVE[1] + 0.5 or self.fx.busy(now):
            return 0.0
        return None


SIDE_SCALE = 0.62      # duas skins lado a lado
CAROUSEL_SCALE = 0.70  # uma por vez no carrossel
SIDE_SPREAD = 0.24     # centros a ±24% da largura do palco
LABEL_GAP = 9.0
LABEL_PX = 11.5
SHADOW_PAD = 14.0      # folga da foto de cada widget para a sombra (cresce até 8 px e desce 4)
DOT, DOT_GAP = 6.0, 6.0


class SkinsStage(Stage):
    height = 236.0

    def __init__(self, theme, animated: bool, demos: Optional[list] = None):
        super().__init__(theme, animated)
        self.demos = demos if demos is not None else [WeatherDemo(animated), PerfDemo(animated), MixerDemo(animated)]
        self.carousel = len(self.demos) > 2
        self.index = 0                  # índice de destino (cresce sem parar; o carrossel dá a volta)
        self.from_pos = 0.0
        self.pos = 0.0
        self.t0 = -1e9
        self.next_slide = CAROUSEL_S
        # cada widget é desenhado (com a sombra) numa foto, refeita só quando ele muda na tela
        self._pix: List[Optional[QPixmap]] = [None] * len(self.demos)
        self._drawn_at = [-1e9] * len(self.demos)
        self._stale = [True] * len(self.demos)
        self._px_scale = SIDE_SCALE
        if self.carousel:   # quem tem roteiro (`on_front`) espera chegar ao centro para começar
            for d in self.demos[1:]:
                if hasattr(d, "park"):
                    d.park()
            self._front(0, 0.0)

    def set_theme(self, theme):
        super().set_theme(theme)
        self._stale = [True] * len(self.demos)
        self.dirty = True

    def tick(self):
        now = self.clock
        if self.carousel and now >= self.next_slide:
            self.from_pos = self.pos
            self.index += 1
            self.t0 = now
            self.next_slide = now + CAROUSEL_S
            self._front(self.index % len(self.demos), now)
        if self.carousel:
            q = SLIDE_CURVE.at(now - self.t0)
            pos = self.from_pos + (self.index - self.from_pos) * q
            if pos != self.pos:
                self.dirty = True
            self.pos = pos
        for i, d in enumerate(self.demos):
            d.tick(now)
            gap = d.frame_interval(now, self._px_scale)
            if gap is not None and now - self._drawn_at[i] >= gap:
                self._stale[i] = True
            if self._stale[i]:
                self.dirty = True

    def _front(self, i: int, now: float):
        d = self.demos[i]
        if hasattr(d, "on_front"):
            d.on_front(now)
            self._stale[i] = True

    def busy(self) -> bool:
        return self.live and self.animated

    def _label_font(self) -> QFont:
        return _font(LABEL_PX)

    def paint(self, p: QPainter, rect: QRectF):
        n = len(self.demos)
        scale = CAROUSEL_SCALE if self.carousel else SIDE_SCALE
        lab_f = self._label_font()
        lab_h = 16.0
        for i, d in enumerate(self.demos):
            w, h = d.shape[0] * scale, d.shape[1] * scale
            block_h = h + LABEL_GAP + lab_h
            if self.carousel:
                off = ((i - self.pos) % n + n) % n
                if off > n / 2:
                    off -= n
                if abs(off) >= 1.0:
                    continue
                cx = rect.center().x() + off * rect.width()
                top = rect.center().y() - block_h / 2.0 - 8.0
            else:
                side = (i - (n - 1) / 2.0) * 2.0 * SIDE_SPREAD if n > 1 else 0.0
                cx = rect.center().x() + side * rect.width()
                top = rect.center().y() - block_h / 2.0
            card = QRectF(cx - w / 2.0, top, w, h)
            p.drawPixmap(QPointF(card.x() - SHADOW_PAD, card.y() - SHADOW_PAD), self._card_pixmap(p, i, w, h))
            p.setFont(lab_f)
            p.setPen(QColor(self.theme.mute))
            p.drawText(QRectF(cx - 100, card.bottom() + LABEL_GAP, 200, lab_h),
                       Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, t(d.label_key))
        if self.carousel:
            k = self.index % n
            x0 = rect.center().x() - (n * DOT + (n - 1) * DOT_GAP) / 2.0
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(n):
                c = QColor(self.theme.mute)
                c.setAlphaF(0.9 if i == k else 0.35)
                p.setBrush(c)
                p.drawEllipse(QRectF(x0 + i * (DOT + DOT_GAP), rect.bottom() - 16.0, DOT, DOT))

    def _card_pixmap(self, p: QPainter, i: int, w: float, h: float) -> QPixmap:
        """A foto do widget i (cartão + sombra), refeita se ele mudou, se o tamanho mudou ou se ainda não existe."""
        dev = p.device()
        dpr = dev.devicePixelRatioF() if dev is not None else 1.0
        self._px_scale = (CAROUSEL_SCALE if self.carousel else SIDE_SCALE) * dpr
        pm = self._pix[i]
        size = (math.ceil((w + 2 * SHADOW_PAD) * dpr), math.ceil((h + 2 * SHADOW_PAD) * dpr))
        if pm is None or self._stale[i] or (pm.width(), pm.height()) != size or pm.devicePixelRatio() != dpr:
            if pm is None or (pm.width(), pm.height()) != size or pm.devicePixelRatio() != dpr:
                pm = QPixmap(*size)
                pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            q = QPainter(pm)
            q.setRenderHint(QPainter.RenderHint.Antialiasing)
            q.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            q.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            card = QRectF(SHADOW_PAD, SHADOW_PAD, w, h)
            self._shadow(q, card)
            self.demos[i].paint(q, card, self.clock, self.theme)
            q.end()
            self._pix[i] = pm
            self._stale[i] = False
            self._drawn_at[i] = self.clock
        return pm

    def _shadow(self, p: QPainter, card: QRectF):
        """Sombra leve sob o widget (como no protótipo), em 3 camadas sem blur."""
        dark = self.theme.is_dark
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        r = 27.0 * card.width() / 280.0
        for i, a in enumerate((0.05, 0.035, 0.02)):
            c = QColor(0, 0, 0)
            c.setAlphaF(a + (0.12 if dark else 0.0) * (1 - i / 3))
            grow = 2.0 + i * 3.0
            p.setBrush(c)
            p.drawRoundedRect(card.adjusted(-grow, -grow + 4, grow, grow + 4), r + grow, r + grow)
        p.restore()


# --- Mural dos balões do "?" ---------------------------------------------------------------------------------------

BALLOON_SCALE = 0.5   # 380 px → 190 px
MURAL_GAP = 10.0
# 4 colunas: as duas do meio inteiras, as das pontas cortadas pela borda; cada uma começa num ponto
MURAL_COLS = (
    (-120.0, -24.0, ("weather_style_help", "battery_phone_help", "weather_model_help", "skin_switch_help")),
    (80.0, -96.0, ("perf_min_layout_help", "anchor_card_help", "weather_cities_help")),
    (280.0, -40.0, ("music_web_compat_help", "keys_oem_osd_help")),
    (480.0, -60.0, ("weather_win_loc_help", "perf_fps_help", "battery_overflow_help", "battery_sources_help")),
)
MURAL_W = 520.0       # largura de desenho das colunas (o palco centraliza o mural)
FIRST_S = 0.5         # o primeiro balão entra meio segundo depois
STEP0_S, STEP_DEC_S, STEP_MIN_S = 0.48, 0.04, 0.15   # 480 → 150 ms entre balões
ENTER_S = 0.32        # "Foco"
SCENE_DELAY_S = 0.2
HOLD_S = 2.6          # todos à vista
FADE_S = 0.3
RESTART_S = 0.7
SCENE_BUDGET_S = 0.006   # no máximo ~6 ms de cena por quadro (cada cena custa 1-4 ms)
SCENE_STEP_MS = 33.3     # ~30 FPS nas mini-cenas de 50% de escala (corta metade dos parses SVG sem perda visual)
COUNT_ROLL_S = 0.22


@dataclass
class _Balloon:
    key: str
    card: HelpCard
    x: float = 0.0
    y: float = 0.0
    w: float = 0.0
    h: float = 0.0                # inclui a seta
    appear: float = 0.0
    plays: bool = False           # inteiro no palco: toca a cena (uma vez)
    pix: Optional[QPixmap] = None
    blurred: Optional[QPixmap] = None
    scene_at: Optional[float] = None


@dataclass
class _Count:
    value: int = 0
    prev: int = 0
    t0: float = -1e9


class HelpMural(Stage):
    height = 300.0

    def __init__(self, theme, animated: bool, dpr: float = 1.0):
        super().__init__(theme, animated)
        self.dpr = dpr
        self.balloons: List[_Balloon] = []
        self.count = _Count()
        self._t0 = 0.0
        self._settled_pm: Optional[QPixmap] = None
        self._settled_key: Optional[tuple] = None
        self._settled_ids: set[int] = set()
        self._count_cache_key: Optional[tuple] = None
        self._count_cache: Optional[tuple] = None
        self._build()

    # --- montagem ---

    def _build(self):
        self.balloons = []
        for x, y0, keys in MURAL_COLS:
            y = y0
            for key in keys:
                entry = HELP_ENTRIES.get(key)
                if entry is None:
                    continue
                card = HelpCard(entry, self.theme).layout(BALLOON_W)
                w = BALLOON_W * BALLOON_SCALE
                h = (card.height + NUB_H) * BALLOON_SCALE
                b = _Balloon(key, card, x, y, w, h)
                b.plays = card.player is not None and 0.0 <= x and x + w <= MURAL_W and 0.0 <= y and y + h <= self.height
                self.balloons.append(b)
                y += h + MURAL_GAP
        # entrada do centro para fora (os inteiros do meio primeiro, os cortados por último)
        cx, cy = MURAL_W / 2.0, self.height * 0.42

        def dist(b: _Balloon) -> float:
            return math.hypot((b.x + b.w / 2.0 - cx) * 0.8, b.y + min(b.h, 80.0) / 2.0 - cy)
        self.balloons.sort(key=dist)
        t = FIRST_S
        for i, b in enumerate(self.balloons):
            b.appear = t
            t += max(STEP_MIN_S, STEP0_S - i * STEP_DEC_S)
        self._fade_at = self.balloons[-1].appear + ENTER_S + HOLD_S if self.balloons else 0.0
        for b in self.balloons:
            self._render(b, 0.0 if (b.plays and self.animated) else self._final(b))
        self.restart()

    def _invalidate_settled(self):
        self._settled_pm = None
        self._settled_key = None
        self._settled_ids.clear()

    def restart(self):
        """Recomeça a volta: mural vazio, cenas dos balões inteiros no quadro 0 (os cortados já estão no final)."""
        self._t0 = self.clock
        self._invalidate_settled()
        if not self.animated:
            n = len(self.balloons)
            self.count = _Count(n, n, -1e9)
            return
        self.count = _Count(0, 0, -1e9)
        for b in self.balloons:
            if b.plays and b.scene_at != 0.0:
                self._render(b, 0.0)

    def warm_blurs(self):
        """Pré-gera as fotos borradas fora do paintEvent para nenhum balão travar a entrada."""
        for b in self.balloons:
            self._blurred(b)

    @staticmethod
    def _final(b: _Balloon) -> float:
        return b.card.player.dur if b.card.player else 0.0

    def set_theme(self, theme):
        super().set_theme(theme)
        self._invalidate_settled()
        self._count_cache_key = None
        self._count_cache = None
        for b in self.balloons:
            b.card.set_theme(theme)
            b.blurred = None
            b.pix = None
            self._render(b, b.scene_at if b.scene_at is not None else self._final(b))

    def set_dpr(self, dpr: float):
        if abs(dpr - self.dpr) > 1e-3:
            self.dpr = dpr
            self._invalidate_settled()
            self._count_cache_key = None
            self._count_cache = None
            for b in self.balloons:
                b.pix = b.blurred = None
                self._render(b, b.scene_at if b.scene_at is not None else self._final(b))

    # --- pixmaps dos balões (o cartão é pintado uma vez; só o palco é refeito enquanto a cena toca) ---

    def _card_rect(self, b: _Balloon) -> QRectF:
        return QRectF(0.0, NUB_H, BALLOON_W, b.card.height)

    def _render(self, b: _Balloon, scene_t: float):
        """Pinta o balão inteiro no pixmap dele (ou só o palco, se o pixmap já existe e a seta não repete a cena)."""
        s = BALLOON_SCALE * self.dpr
        full = b.pix is None or (b.card.entry is not None and b.card.entry.bleed)
        if b.pix is None:
            b.pix = QPixmap(max(1, math.ceil(BALLOON_W * s)), max(1, math.ceil((b.card.height + NUB_H) * s)))
            b.pix.setDevicePixelRatio(self.dpr)
        if full:
            b.pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(b.pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.scale(BALLOON_SCALE, BALLOON_SCALE)
        if full:
            b.card.paint(p, self._card_rect(b), scene_t, NUB_X, True)
        else:
            b.card.paint_stage(p, self._card_rect(b), scene_t)
            # o filete embaixo do palco é refeito junto
            sr = b.card.stage_rect(self._card_rect(b))
            p.setPen(QPen(QColor(b.card.theme.line), 1.0))
            p.drawLine(QPointF(sr.x(), sr.bottom() - 0.5), QPointF(sr.right(), sr.bottom() - 0.5))
        p.end()
        b.scene_at = scene_t

    def _blurred(self, b: _Balloon) -> QPixmap:
        """Versão borrada gerada em meia resolução (4x mais rápido no blur em CPU e visualmente idêntica)."""
        if b.blurred is None and b.pix is not None:
            small = b.pix.scaled(
                max(1, b.pix.width() // 2),
                max(1, b.pix.height() // 2),
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            small.setDevicePixelRatio(1.0)
            b.blurred = _blur_pixmap(small, radius=4.5)
        return b.blurred

    # --- tempo ---

    def elapsed(self) -> float:
        return self.clock - self._t0

    def tick(self):
        el = self.elapsed()
        if el > self._fade_at + FADE_S + RESTART_S:
            self.restart()
            el = 0.0
            self.dirty = True
        shown = sum(1 for b in self.balloons if el >= b.appear)
        if el >= self._fade_at + FADE_S:
            shown = 0
        if shown != self.count.value:
            self.count = _Count(shown, self.count.value, self.clock)
        # algo se mexe: balão entrando, número rolando, mural sumindo (as cenas marcam ao redesenhar, abaixo)
        if (any(b.appear <= el <= b.appear + ENTER_S for b in self.balloons)
                or self.clock - self.count.t0 <= COUNT_ROLL_S
                or self._fade_at <= el <= self._fade_at + FADE_S):
            self.dirty = True
        # cenas: só as dos balões inteiros, uma vez, quantizadas em ~30 FPS (miniaturas a 50% de escala)
        due = []
        for b in self.balloons:
            if not b.plays or b.card.player is None:
                continue
            st = el - b.appear - SCENE_DELAY_S
            dur = b.card.player.dur
            if st < 0:
                want = 0.0
            elif st * 1000.0 >= dur:
                want = dur
            else:
                want = min(dur, round((st * 1000.0) / SCENE_STEP_MS) * SCENE_STEP_MS)
            if b.scene_at != want:
                due.append((abs(want - (b.scene_at or 0.0)), b, want))
        due.sort(key=lambda d: -d[0])
        start = time.perf_counter()
        for _lag, b, want in due:
            if time.perf_counter() - start > SCENE_BUDGET_S:
                break
            self._render(b, want)
            self.dirty = True

    def busy(self) -> bool:
        return self.live and self.animated

    # --- pintura ---

    def _is_settled_balloon(self, b: _Balloon, el: float) -> bool:
        if self.animated and (el - b.appear) < ENTER_S:
            return False
        if b.plays and b.card.player is not None:
            return (b.scene_at or 0.0) >= b.card.player.dur
        return True

    def _ensure_settled_layer(self, rect: QRectF, dpr: float):
        key = (math.ceil(rect.width() * dpr), math.ceil(rect.height() * dpr), dpr)
        if self._settled_pm is None or self._settled_key != key:
            pm = QPixmap(max(1, key[0]), max(1, key[1]))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            self._settled_pm = pm
            self._settled_key = key
            self._settled_ids.clear()

    def paint(self, p: QPainter, rect: QRectF):
        el = self.elapsed() if self.animated else 1e9
        fade = 0.0 if not self.animated else max(0.0, min(1.0, (el - self._fade_at) / FADE_S))
        ox = rect.x() + (rect.width() - MURAL_W) / 2.0
        oy = rect.y()
        dev = p.device()
        dpr = dev.devicePixelRatioF() if dev is not None else self.dpr
        self._ensure_settled_layer(rect, dpr)

        # Balões já assentados (entrada + cena concluídas) são acumulados num único QPixmap estático:
        # em vez de 13 drawPixmaps por quadro, fazemos 1 blit para os assentados + apenas os poucos em movimento.
        local_ox = (rect.width() - MURAL_W) / 2.0
        newly_settled = []
        active = []
        for idx, b in enumerate(self.balloons):
            if b.pix is None:
                continue
            if idx in self._settled_ids:
                continue
            raw = 1.0 if not self.animated else max(0.0, min(1.0, (el - b.appear) / ENTER_S))
            if raw <= 0.0:
                continue
            if fade == 0.0 and self._is_settled_balloon(b, el):
                newly_settled.append((idx, b))
            else:
                active.append((b, raw))

        if newly_settled and self._settled_pm is not None:
            sp = QPainter(self._settled_pm)
            for idx, b in newly_settled:
                sp.drawPixmap(QPointF(local_ox + b.x, b.y), b.pix)
                self._settled_ids.add(idx)
            sp.end()

        p.save()
        base_op = p.opacity()
        if self._settled_ids and self._settled_pm is not None:
            a_set = 1.0 - fade
            if a_set > 0.003:
                p.setOpacity(base_op * a_set)
                p.drawPixmap(QPointF(rect.x(), rect.y() - 6.0 * fade), self._settled_pm)
                p.setOpacity(base_op)
        for b, raw in active:
            e = EASE_OUT(raw)
            a = e * (1.0 - fade)
            if a <= 0.003:
                continue
            x, y = ox + b.x, oy + b.y + 10.0 * (1.0 - e) - 6.0 * fade
            p.save()
            if raw < 1.0:
                tip = QPointF(x + (NUB_X + 10.0) * BALLOON_SCALE, y)
                scale = 0.96 + 0.04 * e
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                p.translate(tip)
                p.scale(scale, scale)
                p.translate(-tip)
                # "Foco": o nítido cruza do desfocado (como o balão aberto)
                blurred = self._blurred(b)
                p.setOpacity(base_op * (a / (1.0 + a)))
                p.drawPixmap(QRectF(x, y, b.w, b.h), blurred, QRectF(0, 0, blurred.width(), blurred.height()))
                p.setOpacity(base_op * a * a)
            else:
                p.setOpacity(base_op * a)
            p.drawPixmap(QPointF(x, y), b.pix)
            p.restore()
        p.restore()
        self._paint_count(p, rect)

    def _count_pill_cache(self, dpr: float) -> tuple:
        """Cacheia a pílula estática do contador (sombra, fundo, '?' e rótulo) + métricas de fonte."""
        th = self.theme
        label = t("wn_tips_count")
        key = (th, label, dpr)
        if key == self._count_cache_key and self._count_cache is not None:
            return self._count_cache
        from PySide6.QtGui import QFontMetricsF
        f = _font(12)
        nf = _font(12, QFont.Weight.Bold)
        qf = _font(11.5, QFont.Weight.Bold)
        fm, nfm = QFontMetricsF(f), QFontMetricsF(nf)
        num_w = max(16.0, nfm.horizontalAdvance("00"))
        w = 5 + 20 + 7 + num_w + 7 + fm.horizontalAdvance(label) + 11
        h = 28.0
        pad_l, pad_t, pad_r, pad_b = 2.0, 2.0, 2.0, 5.0
        pm_w = math.ceil((w + pad_l + pad_r) * dpr)
        pm_h = math.ceil((h + pad_t + pad_b) * dpr)
        pm = QPixmap(max(1, pm_w), max(1, pm_h))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        cp = QPainter(pm)
        cp.setRenderHint(QPainter.RenderHint.Antialiasing)
        cp.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        r = QRectF(pad_l, pad_t, w, h)
        cp.setPen(Qt.PenStyle.NoPen)
        sh = QColor(0, 0, 0)
        sh.setAlphaF(0.08 + (0.2 if th.is_dark else 0.0))
        cp.setBrush(sh)
        cp.drawRoundedRect(r.adjusted(-1, 1, 1, 4), h / 2 + 1, h / 2 + 1)
        cp.setBrush(QColor(th.menu_bg))
        cp.setPen(QPen(QColor(th.line), 1.0))
        cp.drawRoundedRect(r, h / 2, h / 2)
        q = QRectF(r.x() + 5, r.y() + 4, 20, 20)
        acc = QColor(th.accent)
        fill = QColor(acc)
        fill.setAlphaF(0.16)
        cp.setBrush(fill)
        cp.setPen(QPen(acc, 1.4))
        cp.drawEllipse(q.adjusted(0.7, 0.7, -0.7, -0.7))
        cp.setFont(qf)
        cp.drawText(q, Qt.AlignmentFlag.AlignCenter, "?")
        nr_off_x = 5.0 + 20.0 + 7.0
        cp.setFont(f)
        cp.setPen(QColor(th.mute))
        cp.drawText(QRectF(r.x() + nr_off_x + num_w + 7.0, r.y(), w, h),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, label)
        cp.end()
        self._count_cache_key = key
        self._count_cache = (pm, pad_l, pad_t, w, h, nr_off_x, num_w, nf)
        return self._count_cache

    def _paint_count(self, p: QPainter, rect: QRectF):
        """O selo do canto: "?" + número que rola + "dicas ilustradas" (sempre respeitando o clip do viewport/modal)."""
        dev = p.device()
        dpr = dev.devicePixelRatioF() if dev is not None else self.dpr
        pm, pad_l, pad_t, _w, h, nr_off_x, num_w, nf = self._count_pill_cache(dpr)
        rx = rect.x() + 12.0
        ry = rect.bottom() - 12.0 - h
        p.drawPixmap(QPointF(rx - pad_l, ry - pad_t), pm)
        # número que rola (usa IntersectClip dentro de save/restore para nunca destruir o clip do cartão/viewport)
        nr = QRectF(rx + nr_off_x, ry, num_w, h)
        p.save()
        p.setClipRect(nr.adjusted(0, 6, 0, -6), Qt.ClipOperation.IntersectClip)
        p.setFont(nf)
        p.setPen(QColor(self.theme.text))
        u = 1.0 if not self.animated else max(0.0, min(1.0, (self.clock - self.count.t0) / COUNT_ROLL_S))
        e = EASE_TEXT(u)
        base_op = p.opacity()
        if u < 1.0:
            p.setOpacity(base_op * (1.0 - e))
            p.drawText(nr.translated(0, -12 * e), Qt.AlignmentFlag.AlignCenter, str(self.count.prev))
        p.setOpacity(base_op * e)
        p.drawText(nr.translated(0, 12 * (1 - e)), Qt.AlignmentFlag.AlignCenter, str(self.count.value))
        p.restore()


def make_stage(kind: str, theme, animated: bool, dpr: float = 1.0) -> Stage:
    if kind == "skins":
        return SkinsStage(theme, animated)
    if kind == "help":
        return HelpMural(theme, animated, dpr)
    raise KeyError(kind)
