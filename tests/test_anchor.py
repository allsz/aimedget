"""Ancoragem de widgets: geometria do ímã, árvore de junção, gerenciador (arraste, grupo, onda) e desenho da rede."""

import math
import time

import pytest
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QMouseEvent, QPainter, QPainterPath
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core import anchor_geometry as geo
from app.core import anchor_manager as am
from app.core.anchor_geometry import GAP, Rect
from app.core.config_manager import config_manager
from app.ui_components.anchor_net import paint_lattice
from app.ui_components.floating_card import FloatingCard


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


# --- Geometria -----------------------------------------------------------------------------------------------------


def test_candidate_locks_only_when_touching_and_aligned():
    t = Rect.of(100, 100, 200, 120)
    d = Rect.of(t.r + GAP + 4, 103, 150, 120)          # à direita, 4 px longe e 3 px abaixo
    c = geo.candidate(d, t)
    assert c.lock and c.b == 1.0
    assert (c.sx, c.sy) == (-4, -3)
    assert c.ax == "x" and not c.d_first and c.ai == 0
    assert c.origin[0] == pytest.approx(t.r + GAP / 2)

    off = geo.candidate(Rect.of(t.r + GAP + 4, 140, 150, 120), t)   # encostado mas desalinhado
    assert not off.lock and off.sx == -4 and off.sy == 0
    assert 0.0 < off.b < 1.0

    far = geo.candidate(Rect.of(t.r + 600, 100, 150, 120), t)
    assert far.b == 0.0 and not far.lock and (far.sx, far.sy) == (0, 0)


def test_proximity_brightens_as_widgets_approach():
    t = Rect.of(0, 0, 100, 100)
    values = [geo.candidate(Rect.of(100 + gap, 0, 100, 100), t).b for gap in (250, 150, 80, 30)]
    assert values == sorted(values) and values[0] < values[-1] <= geo.PROXIMITY_MAX


def test_focus_seg_is_the_facing_edge():
    a = Rect.of(0, 0, 100, 100)
    assert geo.focus_seg(a, Rect.of(150, 20, 50, 50)) == (100, 20, 100, 70)    # à direita: borda direita
    assert geo.focus_seg(a, Rect.of(10, 130, 50, 50)) == (10, 100, 60, 100)    # embaixo: borda de baixo
    assert geo.focus_seg(a, Rect.of(150, 150, 20, 20)) == (100, 100, 100, 100)  # na diagonal: o canto


def test_layout_keeps_gap_and_alignment_when_a_member_grows():
    rects = {"music": Rect.of(0, 0, 260, 96), "weather": Rect.of(0, 106, 220, 130)}
    stack = geo.join_from_rects("music", "weather", "y", rects)          # weather embaixo, à esquerda
    assert (stack.ai, stack.gap) == (0, 10)
    rects["perf"] = Rect.of(270, (0 + 236) / 2 - 85, 170, 170)         # centrado no lado da pilha
    tree = geo.join_from_rects(stack, "perf", "x", rects)
    assert tree.ai == 2

    sizes = {"music": (260, 96), "weather": (300, 160), "perf": (170, 170)}   # weather cresceu
    pos = geo.layout(tree, sizes, "music", (0, 0))
    assert pos["weather"] == (0, 106)
    stack_r = 300                                                        # o contorno da pilha agora é o weather
    assert pos["perf"][0] == stack_r + 10
    stack_mid = (0 + 106 + 160) / 2
    assert pos["perf"][1] + 85 == pytest.approx(stack_mid)


def test_prune_and_json_round_trip():
    rects = {"a": Rect.of(0, 0, 100, 50), "b": Rect.of(110, 0, 80, 50), "c": Rect.of(0, 60, 100, 40)}
    tree = geo.join_from_rects(geo.join_from_rects("a", "b", "x", rects), "c", "y", rects)
    assert sorted(geo.members(tree)) == ["a", "b", "c"]
    back = geo.from_json(geo.to_json(tree))
    assert geo.to_json(back) == geo.to_json(tree)

    rest = geo.prune(tree, "b", rects)
    assert sorted(geo.members(rest)) == ["a", "c"]
    assert geo.layout(rest, {"a": (100, 50), "c": (100, 40)}, "a", (0, 0))["c"] == (0, 60)   # nada se mexe
    assert geo.prune("a", "a", rects) is None

    assert geo.from_json({"A": "a", "B": "a", "ax": "x", "ai": 0, "off": 0, "gap": 10}) is None   # repetido
    assert geo.from_json({"A": "a", "ax": "x"}) is None
    assert geo.from_json({"A": "a", "B": "b", "ax": "z", "ai": 0, "off": 0, "gap": 10}) is None


# --- Desenho -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("style", ["dots", "lines", "both"])
def test_paint_lattice_draws_only_where_visible(qapp, style):
    img = QImage(400, 400, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(0)
    p = QPainter(img)
    U = Rect.of(150, 150, 100, 100)
    lit = paint_lattice(p, U, U.grown(120), 18, style, lambda x, y: (1.0 if x > 250 else 0.0, 0.0, 0.0))
    none = paint_lattice(p, U, U.grown(120), 18, style, lambda x, y: (0.0, 0.0, 0.0))
    p.end()
    assert lit > 0 and none == 0
    assert img.pixelColor(380, 200).alpha() == 0 or style == "lines"   # longe da grade (entre linhas) nada


@pytest.mark.parametrize("style", ["dots", "lines", "both"])
def test_net_only_computes_the_lit_area_and_looks_the_same(qapp, style):
    """"Linhas" e "os dois" perdiam quadros: a rede inteira era calculada em Python a cada quadro, mesmo onde a luz
    não chega. Com a área acesa (`active`) o desenho é idêntico e só ela é calculada."""
    U = Rect.of(300, 200, 620, 262)
    B = U.grown(am.NET_MARGIN)
    focus = (U.r, U.t, U.r, U.b)
    rf = 18 * 7.0

    calls = {"n": 0}

    def alpha(x, y):
        calls["n"] += 1
        d = geo.dist_to_seg(x, y, focus)
        return (max(0.0, 1.0 - d / rf), 0.35, 0.0)

    active = Rect(U.r - rf, U.t - rf, U.r + rf, U.b + rf)
    images, counts = [], []
    for act in (None, active):
        img = QImage(int(B.w) + 20, int(B.h) + 20, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(0)
        p = QPainter(img)
        p.translate(-B.l + 10, -B.t + 10)
        calls["n"] = 0
        paint_lattice(p, U, B, 18, style, alpha, active=act)
        p.end()
        images.append(img)
        counts.append(calls["n"])
    assert images[0] == images[1]
    assert counts[1] < counts[0] / 2


def test_lattice_cells_are_square_and_phase_locked():
    from app.ui_components.anchor_net import lattice
    xs = lattice(100.0, 0.0, 400.0, 18.0)
    assert 100.0 in xs
    assert {round(b - a, 6) for a, b in zip(xs, xs[1:])} == {18.0}


# --- Gerenciador com janelas de verdade --------------------------------------------------------------------------


class _Card(FloatingCard):
    def __init__(self, key: str):
        self.ANCHOR_KEY = key
        super().__init__(scale=1.0)

    def paint_card_content(self, p, rect, now):
        pass


@pytest.fixture
def env(qapp, monkeypatch):
    store = {}
    monkeypatch.setattr(config_manager, "get_anchor", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(config_manager, "set_anchor", lambda k, v: store.__setitem__(k, v))
    state = {"anim": False}
    monkeypatch.setattr(am, "animations_enabled", lambda: state["anim"])
    monkeypatch.setattr(am, "_manager", None)
    # Uma tela grande e fixa: os testes daqui não dependem dos monitores (o EdgeFit tem os testes dele)
    big = Rect.of(0, 0, 4000, 3000)
    monkeypatch.setattr(am.AnchorManager, "_screen_areas", staticmethod(lambda: [(big, big)]))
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


def _drag(mgr, card, dx, dy):
    """Arrasta o cartão em (dx, dy) como o mouseMoveEvent faria (janela = posição atual + delta)."""
    start = card.pos()
    mgr.drag_to(card, QPoint(start.x() + dx, start.y() + dy))


def _rect(card):
    return am.card_rect(card)


def test_join_without_animations_is_instant_and_saved(env):
    a = env.make("weather", 200, 200)
    b = env.make("performance", 700, 260)
    env.mgr.set_anchored(a, True)
    ra, rb = _rect(a), _rect(b)
    # leva b para 4 px à direita do encaixe e 5 px abaixo do topo de a
    _drag(env.mgr, b, int(ra.r + GAP + 4 - rb.l), int(ra.t + 5 - rb.t))
    assert env.mgr._drag.best.lock
    rb = _rect(b)
    assert rb.l == pytest.approx(ra.r + GAP, abs=1) and rb.t == pytest.approx(ra.t, abs=1)   # ímã na hora
    env.mgr.drag_end(b)
    assert env.mgr.is_grouped(a) and env.mgr.is_grouped(b)
    assert not env.mgr.is_anchored(a)                     # o grupo novo nasce sem âncora
    assert env.mgr._boom is None                          # sem animações: sem onda
    assert len(env.store["groups"]) == 1
    QTest.qWait(30)
    assert env.mgr._overlay is None or not env.mgr._overlay.isVisible()


def test_group_moves_together_and_detach_keeps_positions(env):
    a = env.make("weather", 200, 200)
    b = env.make("performance", 700, 260)
    env.mgr.set_anchored(a, True)
    ra, rb = _rect(a), _rect(b)
    _drag(env.mgr, b, int(ra.r + GAP - rb.l), int(ra.t - rb.t))
    env.mgr.drag_end(b)
    before_a, before_b = _rect(a), _rect(b)

    _drag(env.mgr, a, 37, -21)                            # arrastar qualquer membro leva o grupo
    env.mgr.drag_end(a)
    assert _rect(a).l - before_a.l == pytest.approx(37, abs=1)
    assert _rect(b).l - before_b.l == pytest.approx(37, abs=1)
    assert _rect(b).t - before_b.t == pytest.approx(-21, abs=1)

    keep_a, keep_b = _rect(a), _rect(b)
    env.mgr.detach(b)
    assert not env.mgr.is_grouped(a) and not env.mgr.is_grouped(b)
    assert _rect(a) == keep_a and _rect(b) == keep_b
    assert env.store["groups"] == []


def test_resizing_a_member_keeps_the_stack_seamless(env):
    a = env.make("weather", 200, 200)
    b = env.make("performance", 200, 600)
    env.mgr.set_anchored(a, True)
    ra, rb = _rect(a), _rect(b)
    _drag(env.mgr, b, int(ra.l - rb.l), int(ra.b + GAP - rb.t))      # embaixo de a, alinhado à esquerda
    env.mgr.drag_end(b)
    assert env.mgr.is_grouped(b)
    a.set_scale(1.3)                                                  # a cresce: b desce junto, sem encostar
    ra, rb = _rect(a), _rect(b)
    assert rb.t - ra.b == pytest.approx(GAP, abs=1)
    assert rb.l == pytest.approx(ra.l, abs=1)


def test_member_returns_to_its_place_when_shown_again(env):
    a = env.make("weather", 200, 200)
    b = env.make("performance", 700, 260)
    env.mgr.set_anchored(a, True)
    ra, rb = _rect(a), _rect(b)
    _drag(env.mgr, b, int(ra.r + GAP - rb.l), int(ra.t - rb.t))
    env.mgr.drag_end(b)
    b.hide()
    b.move_card_to(50, 50)                                            # o controller pôs em outro lugar
    b.show()
    QApplication.processEvents()
    assert _rect(b).l == pytest.approx(_rect(a).r + GAP, abs=1)
    assert _rect(b).t == pytest.approx(_rect(a).t, abs=1)


def test_magnet_and_net_animate_then_end_clean(env):
    env.state["anim"] = True
    a = env.make("weather", 200, 200)
    b = env.make("performance", 700, 260)
    env.mgr.set_anchored(a, True)
    QTest.qWait(600)                                                  # o brilho de "Ancorar" assenta
    ra, rb = _rect(a), _rect(b)
    _drag(env.mgr, b, int(ra.r + GAP + 6 - rb.l), int(ra.t + 6 - rb.t))
    g = env.mgr.group_of("weather")
    first_gain = g.gain
    first_l = _rect(b).l
    assert ra.r + GAP + 1 < first_l <= ra.r + GAP + 6.5               # o ímã puxa aos poucos: não pula
    assert first_gain < 0.9                                           # a rede acende aos poucos
    QTest.qWait(400)
    assert _rect(b).l == pytest.approx(ra.r + GAP, abs=1)             # o ímã assentou
    assert g.gain == pytest.approx(1.0, abs=0.02)                     # travado: brilho (quase) cheio
    assert env.mgr._overlay is not None and env.mgr._overlay.isVisible()

    env.mgr.drag_end(b)
    assert env.mgr._boom is not None                                  # junção com onda
    origin = env.mgr._boom.origin
    assert origin[0] == pytest.approx(ra.r + GAP / 2, abs=1)          # sai do meio do encaixe
    env.mgr._boom.t0 -= am.BOOM_DUR * 0.6                             # adianta a onda
    QTest.qWait(int(am.BOOM_DUR * 0.4 * 1000) + 300)
    assert env.mgr._boom is None
    assert all(gr.gain == 0.0 for gr in env.mgr.groups())
    assert not env.mgr.is_busy()                                      # relógio parado: custo zero
    assert not env.mgr._overlay.isVisible()                           # a janela da rede some


def _layer(card):
    layer = getattr(card, "_anchor_glow_layer", None)
    return layer if layer is not None and am._alive(layer) else None


def test_anchor_mode_is_a_pulsing_glow_not_a_grid_flash(env, monkeypatch):
    from app.ui_components import anchor_net
    drawn = []
    real = anchor_net.paint_lattice
    monkeypatch.setattr(anchor_net, "paint_lattice", lambda *a, **k: drawn.append(1) or real(*a, **k))
    env.state["anim"] = True
    a = env.make("weather", 200, 200)
    g = env.mgr.group_of("weather")

    env.mgr.set_anchored(a, True)
    seen = [g.glow]
    for _ in range(12):
        QTest.qWait(40)
        seen.append(g.glow)
    assert seen == sorted(seen) and seen[0] < 0.2 and seen[-1] > 0.6           # acende aos poucos, sem salto
    QTest.qWait(500)
    layer = _layer(a)
    assert layer is not None and layer.level() > 0.3 and env.mgr.is_busy()     # o pulso mantém o relógio
    assert env.mgr._clock.interval() == am.PULSE_FRAME_MS                        # só o pulso: 30 fps
    levels = set()
    for _ in range(25):                                                          # pulsa (varia), não fica parado
        QTest.qWait(60)
        levels.add(round(layer.level(), 2))
    assert len(levels) > 5
    assert g.gain == 0.0 and not drawn                                           # nenhuma grade, nenhum círculo
    assert env.mgr._overlay is None or not env.mgr._overlay.isVisible()          # nada na janela de cima

    env.mgr.set_anchored(a, False)
    seen = [g.glow]
    for _ in range(30):
        QTest.qWait(40)
        seen.append(g.glow)
    assert seen == sorted(seen, reverse=True) and seen[-1] == 0.0               # apaga aos poucos
    assert not drawn and layer.level() == 0.0 and not layer.has_room
    assert not env.mgr.is_busy()                                                 # custo zero de novo


def test_glow_layer_always_reaches_zero_from_a_tiny_level(env):
    """A dedup de variações < 0.002 não pode engolir o apagar: um resto ínfimo ficaria aceso para sempre."""
    from app.ui_components.anchor_net import GlowLayer
    a = env.make("weather", 200, 200)
    layer = GlowLayer(a, lambda: am.card_shape(a))
    layer.set_level(0.0015, 1.0, None)
    assert layer.level() == pytest.approx(0.0015)
    layer.set_level(0.0, 1.0, None)
    assert layer.level() == 0.0


# --- O brilho segue o contorno do cartão (qualquer forma) ---

class _SquareCard(_Card):
    def anchor_card_radius(self) -> float:
        return 0.0


STAR_TIP = 6.0   # px que as pontas do quadrado girado passam da borda (como o skin Shinra)


class _StarCard(_Card):
    """Dois quadrados sobrepostos, um girado 45°: triângulos saindo do meio de cada lado do cartão."""

    def anchor_card_path(self):
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QPolygonF
        r = self.card_rect()
        c, half = r.center(), r.width() / 2.0 + STAR_TIP
        path = QPainterPath()
        path.addRect(r)
        path.addPolygon(QPolygonF([QPointF(c.x(), c.y() - half), QPointF(c.x() + half, c.y()),
                                   QPointF(c.x(), c.y() + half), QPointF(c.x() - half, c.y())]))
        path.closeSubpath()
        return path.simplified()


def _glow_image(card):
    from PySide6.QtGui import QImage
    from app.ui_components.anchor_net import GlowLayer
    layer = GlowLayer(card, lambda: am.card_shape(card))
    layer.set_level(1.0, 1.0, None)
    img = QImage(layer.size(), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(0)
    layer.render(img)
    return layer, img


def _lit(img, x, y) -> bool:
    return img.pixelColor(int(x), int(y)).alpha() > 8


def _square_card(qapp):
    """Cartão quadrado (largura = altura) para a estrela ficar simétrica."""
    c = _StarCard("weather")
    c._card_h = c._card_w
    c.set_scale(1.0)
    return c


def test_glow_hugs_square_corners(env):
    rounded, square = _Card("weather"), _SquareCard("timer")
    for c in (rounded, square):
        c.show()
    _, img_r = _glow_image(rounded)
    _, img_s = _glow_image(square)
    r = square.card_rect()
    corner = (r.right() + 2, r.top() - 2)               # logo fora da quina, na diagonal
    assert _lit(img_s, *corner)                         # cantos retos: o halo contorna a quina
    assert not _lit(img_r, *corner)                     # arredondado: a quina fica longe da curva
    mid = (r.center().x(), r.top() - 2)                 # no meio de um lado os dois brilham
    assert _lit(img_s, *mid) and _lit(img_r, *mid)


def test_glow_follows_a_star_shaped_card(env, qapp):
    star = _square_card(qapp)
    star.show()
    layer, img = _glow_image(star)
    r = star.card_rect()
    assert am.shape_overhang(star) == math.ceil(STAR_TIP)
    tip_y = r.top() - STAR_TIP
    assert _lit(img, r.center().x(), tip_y - 2)          # brilha além da ponta do triângulo
    assert not _lit(img, r.center().x(), r.top() - 2)    # dentro do triângulo: nunca pinta no cartão
    assert not _lit(img, r.center().x(), r.center().y())


def test_glow_never_touches_the_window_edge(env):
    from app.ui_components.anchor_net import GLOW_EDGE_GAP
    for c in (_Card("weather"), _SquareCard("timer")):
        c.show()
        _, img = _glow_image(c)
        gap = int(GLOW_EDGE_GAP) - 1
        for x in range(img.width()):
            for y in list(range(gap)) + list(range(img.height() - gap, img.height())):
                assert not _lit(img, x, y)
        for y in range(img.height()):
            for x in list(range(gap)) + list(range(img.width() - gap, img.width())):
                assert not _lit(img, x, y)


def test_card_without_shape_contract_gets_square_corners(env):
    """Sem `anchor_card_radius`, nada de raio adivinhado: cantos retos (erro visível)."""
    class _Bare:
        def card_rect(self):
            return QRectF(0, 0, 100, 60)

    assert am.card_radius(_Bare()) == 0.0
    assert am.card_shape(_Bare()).boundingRect() == QRectF(0, 0, 100, 60)


def test_every_widget_base_declares_its_corner_radius():
    from app.ui_components.floating_card import FloatingCard
    from app.widgets.music.skins.base_skin import BaseMusicSkin
    from app.widgets.timer.skins.base_skin import BaseTimerSkin
    for cls in (FloatingCard, BaseMusicSkin, BaseTimerSkin):
        assert hasattr(cls, "anchor_card_radius"), cls.__name__


def test_glow_lives_in_the_widget_window_and_follows_it(env):
    """Na janela do próprio widget: mesma camada (área de trabalho ou por cima) e mesmo quadro no arraste."""
    env.state["anim"] = True
    a = env.make("weather", 200, 200)
    env.mgr.set_anchored(a, True)
    QTest.qWait(600)
    layer = _layer(a)
    assert layer.window() is a and layer.geometry() == a.rect()
    for _ in range(6):
        QTest.qWait(30)
        _drag(env.mgr, a, 25, 10)
        assert layer.window() is a
    assert env.mgr.group_of("weather").glow > 0.95                               # continua aceso no arraste
    env.mgr.drag_end(a)


def test_glow_uses_the_app_accent_color(env, monkeypatch):
    from app.hub import theme as hub_theme
    monkeypatch.setattr(hub_theme, "resolve_theme", lambda *a, **k: type("T", (), {"accent": "#12ab34"})())
    a = env.make("weather", 200, 200)
    env.mgr._accent_cache = None
    env.mgr.set_anchored(a, True)
    assert _layer(a)._color.name() == "#12ab34"


def _join_right(env, a, b):
    ra, rb = _rect(a), _rect(b)
    _drag(env.mgr, b, int(ra.r + GAP + 3 - rb.l), int(ra.t + 2 - rb.t))
    env.mgr.drag_end(b)


def test_glow_fades_away_after_a_successful_join(env):
    env.state["anim"] = True
    a = env.make("weather", 200, 200)
    b = env.make("performance", 800, 260)
    env.mgr.set_anchored(b, True)                     # X (b) ancorado, arrastado até Y (a)
    QTest.qWait(1000)
    assert _layer(b).level() > 0.3
    _join_right(env, a, b)
    assert env.mgr.is_grouped(b) and not env.mgr.is_anchored(b)
    seen = []
    for _ in range(30):
        QTest.qWait(40)
        seen.append(env.mgr.group_of("performance").glow)
    assert seen == sorted(seen, reverse=True) and seen[0] > 0.0      # apaga aos poucos, não corta
    assert seen[-1] == 0.0 and _layer(b).level() == 0.0              # e não fica aceso depois da junção


def test_glow_is_gone_after_join_without_animations(env):
    a = env.make("weather", 200, 200)
    b = env.make("performance", 800, 260)
    env.mgr.set_anchored(b, True)
    _join_right(env, a, b)
    assert _layer(b).level() == 0.0


@pytest.mark.parametrize("target_pinned", [True, False])
def test_dragged_widget_adopts_the_target_layer(env, target_pinned):
    a = env.make("weather", 200, 200)                  # Y: o alvo
    b = env.make("performance", 800, 260)              # X: ancorado e arrastado
    for card in (a, b):                                # o controller aplica o pedido (como no app)
        card.desktop_mode_changed.connect(card.set_desktop_mode)
    a.set_desktop_mode(target_pinned)
    b.set_desktop_mode(not target_pinned)
    QTest.qWait(900)                                   # trocar de camada passa pela onda de pontos do cartão
    assert a.is_desktop_mode() is target_pinned and b.is_desktop_mode() is not target_pinned
    env.mgr.set_anchored(b, True)
    _join_right(env, a, b)
    QTest.qWait(900)
    assert b.is_desktop_mode() is target_pinned and a.is_desktop_mode() is target_pinned


def test_anchor_glow_without_animations_is_steady_and_instant(env):
    a = env.make("weather", 200, 200)
    g = env.mgr.group_of("weather")
    env.mgr.set_anchored(a, True)
    assert g.glow == 1.0 and _layer(a).level() > 0
    assert not env.mgr.is_busy()                                                 # sem pulso, sem relógio
    env.mgr.set_anchored(a, False)
    assert g.glow == 0.0 and _layer(a).level() == 0.0


def test_timer_window_makes_room_for_the_glow_without_moving_the_card(qapp):
    from app.widgets.timer.skins.windows_skin import WindowsTimerSkin
    t = WindowsTimerSkin()
    t.move_square_to(300, 300)
    before_origin, before_side, before_w = t.square_origin(), t.square_side(), t.width()
    t.anchor_glow_room(True)
    assert t.square_origin() == before_origin and t.square_side() == before_side
    assert t.width() >= before_side + 2 * (t.ANCHOR_GLOW_ROOM - t.ART_FREE_PAD)
    t.anchor_glow_room(False)
    assert t.width() == before_w and t.square_origin() == before_origin
    t.deleteLater()


def test_no_net_without_anchor(env):
    a = env.make("weather", 200, 200)
    b = env.make("performance", 700, 260)
    ra, rb = _rect(a), _rect(b)
    _drag(env.mgr, b, int(ra.r + GAP + 4 - rb.l), int(ra.t + 3 - rb.t))
    assert env.mgr._drag.best is None                                 # ninguém ancorado: arraste livre
    assert _rect(b).l == pytest.approx(ra.r + GAP + 4, abs=1)
    env.mgr.drag_end(b)
    assert not env.mgr.is_grouped(b)


def test_floating_card_drag_goes_through_the_manager(env):
    a = env.make("weather", 200, 200)
    b = env.make("performance", 700, 260)
    env.mgr.set_anchored(a, True)
    b._drag_offset = QPoint(40, 40)
    ra = _rect(a)
    local = am._local_card(b)
    target = QPoint(int(ra.r + GAP + 3 - local.x()) + 40, int(ra.t + 2 - local.y()) + 40)
    ev = QMouseEvent(QMouseEvent.Type.MouseMove, QPointF(10, 10), QPointF(target), Qt.MouseButton.NoButton,
                     Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    b.mouseMoveEvent(ev)
    assert _rect(b).l == pytest.approx(ra.r + GAP, abs=1)             # o ímã agiu no arraste real
    rel = QMouseEvent(QMouseEvent.Type.MouseButtonRelease, QPointF(10, 10), QPointF(target),
                      Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    b.mouseReleaseEvent(rel)
    assert env.mgr.is_grouped(b)


def test_saved_groups_are_loaded_and_bad_entries_ignored(qapp, monkeypatch):
    tree = geo.join_from_rects("music", "weather", "y",
                               {"music": Rect.of(0, 0, 260, 96), "weather": Rect.of(0, 106, 220, 130)})
    store = {"groups": [geo.to_json(tree), {"A": "x"}, geo.to_json(geo.Join("timer", "nope", "x", 0, 0, 10))],
             "sizes": {"music": [260, 96]}}
    monkeypatch.setattr(config_manager, "get_anchor", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(config_manager, "set_anchor", lambda k, v: store.__setitem__(k, v))
    mgr = am.AnchorManager()
    assert sorted(mgr.group_of("music").keys()) == ["music", "weather"]
    assert mgr.group_of("timer").keys() == ["timer"]
    assert mgr._sizes["music"] == (260.0, 96.0)


def test_saved_group_with_a_hole_is_split_on_load(qapp, monkeypatch):
    """O estado que o bug deixou salvo: Clima+Desempenho presos ao Armazenamento por um vão de 262 px (onde a
    Bateria estava). Ao carregar, o par continua um grupo e o Armazenamento fica solto; o conserto é gravado."""
    saved = {"A": {"A": "weather", "B": "performance", "ax": "x", "ai": 0, "off": 0.0, "gap": 5.25},
             "B": "storage", "ax": "x", "ai": 0, "off": 0.0, "gap": 262.25}
    store = {"groups": [saved]}
    monkeypatch.setattr(config_manager, "get_anchor", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(config_manager, "set_anchor", lambda k, v: store.__setitem__(k, v))
    mgr = am.AnchorManager()
    assert sorted(mgr.group_of("weather").keys()) == ["performance", "weather"]
    assert mgr.group_of("storage").keys() == ["storage"]
    assert store["groups"] == [saved["A"]]


def test_cut_loose_keeps_real_joins_at_the_largest_align_gap():
    tree = geo.Join(geo.Join("a", "b", "x", 0, 0.0, 32.0), "c", "y", 0, 0.0, 32.0)
    assert geo.cut_loose(tree) == [tree]


def test_style_settings_fall_back_to_defaults(monkeypatch):
    store = {"net_style": "squiggles", "boom": "ring"}
    monkeypatch.setattr(config_manager, "get_anchor", lambda k, d=None: store.get(k, d))
    assert am.net_style() == am.DEFAULT_NET_STYLE
    assert am.boom_style() == "ring"


# --- Camada do grupo e movimento em lote -------------------------------------------------------------------------


def _pinnable(env, key, x, y, pinned=False):
    card = env.make(key, x, y)
    card.desktop_mode_changed.connect(card.set_desktop_mode)     # o controller aplica o pedido (como no app)
    card.set_desktop_mode(pinned)
    return card


def test_pinning_one_member_pins_the_whole_group(env):
    a = _pinnable(env, "weather", 200, 200)
    b = _pinnable(env, "performance", 800, 260)
    env.mgr.set_anchored(b, True)
    _join_right(env, a, b)
    a.set_desktop_mode(True)                                     # "Fixar na área de trabalho" num membro
    QTest.qWait(900)
    assert a.is_desktop_mode() and b.is_desktop_mode()
    b.set_desktop_mode(False)                                    # e soltar pelo outro membro solta os dois
    QTest.qWait(900)
    assert not a.is_desktop_mode() and not b.is_desktop_mode()


def test_net_window_lives_in_the_group_layer(env):
    from app.core import desktop_layer
    a = _pinnable(env, "weather", 200, 200, pinned=True)
    b = _pinnable(env, "performance", 800, 260, pinned=True)
    QTest.qWait(900)
    env.mgr.set_anchored(a, True)
    ra, rb = _rect(a), _rect(b)
    _drag(env.mgr, b, int(ra.r + 60 - rb.l), int(ra.t - rb.t))   # perto: a rede aparece
    ov = env.mgr._overlay
    assert ov.isVisible() and ov.is_desktop()                    # grupo na área de trabalho: rede também
    if desktop_layer.IS_WINDOWS:
        ex = desktop_layer._user32.GetWindowLongW(int(ov.winId()), desktop_layer.GWL_EXSTYLE)
        assert not ex & desktop_layer.WS_EX_TOPMOST              # não fica por cima dos apps
    env.mgr.drag_end(b)

    a.set_desktop_mode(False)                                    # o alvo (e o grupo dele) vai para cima
    QTest.qWait(900)
    _drag(env.mgr, b, int(ra.r + 60 - _rect(b).l), 0)
    assert not env.mgr._overlay.is_desktop()
    env.mgr.drag_end(b)


@pytest.mark.native
def test_group_windows_move_in_one_batch(env, monkeypatch):
    from app.core import desktop_layer
    if not desktop_layer.IS_WINDOWS:
        pytest.skip("lote de janelas só no Windows")
    calls = []
    real = desktop_layer.defer_move
    monkeypatch.setattr(desktop_layer, "defer_move", lambda moves: calls.append(len(moves)) or real(moves))
    a = env.make("weather", 200, 200)
    b = env.make("performance", 800, 260)
    env.mgr.set_anchored(a, True)
    _join_right(env, b, a)
    before_a, before_b = _rect(a), _rect(b)
    calls.clear()
    _drag(env.mgr, a, 40, 25)
    assert calls and calls[-1] == 2                              # os dois na mesma chamada
    assert _rect(a).l - before_a.l == pytest.approx(40, abs=1)
    assert _rect(b).l - before_b.l == pytest.approx(40, abs=1)
    assert _rect(b).t - before_b.t == pytest.approx(25, abs=1)
    env.mgr.drag_end(a)


def test_batch_failure_falls_back_to_moving_one_by_one(env, monkeypatch):
    from app.core import desktop_layer
    monkeypatch.setattr(desktop_layer, "defer_move", lambda moves: False)
    a = env.make("weather", 200, 200)
    b = env.make("performance", 800, 260)
    env.mgr.set_anchored(a, True)
    _join_right(env, b, a)
    before_b = _rect(b)
    _drag(env.mgr, a, -30, 15)
    assert _rect(b).l - before_b.l == pytest.approx(-30, abs=1)
    assert _rect(b).t - before_b.t == pytest.approx(15, abs=1)
    env.mgr.drag_end(a)


# --- Alinhador (HUD): só o mais próximo, desliza, uma camada só ----------------------------------------------------


def test_align_without_group_takes_only_the_nearest_widget(env):
    a = env.make("weather", 200, 200)
    near = env.make("performance", 620, 240)
    far = env.make("music", 1400, 700)
    far_before = _rect(far)
    env.mgr.align_widgets(a, axis="y", align=0, gap=10.0)
    assert sorted(env.mgr.group_of("weather").keys()) == ["performance", "weather"]
    assert len(env.mgr.group_of("music").keys()) == 1                  # o de longe não foi puxado
    assert (_rect(far).l, _rect(far).t) == (far_before.l, far_before.t)
    ra, rn = _rect(a), _rect(near)
    assert abs(rn.l - ra.l) < 1.0 and abs(rn.t - ra.b - 10.0) < 1.0


def test_align_swings_around_the_clicked_widget_then_ends_clean(env):
    """ "Giro em torno do clicado" (mockups/widget-stack-edge-aware.html): o clicado fica, o vizinho gira até o lugar."""
    env.state["anim"] = True
    a = env.make("weather", 200, 200)
    b = env.make("performance", 700, 260)
    start, ra = _rect(b), _rect(a)
    env.mgr.align_widgets(a, axis="y", align=0, gap=10.0)
    goal = (ra.l, ra.b + 10.0)
    assert env.mgr._arranging()                                          # não pulou para o lugar
    pts = []
    for _ in range(90):
        QTest.qWait(16)
        pts.append((_rect(b).l, _rect(b).t))
        if not env.mgr._arranging():
            break
    assert len(set(round(x) for x, _y in pts)) > 4                      # passou por várias posições
    r0 = math.hypot(start.l - ra.l, start.t - ra.t)
    r1 = math.hypot(goal[0] - ra.l, goal[1] - ra.t)
    radii = [math.hypot(x - ra.l, y - ra.t) for x, y in pts]
    # gira em volta do clicado: a distância até ele só encurta até o ponto mais próximo; a mola 380/30 passa poucos px
    # de r1 e volta. A volta não tem limite por quadro (num quadro atrasado ela anda vários px), só não passa de r1.
    nearest = radii.index(min(radii))
    assert all(r2 <= r1_ + 1.0 for r1_, r2 in zip([r0] + radii, radii[:nearest + 1]))
    assert max(radii[nearest:]) <= r1 + 2.0
    assert min(radii) >= r1 - 0.06 * (r0 - r1) - 2.0
    # e é um arco, não uma reta do começo ao fim
    (x0, y0), (x1, y1) = (start.l, start.t), goal
    seg = math.hypot(x1 - x0, y1 - y0)
    off_line = max(abs((x1 - x0) * (y0 - y) - (x0 - x) * (y1 - y0)) / seg for x, y in pts)
    assert off_line > 20.0
    assert not env.mgr._arranging()
    assert (_rect(a).l, _rect(a).t) == (ra.l, ra.t)                      # o clicado não se mexeu
    assert abs(_rect(b).l - goal[0]) < 1.0 and abs(_rect(b).t - goal[1]) < 1.0
    assert env.store.get("groups")                                      # salvo ao terminar


def test_align_without_animations_is_instant(env):
    a = env.make("weather", 200, 200)
    b = env.make("performance", 700, 260)
    env.mgr.align_widgets(a, axis="x", align=0, gap=10.0)
    assert not env.mgr._arranging()
    assert abs(_rect(b).l - _rect(a).r - 10.0) < 1.0 and abs(_rect(b).t - _rect(a).t) < 1.0


def test_aligned_group_shares_the_reference_layer(env):
    a = _pinnable(env, "weather", 200, 200, pinned=True)
    b = _pinnable(env, "performance", 700, 260, pinned=False)
    QTest.qWait(900)
    env.mgr.align_widgets(a, axis="y", align=0)
    QTest.qWait(900)
    assert a.is_desktop_mode() and b.is_desktop_mode()


def test_group_with_a_member_that_cannot_pin_stays_on_top(env):
    a = _pinnable(env, "weather", 200, 200, pinned=True)
    music = env.make("music", 700, 260)
    music.desktop_mode_target = None          # um widget sem "Fixar na área de trabalho" (salvaguarda do anchor)
    QTest.qWait(900)
    env.mgr.align_widgets(a, axis="y", align=0)
    QTest.qWait(900)
    assert not a.is_desktop_mode()            # uma camada só: o grupo inteiro fica por cima


@pytest.mark.native
def test_picking_a_quadrant_in_the_hub_takes_the_widget_out_of_its_group(env, monkeypatch):
    """Bateria ancorada a Clima+Desempenho, posição escolhida no Hub: ela vai sozinha e SAI do grupo. Arrastá-la
    depois não leva os outros; os outros continuam juntos, onde estavam."""
    from types import SimpleNamespace
    from unittest import mock
    from app.hub.service_bridge import HubServiceBridge

    a = env.make("weather", 200, 200)
    b = env.make("performance", 700, 260)
    c = env.make("battery", 1200, 300)
    env.mgr.set_anchored(b, True)
    _join_right(env, a, b)
    env.mgr.set_anchored(c, True)
    _join_right(env, b, c)
    assert env.mgr.group_of("battery") is env.mgr.group_of("weather")
    keep_a, keep_b = _rect(a), _rect(b)

    monkeypatch.setattr(config_manager, "set_battery", lambda *a, **k: None)
    fake = SimpleNamespace(
        battery_controller=SimpleNamespace(skin=c, settle=lambda: None,
                                           remember_position_changed=mock.Mock()),
        _calc_coords=lambda *a: (60, 700),
        _leave_anchor_group=HubServiceBridge._leave_anchor_group,
    )
    HubServiceBridge.move_battery_to_screen_position(fake, "bl")
    QTest.qWait(700)                                             # o deslize até o quadrante termina

    assert not env.mgr.is_grouped(c)
    assert env.mgr.is_grouped(a) and env.mgr.group_of("weather") is env.mgr.group_of("performance")
    assert _rect(a) == keep_a and _rect(b) == keep_b             # os que ficaram não se mexeram
    assert _rect(c).l == pytest.approx(60, abs=2) and _rect(c).t == pytest.approx(700, abs=2)

    _drag(env.mgr, c, 40, -30)                                   # arrastar a bateria: só ela anda
    env.mgr.drag_end(c)
    assert _rect(a) == keep_a and _rect(b) == keep_b
    _drag(env.mgr, a, 25, 15)                                    # e o par continua um grupo
    env.mgr.drag_end(a)
    assert _rect(b).l - keep_b.l == pytest.approx(25, abs=1)
    assert ["battery" not in str(g) for g in env.store["groups"]] == [True] * len(env.store["groups"])


def _row_of_three(env, mid="battery"):
    a = env.make("weather", 200, 200)
    b = env.make(mid, 700, 260)
    c = env.make("storage", 1200, 300)
    env.mgr.set_anchored(a, True)
    _join_right(env, a, b)
    env.mgr.set_anchored(b, True)
    _join_right(env, b, c)
    assert env.mgr.group_of("weather") is env.mgr.group_of("storage")
    return a, b, c


@pytest.mark.native
def test_leaving_from_the_middle_closes_the_gap_without_animations(env):
    """Clima | Bateria | Armazenamento, a Bateria sai: os dois que ficam se juntam (sem vão preso no grupo) e a
    Bateria consegue encaixar de volta."""
    a, b, c = _row_of_three(env)
    keep_a, keep_b, keep_c = _rect(a), _rect(b), _rect(c)
    env.mgr.detach(b)
    assert env.mgr._slide is None                                   # sem animações: na hora
    assert not env.mgr.is_grouped(b) and env.mgr.group_of("weather") is env.mgr.group_of("storage")
    assert _rect(b) == keep_b                                       # quem saiu não é empurrado
    ra, rc = _rect(a), _rect(c)
    assert rc.l == pytest.approx(ra.r + GAP, abs=1) and rc.t == pytest.approx(ra.t, abs=1)
    assert ra == keep_a or rc == keep_c                             # um lado (o da borda mais perto) fica parado
    assert len(env.store["groups"]) == 1

    _drag(env.mgr, b, 0, 400)                                       # a Bateria vai para longe
    env.mgr.drag_end(b)
    env.mgr.set_anchored(c, True)
    _join_right(env, c, b)                                          # e volta, na ponta do par
    assert env.mgr.group_of("battery") is env.mgr.group_of("weather")


def test_leaving_from_the_middle_slides_the_rest_together_then_ends_clean(env):
    a, b, c = _row_of_three(env)
    env.state["anim"] = True
    env.mgr.detach(b)
    assert env.mgr._slide is not None                               # anima, não pula
    widths, t0 = [], time.perf_counter()
    while env.mgr._slide is not None and time.perf_counter() - t0 < 3.0:
        QTest.qWait(8)
        ra, rc = _rect(a), _rect(c)
        widths.append(max(ra.r, rc.r) - min(ra.l, rc.l))
    assert env.mgr._slide is None                                   # termina limpo
    assert len(widths) > 3
    assert all(w2 <= w1 + 0.5 for w1, w2 in zip(widths, widths[1:]))   # o contorno só encolhe (sem dente)
    ra, rc = _rect(a), _rect(c)
    assert rc.l == pytest.approx(ra.r + GAP, abs=1)
    assert len(env.store["groups"]) == 1


@pytest.mark.native
def test_leaving_from_the_end_moves_nobody(env):
    a, c, b = _row_of_three(env, mid="performance")                 # Clima | Desempenho | Armazenamento
    keep_a, keep_c = _rect(a), _rect(c)
    env.state["anim"] = True
    env.mgr.detach(b)
    QTest.qWait(50)
    assert env.mgr.group_of("weather") is env.mgr.group_of("performance")
    assert _rect(a) == keep_a and _rect(c) == keep_c


def test_picking_a_quadrant_for_a_widget_that_is_not_grouped_is_harmless(env):
    from app.hub.service_bridge import HubServiceBridge
    a = env.make("weather", 200, 200)
    HubServiceBridge._leave_anchor_group(a)
    assert not env.mgr.is_grouped(a)
