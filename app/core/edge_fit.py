"""
EdgeFit - o widget (ou o grupo) nunca vai para onde não há tela.

Protótipos e valores escolhidos:
- `mockups/widget-offscreen-pullback.html`: widget SOZINHO solto fora da tela volta para dentro com a mola SLIDE.
  A regra "Espiar" (ficava com PEEK_MIN px numa tela) foi trocada pela do grupo: o widget sozinho também fica
  inteiro num monitor só, o que tem mais dele, nunca na divisa de dois.
- `mockups/widget-edge-stop-resize.html`: o canto que redimensiona para na borda com o "Freio antes da borda"
  (`brake`): nos últimos BRAKE_PX o canto anda cada vez menos e para exatamente no limite.
- Tudo é medido pela EXTENSÃO VISUAL (cartão + pixels opacos das figurinhas do tema, `overhang`), não pelo cartão:
  a folga da borda conta a partir do último pixel visível.
- `mockups/widget-stack-edge-aware.html`: GRUPO. Regra "Inverter lado e virar o eixo", custos padrão, movimento
  "Giro em torno do clicado" (`pivot_point`, mola PIVOT_SPRING).

Regras do grupo
- Área útil: a da tela debaixo do widget clicado (ou arrastado), sem a barra de tarefas. Sem overflow entre monitores:
  o grupo fica num monitor só, e o vazio (onde não há monitor) é sempre parede.
- Pedido do menu ("lado a lado", "empilhado"): se cabe como pedido, faz exatamente isso. Senão, entre os candidatos
  que cabem, o de menor custo: espelhar a fila (o clicado vai para a outra ponta e fica parado), empurrar o grupo
  para dentro, ou os dois. Virar o eixo só entra se NADA couber no eixo pedido (o usuário escolheu o eixo).
- Soltar um grupo: se já cabe, fica. Senão, o de menor custo entre empurrar o mesmo arranjo, refazer a fila
  (espelhada ou não) e virar o eixo. Só uma fila num eixo só pode ser refeita; uma grade só é empurrada.
- Folga: tudo o que o EdgeFit MOVE para dentro termina, de cada borda que encostaria (num canto, das duas), à
  mesma distância que há ENTRE os widgets do grupo (a folga do slider do alinhador; widget sozinho: a última
  escolhida), nunca menos que EDGE_MARGIN (folga 0 = colados entre si, mas não colados na borda). O que já cabe
  como o usuário pôs (ou pediu) é julgado pela borda de verdade e não se mexe.
- Custo = soma dos deslocamentos (o clicado pesa REF_WEIGHT×) + AXIS_COST para virar o eixo + MIRROR_COST para
  espelhar. Nada cabe (grupo maior que a tela): o pedido, empurrado para o canto da área (melhor esforço).

Lógica pura (sem Qt), para ser testável sem monitores de verdade.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from app.core import anchor_geometry as geo
from app.core.anchor_geometry import Rect

BRAKE_PX = 60.0              # px: o canto que redimensiona começa a frear a esta distância do limite
REF_WEIGHT = 3.0             # o clicado se mexer surpreende mais que os vizinhos se mexerem
AXIS_COST = 120.0            # px equivalentes: virar o eixo da fila
MIRROR_COST = 40.0           # px equivalentes: o clicado ir para a outra ponta da fila
PIVOT_SPRING = (380.0, 30.0)   # "Giro em torno do clicado" (massa 1, 4 subpassos)
EDGE_MARGIN = 4.0            # px: o mínimo de folga da borda para quem o EdgeFit traz de volta (ver edge_margin)
_EPS = 0.5                   # px: sobra de arredondamento que não conta como "fora"

Pos = Tuple[float, float]
Overhang = Tuple[float, float, float, float]   # px que a arte passa do cartão: (esquerda, cima, direita, baixo)
NO_OVERHANG: Overhang = (0.0, 0.0, 0.0, 0.0)


def grow(r: Rect, ov: Optional[Overhang]) -> Rect:
    """O cartão `r` com o que a arte dele passa da borda (a extensão visual)."""
    if not ov:
        return r
    return Rect(r.l - ov[0], r.t - ov[1], r.r + ov[2], r.b + ov[3])


def brake(want: float, limit: float, zone: float = BRAKE_PX) -> float:
    """
    "Freio antes da borda": até `limit - zone` o valor segue o pedido; dali em diante anda cada vez menos e encosta em
    `limit` sem nunca passar (a mesma inclinação na entrada do freio, sem degrau). A menos de meio px, vale o limite.
    """
    if want <= limit - zone:
        return want
    v = limit - zone * math.exp(-(want - (limit - zone)) / zone)
    return limit if limit - v < 0.5 else v


# --- Cobertura -----------------------------------------------------------------------------------------------------


def covered(r: Rect, areas: Sequence[Rect]) -> bool:
    """O retângulo inteiro está dentro da UNIÃO das áreas? (monitores desalinhados deixam buracos no contorno)"""
    if r.w <= 0 or r.h <= 0:
        return True
    xs, ys = {r.l, r.r}, {r.t, r.b}
    for a in areas:
        if a.r > r.l and a.l < r.r:
            xs.update((geo.clamp(a.l, r.l, r.r), geo.clamp(a.r, r.l, r.r)))
        if a.b > r.t and a.t < r.b:
            ys.update((geo.clamp(a.t, r.t, r.b), geo.clamp(a.b, r.t, r.b)))
    xs, ys = sorted(xs), sorted(ys)
    for x0, x1 in zip(xs, xs[1:]):
        if x1 - x0 <= _EPS:
            continue
        cx = (x0 + x1) / 2
        for y0, y1 in zip(ys, ys[1:]):
            if y1 - y0 <= _EPS:
                continue
            cy = (y0 + y1) / 2
            if not any(a.l <= cx <= a.r and a.t <= cy <= a.b for a in areas):
                return False
    return True


def all_covered(rects: Iterable[Rect], areas: Sequence[Rect]) -> bool:
    return all(covered(r, areas) for r in rects)


def inside(r: Rect, area: Rect) -> bool:
    """`r` inteiro dentro de `area` (sobra de arredondamento não conta)."""
    return r.l >= area.l - _EPS and r.t >= area.t - _EPS and r.r <= area.r + _EPS and r.b <= area.b + _EPS


def nearest_area(box: Rect, areas: Sequence[Rect]) -> Optional[Rect]:
    """A área com mais do `box` dentro; sem nenhuma, a mais perto do centro dele."""
    best, most = None, 0.0
    for a in areas:
        w = min(box.r, a.r) - max(box.l, a.l)
        h = min(box.b, a.b) - max(box.t, a.t)
        if w > 0 and h > 0 and w * h > most:
            best, most = a, w * h
    if best is not None:
        return best
    cx, cy = (box.l + box.r) / 2, (box.t + box.b) / 2

    def dist(a: Rect) -> float:
        return math.hypot(max(a.l - cx, 0.0, cx - a.r), max(a.t - cy, 0.0, cy - a.b))

    return min(areas, key=dist) if areas else None


def edge_margin(gap: Optional[float]) -> float:
    """Folga da borda para quem volta: a mesma folga entre os widgets do grupo, nunca menos que EDGE_MARGIN."""
    return max(EDGE_MARGIN, float(gap or 0.0))


def inset(area: Rect, margin: float = EDGE_MARGIN) -> Rect:
    """A área sem `margin` px de cada lado (nunca menor que nada: área estreita demais vira uma linha no meio)."""
    mx, my = min(margin, area.w / 2), min(margin, area.h / 2)
    return Rect(area.l + mx, area.t + my, area.r - mx, area.b - my)


def clamp_shift(box: Rect, area: Rect) -> Pos:
    """Menor deslocamento que põe `box` dentro de `area`; maior que ela num eixo: encosta no começo."""
    dx = max(0.0, area.l - box.l) - max(0.0, box.r - area.r) if box.w <= area.w else area.l - box.l
    dy = max(0.0, area.t - box.t) - max(0.0, box.b - area.b) if box.h <= area.h else area.t - box.t
    return dx, dy


def fit_shift(rects: Sequence[Rect], areas: Sequence[Rect]) -> Tuple[float, float, bool]:
    """Menor deslocamento do conjunto que deixa todos cobertos. (dx, dy, coube?); não cabendo, o melhor esforço."""
    if not rects:
        return 0.0, 0.0, True
    if not areas:
        return 0.0, 0.0, False
    box = geo.union(rects)
    best = None
    for dx, dy in [(0.0, 0.0)] + [clamp_shift(box, a) for a in areas]:
        if all_covered((r.moved(dx, dy) for r in rects), areas):
            n = math.hypot(dx, dy)
            if best is None or n < best[2]:
                best = (dx, dy, n)
    if best is not None:
        return best[0], best[1], True
    dx, dy = clamp_shift(box, nearest_area(box, areas))
    return dx, dy, False


# --- Fila (pilha num eixo só) --------------------------------------------------------------------------------------


def chain_tree(order: Sequence[str], axis: str, ai: int, gap: float) -> geo.Tree:
    """A fila `order` no eixo `axis`, cada um encostado no anterior, todos com o mesmo alinhamento e folga."""
    tree: geo.Tree = order[0]
    for k in order[1:]:
        tree = geo.Join(tree, k, axis, int(ai), 0.0, float(gap))
    return tree


def chain_of(tree: geo.Tree) -> Optional[Tuple[str, int, float]]:
    """(eixo, alinhamento, folga) se `tree` é uma fila num eixo só; None para uma grade (ou widget sozinho)."""
    joins, node = [], tree
    while isinstance(node, geo.Join):
        if not isinstance(node.B, str):
            return None
        joins.append(node)
        node = node.A
    if not joins or any(j.ax != joins[0].ax for j in joins):
        return None
    ai = joins[-1].ai
    return joins[0].ax, (ai if ai in (0, 1, 2) else 0), float(joins[0].gap)


# --- Candidatos ----------------------------------------------------------------------------------------------------


@dataclass
class Candidate:
    axis: str                 # 'x' lado a lado, 'y' empilhado
    order: str                # 'first' clicado na frente, 'last' clicado no fim (espelhado), 'rigid' mesmo arranjo
    anchor: str               # 'hold' o clicado fica parado, 'shift' o grupo todo é empurrado para dentro
    tree: geo.Tree
    pos: Dict[str, Pos]       # canto de cada membro presente
    ok: bool = False
    disp: float = 0.0
    cost: float = 0.0
    allowed: bool = True
    forced: bool = False      # nada cabia: melhor esforço


def solve(*, mode: str, ref: str, order: Sequence[str], sizes: Dict[str, Tuple[float, float]],
          start: Dict[str, Pos], areas: Sequence[Rect], axis: str, ai: int, gap: float,
          tree: Optional[geo.Tree] = None, absent: Iterable[str] = (),
          chain_ok: bool = True, margin: float = EDGE_MARGIN,
          overhang: Optional[Dict[str, Overhang]] = None) -> Tuple[Optional[Candidate], List[Candidate]]:
    """
    Escolhe onde o grupo fica.
    - mode 'align': `axis` é o eixo PEDIDO (menu); `order` é a fila com o clicado (`ref`).
    - mode 'drop': `axis` é o eixo da fila atual; `tree` é o arranjo atual ("rigid"); `chain_ok` diz se dá para
      refazer a fila (grade: só empurrar).
    `start`: canto de cada membro presente e visível agora (`ref` incluído). `absent`: membros sem lugar (escondidos).
    `margin`: folga da borda para as correções (`edge_margin` da folga do grupo).
    `overhang`: o que a arte de cada membro passa do cartão; a borda é julgada pela extensão visual.
    """
    if ref not in start or not areas:
        return None, []
    absent = set(absent)
    ovs = overhang or {}

    def box(k: str, p: Pos) -> Rect:
        return grow(Rect.of(*p, *sizes[k]), ovs.get(k))

    inner = [inset(a, margin) for a in areas]     # correções terminam a `margin` px das bordas
    present = [k for k in order if k in start]
    others = [k for k in order if k != ref]
    other_axis = "y" if axis == "x" else "x"
    specs = []
    if mode == "drop" and tree is not None:
        specs += [("rigid", axis, "hold"), ("rigid", axis, "shift")]
    if mode == "align" or chain_ok:
        for ax in (axis, other_axis):
            for o in ("first", "last"):
                for an in ("hold", "shift"):
                    specs.append((o, ax, an))

    def is_default(c) -> bool:
        if mode == "align":
            return c[1] == axis and c[0] == "first" and c[2] == "hold"
        return c[0] == "rigid" and c[2] == "hold"

    cands: List[Candidate] = []
    for o, ax, an in specs:
        bounds = areas if is_default((o, ax, an)) else inner
        if o == "rigid":
            t, pos = tree, {k: start[k] for k in present}
        else:
            t = chain_tree([ref, *others] if o == "first" else [*others, ref], ax, ai, gap)
            lay = geo.layout(t, sizes, ref, start[ref], absent)
            pos = {k: lay[k] for k in present}
        fits = True
        if an == "shift":
            dx, dy, fits = fit_shift([box(k, pos[k]) for k in present], bounds)
            pos = {k: (x + dx, y + dy) for k, (x, y) in pos.items()}
        ok = fits and all_covered((box(k, pos[k]) for k in present), bounds)
        disp = cost = 0.0
        for k in present:
            d = math.hypot(pos[k][0] - start[k][0], pos[k][1] - start[k][1])
            disp += d
            cost += d * (REF_WEIGHT if k == ref else 1.0)
        cost += (AXIS_COST if ax != axis else 0.0) + (MIRROR_COST if o == "last" else 0.0)
        cands.append(Candidate(ax, o, an, t, pos, ok, disp, cost))

    for c in cands:
        c.allowed = c.axis == axis if mode == "align" else True
    pool = [c for c in cands if c.allowed and c.ok]
    if mode == "align" and not pool:          # o eixo pedido não cabe de jeito nenhum: libera o outro
        for c in cands:
            c.allowed = True
        pool = [c for c in cands if c.ok]
    pick = next((c for c in pool if is_default((c.order, c.axis, c.anchor))), None)
    if pick is None and pool:
        pick = min(pool, key=lambda c: c.cost)
    if pick is None:
        pick = next((c for c in cands if c.axis == axis and c.anchor == "shift" and c.order in ("first", "rigid")),
                    None)
        if pick is not None:
            pick.forced = True
    return pick, cands


# --- Movimento: "Giro em torno do clicado" --------------------------------------------------------------------------


def pivot_point(start: Pos, pivot0: Pos, goal: Pos, pivot1: Pos, e: float) -> Pos:
    """
    Onde um vizinho está no progresso `e` (0 → 1, com a mola pode passar um pouco de 1): o vetor do clicado até ele
    gira e muda de tamanho (polar), enquanto o próprio clicado anda de `pivot0` a `pivot1`. Perto demais do clicado
    para ter ângulo, anda em linha reta.
    """
    px, py = pivot0[0] + (pivot1[0] - pivot0[0]) * e, pivot0[1] + (pivot1[1] - pivot0[1]) * e
    v0 = (start[0] - pivot0[0], start[1] - pivot0[1])
    v1 = (goal[0] - pivot1[0], goal[1] - pivot1[1])
    r0, r1 = math.hypot(*v0), math.hypot(*v1)
    if r0 < 1.0 or r1 < 1.0:
        return start[0] + (goal[0] - start[0]) * e, start[1] + (goal[1] - start[1]) * e
    a0, a1 = math.atan2(v0[1], v0[0]), math.atan2(v1[1], v1[0])
    da = ((a1 - a0 + 3.0 * math.pi) % (2.0 * math.pi)) - math.pi
    ang, r = a0 + da * e, r0 + (r1 - r0) * e
    return px + r * math.cos(ang), py + r * math.sin(ang)
