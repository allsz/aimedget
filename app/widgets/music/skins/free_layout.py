"""
Formato livre do cartão do Music (Vinil, Capa Completa, Ecos). Protótipo: mockups/music-free-resize.html.

Antes o cartão era uma imagem 16:9 (960x540 no desenho) que só mudava de escala. Agora a LARGURA e a ALTURA do desenho
são livres (o canto do widget e o "Igualar tamanho" da ancoragem mexem nelas) e a escala continua sendo só o tamanho do
texto e dos botões. Nada estica: cada skin escolhe uma FAIXA pelo formato (folgado, regular, compacto; estreito tira
shuffle e repetir; no Vinil, alto e estreito põe o disco em cima) e as peças vão para o lugar da faixa.

Em 960x540 cada faixa "folgada" devolve exatamente as posições de antes (os testes conferem).

Movimento: quando a faixa muda, `LayoutMotion` dá a cada peça um deslocamento (lugar antigo - lugar novo) que uma mola
SLIDE leva a zero; peças que saem somem no lugar onde estavam e as que entram aparecem deslizando, tudo na mesma linha
do tempo. Entre faixas (arrastando o canto) as peças acompanham o formato direto, sem atraso.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

from app.core.motion_curves import SLIDE, SUBSTEPS

DEFAULT_SHAPE = (960.0, 540.0)
MIN_W, MIN_H = 480.0, 220.0
MAX_W, MAX_H = 2400.0, 1600.0
SNAP_PX = 8.0              # px de tela: o canto "gruda" no 16:9 e no tamanho dos vizinhos
FADE_RATE = 14.0           # 1/s: peças que entram/saem (exponencial, ~250 ms)
_DIAG_DEFAULT = math.hypot(*DEFAULT_SHAPE)


def clamp(x: float, a: float, b: float) -> float:
    return max(a, min(b, x))


def clamp_shape(w: float, h: float) -> tuple[float, float]:
    return clamp(float(w), MIN_W, MAX_W), clamp(float(h), MIN_H, MAX_H)


# --- Peças e layout ---

@dataclass
class Box:
    """Uma peça no desenho. Texto e barra: x à esquerda, y no CENTRO. Ícones e botão redondo: (x, y) é o centro."""
    x: float
    y: float
    w: float = 0.0
    h: float = 0.0
    show: bool = True


@dataclass
class Layout:
    tier: str
    boxes: dict = field(default_factory=dict)
    vals: dict = field(default_factory=dict)

    def __getitem__(self, key: str) -> Box:
        return self.boxes[key]


def _text_width(W: float, pad: float, title_top: float, play_x: float, play_y: float, play_r: float) -> float:
    """Em 960 sobra a mesma margem de antes à direita do título (690). Se o título fica na altura do play (cartão
    baixo), ele para antes do botão."""
    w = W - 2.0 * pad - min(158.0, W * 0.165)
    if title_top < play_y + play_r + 6.0:
        w = min(w, play_x - play_r - 24.0 - pad)
    return max(120.0, w)


ROW_SLOTS = (90.0, 76.0, 64.0)   # espaço entre os ícones da fileira de baixo, do folgado ao mais justo
BAR_MIN = 160.0                  # a barra encolhe até isto antes de um ícone sair da fileira


ICON_REACH = 26.0   # do centro de um ícone da fileira até a borda dele, com um respiro


def _bottom_row(W: float, pad: float, slots: tuple, extras: list,
                right_limit: float | None = None) -> tuple[dict, float, float, float, bool]:
    """
    Fileira de baixo: anterior | barra | próxima [aleatório] [repetir]. Primeiro aperta o espaço entre os ícones e
    encolhe a barra; só quando a barra ficaria menor que `BAR_MIN` os extras saem. Devolve (centros, x0 e x1 da barra,
    espaço usado, se os extras cabem). `right_limit`: centro mais à direita que um ícone pode ter (a alça de
    redimensionar fica ali): a fileira anda para a esquerda e a barra encolhe, em vez de disputar o canto.
    """
    prev_x = pad + 14.0
    x0 = prev_x + 66.0

    def place(slot: float, keys: list) -> tuple[dict, float]:
        pos = {"prev": prev_x}
        cur = W - pad - 48.0
        if right_limit is not None:
            cur = min(cur, right_limit)
        for key in reversed(keys):
            pos[key] = cur
            cur -= slot
        pos["next"] = cur if keys else (W - pad - 14.0 if right_limit is None else min(W - pad - 14.0, right_limit))
        return pos, pos["next"] - 62.0

    if extras:
        for slot in slots:
            pos, x1 = place(slot, extras)
            if x1 - x0 >= BAR_MIN:
                return pos, x0, x1, slot, True
    pos, x1 = place(slots[0], [])
    ghost, _ = place(slots[-1], extras)   # onde os extras ficariam: saem/entram com fade ali
    for key in extras:
        pos[key] = ghost[key]
    return pos, x0, x1, slots[0], False


def cover_layout(W: float, H: float, skin: str, shuffle: bool = True, repeat: bool = True,
                 grip: float = 0.0) -> Layout:
    """
    Ecos (`ripple`) e Capa Completa (`fullcover`): texto embaixo à esquerda, play à direita, fileira de controles.
    `shuffle`/`repeat` False: o player não aceita mudá-los, os botões não entram na fileira.
    `grip`: lado da alça de redimensionar no desenho (0 = ignora). Se a fileira de baixo passa pela altura dela, o
    último ícone fica à esquerda da alça.
    """
    tier = "roomy" if H >= 440 else "regular" if H >= 300 else "compact"
    pad = clamp(H * 0.104, 30.0, 56.0)
    i = ("roomy", "regular", "compact").index(tier)
    if skin == "ripple":
        bar_y = H - pad - (4.0 if tier == "roomy" else 0.0)
        title_px, artist_px = (36, 32, 26)[i], (20, 18, 16)[i]
        d_title, d_artist = (121.0, 94.0, 70.0)[i], (81.0, 58.0, 42.0)[i]
        r = (54.0, 46.0, 38.0)[i]
        play_x = W - pad - 8.0 - r
        logo_on = tier == "roomy"
        thick = 3.2
    else:
        bar_y = H - pad - (36.0, 18.0, 0.0)[i]
        title_px, artist_px = (38, 34, 27)[i], (23, 20, 17)[i]
        # Texto logo acima da fileira de controles, como no Ecos. Antes, no folgado, o título ficava na altura do play
        # (y 248 em 960x540) e sobrava um vão grande até a barra.
        d_title, d_artist = (128.0, 104.0, 72.0)[i], (83.0, 66.0, 42.0)[i]
        r = (49.0, 42.0, 36.0)[i]
        play_x = W - pad - 13.0 - r
        logo_on = tier != "compact"
        thick = 3.6
    play_y = H * (0.40 if tier == "compact" else 256.0 / 540.0)
    slots = ROW_SLOTS[1:] if tier == "compact" else ROW_SLOTS
    extras = [k for k, on in (("shuffle", shuffle), ("repeat", repeat)) if on]
    right_limit = W - grip - ICON_REACH if grip > 0 and bar_y + ICON_REACH > H - grip else None
    row, x0, x1, _slot, fits = _bottom_row(W, pad, slots, extras, right_limit)
    wide = fits or not extras
    text_w = _text_width(W, pad, bar_y - d_title - title_px * 0.7, play_x, play_y, r)
    lay = Layout(f"{tier}{'' if wide else ' narrow'}")
    edge = W - pad - 48.0 if right_limit is None else min(W - pad - 48.0, right_limit)
    if "shuffle" not in row:   # sem suporte: some no lugar de sempre (ou onde estava)
        row["shuffle"] = edge - slots[0]
    if "repeat" not in row:
        row["repeat"] = edge
    lay.boxes = {
        "logo": Box(pad, pad - 4.0, 44.0, 44.0, logo_on),
        "title": Box(pad, bar_y - d_title, text_w, float(title_px)),
        "artist": Box(pad, bar_y - d_artist, text_w, float(artist_px)),
        "play": Box(play_x, play_y, r, r),
        "bar": Box(x0, bar_y, max(40.0, x1 - x0), thick),
        "prev": Box(row["prev"], bar_y),
        "next": Box(row["next"], bar_y),
        "shuffle": Box(row["shuffle"], bar_y, show=fits and shuffle),
        "repeat": Box(row["repeat"], bar_y, show=fits and repeat),
    }
    left_grad = min(420.0, W * 0.4375) if skin == "ripple" else min(480.0, W * 0.5)
    lay.vals = {"pad": pad, "ring_k": math.hypot(W, H) / _DIAG_DEFAULT, "left_grad": left_grad}
    return lay


# --- Vinil ---

VINYL_COL_MIN = 260.0      # coluna de texto mínima ao lado do disco
VINYL_STACK_MIN_H = 560.0  # abaixo disso não cabe o disco em cima do texto
_DISC = 420.0              # diâmetro do disco no desenho de sempre


def _vinyl_pad(H: float) -> float:
    return clamp(H * 0.0963, 26.0, 52.0)


def _vinyl_right_margin(H: float) -> float:
    return min(60.0, H * 0.1112)


def vinyl_min_width(H: float) -> float:
    """Largura mínima do disco ao lado do texto: coluna de 260 + disco a meia altura."""
    return _vinyl_pad(H) + 23.0 + VINYL_COL_MIN + _vinyl_right_margin(H) + 0.5 * H


def vinyl_fit_shape(w: float, h: float) -> tuple[float, float]:
    """O Vinil só alarga o que não caberia: baixo e estreito demais não tem layout (disco ao lado nem em cima)."""
    w, h = clamp_shape(w, h)
    if h < VINYL_STACK_MIN_H:
        w = max(w, vinyl_min_width(h))
    return w, h


def vinyl_layout(W: float, H: float) -> Layout:
    stacked = H >= VINYL_STACK_MIN_H and (W < H * 1.1 or W < vinyl_min_width(H))
    btn_h = 78.0   # o botão tátil tem a pílula de 48 e a legenda embaixo: a altura dele não muda
    if stacked:
        pad = clamp(min(W, H) * 0.09, 24.0, 52.0)
        col_x, col_w = pad, W - 2.0 * pad
        btn_y = H - pad - 10.0 - btn_h
        bar = btn_y - 72.0
        title_y, artist_y = bar - 113.0, bar - 61.0
        top = pad * 0.9 + 16.0
        D = clamp(min((W - pad) / 1.1, title_y - 48.0 - top), 90.0, 640.0)
        cx, cy = W / 2.0, top + D / 2.0
        btn_w, gap = min(170.0, (col_w - 32.0) / 3.0), 16.0
        tier, title_px, artist_px, logo_on, times_on, n_btn = "stacked", 40, 22, False, True, 3
        bar_x, bar_w = col_x, col_w
    else:
        pad = _vinyl_pad(H)
        mr = _vinyl_right_margin(H)
        D = min(H * (_DISC / 540.0), W * 0.46, W - pad - 23.0 - VINYL_COL_MIN - mr)
        D = max(D, 0.5 * H)
        cx, cy = W - mr - D / 2.0, H / 2.0
        col_x = pad
        col_w = max(120.0, cx - D / 2.0 - 23.0 - pad)
        if H >= 460:
            tier, title_px, artist_px, logo_on = "roomy", 44, 24, True
            btn_y = H - pad - 12.0 - btn_h
            bar = btn_y - 72.0
            title_y, artist_y = bar - 113.0, bar - 61.0
            btn_w, gap, n_btn, times_on = min(110.0, (col_w - 32.0) / 3.0), 16.0, 3, True
            bar_x, bar_w = col_x, col_w
        elif H >= 330:
            tier, title_px, artist_px, logo_on = "regular", 40, 22, False
            btn_y = H - pad - 4.0 - btn_h
            bar = btn_y - 58.0
            title_y, artist_y = bar - 94.0, bar - 48.0
            btn_w, gap, n_btn, times_on = min(100.0, (col_w - 32.0) / 3.0), 16.0, 3, True
            bar_x, bar_w = col_x, col_w
        else:
            tier, title_px, artist_px, logo_on = "compact", 34, 18, False
            title_y = pad + 22.0
            artist_y = title_y + 38.0
            btn_y = H - pad - btn_h + 8.0
            btn_w, gap, times_on = 64.0, 12.0, False
            n_btn = 3 if col_w >= 430 else 1
            bar = btn_y + 24.0 - 3.0
            bar_x = col_x + n_btn * btn_w + (n_btn - 1) * gap + 22.0
            bar_w = max(40.0, col_x + col_w - bar_x)
    btn_x = col_x
    if stacked:   # cartão perto do quadrado: a fileira de botões fica no meio, embaixo do disco centralizado
        btn_x = col_x + (col_w - (3.0 * btn_w + 2.0 * gap)) / 2.0
    k = D / _DISC
    lay = Layout(tier)
    lay.boxes = {
        "logo": Box(col_x, pad, 44.0, 44.0, logo_on),
        "title": Box(col_x, title_y, col_w, float(title_px)),
        "artist": Box(col_x, artist_y, col_w, float(artist_px)),
        "bar": Box(bar_x, bar, bar_w, 6.0),
        "time_l": Box(bar_x, bar + 27.0, 110.0, 26.0, times_on),
        "time_r": Box(bar_x + bar_w, bar + 27.0, 110.0, 26.0, times_on),
        "main": Box(btn_x, btn_y, btn_w, btn_h),
        "prev": Box(btn_x + (btn_w + gap), btn_y, btn_w, btn_h, n_btn == 3),
        "next": Box(btn_x + 2.0 * (btn_w + gap), btn_y, btn_w, btn_h, n_btn == 3),
        "disc": Box(cx, cy, k, 0.0),   # centro do disco e escala do grupo disco + braço
    }
    lay.vals = {"pad": pad}
    return lay


# --- Capa Empilhada (mockups/stacked-cover-free-resize.html) ---

STACK_DEFAULT = (980.0, 480.0)
STACK_BOX = (52.0, 54.0, 421.0, 372.0)   # caixa da pilha de 3 capas no desenho de sempre (x, y, largura, altura)
_STACK_TIERS = {   # título, subtítulo, lado do botão play, vão título->subtítulo, subtítulo->centro dos botões
    "roomy": (38, 21, 120.0, 53.0, 135.0),
    "regular": (34, 19, 96.0, 46.0, 108.0),
    "compact": (28, 17, 72.0, 36.0, 78.0),
}


def stacked_card_radius(W: float, H: float) -> float:
    """O raio 88 de sempre, limitado a ~18% do lado menor: cartão baixo não vira pílula."""
    return min(88.0, min(W, H) * 0.1834)


def stacked_layout(W: float, H: float, shuffle: bool = True, repeat: bool = True) -> Layout:
    """
    Capa Empilhada: a pilha é um grupo (`stack`: canto e escala) desenhado no lugar de sempre; texto e botões à direita
    por faixa (folgado, regular, compacto) ou, perto do quadrado, a pilha em cima e tudo centralizado embaixo.
    """
    gw, gh = STACK_BOX[2], STACK_BOX[3]
    stacked = W < H * 1.25 and H >= 420
    if not stacked:
        tier = "roomy" if H >= 400 else "regular" if H >= 300 else "compact"
        tf, sf, b, d_sub, d_btn = _STACK_TIERS[tier]
        m = clamp(H * 0.1125, 20.0, 54.0)
        pad_r = clamp(W * 0.0511, 28.0, 50.0)
        gx = m * STACK_BOX[0] / STACK_BOX[1]
        k = max(0.3, min((H - 2.0 * m) / gh, (W - gx - 43.0 - 240.0 - pad_r) / gw))
        gy = (H - gh * k) / 2.0
        tx = gx + gw * k + 43.0
        cw = W - tx - pad_r
        block = tf * 26.0 / 38.0 + d_sub + d_btn + b / 2.0
        top = (H - block) / 2.0 + 19.0 * min(1.0, H / 480.0)
        ty = top + tf * 26.0 / 38.0
        sy = ty + d_sub
        by = sy + d_btn
        px = tx + 2.0
        align, limit = "left", W - pad_r * 0.5
    else:
        tier = "stacked"
        tf, sf, b = 34, 19, 96.0
        m = clamp(min(W, H) * 0.08, 24.0, 54.0)
        by = H - m - b / 2.0
        sy = by - b / 2.0 - 34.0
        ty = sy - 44.0
        avail = ty - tf * 0.7 - 28.0 - m
        k = clamp(min(avail / gh, (W - 2.0 * m) / gw), 0.3, 1.2)
        gx, gy = (W - gw * k) / 2.0, m + (avail - gh * k) / 2.0
        tx, cw = m, W - 2.0 * m
        n_extra = int(shuffle) + int(repeat)
        row = b + (62.0 + (94.0 if n_extra > 1 else 0.0)) * b / 120.0 + (26.0 if n_extra else 0.0)
        px = (W - row) / 2.0
        align, limit = "center", W
    # Aleatório e repetir em fila depois do play; saem (repetir por último) quando não cabem ou o player não aceita
    slots = [px + b + 62.0 * b / 120.0, px + b + (62.0 + 94.0) * b / 120.0]
    pos, i = {}, 0
    for key, on in (("repeat", repeat), ("shuffle", shuffle)):
        x = slots[min(i, 1)]
        fits = on and x + 26.0 <= limit
        pos[key] = (x, fits)
        if fits:
            i += 1
    lay = Layout(tier)
    lay.boxes = {
        "stack": Box(gx, gy, k, 0.0),
        "title": Box(W / 2.0 if align == "center" else tx, ty, cw, float(tf)),
        "sub": Box(W / 2.0 if align == "center" else tx, sy, cw, float(sf)),
        "play": Box(px, by - b / 2.0, b, 38.0 * b / 120.0),   # x, y do canto, lado, raio
        "repeat": Box(pos["repeat"][0], by, show=pos["repeat"][1]),
        "shuffle": Box(pos["shuffle"][0], by, show=pos["shuffle"][1]),
    }
    lay.vals = {"align": align, "radius": stacked_card_radius(W, H)}
    return lay


def stacked_fit_shape(w: float, h: float) -> tuple[float, float]:
    return clamp_shape(w, h)


# --- Movimento entre faixas ---

class _Spring:
    __slots__ = ("x", "v")

    def __init__(self):
        self.x = self.v = 0.0

    def step(self, dt: float, k: float, c: float):
        h = dt / SUBSTEPS
        for _ in range(SUBSTEPS):
            self.v += (-k * self.x - c * self.v) * h
            self.x += self.v * h

    def settled(self) -> bool:
        return abs(self.x) < 0.05 and abs(self.v) < 1.0


class _Piece:
    __slots__ = ("off", "alpha", "target", "drawn", "shown")

    def __init__(self, box: Box):
        self.off = [_Spring() for _ in range(4)]
        self.alpha = 1.0 if box.show else 0.0
        self.target = (box.x, box.y, box.w, box.h)
        self.drawn = self.target
        self.shown = box.show


@dataclass
class Placed:
    x: float
    y: float
    w: float
    h: float
    a: float    # opacidade 0..1

    @property
    def visible(self) -> bool:
        return self.a > 0.004


class LayoutMotion:
    """Lugar animado de cada peça. `frame(layout, animate)` uma vez por pintura; depois `place(key)`."""

    def __init__(self):
        self._pieces: dict[str, _Piece] = {}
        self._tier: str | None = None
        self._last = 0.0
        self._busy = False
        self._last_layout: Layout | None = None

    def frame(self, layout: Layout, animate: bool, now: float | None = None):
        now = time.perf_counter() if now is None else now
        if (
            not self._busy
            and self._tier is not None
            and layout.tier == self._tier
            and (layout is self._last_layout
                 or (self._last_layout is not None and layout.boxes == self._last_layout.boxes))
        ):
            self._last = now
            return
        dt = clamp(now - self._last, 0.0, 0.05) if self._last else 0.0
        self._last = now
        kick = animate and self._tier is not None and layout.tier != self._tier
        self._tier = layout.tier
        busy = False
        fade_k = None
        for key, box in layout.boxes.items():
            pc = self._pieces.get(key)
            if pc is None:
                pc = self._pieces[key] = _Piece(box)
            if box.show:
                tgt = (box.x, box.y, box.w, box.h)
            else:
                tgt = pc.target   # saindo: some no lugar onde estava
            if kick and pc.alpha > 0.05:
                for s, d, t in zip(pc.off, pc.drawn, tgt):
                    s.x, s.v = d - t, 0.0
            pc.target = tgt
            for s in pc.off:
                if s.x != 0.0 or s.v != 0.0:
                    if animate:
                        s.step(dt, *SLIDE)
                        if s.settled():
                            s.x = s.v = 0.0
                    else:
                        s.x = s.v = 0.0
            want = 1.0 if box.show else 0.0
            if pc.alpha != want:
                if animate:
                    if fade_k is None:
                        fade_k = 1.0 - math.exp(-dt * FADE_RATE)
                    pc.alpha += (want - pc.alpha) * fade_k
                    if abs(pc.alpha - want) < 0.01:
                        pc.alpha = want
                else:
                    pc.alpha = want
            pc.shown = box.show
            pc.drawn = tuple(t + s.x for t, s in zip(tgt, pc.off))
            busy = busy or pc.alpha != want or any(s.x != 0.0 for s in pc.off)
        self._busy = busy
        self._last_layout = layout if not busy else None

    def place(self, key: str) -> Placed:
        pc = self._pieces[key]
        x, y, w, h = pc.drawn
        return Placed(x, y, w, h, pc.alpha)

    def busy(self) -> bool:
        """Ainda há peça deslizando ou aparecendo/sumindo (a skin pede outro quadro)."""
        return self._busy

    @property
    def tier(self) -> str | None:
        return self._tier
