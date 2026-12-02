"""
EdgeFit: o widget (ou o grupo) nunca vai para onde não há tela.

Protótipos: mockups/widget-offscreen-pullback.html (widget solto) e mockups/widget-stack-edge-aware.html (grupo:
"Inverter lado e virar o eixo", "Giro em torno do clicado").
"""

import math

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core import anchor_manager as am
from app.core import edge_fit as ef
from app.core.anchor_geometry import Rect
from app.core.config_manager import config_manager
from app.ui_components.floating_card import FloatingCard

TASK = 48
MON1 = Rect.of(0, 0, 1920, 1080)
MON2 = Rect.of(1920, 0, 1920, 1080)            # o seu: dois lado a lado, nada à direita do 2º


def _avail(m: Rect) -> Rect:
    return Rect.of(m.l, m.t, m.w, m.h - TASK)


SIZES = {"music": (400, 250), "timer": (300, 170), "weather": (260, 300)}
ORDER = ["music", "timer", "weather"]


def _stack(x, y, axis="y", order=ORDER, sizes=SIZES, gap=10):
    pos, c = {}, (y if axis == "y" else x)
    for k in order:
        pos[k] = (x, c) if axis == "y" else (c, y)
        c += (sizes[k][1] if axis == "y" else sizes[k][0]) + gap
    return pos


def _rects(pos, sizes=SIZES):
    return [Rect.of(*pos[k], *sizes[k]) for k in pos]


# --- Geometria pura ------------------------------------------------------------------------------------------------


def test_covered_uses_the_union_of_screens_and_sees_the_holes():
    side = [MON1, MON2]
    assert ef.covered(Rect.of(1800, 100, 300, 200), side)              # atravessa a costura: os dois cobrem
    assert not ef.covered(Rect.of(3700, 100, 300, 200), side)          # passa da borda direita: vazio
    offset = [MON1, Rect.of(1920, 380, 1920, 1080)]                    # o 2º mais baixo: buraco acima dele
    assert not ef.covered(Rect.of(1800, 100, 300, 200), offset)
    assert ef.covered(Rect.of(1800, 400, 300, 200), offset)


def test_inside_is_one_area_whole():
    assert ef.inside(Rect.of(10, 10, 300, 200), _avail(MON1))
    assert not ef.inside(Rect.of(1800, 100, 300, 200), _avail(MON1))      # na divisa: não está inteiro em nenhum
    assert not ef.inside(Rect.of(1800, 100, 300, 200), _avail(MON2))


def test_grow_adds_what_the_art_sticks_out():
    r = ef.grow(Rect.of(100, 100, 200, 100), (31, 25, 26, 26))
    assert (r.l, r.t, r.r, r.b) == (69, 75, 326, 226)
    assert ef.grow(r, None) == r


def test_brake_follows_then_slows_and_never_passes_the_limit():
    lim, z = 1000.0, ef.BRAKE_PX
    assert ef.brake(800.0, lim) == 800.0                                   # longe do limite: segue o ponteiro
    assert ef.brake(lim - z, lim) == pytest.approx(lim - z)                # entra no freio sem degrau
    seq = [ef.brake(lim - z + d, lim) for d in range(0, 2000, 5)]
    assert all(b >= a for a, b in zip(seq, seq[1:]))                       # sempre anda para o mesmo lado
    assert all(v <= lim for v in seq)                                      # nunca passa
    assert seq[-1] == lim                                                  # e encosta exatamente no limite
    eps = 0.01                                                             # mesma inclinação dos dois lados
    assert (ef.brake(lim - z + eps, lim) - ef.brake(lim - z, lim)) / eps == pytest.approx(1.0, abs=1e-3)


def test_brake_slows_down_inside_the_zone():
    lim = 500.0
    step_out = ef.brake(lim - 100, lim) - ef.brake(lim - 110, lim)        # fora do freio: 10 px andam 10
    step_in = ef.brake(lim + 30, lim) - ef.brake(lim + 20, lim)           # dentro: andam bem menos
    assert step_out == pytest.approx(10.0)
    assert 0 < step_in < 3.0                                               # ~e^(−80/60)·10 ≈ 2.4


def test_solve_judges_the_edge_by_the_stickers_too():
    pos = _stack(MON2.r - 400, 100)                                        # o cartão encosta na borda; a arte passa
    ov ={"music": (31, 25, 26, 26), "timer": (0, 0, 0, 0), "weather": (0, 0, 0, 0)}
    plain, _ = ef.solve(mode="drop", ref="music", order=ORDER, sizes=SIZES, start=pos, areas=[_avail(MON2)],
                        axis="y", ai=0, gap=10, tree=ef.chain_tree(ORDER, "y", 0, 10))
    assert plain.pos["music"] == pos["music"]                              # o cartão cabe: sem figurinhas, fica
    art, _ = ef.solve(mode="drop", ref="music", order=ORDER, sizes=SIZES, start=pos, areas=[_avail(MON2)],
                      axis="y", ai=0, gap=10, tree=ef.chain_tree(ORDER, "y", 0, 10), overhang=ov)
    right = art.pos["music"][0] + SIZES["music"][0] + 26                   # o último pixel da figurinha
    assert right == pytest.approx(_avail(MON2).r - ef.EDGE_MARGIN, abs=0.5)
    assert all(ef.covered(ef.grow(Rect.of(*art.pos[k], *SIZES[k]), ov[k]), [_avail(MON2)]) for k in ORDER)


def test_align_that_fits_is_exactly_the_old_behaviour():
    area = [_avail(MON1)]
    start = _stack(300, 100)
    pick, _ = ef.solve(mode="align", ref="music", order=ORDER, sizes=SIZES, start=start, areas=area,
                       axis="x", ai=0, gap=10)
    assert (pick.axis, pick.order, pick.anchor) == ("x", "first", "hold")
    assert pick.pos["music"] == start["music"]
    assert pick.pos["timer"][0] == 300 + 400 + 10                     # cresce para a direita, como sempre


def test_side_by_side_at_the_void_edge_flips_and_keeps_the_clicked_widget():
    area = [_avail(MON2)]
    start = _stack(MON2.r - 430, 70)
    pick, cands = ef.solve(mode="align", ref="music", order=ORDER, sizes=SIZES, start=start, areas=area,
                           axis="x", ai=0, gap=10)
    plain = next(c for c in cands if (c.axis, c.order, c.anchor) == ("x", "first", "hold"))
    assert not plain.ok                                                # como hoje: iria para o vazio
    assert (pick.axis, pick.order, pick.anchor) == ("x", "last", "hold")
    assert pick.pos["music"] == start["music"]                          # o clicado não se mexe
    assert all(pick.pos[k][0] < start["music"][0] for k in ("timer", "weather"))   # os outros vão para a esquerda
    assert ef.all_covered(_rects(pick.pos), area)


def test_stack_centered_near_the_bottom_grows_up():
    area = [_avail(MON1)]
    start = _stack(480, area[0].b - 330, axis="x")
    pick, _ = ef.solve(mode="align", ref="music", order=ORDER, sizes=SIZES, start=start, areas=area,
                       axis="y", ai=2, gap=10)
    assert (pick.axis, pick.order, pick.anchor) == ("y", "last", "hold")
    assert all(pick.pos[k][1] < start["music"][1] for k in ("timer", "weather"))
    assert ef.all_covered(_rects(pick.pos), area)


def test_requested_axis_only_changes_when_nothing_fits_on_it():
    tall = {k: (300, 420) for k in ORDER}                              # 3 × 420 + folgas > 1032: não cabe em pé
    area = [_avail(MON1)]
    start = _stack(400, 80, axis="x", sizes=tall)
    pick, _ = ef.solve(mode="align", ref="music", order=ORDER, sizes=tall, start=start, areas=area,
                       axis="y", ai=0, gap=10)
    assert pick.axis == "x" and not pick.forced
    assert ef.all_covered(_rects(pick.pos, tall), area)


def test_dropping_a_stack_in_the_corner_turns_it_sideways():
    """Os números do protótipo (lado a lado espelhado 1312, espelhar em pé 1540); só empurrar custa 1820 com a folga."""
    area = [_avail(MON2)]
    start = _stack(3380, 652)
    tree = ef.chain_tree(ORDER, "y", 0, 10)
    pick, cands = ef.solve(mode="drop", ref="music", order=ORDER, sizes=SIZES, start=start, areas=area,
                           axis="y", ai=0, gap=10, tree=tree)
    assert (pick.axis, pick.order, pick.anchor) == ("x", "last", "hold")
    assert round(pick.cost) == 1312
    by = {(c.axis, c.order, c.anchor): round(c.cost) for c in cands if c.ok}
    assert by[("y", "last", "hold")] == 1540 and by[("y", "rigid", "shift")] == 1820


def test_turning_the_axis_has_a_price(monkeypatch):
    monkeypatch.setattr(ef, "AXIS_COST", 10_000.0)
    pick, _ = ef.solve(mode="drop", ref="music", order=ORDER, sizes=SIZES, start=_stack(3380, 652),
                       areas=[_avail(MON2)], axis="y", ai=0, gap=10, tree=ef.chain_tree(ORDER, "y", 0, 10))
    assert (pick.axis, pick.order, pick.anchor) == ("y", "last", "hold")


def test_a_grid_is_only_pushed_never_rebuilt():
    area = [_avail(MON2)]
    start = _stack(3380, 652)
    pick, cands = ef.solve(mode="drop", ref="music", order=ORDER, sizes=SIZES, start=start, areas=area,
                           axis="y", ai=0, gap=10, tree="grid", chain_ok=False)
    assert {c.order for c in cands} == {"rigid"}
    assert pick.order == "rigid" and pick.anchor == "shift" and pick.tree == "grid"
    dx = {round(pick.pos[k][0] - start[k][0]) for k in ORDER}
    dy = {round(pick.pos[k][1] - start[k][1]) for k in ORDER}
    assert len(dx) == 1 and len(dy) == 1                               # mesmo arranjo, só empurrado
    assert ef.all_covered(_rects(pick.pos), area)


def test_a_group_bigger_than_the_screen_is_best_effort():
    huge = {k: (900, 900) for k in ORDER}
    pick, _ = ef.solve(mode="align", ref="music", order=ORDER, sizes=huge, start=_stack(100, 50, sizes=huge),
                       areas=[_avail(MON1)], axis="x", ai=0, gap=10)
    assert pick.forced and pick.axis == "x"


def test_pushed_back_group_keeps_4px_from_both_corner_edges():
    area = _avail(MON2)
    start = _stack(3380, 652)
    pick, _ = ef.solve(mode="drop", ref="music", order=ORDER, sizes=SIZES, start=start, areas=[area],
                       axis="y", ai=0, gap=10, tree="grid", chain_ok=False)
    box = am.geo.union(_rects(pick.pos))
    assert box.b == pytest.approx(area.b - ef.EDGE_MARGIN)            # 4 px acima da barra de tarefas
    assert box.r <= area.r - ef.EDGE_MARGIN


def test_pushed_back_group_keeps_its_own_gap_from_the_edge():
    area = _avail(MON2)
    pick, _ = ef.solve(mode="drop", ref="music", order=ORDER, sizes=SIZES, start=_stack(3380, 652, gap=16),
                       areas=[area], axis="y", ai=0, gap=16, tree="grid", chain_ok=False,
                       margin=ef.edge_margin(16))
    assert am.geo.union(_rects(pick.pos)).b == pytest.approx(area.b - 16)


def test_edge_margin_is_the_gap_with_a_floor():
    assert ef.edge_margin(16) == 16 and ef.edge_margin(0) == ef.EDGE_MARGIN and ef.edge_margin(None) == ef.EDGE_MARGIN


def test_a_group_that_already_fits_is_judged_by_the_real_edge():
    area = _avail(MON1)
    start = _stack(area.r - 401, 100)                                 # 1 px da borda: foi o usuário que pôs
    pick, _ = ef.solve(mode="drop", ref="music", order=ORDER, sizes=SIZES, start=start, areas=[area],
                       axis="y", ai=0, gap=10, tree=ef.chain_tree(ORDER, "y", 0, 10))
    assert (pick.order, pick.anchor) == ("rigid", "hold") and pick.pos == start


def test_inset_never_turns_inside_out():
    assert ef.inset(Rect.of(0, 0, 6, 100)) == Rect.of(3, 4, 0, 92)    # estreita: vira linha no meio, só nesse eixo


def test_chain_of_reads_one_axis_queues_only():
    assert ef.chain_of(ef.chain_tree(ORDER, "x", 2, 14)) == ("x", 2, 14.0)
    grid = am.geo.Join(ef.chain_tree(["music", "timer"], "x", 0, 10), "weather", "y", 0, 0.0, 10.0)
    assert ef.chain_of(grid) is None
    assert ef.chain_of("music") is None


def test_pivot_point_turns_around_the_clicked_widget():
    pivot, start, goal = (0.0, 0.0), (500.0, 60.0), (0.0, 272.0)
    assert ef.pivot_point(start, pivot, goal, pivot, 0.0) == pytest.approx(start)
    assert ef.pivot_point(start, pivot, goal, pivot, 1.0) == pytest.approx(goal)
    r0, r1 = math.hypot(*start), math.hypot(*goal)
    mid = ef.pivot_point(start, pivot, goal, pivot, 0.5)
    assert math.hypot(*mid) == pytest.approx((r0 + r1) / 2)            # o raio anda junto com o ângulo
    assert mid[0] > (start[0] + goal[0]) / 2                           # por fora da reta: é um arco


# --- Gerenciador com janelas de verdade e dois monitores falsos ----------------------------------------------------


class _Card(FloatingCard):
    def __init__(self, key: str):
        self.ANCHOR_KEY = key
        super().__init__(scale=1.0)

    def paint_card_content(self, p, rect, now):
        pass


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def env(qapp, monkeypatch):
    store = {}
    monkeypatch.setattr(config_manager, "get_anchor", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(config_manager, "set_anchor", lambda k, v: store.__setitem__(k, v))
    state = {"anim": False}
    monkeypatch.setattr(am, "animations_enabled", lambda: state["anim"])
    monkeypatch.setattr(am, "_manager", None)
    monkeypatch.setattr(am.AnchorManager, "_screen_areas",
                        staticmethod(lambda: [(MON1, _avail(MON1)), (MON2, _avail(MON2))]))
    cards = []

    def make(key, x, y):
        c = _Card(key)
        c.move_card_to(x, y)
        c.show()
        QApplication.processEvents()
        cards.append(c)
        return c

    class Env:
        pass

    e = Env()
    e.store, e.state, e.make = store, state, make
    e.mgr = am.anchor_manager()
    yield e
    for c in cards:
        c.hide()
        c.deleteLater()
    if am._manager is not None and am._manager._overlay is not None:
        am._manager._overlay.hide()
        am._manager._overlay.deleteLater()
    QApplication.processEvents()


def _rect(card):
    return am.card_rect(card)


def _drop(mgr, card, dx, dy):
    start = card.pos()
    mgr.drag_to(card, QPoint(start.x() + dx, start.y() + dy))
    mgr.drag_end(card)


def _column(env, x, y):
    """Três cartões (300×262) empilhados com folga 10, o de cima é o clicado."""
    a = env.make("weather", x, y)
    b = env.make("performance", x, y + 272)
    c = env.make("storage", x, y + 544)
    g = am.Group(ef.chain_tree(["weather", "performance", "storage"], "y", 0, 10.0))
    for k in g.keys():
        env.mgr._groups[k] = g
    env.mgr._reflow(g, "weather")
    return a, b, c


def _inside(cards, area):
    return ef.all_covered([_rect(c) for c in cards], [area])


def test_side_by_side_at_the_void_edge_without_animations(env):
    a, b, c = _column(env, MON2.r - 330, 80)
    before = _rect(a)
    env.mgr.align_widgets(a, axis="x", align=0, gap=10.0)
    assert (_rect(a).l, _rect(a).t) == (before.l, before.t)            # o clicado fica
    assert _rect(b).r <= _rect(a).l and _rect(c).r <= _rect(a).l       # os outros foram para a esquerda
    assert abs(_rect(b).t - _rect(a).t) < 1 and abs(_rect(c).t - _rect(a).t) < 1
    assert _inside([a, b, c], _avail(MON2))


def test_side_by_side_at_the_void_edge_swings_then_ends_clean(env):
    a, b, c = _column(env, MON2.r - 330, 80)
    env.state["anim"] = True
    before = _rect(a)
    env.mgr.align_widgets(a, axis="x", align=0, gap=10.0)
    assert env.mgr._arranging()                                         # não pulou
    seen = set()
    for _ in range(120):
        QTest.qWait(16)
        seen.add((round(_rect(b).l), round(_rect(b).t)))
        assert (_rect(a).l, _rect(a).t) == (before.l, before.t)        # o clicado fica parado o tempo todo
        if not env.mgr._arranging():
            break
    assert len(seen) > 4
    assert not env.mgr._arranging()
    assert _inside([a, b, c], _avail(MON2))
    assert env.store.get("groups")


def test_side_by_side_pushed_in_keeps_the_requested_gap_from_the_edge(env, monkeypatch):
    monkeypatch.setattr(ef, "MIRROR_COST", 1e9)                         # sem espelhar: só empurrar resolve
    a, b, c = _column(env, MON2.r - 330, 80)
    env.mgr.align_widgets(a, axis="x", align=0, gap=20.0)
    assert _rect(c).r == pytest.approx(_avail(MON2).r - 20, abs=1)     # 20 entre eles, 20 até a borda


def test_side_by_side_at_the_seam_stays_on_its_monitor(env):
    """Sem overflow entre monitores: na borda do 1º (com o 2º ao lado) a fila também vira para a esquerda."""
    a, b, c = _column(env, MON1.r - 330, 80)
    env.mgr.align_widgets(a, axis="x", align=0, gap=10.0)
    assert _inside([a, b, c], _avail(MON1))


def test_dropping_a_lone_widget_in_the_void_slides_it_back(env):
    env.state["anim"] = True
    a = env.make("weather", 3000, 200)
    _drop(env.mgr, a, 900, 0)                                           # todo para fora, à direita do 2º
    assert not ef.covered(_rect(a), [_avail(MON2)])                     # ainda não pulou
    xs = []
    for _ in range(80):
        QTest.qWait(16)
        xs.append(_rect(a).l)
        if env.mgr._slide is None:
            break
    assert len(set(round(x) for x in xs)) > 3
    assert all(x2 <= x1 + 3.0 for x1, x2 in zip(xs, xs[1:]))           # só volta (SLIDE passa poucos px)
    assert env.mgr._slide is None
    assert _rect(a).r == pytest.approx(_avail(MON2).r - 10, abs=1)    # volta com a folga padrão (10)


@pytest.mark.parametrize("slider, edge", [(24, 24), (0, ef.EDGE_MARGIN)])
def test_a_lone_widget_comes_back_with_the_slider_gap_from_both_corner_edges(env, slider, edge):
    env.store["align_prefs"] = {"gap": slider}                          # a última folga escolhida no alinhador
    a = env.make("weather", 3000, 600)
    _drop(env.mgr, a, 1000, 700)                                        # passou da direita e da barra
    area = _avail(MON2)
    assert _rect(a).r == pytest.approx(area.r - edge, abs=1)            # folga 0 ainda deixa os 4 px
    assert _rect(a).b == pytest.approx(area.b - edge, abs=1)


def test_a_lone_widget_left_peeking_comes_back_whole(env):
    """Sem o "Espiar": mesmo com 80 px na tela, o widget sozinho volta inteiro, como o grupo."""
    a = env.make("weather", 3000, 200)
    _drop(env.mgr, a, MON2.r - 80 - 3000, 0)
    area = _avail(MON2)
    assert _rect(a).r == pytest.approx(area.r - 10, abs=1)              # folga padrão (10) da borda
    assert ef.inside(_rect(a), area)


@pytest.mark.parametrize("on_left, mon", [(0.3, MON2), (0.7, MON1)])
def test_a_lone_widget_on_the_seam_goes_to_the_monitor_with_most_of_it(env, on_left, mon):
    """Não para na divisa (como o grupo): vai inteiro para o monitor que tem mais dele."""
    a = env.make("weather", 1000, 200)
    w = _rect(a).w
    _drop(env.mgr, a, (MON1.r - w * on_left) - 1000, 0)
    assert ef.inside(_rect(a), _avail(mon))
    if mon is MON2:
        assert _rect(a).l == pytest.approx(MON2.l + 10, abs=1)
    else:
        assert _rect(a).r == pytest.approx(MON1.r - 10, abs=1)


def test_a_lone_widget_that_fits_is_judged_by_the_real_edge(env):
    a = env.make("weather", MON2.r - 302, 200)                          # 2 px da borda: cabe, não mexe
    before = _rect(a)
    _drop(env.mgr, a, 0, 0)
    assert (_rect(a).l, _rect(a).t) == (before.l, before.t)


def test_a_lone_widget_with_stickers_keeps_the_last_pixel_off_the_edge(env, monkeypatch):
    ov = (31.0, 25.0, 26.0, 26.0)
    monkeypatch.setattr(am, "visual_overhang", lambda w: ov)
    env.store["align_prefs"] = {"gap": 4}
    a = env.make("weather", 3000, 200)
    _drop(env.mgr, a, (MON2.r - _rect(a).w) - 3000, 0)                  # o cartão encosta; as figurinhas passam
    assert _rect(a).r + ov[2] == pytest.approx(_avail(MON2).r - 4, abs=1)
    _drop(env.mgr, a, 0, (_avail(MON2).b - _rect(a).b) - 5)             # encostado na barra de tarefas
    assert _rect(a).b + ov[3] == pytest.approx(_avail(MON2).b - 4, abs=1)


def test_keep_on_screen_after_a_change_that_is_not_a_drag(env, monkeypatch):
    a = env.make("weather", MON2.r - 310, 200)                          # cabe, a 10 px da borda
    env.mgr.keep_on_screen(a)
    assert _rect(a).l == pytest.approx(MON2.r - 310, abs=1)
    monkeypatch.setattr(am, "visual_overhang", lambda w: (0.0, 0.0, 40.0, 0.0))   # tema novo: figurinha passa
    env.mgr.keep_on_screen(a)
    assert _rect(a).r + 40 == pytest.approx(_avail(MON2).r - 10, abs=1)


def test_keep_on_screen_animated_wakes_clock_and_slides_back(env):
    a = env.make("weather", MON1.r - 180, 200)                          # atravessando a divisa MON1/MON2
    env.state["anim"] = True
    env.mgr.keep_on_screen(a)
    assert env.mgr._slide is not None
    assert env.mgr._clock.isActive()                                    # o relógio acordou sozinho (não travou)
    for _ in range(120):
        QTest.qWait(16)
        if env.mgr._slide is None:
            break
    assert env.mgr._slide is None
    assert ef.inside(_rect(a), _avail(MON1))
    assert _rect(a).r == pytest.approx(_avail(MON1).r - 10, abs=1)


def test_keep_on_screen_pins_to_preferred_area_even_when_more_than_half_crosses_seam(env):
    a = env.make("weather", MON1.r - 210, 200)                          # 210 px no MON1
    env.mgr.keep_on_screen(a, area=_avail(MON1), target_size=(500.0, 262.0))   # 290 px cairiam no MON2
    assert _rect(a).l + 500.0 == pytest.approx(_avail(MON1).r - 10, abs=1)     # voltou para MON1, não pulou pro MON2


def test_max_card_size_leaves_room_for_the_stickers(env, monkeypatch):
    monkeypatch.setattr(am, "visual_overhang", lambda w: (31.0, 25.0, 26.0, 26.0))
    env.store["align_prefs"] = {"gap": 4}
    a = env.make("weather", 2200, 200)
    w, h = env.mgr.max_card_size(a)
    assert w == pytest.approx(MON2.w - 8 - 57)
    assert h == pytest.approx(MON2.h - TASK - 8 - 51)


def test_dropping_a_lone_widget_without_animations_is_instant(env):
    a = env.make("weather", 3000, 200)
    _drop(env.mgr, a, 900, 0)
    assert env.mgr._slide is None
    assert ef.covered(_rect(a), [_avail(MON2)])


def test_dropping_a_stack_in_the_corner_reorganizes_it_on_screen(env):
    a, b, c = _column(env, 2600, 60)
    env.mgr.set_anchored(a, False)
    _drop(env.mgr, a, (MON2.r - 360) - 2600, 700 - 60)                 # o de cima perto do canto: a pilha sobra
    assert _inside([a, b, c], _avail(MON2))
    assert len(env.mgr.group_of("weather").keys()) == 3                # continua um grupo
    ra = _rect(a)
    assert (ra.l, ra.t) == pytest.approx((MON2.r - 360, 700), abs=1)  # o arrastado fica onde foi solto
