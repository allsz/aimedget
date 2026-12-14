"""
Skin Mínima do Desempenho (protótipo `mockups/minimal-skins.html`).

Uma métrica por vez: nome no canto de cima à esquerda, valor ao vivo à direita (CPU/GPU em %, RAM/VRAM em GB em uso,
FPS o número) e um gráfico de linha de 2 px que vaza até as bordas do cartão, com um degradê de 28% a 0 em 110 px
que segue a linha. A linha em 100% fica abaixo do nome à mesma distância que o nome fica do topo (altura das
maiúsculas). Uma amostra por segundo, deslizando para a esquerda sem parar.

- Rolagem: CPU, GPU, RAM, VRAM, FPS e "Todos" (o último ponto é um quadradinho). Entre métricas, "Rolo" (SLIDE
  420/34): o nome e o valor antigos sobem e saem, os novos entram por baixo, a linha vai dos valores antigos aos novos
  e a cor se mistura.
- "Todos" se arranja pelo formato (largo = linha de 4, alto = coluna, senão grade 2x2) ou como o usuário fixar. Cartão
  pequeno demais: o ponto de "Todos" some e volta-se à última métrica. FPS em "Todos": só o número no topo central
  (grade e linha) ou uma 5ª fileira curta (coluna), quando ele é medido.
- Sem leitura: linha apagada no chão e "—". Primeira leitura: a linha sobe reta a 50% (SETTLE 380/30) e o lado
  direito inclina até a leitura (MORPH 320/20); parou de medir (jogo fechado): desce ao chão e volta ao "—".

`MinimalPerfView` guarda o movimento (molas no modelo do app) e é guardado no `PerformanceState`; `paint_minimal`
pinta o widget vivo e a miniatura do Hub.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

from app.core.motion_curves import ease_in_out
from app.core.minimal_motion import (
    MORPH_CURVE,
    SETTLE_CURVE,
    SLIDE,
    SLIDE_CURVE,
    Spring,
    approach,
    clamp,
    lerp,
    smoothstep,
)
from app.core.typography import set_text_opacity
from app.ui_components.minimal_type import min_font

DEFAULT_SHAPE = (280.0, 252.0)
RADIUS = 27.0
N = 34                      # pontos na tela (uma amostra por segundo)
SAMPLE_S = 1.0
OFF_A = 0.22                # linha apagada no chão, sem leitura
RAMP_K = 9                  # a 1ª leitura inclina os últimos 9 pontos (smoothstep)
RISE_HOLD = SETTLE_CURVE.duration   # a linha termina de subir a 50% antes de inclinar
LABEL_BASE = 30.0           # linha de base do nome, do topo da célula
LABEL_PX = 12.5
LINE_W = 2.0
FADE_LEN = 110.0
FADE_A0 = 0.28
FADE_POW = 2.2              # curva "Suave": a0 * (1 - t)^2.2
STRIP_PAD = 60.0            # trecho cheio acima do início do degradê (cobre o vão até a linha)
SMOOTH_R = 9.0              # suavização horizontal do início do degradê (px do desenho)
CELL_GAP = 6.0              # o gráfico para 6 px antes do divisor
DIV_INSET = 14.0            # divisores nunca encostam na borda
DIV_ALPHA = 0.16
DIV_CROSS_GAP = 9.0         # grade: o divisor vertical abre 9 px onde cruza o horizontal
FPS_ROW = 38.0              # 5ª fileira da coluna (só o FPS)
DOT_GAP, DOT_R, DOT_Y = 9.0, 2.0, 16.0
DOTS_LINGER = 1.2           # s: os pontos ficam depois de rolar
CELL_TAU, DOTS_TAU, MARK_TAU = 0.110, 0.090, 0.070
NAME_A, VALUE_A = 0.55, 0.9  # destaque no valor

METRICS = ("cpu", "gpu", "ram", "vram", "fps")
ALL = "all"
LABELS = {"cpu": "CPU", "gpu": "GPU", "ram": "RAM", "vram": "VRAM", "fps": "FPS"}
BLUE = "#1EA0E6"
METRIC_COLORS = {"cpu": "#1EA0E6", "gpu": "#30C67C", "ram": "#A06CFF", "vram": "#FF5E8E", "fps": "#FFA336"}
COLOR_MODES = ("blue", "metric", "accent")
COLOR_MORPH_S = 0.300       # troca de cor do gráfico: a tinta vai de uma à outra (a curva e a duração da troca de modo)
LAYOUTS = ("auto", "grid", "row", "col")
MULTI_MIN = {"grid": (260.0, 220.0), "row": (440.0, 110.0), "col": (150.0, 360.0)}
DIVIDERS = {"grid": ("v50", "h50"), "row": ("v25", "v50", "v75"), "col": ("h25", "h50", "h75"), "single": ()}
_FPS_CEILINGS = (60.0, 120.0, 144.0, 165.0, 240.0, 360.0, 500.0)


def multi_layout(w: float, h: float, forced: str = "auto") -> str:
    if forced in ("grid", "row", "col"):
        return forced
    r = w / max(1.0, h)
    if r >= 2.4:
        return "row"
    if r <= 0.55:
        return "col"
    return "grid"


def all_fits(w: float, h: float, forced: str = "auto") -> bool:
    mw, mh = MULTI_MIN[multi_layout(w, h, forced)]
    return w >= mw and h >= mh


def pages(fps_enabled: bool, w: float, h: float, forced: str = "auto") -> list[str]:
    out = [m for m in METRICS if fps_enabled or m != "fps"]
    if all_fits(w, h, forced):
        out.append(ALL)
    return out


def fps_ceiling(peak: float) -> float:
    for cap in _FPS_CEILINGS:
        if peak <= cap:
            return cap
    return float(((int(peak) // 100) + 1) * 100)


# --- Estado de cada métrica: sem leitura -> sobe a 50% -> inclina até a 1ª leitura -> ao vivo -> desce ---

@dataclass
class Track:
    state: str = "off"                 # off | rise | live | fall
    vals: list = field(default_factory=lambda: [0.0] * N)   # 0..1 (FPS: pelo teto `ceil`)
    t0: float = 0.0
    from_vals: list = field(default_factory=list)
    from_a: float = OFF_A
    pending: Optional[float] = None    # 1ª leitura esperando a linha terminar de subir
    incline: Optional[tuple] = None    # (início, base, alvo)
    fall_num: Optional[str] = None
    last_push: float = -1e9
    seen: Optional[int] = None
    ceil: float = 100.0


@dataclass
class Shown:
    vals: list
    alpha: float
    meas: float                        # 0 = "—", 1 = número
    num: Optional[str] = None          # número congelado (descendo ao parar de medir)


class Cell:
    def __init__(self, visible: bool):
        self.r = [Spring(v, SLIDE) for v in (0.0, 0.0, 1.0, 1.0)]
        self.a = 1.0 if visible else 0.0


class MinimalPerfView:
    def __init__(self):
        self.tracks = {m: Track() for m in METRICS}
        self.cells = {m: Cell(False) for m in METRICS}
        self.divs = {k: {"a": 0.0, "len": Spring(0.0, SLIDE)} for k in ("v25", "v50", "v75", "h25", "h50", "h75", "hF")}
        self.fps_row = Spring(0.0, SLIDE)
        self.cur: Optional[str] = None
        self.last_single = "cpu"
        self.trans: Optional[tuple] = None     # (de, para, direção, início)
        self.layout = "single"
        self.multi_a = self.grid_a = self.col_a = 0.0
        self.all_dot_a = 1.0
        self.ind_a = 0.0
        self.ind_x = 0.0
        self.hovered = False
        self.last_scroll = -1e9
        self.scroll_dir = 0
        self.last_now: Optional[float] = None
        self.fps_reserve = 0.0
        self.size = DEFAULT_SHAPE
        self.painted_colors: dict[str, QColor] = {}   # a cor de cada métrica no último quadro
        self.color_from: dict[str, QColor] = {}
        self.color_t0 = -1e9

    # --- Cor ---

    def begin_color_change(self, now: float, animated: bool):
        """A cor do gráfico mudou: cada linha vai da cor que está na tela à nova (o cartão nunca fica transparente).
        Trocar de novo no meio parte das cores daquele quadro."""
        if not animated or not self.painted_colors:
            self.color_from = {}
            return
        self.color_from = {m: QColor(c) for m, c in self.painted_colors.items()}
        self.color_t0 = now

    def color_morphing(self, now: float) -> bool:
        return bool(self.color_from) and now - self.color_t0 < COLOR_MORPH_S

    def color(self, m: str, mode: str, theme, now: float) -> QColor:
        target = metric_color(m, mode, theme)
        if m in self.color_from and now - self.color_t0 < COLOR_MORPH_S:
            target = _mix(self.color_from[m], target, ease_in_out((now - self.color_t0) / COLOR_MORPH_S))
        elif self.color_from and now - self.color_t0 >= COLOR_MORPH_S:
            self.color_from = {}
        self.painted_colors[m] = QColor(target)
        return target

    # --- Dados ---

    def _value(self, state, m: str) -> Optional[float]:
        if m == "fps":
            hist = state.history.get("fps")
            return float(hist[-1]) if hist else None
        hist = state.history.get(m)
        return float(hist[-1]) / 100.0 if hist else None

    def _measuring(self, state, m: str) -> bool:
        if m == "fps":
            return state.fps_enabled and state.fps_reading.fps is not None and bool(state.history.get("fps"))
        return state.current_pct(m) is not None

    def _norm_fps(self, tr: Track, raw: float, state) -> float:
        """FPS em 0..1 pelo teto da janela; se o teto muda, a linha inteira é reescalada junto."""
        hist = list(state.history.get("fps") or ())[-N:]
        cap = fps_ceiling(max(hist, default=raw))
        if abs(cap - tr.ceil) > 1e-6:
            k = tr.ceil / cap
            tr.vals = [v * k for v in tr.vals]
            if tr.incline:
                s0, base, target = tr.incline
                tr.incline = (s0, [v * k for v in base], [v * k for v in target])
            tr.ceil = cap
        return raw / cap

    def _sync_track(self, state, m: str, now: float, animated: bool):
        tr = self.tracks[m]
        count = state.sample_counts.get(m, 0)
        if tr.seen is None:
            # Primeira olhada: o que já foi medido aparece pronto (widget reaberto, miniatura do Hub)
            hist = list(state.history.get(m) or ())[-N:]
            tr.seen = count
            if hist and (m != "fps" or self._measuring(state, m)):
                if m == "fps":
                    tr.ceil = fps_ceiling(max(hist))
                    norm = [v / tr.ceil for v in hist]
                else:
                    norm = [v / 100.0 for v in hist]
                tr.vals = [norm[0]] * (N - len(norm)) + norm
                tr.state, tr.last_push = "live", now
            return
        if count != tr.seen:
            tr.seen = count
            raw = self._value(state, m)
            if raw is not None:
                v = self._norm_fps(tr, raw, state) if m == "fps" else raw
                if tr.state in ("off", "fall"):
                    self._start_rise(tr, now)
                    tr.pending = v
                elif tr.state == "rise":
                    tr.pending = v
                else:
                    tr.vals = tr.vals[1:] + [v]
                    if tr.incline:
                        s0, base, target = tr.incline
                        tr.incline = (s0, base[1:] + [base[-1]], target)
                    tr.last_push = now
        if tr.state == "rise" and tr.pending is not None and (not animated or now - tr.t0 >= RISE_HOLD):
            r = tr.pending
            target = [lerp(0.5, r, smoothstep((i - (N - 1 - RAMP_K)) / RAMP_K)) for i in range(N)]
            base = self.shown(m, now).vals
            tr.state, tr.vals, tr.pending, tr.last_push = "live", target, None, now
            tr.incline = (now, list(base), target) if animated else None
        if tr.state in ("live", "rise") and not self._measuring(state, m):
            self._start_fall(tr, m, now, state)
        if tr.state == "fall" and (not animated or now - tr.t0 >= SETTLE_CURVE.duration):
            tr.state = "off"
            tr.vals = [0.0] * N

    def _start_rise(self, tr: Track, now: float):
        d = self._shown_track(tr, now)
        tr.from_vals, tr.from_a = list(d.vals), d.alpha
        tr.state, tr.t0, tr.incline = "rise", now, None

    def _start_fall(self, tr: Track, m: str, now: float, state):
        d = self._shown_track(tr, now)
        tr.from_vals, tr.from_a = list(d.vals), d.alpha
        tr.fall_num = value_text(m, edge_value(d.vals, self.frac(m, now)), state, tr.ceil) if d.meas > 0 else None
        tr.state, tr.t0, tr.incline, tr.pending = "fall", now, None, None

    def frac(self, m: str, now: float, animated: bool = True) -> float:
        """Quanto o último ponto já deslizou para dentro (0..1). Sem animações, parado na borda."""
        if not animated:
            return 1.0
        return clamp((now - self.tracks[m].last_push) / SAMPLE_S, 0.0, 1.0)

    def shown(self, m: str, now: float) -> Shown:
        return self._shown_track(self.tracks[m], now)

    def _shown_track(self, tr: Track, now: float) -> Shown:
        if tr.state == "off":
            return Shown([0.0] * N, OFF_A, 0.0)
        if tr.state == "rise":
            p = SETTLE_CURVE.at(now - tr.t0)
            src = tr.from_vals or [0.0] * N
            return Shown([lerp(v, 0.5, p) for v in src], lerp(tr.from_a, 1.0, clamp(p * 1.4, 0.0, 1.0)), 0.0)
        if tr.state == "fall":
            q = SETTLE_CURVE.at(now - tr.t0)
            meas = 1.0 - clamp(q * 1.6, 0.0, 1.0) if tr.fall_num else 0.0
            return Shown([v * (1.0 - q) for v in tr.from_vals], lerp(tr.from_a, OFF_A, q), meas, tr.fall_num)
        if tr.incline is not None:
            s0, base, target = tr.incline
            el = now - s0
            if el >= MORPH_CURVE.duration:
                tr.incline = None
            else:
                q = MORPH_CURVE.at(el)
                return Shown([lerp(b, t, q) for b, t in zip(base, tr.vals)], 1.0, clamp(q * 1.3, 0.0, 1.0))
        return Shown(tr.vals, 1.0, 1.0)

    # --- Páginas e layout ---

    def wanted_page(self, state, w: float, h: float) -> str:
        avail = pages(state.fps_enabled, w, h, state.minimal_layout)
        if state.minimal_all and ALL in avail:
            return ALL
        sel = state.selected if state.selected in avail else "cpu"
        return sel

    def sync(self, state, w: float, h: float, now: float, animated: bool):
        """Avança o movimento até `now` com o estado e o formato de agora."""
        dt = 0.0 if self.last_now is None else clamp(now - self.last_now, 0.0, 0.05)
        first = self.last_now is None
        self.last_now = now
        self.size = (w, h)
        for m in METRICS:
            self._sync_track(state, m, now, animated)

        want = self.wanted_page(state, w, h)
        if self.cur is None:
            self.cur = want
            if want != ALL:
                self.last_single = want
        elif want != self.cur:
            self._go(state, self.cur, want, now, animated, w, h)

        forced = state.minimal_layout
        L = multi_layout(w, h, forced) if self.cur == ALL else "single"
        self.layout = L
        fps_live = state.fps_enabled and self.tracks["fps"].state in ("rise", "live")
        self.fps_row.t = 1.0 if L == "col" and fps_live else 0.0
        for m, tr in self._cell_targets(L, h).items():
            if tr is not None:
                for s, v in zip(self.cells[m].r, tr):
                    s.t = v
        for k, d in self.divs.items():
            d["len"].t = 1.0 if (self.fps_row.t > 0 if k == "hF" else k in DIVIDERS[L]) else 0.0

        if first or not animated:
            for c in self.cells.values():
                for s in c.r:
                    s.snap()
            for d in self.divs.values():
                d["len"].snap()
            self.fps_row.snap()
        else:
            self.fps_row.step(dt)
            for c in self.cells.values():
                for s in c.r:
                    s.step(dt)
            for d in self.divs.values():
                d["len"].step(dt)

        go = animated and not first
        busy = self.trans[:2] if self.trans else ()
        for m, c in self.cells.items():
            if m in busy:
                continue
            want_a = (1.0 if m == self.cur else 0.0) if L == "single" else (1.0 if m != "fps" else 0.0)
            c.a = approach(c.a, want_a, dt, CELL_TAU, go)
        for d in self.divs.values():
            d["a"] = approach(d["a"], d["len"].t, dt, CELL_TAU, go)
        self.multi_a = approach(self.multi_a, 0.0 if L == "single" else 1.0, dt, CELL_TAU, go)
        self.grid_a = approach(self.grid_a, 1.0 if L in ("grid", "row") else 0.0, dt, CELL_TAU, go)
        self.col_a = approach(self.col_a, 1.0 if L == "col" else 0.0, dt, CELL_TAU, go)
        self.all_dot_a = approach(self.all_dot_a, 1.0 if all_fits(w, h, forced) else 0.0, dt, CELL_TAU, go)
        want_ind = 1.0 if (self.hovered or now - self.last_scroll < DOTS_LINGER) else 0.0
        self.ind_a = approach(self.ind_a, want_ind, dt, DOTS_TAU, go)
        idx = self._page_index(state, self.cur, w, h)
        self.ind_x = approach(self.ind_x, float(idx), dt, MARK_TAU, go) if not first else float(idx)
        if self.trans and (not animated or now - self.trans[3] >= SLIDE_CURVE.duration):
            self.trans = None

    def _page_index(self, state, page: str, w: float, h: float) -> int:
        order = [m for m in METRICS if state.fps_enabled or m != "fps"] + [ALL]
        return order.index(page) if page in order else 0

    def _go(self, state, frm: str, to: str, now: float, animated: bool, w: float, h: float):
        self.last_scroll = now
        if frm == ALL or to == ALL or not animated:
            self.trans = None
            self.cur = to
            if to != ALL:
                self.last_single = to
                self.cells[to].a = 1.0
                if not animated:
                    for s, v in zip(self.cells[to].r, (0.0, 0.0, 1.0, 1.0)):
                        s.snap(v)
            return
        i, j = self._page_index(state, frm, w, h), self._page_index(state, to, w, h)
        d = self.scroll_dir or (1 if j > i else -1)
        self.scroll_dir = 0
        self.trans = (frm, to, d, now)
        self.cur = self.last_single = to
        for s, v in zip(self.cells[to].r, (0.0, 0.0, 1.0, 1.0)):
            s.snap(v)
        self.cells[to].a, self.cells[frm].a = 1.0, 0.0

    def _cell_targets(self, L: str, h: float) -> dict:
        if L == "single":
            return {m: ((0.0, 0.0, 1.0, 1.0) if m == self.cur else None) for m in METRICS}
        if L == "grid":
            rects = [(0, 0, .5, .5), (.5, 0, .5, .5), (0, .5, .5, .5), (.5, .5, .5, .5)]
        elif L == "row":
            rects = [(0, 0, .25, 1), (.25, 0, .25, 1), (.5, 0, .25, 1), (.75, 0, .25, 1)]
        else:
            each = (1.0 - self.fps_row.t * FPS_ROW / max(1.0, h)) / 4.0
            rects = [(0, i * each, 1, each) for i in range(4)]
        out = {m: tuple(float(v) for v in r) for m, r in zip(("cpu", "gpu", "ram", "vram"), rects)}
        out["fps"] = None
        return out

    def busy(self, now: float) -> bool:
        """Algo em transição (quadros na taxa do monitor); o deslizar da linha sozinho é o modo ambiente."""
        if self.trans is not None or self.color_morphing(now):
            return True
        for tr in self.tracks.values():
            if tr.state in ("rise", "fall") or tr.incline is not None:
                return True
        if any(not s.settled() for c in self.cells.values() for s in c.r) or not self.fps_row.settled():
            return True
        if any(not d["len"].settled() or abs(d["a"] - d["len"].t) > 0.002 for d in self.divs.values()):
            return True
        want_ind = 1.0 if (self.hovered or now - self.last_scroll < DOTS_LINGER) else 0.0
        if abs(self.ind_a - want_ind) > 0.002 or (self.ind_a > 0.002 and now - self.last_scroll < DOTS_LINGER + 0.3):
            return True
        return any(abs(c.a - round(c.a)) > 0.002 for c in self.cells.values())

    def gliding(self) -> bool:
        return any(tr.state == "live" for tr in self.tracks.values())


# --- Texto ---

def edge_value(vals: list, frac: float) -> float:
    """O valor que a ponta direita da linha mostra agora (segue o deslizar, sem saltos)."""
    return lerp(vals[N - 2], vals[N - 1], frac)


def value_text(m: str, v: float, state, ceil: float = 100.0) -> str:
    v = max(0.0, v)
    if m in ("cpu", "gpu"):
        return f"{int(round(v * 100.0))}%"
    if m == "fps":
        return str(int(round(v * ceil)))
    snap = state.latest
    total = snap.ram_total_gb if m == "ram" else snap.vram_total_gb
    used = snap.ram_used_gb if m == "ram" else snap.vram_used_gb
    gb = v * total if total else (used or 0.0)
    return f"{gb:.1f} GB"


def metric_color(m: str, mode: str, theme) -> QColor:
    if mode == "metric":
        return QColor(METRIC_COLORS[m])
    if mode == "accent":
        return QColor(theme.accent)
    return QColor(BLUE)


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    t = clamp(t, 0.0, 1.0)
    return QColor(round(lerp(a.red(), b.red(), t)), round(lerp(a.green(), b.green(), t)),
                  round(lerp(a.blue(), b.blue(), t)))


# --- Pintura ---

_ascent_cache: dict[float, float] = {}
_label_cache: dict = {}     # rótulos estáticos (CPU/GPU/RAM/VRAM + valor) em QPixmap pequeno (~23 KB/célula)
_LABEL_STRIP_H = LABEL_BASE + 12.0


def _cell_font_px(r: QRectF) -> float:
    return round(clamp(lerp(11.5, 12.5, (r.width() - 130.0) / 120.0), 11.5, 12.5), 2)


def cell_font(r: QRectF):
    return min_font(_cell_font_px(r), 600, tabular=True)


def label_gap(r: QRectF) -> float:
    """Vão simétrico: o nome fica tão longe do topo da célula quanto o topo da linha em 100% fica do pé do nome."""
    px = _cell_font_px(r)
    asc = _ascent_cache.get(px)
    if asc is None:
        asc = min_font(px, 600, tabular=True).ink_ascent("H")
        _ascent_cache[px] = asc
    return LABEL_BASE - asc


def y_full(r: QRectF) -> float:
    return r.y() + LABEL_BASE + label_gap(r) + LINE_W / 2.0


_strips: dict = {}
_grad_cache: dict = {}      # (vals, rgb, fade_len, w, h, sx, sy) -> (QPixmap, pad_top_dev)
_grad_seen: set = set()     # só gera o pixmap na 2ª repetição (transições de 300 ms ficam no desenho direto)


def _strip(color: QColor, fade_len: float, sy: float) -> QImage:
    """Coluna de 1 px: STRIP_PAD cheio e o degradê "Suave" até zero em `fade_len` (px de tela)."""
    key = (color.rgb(), round(fade_len, 1), round(sy, 2))
    img = _strips.get(key)
    if img is not None:
        return img
    pad, fl = STRIP_PAD * sy, max(1.0, fade_len * sy)
    img = QImage(1, max(2, int(math.ceil(pad + fl))), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    g = QLinearGradient(0.0, pad, 0.0, pad + fl)
    for i in range(13):
        t = i / 12.0
        c = QColor(color)
        c.setAlphaF(FADE_A0 * (1.0 - t) ** FADE_POW)
        g.setColorAt(t, c)
    q = QPainter(img)
    top = QColor(color)
    top.setAlphaF(FADE_A0)
    q.fillRect(QRectF(0, 0, 1, pad), top)
    q.fillRect(QRectF(0, pad, 1, fl), g)
    q.end()
    if len(_strips) > 48:
        _strips.clear()
    _strips[key] = img
    return img


def _box_blur(ys: list, r: int) -> list:
    if r <= 0 or len(ys) < 3:
        return ys
    n = len(ys)
    for _ in range(3):
        pre = [0.0]
        for v in ys:
            pre.append(pre[-1] + v)
        out = []
        for x in range(n):
            a, b = max(0, x - r), min(n - 1, x + r)
            out.append((pre[b + 1] - pre[a]) / (b - a + 1))
        ys = out
    return ys


def _render_gradient_field(vals: list, color: QColor, fade_len: float, step: float, span_y: float,
                           sx: float, sy: float, y_sub: float = 0.0) -> tuple[QPixmap, float, int]:
    """Pré-renderiza o degradê suavizado já recortado sob a curva (para todos os N pontos).
    A linha em si continua sendo desenhada ao vivo via `drawPolyline` (vetor subpixel a 60 Hz),
    porque `QPainter.drawPixmap` em translação pura arredonda X para pixel inteiro — o que travaria
    a linha de 2 px em passos de 1 px (~5–9 Hz), enquanto o degradê borrado (±0,5 px coberto pela
    linha de 2 px) fica 100% liso sem precisar de `setClipPath(area)` a cada quadro."""
    n_pts = len(vals)
    step_dev = max(1e-3, step * sx)
    pad_x_dev = 2.0
    pm_w = max(2, int(math.ceil(pad_x_dev * 2.0 + (n_pts - 1) * step_dev)) + 2)
    y_over = max(0.0, max(vals, default=1.0) - 1.0) * span_y
    y_under = max(0.0, -min(vals, default=0.0)) * span_y
    pad_top_int = int(math.ceil((y_over + STRIP_PAD) * sy))
    pad_top_dev = float(pad_top_int) + y_sub
    img = _strip(color, fade_len, sy)
    h_img = img.height()
    pm_h = max(h_img + 2, int(math.ceil(pad_top_dev + (span_y + y_under) * sy + h_img)) + 2)

    col_w = 2
    xs = list(range(0, pm_w, col_w))
    ys = []
    for x in xs:
        f = (x + col_w * 0.5 - pad_x_dev) / step_dev
        idx = int(f)
        if idx < 0:
            v = vals[0]
        elif idx >= n_pts - 1:
            v = vals[-1]
        else:
            v = lerp(vals[idx], vals[idx + 1], f - idx)
        ys.append(pad_top_dev + (1.0 - v) * span_y * sy)
    ys = _box_blur(ys, int(round(SMOOTH_R * sx / col_w)))

    pts_dev = [QPointF(pad_x_dev + i * step_dev, pad_top_dev + (1.0 - v) * span_y * sy) for i, v in enumerate(vals)]

    pm = QPixmap(pm_w, pm_h)
    pm.fill(Qt.GlobalColor.transparent)
    q = QPainter(pm)
    q.setRenderHint(QPainter.RenderHint.Antialiasing)

    # Recorta o degradê sob a polilinha uma única vez (elimina setClipPath(area) nos quadros de deslize)
    area_local = QPainterPath()
    area_local.addPolygon(QPolygonF(pts_dev + [
        QPointF(pts_dev[-1].x(), float(pm_h) + 10.0),
        QPointF(pts_dev[0].x(), float(pm_h) + 10.0),
    ]))
    area_local.closeSubpath()
    q.setClipPath(area_local, Qt.ClipOperation.IntersectClip)
    pad_dev = STRIP_PAD * sy
    for x, y in zip(xs, ys):
        q.drawImage(QRect(x, int(round(y - pad_dev)), col_w, h_img), img)
    q.end()
    return pm, pad_x_dev, pad_top_int


def draw_graph(p: QPainter, vals: list, frac: float, color: QColor, alpha: float, dy: float, r: QRectF):
    if alpha <= 0.005:
        return
    t0 = y_full(r) + dy
    t1 = r.y() + r.height() - LINE_W / 2.0 - 1.0 + dy
    if t1 - t0 < 4.0:
        return
    step = r.width() / (N - 3)
    x0_pt = r.x() - (1.0 + frac) * step
    span_neg = t0 - t1
    pts = [QPointF(x0_pt + i * step, t1 + span_neg * v) for i, v in enumerate(vals)]
    fade_len = round(min(FADE_LEN, max(16.0, t1 - t0 + 6.0)))
    p.save()
    p.setClipRect(r, Qt.ClipOperation.IntersectClip)
    p.setOpacity(p.opacity() * alpha)

    tf = p.worldTransform()
    sx, sy = tf.m11(), tf.m22()
    axis_aligned = abs(tf.m12()) < 1e-6 and abs(tf.m21()) < 1e-6 and sx > 0.0 and sy > 0.0 and len(vals) >= 2
    used_cache = False
    if axis_aligned:
        span_y = t1 - t0
        origin = tf.map(QPointF(x0_pt, t0))
        y_floor = math.floor(origin.y())
        y_sub = round(origin.y() - y_floor, 3)
        key = (tuple(vals), color.rgb(), fade_len,
               round(r.width(), 1), round(span_y, 1), round(sx, 3), round(sy, 3), y_sub)
        cached = _grad_cache.get(key)
        if cached is None and key in _grad_seen:
            if len(_grad_cache) >= 12:
                _grad_cache.pop(next(iter(_grad_cache)))
            cached = _grad_cache[key] = _render_gradient_field(vals, color, fade_len, step, span_y, sx, sy, y_sub)
        if cached is not None:
            pm, pad_x_dev, pad_top_int = cached
            p.save()
            p.resetTransform()
            p.drawPixmap(QPointF(origin.x() - pad_x_dev, float(y_floor - pad_top_int)), pm)
            p.restore()
            used_cache = True
        else:
            if len(_grad_seen) >= 24:
                _grad_seen.clear()
            _grad_seen.add(key)

    if not used_cache:
        area = QPainterPath()
        area.addPolygon(QPolygonF(pts + [QPointF(pts[-1].x(), t1 + 600.0), QPointF(pts[0].x(), t1 + 600.0)]))
        area.closeSubpath()
        p.save()
        p.setClipPath(area, Qt.ClipOperation.IntersectClip)
        img = _strip(color, fade_len, sy)
        p.resetTransform()
        x0 = int(math.floor(tf.map(QPointF(r.x(), 0)).x()))
        x1 = int(math.ceil(tf.map(QPointF(r.x() + r.width(), 0)).x()))
        col_w = 2
        xs = list(range(x0, x1 + 1, col_w))
        ys = []
        j = 0
        dev = [tf.map(pt) for pt in pts]
        for x in xs:
            cx = x + col_w / 2.0
            while j < len(dev) - 2 and dev[j + 1].x() < cx:
                j += 1
            a, b = dev[j], dev[j + 1]
            span = (b.x() - a.x()) or 1.0
            ys.append(lerp(a.y(), b.y(), clamp((cx - a.x()) / span, 0.0, 1.0)))
        ys = _box_blur(ys, int(round(SMOOTH_R * sx / col_w)))
        pad_dev = STRIP_PAD * sy
        h_img = img.height()
        for x, y in zip(xs, ys):
            p.drawImage(QRect(x, int(round(y - pad_dev)), col_w, h_img), img)
        p.restore()

    # Linha em cor cheia desenhada ao vivo (vetor antialiasing subpixel a 60 Hz: 0 passos inteiros!)
    pen = QPen(color, LINE_W)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPolyline(QPolygonF(pts))
    p.restore()


def draw_label(p: QPainter, view: MinimalPerfView, m: str, dy: float, alpha: float, r: QRectF, d: Shown,
               ink: QColor, state, frac: float):
    if alpha <= 0.005:
        return
    pad = clamp(r.width() * 0.07, 14.0, 20.0)
    pad_l = pad_r = pad
    w = view.size[0]
    if view.fps_reserve > 0 and r.y() < CELL_GAP + 1.0:
        mid = w / 2.0
        if abs(r.x() + r.width() - mid) <= CELL_GAP + 1.0:
            pad_r = max(pad, (mid - (r.x() + r.width())) + view.fps_reserve)
        if abs(r.x() - mid) <= CELL_GAP + 1.0:
            pad_l = max(pad, (r.x() - mid) + view.fps_reserve)

    # Caminho rápido em regime estacionário: texto/valor mudam no máx. ~1 Hz, então cacheamos o cabeçalho da célula
    if d.meas >= 0.999 and abs(dy) < 0.01:
        tf = p.worldTransform()
        sx, sy = tf.m11(), tf.m22()
        if abs(tf.m12()) < 1e-6 and abs(tf.m21()) < 1e-6 and sx > 0.0 and sy > 0.0:
            text = d.num if d.num is not None else value_text(m, edge_value(d.vals, frac), state, view.tracks[m].ceil)
            origin = tf.map(QPointF(r.x(), r.y()))
            ox, oy = math.floor(origin.x()), math.floor(origin.y())
            x_sub, y_sub = round(origin.x() - ox, 2), round(origin.y() - oy, 2)
            key = (m, text, ink.rgba(), round(alpha, 3), round(r.width(), 1), round(pad_l, 1), round(pad_r, 1),
                   round(sx, 3), round(sy, 3), x_sub, y_sub)
            pm = _label_cache.get(key)
            if pm is None:
                pm_w = max(2, int(math.ceil(r.width() * sx)) + 2)
                pm_h = max(2, int(math.ceil(_LABEL_STRIP_H * sy)) + 2)
                pm = QPixmap(pm_w, pm_h)
                pm.fill(Qt.GlobalColor.transparent)
                q = QPainter(pm)
                q.setRenderHint(QPainter.RenderHint.Antialiasing)
                q.setRenderHint(QPainter.RenderHint.TextAntialiasing)
                q.translate(x_sub, y_sub)
                q.scale(sx, sy)
                f = cell_font(r)
                q.setPen(ink)
                set_text_opacity(q, alpha * NAME_A)
                f.draw(q, LABELS[m], pad_l, LABEL_BASE)
                set_text_opacity(q, alpha * VALUE_A)
                f.draw(q, text, r.width() - pad_r - f.width(text), LABEL_BASE)
                q.end()
                if len(_label_cache) >= 24:
                    _label_cache.pop(next(iter(_label_cache)))
                _label_cache[key] = pm
            p.save()
            p.resetTransform()
            p.drawPixmap(ox, oy, pm)
            p.restore()
            return

    f = cell_font(r)
    base = r.y() + LABEL_BASE + dy
    p.setPen(ink)
    set_text_opacity(p, alpha * NAME_A)
    f.draw(p, LABELS[m], r.x() + pad_l, base)
    right = r.x() + r.width() - pad_r
    if d.meas < 1.0:
        set_text_opacity(p, alpha * VALUE_A * 0.55 * (1.0 - d.meas))
        f.draw(p, "—", right - f.width("—"), base)
    if d.meas > 0.0:
        text = d.num if d.num is not None else value_text(m, edge_value(d.vals, frac), state, view.tracks[m].ceil)
        set_text_opacity(p, alpha * VALUE_A * d.meas)
        f.draw(p, text, right - f.width(text), base + (1.0 - d.meas) * 3.0)
    p.setOpacity(1.0)


def _px_rect(c: Cell, w: float, h: float) -> QRectF:
    fx, fy, fw, fh = (s.x for s in c.r)
    gl = CELL_GAP * clamp(fx * 40.0, 0.0, 1.0)
    gr = CELL_GAP * clamp((1.0 - fx - fw) * 40.0, 0.0, 1.0)
    gt = CELL_GAP * clamp(fy * 40.0, 0.0, 1.0)
    gb = CELL_GAP * clamp((1.0 - fy - fh) * 40.0, 0.0, 1.0)
    return QRectF(fx * w + gl, fy * h + gt, max(1.0, fw * w - gl - gr), max(1.0, fh * h - gt - gb))


def _draw_dividers(p: QPainter, view: MinimalPerfView, w: float, h: float, fps_a: float, ink: QColor):
    cross = view.divs["h50"]["a"] * view.divs["h50"]["len"].x
    col_each = (h - view.fps_row.x * FPS_ROW) / 4.0
    pen = QPen(ink, 1.0)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    for k, d in view.divs.items():
        ln = d["len"].x
        if d["a"] < 0.01 or ln < 0.01:
            continue
        set_text_opacity(p, DIV_ALPHA * d["a"])
        if k[0] == "v":
            x = round(int(k[1:]) / 100.0 * w) + 0.5
            y0 = lerp(DIV_INSET, LABEL_BASE + 10.0, fps_a) if k == "v50" else DIV_INSET
            y1 = h - DIV_INSET - (view.ind_a * 14.0 if k == "v50" else 0.0)
            c, half = (y0 + y1) / 2.0, (y1 - y0) / 2.0 * ln
            a0, a1, yc, g = c - half, c + half, round(h / 2.0), DIV_CROSS_GAP * cross
            if g > 0.5 and yc - g > a0 and yc + g < a1:
                p.drawLine(QPointF(x, a0), QPointF(x, yc - g))
                p.drawLine(QPointF(x, yc + g), QPointF(x, a1))
            else:
                p.drawLine(QPointF(x, a0), QPointF(x, a1))
        else:
            if k == "hF":
                yy = h - view.fps_row.x * FPS_ROW
            elif view.layout == "col":
                yy = {"h25": 1, "h50": 2, "h75": 3}[k] * col_each
            else:
                yy = int(k[1:]) / 100.0 * h
            y = round(yy) + 0.5
            c, half = w / 2.0, (w / 2.0 - DIV_INSET) * ln
            p.drawLine(QPointF(c - half, y), QPointF(c + half, y))
    p.setOpacity(1.0)


def _draw_dots(p: QPainter, view: MinimalPerfView, state, w: float, h: float, ink: QColor):
    if view.ind_a <= 0.01:
        return
    count = len([m for m in METRICS if state.fps_enabled or m != "fps"])
    n = count + view.all_dot_a
    x0 = w / 2.0 - (n - 1.0) * DOT_GAP / 2.0
    y = h - DOT_Y + (1.0 - view.ind_a) * 4.0
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ink)
    set_text_opacity(p, view.ind_a * 0.22)
    for i in range(count):
        p.drawEllipse(QPointF(x0 + i * DOT_GAP, y), DOT_R, DOT_R)
    if view.all_dot_a > 0.01:
        set_text_opacity(p, view.ind_a * 0.22 * view.all_dot_a)
        p.drawRoundedRect(QRectF(x0 + count * DOT_GAP - 2.0, y - 2.0, 4.0, 4.0), 1.0, 1.0)
    sq = clamp(1.0 - abs(view.ind_x - count), 0.0, 1.0)
    sz = lerp(4.4, 5.0, sq)
    rad = lerp(2.2, 1.2, sq)
    set_text_opacity(p, view.ind_a * 0.9)
    p.drawRoundedRect(QRectF(x0 + view.ind_x * DOT_GAP - sz / 2.0, y - sz / 2.0, sz, sz), rad, rad)
    p.setOpacity(1.0)


def paint_minimal(p: QPainter, rect: QRectF, state, now: float, theme, shape: tuple[float, float] | None = None):
    w, h = shape or DEFAULT_SHAPE
    s = rect.width() / w if w > 0 else 1.0
    view = state.minimal
    if view is None:
        view = state.minimal = MinimalPerfView()
    animated = bool(state.animated)
    view.sync(state, w, h, now, animated)
    ink = QColor(theme.text)
    bg = QColor(theme.widget_bg)
    mode = state.minimal_color if state.minimal_color in COLOR_MODES else "blue"

    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.translate(rect.topLeft())
    p.scale(s, s)
    card = QPainterPath()
    card.addRoundedRect(QRectF(0.0, 0.0, w, h), RADIUS, RADIUS)
    p.fillPath(card, bg)
    p.setClipPath(card)

    shown = {m: view.shown(m, now) for m in METRICS}
    fps_on = state.fps_enabled
    fps_a = view.grid_a * shown["fps"].meas if fps_on else 0.0
    lf = min_font(LABEL_PX, 600, tabular=True)
    view.fps_reserve = (lf.width("000") / 2.0 + 12.0) * fps_a if fps_a > 0.01 and view.layout != "col" else 0.0

    busy = view.trans[:2] if view.trans else ()
    for m in METRICS:
        c = view.cells[m]
        if c.a < 0.01 or m in busy:
            continue
        r = _px_rect(c, w, h)
        fr = view.frac(m, now, animated)
        draw_graph(p, shown[m].vals, fr, view.color(m, mode, theme, now), c.a * shown[m].alpha, 0.0, r)
        draw_label(p, view, m, 0.0, c.a, r, shown[m], ink, state, fr)

    if view.trans:
        a, b, d, t0 = view.trans
        q = SLIDE_CURVE.at(now - t0)
        r = QRectF(0.0, 0.0, w, h)
        da, db = shown[a], shown[b]
        k = clamp(q, 0.0, 1.08)
        vals = [lerp(x, y, k) for x, y in zip(da.vals, db.vals)]
        color = _mix(view.color(a, mode, theme, now), view.color(b, mode, theme, now), q)
        fb = view.frac(b, now, animated)
        draw_graph(p, vals, fb, color, lerp(da.alpha, db.alpha, clamp(q, 0.0, 1.0)), 0.0, r)
        out = clamp(q * 1.5, 0.0, 1.0)
        draw_label(p, view, a, -d * 14.0 * out, 1.0 - out, r, da, ink, state, view.frac(a, now, animated))
        draw_label(p, view, b, d * 14.0 * (1.0 - clamp(q, 0.0, 1.05)), clamp((q - 0.15) * 1.4, 0.0, 1.0), r, db,
                   ink, state, fb)

    _draw_dividers(p, view, w, h, fps_a, ink)
    if fps_a > 0.01:
        d = shown["fps"]
        text = d.num if d.num is not None else value_text("fps", edge_value(d.vals, view.frac("fps", now, animated)),
                                                           state, view.tracks["fps"].ceil)
        p.setPen(ink)
        set_text_opacity(p, fps_a * 0.9)
        lf.draw(p, text, w / 2.0 - lf.width(text) / 2.0, LABEL_BASE + (1.0 - fps_a) * 4.0)
        p.setOpacity(1.0)
    row_a = view.col_a * view.fps_row.x if fps_on else 0.0
    if row_a > 0.01:
        r = QRectF(0.0, h - view.fps_row.x * FPS_ROW, w, FPS_ROW)
        p.save()
        p.setClipRect(QRectF(0.0, r.y(), w, h - r.y()), Qt.ClipOperation.IntersectClip)
        draw_label(p, view, "fps", -6.0, row_a, r, shown["fps"], ink, state, view.frac("fps", now, animated))
        p.restore()
    _draw_dots(p, view, state, w, h, ink)

    p.setClipping(False)
    if bg.lightnessF() < 0.06:   # fundo preto (OLED): o anel separa o cartão da tela
        ring = QColor(ink)
        ring.setAlphaF(0.10)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(ring, 1.0 / s))
        inset = 0.5 / s
        p.drawRoundedRect(QRectF(inset, inset, w - 2 * inset, h - 2 * inset), RADIUS, RADIUS)
    p.restore()
