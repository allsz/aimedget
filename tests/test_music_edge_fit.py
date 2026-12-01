"""
Music "beauty safe" na borda: o canto para (com o freio) onde a figurinha mais de fora fica à folga da borda, um
tamanho lembrado grande demais para o monitor é mostrado menor sem ser regravado, e a extensão visual que o EdgeFit
usa bate com os pixels que a skin realmente pinta.

Protótipo: mockups/widget-edge-stop-resize.html (estilo 01, "Freio antes da borda").
"""

import json
import os
import tempfile

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core import anchor_manager as am
from app.core import edge_fit as ef
from app.core.anchor_geometry import GAP, Rect
from app.core.config_manager import config_manager
from app.widgets.music.skins import base_skin as bs
from app.widgets.music.skins import stack_theme
from app.widgets.music.skins.capa_empilhada_skin import CapaEmpilhadaSkin

# O monitor vertical do usuário (1080×1920, barra de 48 px) ao lado de um principal 2560×1440
PRIMARY = Rect.of(0, 0, 2560, 1440)
VERTICAL = Rect.of(2560, -195, 1080, 1920)
TASK = 48
MARGIN = ef.edge_margin(GAP)          # sem folga escolhida no alinhador: a padrão

# Figurinhas sólidas que passam da borda da esquerda, da direita, de cima e de baixo
THEME = {"stickers": [
    {"image": "s.png", "anchor": "left", "x": -10, "y": 0, "width": 40},
    {"image": "s.png", "anchor": "right", "x": 8, "y": 0, "width": 40},
    {"image": "s.png", "anchor": "top", "x": 0, "y": -12, "width": 36},
    {"image": "s.png", "anchor": "bottom", "x": 30, "y": 10, "width": 36},
]}


def _avail(m: Rect) -> Rect:
    return Rect(m.l, m.t, m.r, m.b - TASK)


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def env(qapp, monkeypatch):
    tmp = tempfile.TemporaryDirectory()
    old = (config_manager.config_dir, config_manager.config_path, config_manager._data)
    config_manager.config_dir = tmp.name
    config_manager.config_path = os.path.join(tmp.name, "settings.json")
    config_manager._data = config_manager._default_config()
    stack_theme.loader.reset()
    folder = os.path.join(stack_theme.loader.themes_dir(), "edge")
    os.makedirs(folder, exist_ok=True)
    img = QImage(16, 16, QImage.Format.Format_ARGB32)
    img.fill(QColor("#ff00ff"))
    img.save(os.path.join(folder, "s.png"))
    with open(os.path.join(folder, "theme.json"), "w", encoding="utf-8") as f:
        json.dump(THEME, f)
    stack_theme.loader.set_active("edge")

    # O conftest guarda o formato do Music numa memória da sessão inteira: estes testes usam uma só deles
    shapes = {}
    monkeypatch.setattr(config_manager, "get_music_card_shape", lambda key="card_shape": shapes.get(key))
    monkeypatch.setattr(config_manager, "set_music_card_shape",
                        lambda shape, key="card_shape": shapes.__setitem__(key, shape))
    monkeypatch.setattr(config_manager, "get_music_group_side", lambda: shapes.get("group_side"))
    monkeypatch.setattr(config_manager, "set_music_group_side", lambda side: shapes.__setitem__("group_side", side))

    state = {"anim": False}
    monkeypatch.setattr(am, "animations_enabled", lambda: state["anim"])
    monkeypatch.setattr(bs, "animations_enabled", lambda: state["anim"])
    monkeypatch.setattr(am, "_manager", None)
    monkeypatch.setattr(am.AnchorManager, "_screen_areas",
                        staticmethod(lambda: [(PRIMARY, _avail(PRIMARY)), (VERTICAL, _avail(VERTICAL))]))
    skins = []

    def make(x, y, shape=None, scale=0.45):
        if shape is not None:
            config_manager.set_music_card_shape(shape, "card_shape_stacked")
        s = CapaEmpilhadaSkin(scale=scale)
        s.timer.stop()
        s.move_card_to(x, y)
        s.show()
        QApplication.processEvents()
        skins.append(s)
        return s

    class Env:
        pass

    e = Env()
    e.state, e.make = state, make
    yield e
    for s in skins:
        s.hide()
        s.deleteLater()
    if am._manager is not None and am._manager._overlay is not None:
        am._manager._overlay.hide()
        am._manager._overlay.deleteLater()
    QApplication.processEvents()
    config_manager.config_dir, config_manager.config_path, config_manager._data = old
    stack_theme.loader.reset()
    tmp.cleanup()


def _vis(skin) -> Rect:
    return am.visual_rect(skin)


def _ink_box(img: QImage):
    """Caixa dos pixels pintados (alfa > 8) da janela inteira."""
    img = img.convertToFormat(QImage.Format.Format_ARGB32)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    data = bytes(img.constBits())
    xs, ys = [], []
    for y in range(h):
        row = data[y * bpl: y * bpl + 4 * w]
        alpha = row[3::4]
        hits = [i for i, a in enumerate(alpha) if a > 8]
        if hits:
            xs += (hits[0], hits[-1] + 1)
            ys.append(y)
    return min(xs), min(ys), max(xs), max(ys) + 1


# --- A extensão visual é o que se vê ---------------------------------------------------------------------------------


def test_visual_overhang_matches_the_rendered_pixels(env):
    skin = env.make(2700, 300)
    ov = am.visual_overhang(skin)
    assert min(ov) > 0                                              # o tema passa da borda dos quatro lados
    card = skin.card_rect()
    l, t, r, b = _ink_box(skin.grab().toImage())
    assert l > 0 and t > 0 and r < skin.width() and b < skin.height()   # a janela não corta a arte
    rendered = (card.left() - l, card.top() - t, r - card.right(), b - card.bottom())
    for got, want in zip(rendered, ov):
        assert got == pytest.approx(want, abs=2.0)


def test_big_text_scale_never_cuts_the_sticker_with_the_window_itself(env):
    """Texto grande (1,0): a figurinha da esquerda passa ~80 px do cartão, mais do que o antigo limite de 48 + 16 px
    de tela. A janela cresce junto com a escala e a tinta nunca encosta na borda dela."""
    folder = os.path.join(stack_theme.loader.themes_dir(), "wide")
    os.makedirs(folder, exist_ok=True)
    QImage(os.path.join(stack_theme.loader.themes_dir(), "edge", "s.png")).save(os.path.join(folder, "s.png"))
    with open(os.path.join(folder, "theme.json"), "w", encoding="utf-8") as f:
        json.dump({"stickers": [{"image": "s.png", "anchor": "left", "x": -10, "y": 0, "width": 60}]}, f)
    stack_theme.loader.set_active("wide")
    skin = env.make(2700, 300, scale=1.0)
    ov = am.visual_overhang(skin)
    assert ov[0] > 64                                                # além do antigo teto da janela
    card = skin.card_rect()
    l, t, r, b = _ink_box(skin.grab().toImage())
    assert l > 0 and t > 0 and r < skin.width() and b < skin.height()   # nada encosta na borda da janela
    assert card.left() - l == pytest.approx(ov[0], abs=2.0)         # a figurinha aparece inteira


# --- O canto para na borda (freio) -----------------------------------------------------------------------------------


def _mouse(skin, kind, local: QPointF, buttons):
    glob = QPointF(skin.mapToGlobal(local.toPoint()))
    return QMouseEvent(kind, local, glob, Qt.MouseButton.LeftButton, buttons, Qt.KeyboardModifier.NoModifier)


def test_corner_drag_brakes_and_stops_with_the_sticker_off_the_edge(env):
    skin = env.make(2846, 320, shape=(1124.4, 550.7))
    area = _avail(VERTICAL)
    grip = skin.card_rect().bottomRight() - QPointF(8, 8)
    assert skin.is_in_resize_grip(grip)
    assert skin.handle_resize_press(_mouse(skin, QEvent.Type.MouseButtonPress, grip, Qt.MouseButton.LeftButton))
    rights, step = [], 0
    for dx in range(0, 900, 15):                                     # muito além da borda direita
        local = grip + QPointF(dx, 20)
        skin.handle_resize_move(_mouse(skin, QEvent.Type.MouseMove, local, Qt.MouseButton.LeftButton))
        rights.append(_vis(skin).r)
        step += 1
    skin.handle_resize_release(_mouse(skin, QEvent.Type.MouseButtonRelease, grip, Qt.MouseButton.NoButton))
    assert max(rights) <= area.r - MARGIN + 1.0                      # nem no meio do arraste a figurinha passou
    assert all(b >= a - 0.5 for a, b in zip(rights, rights[1:]))     # o canto só anda para fora
    assert rights[-1] == pytest.approx(area.r - MARGIN, abs=1.5)     # e encosta na folga
    gaps = [b - a for a, b in zip(rights, rights[1:])]
    assert gaps[-1] < gaps[0]                                        # freou perto do limite
    w, _h = config_manager.get_music_card_shape("card_shape_stacked")
    assert w == pytest.approx(skin.card_shape()[0], abs=0.2)         # grava o que se vê


def test_corner_drag_far_from_the_edge_follows_the_pointer(env):
    skin = env.make(2600, 300, shape=(600.0, 400.0))
    grip = skin.card_rect().bottomRight() - QPointF(8, 8)
    w0 = skin.card_rect().width()
    skin.handle_resize_press(_mouse(skin, QEvent.Type.MouseButtonPress, grip, Qt.MouseButton.LeftButton))
    skin.handle_resize_move(_mouse(skin, QEvent.Type.MouseMove, grip + QPointF(100, 0), Qt.MouseButton.LeftButton))
    skin.handle_resize_release(_mouse(skin, QEvent.Type.MouseButtonRelease, grip, Qt.MouseButton.NoButton))
    assert skin.card_rect().width() == pytest.approx(w0 + 100, abs=SNAP_TOL)


SNAP_TOL = 9.0   # o canto gruda no 16:9 e nos vizinhos (SNAP_PX)


# --- Tamanho lembrado grande demais: mostra menor, não regrava --------------------------------------------------------


def test_remembered_size_too_wide_for_the_monitor_is_shown_smaller_without_saving(env):
    skin = env.make(2700, 600, shape=(2400.0, 550.7))                # 1080 px: a largura inteira do vertical
    skin._run_screen_fit()                                           # sem animações: encolhe na hora
    assert skin.card_rect().width() <= am.anchor_manager().max_card_size(skin)[0] + 1.0
    skin._run_screen_fit()                                           # a segunda conferência traz para dentro
    vis, area = _vis(skin), _avail(VERTICAL)
    assert ef.inside(vis, area)
    assert vis.r == pytest.approx(area.r - MARGIN, abs=1.0)         # o último pixel à folga da borda
    assert config_manager.get_music_card_shape("card_shape_stacked") == (2400.0, 550.7)   # o lembrado ficou


def test_screen_fit_animates_without_a_dent_and_ends_clean(env):
    skin = env.make(2600, 600, shape=(2400.0, 550.7))
    env.state["anim"] = True
    widths = [skin.card_rect().width()]
    skin._run_screen_fit()
    assert skin.is_shape_animating()                                 # não pulou
    for _ in range(120):
        QTest.qWait(16)
        widths.append(skin.card_rect().width())
        if not skin.is_shape_animating() and am.anchor_manager()._slide is None and \
                not skin._screen_fit_timer.isActive():
            break
    assert len(set(round(w) for w in widths)) > 3
    assert all(b <= a + 0.5 for a, b in zip(widths, widths[1:]))     # só encolhe (sem encolher e crescer)
    assert not skin.is_shape_animating() and am.anchor_manager()._slide is None
    assert ef.inside(_vis(skin), _avail(VERTICAL))
    assert config_manager.get_music_card_shape("card_shape_stacked") == (2400.0, 550.7)


def test_a_size_that_fits_is_left_alone(env):
    skin = env.make(2700, 600, shape=(800.0, 400.0))
    before = (skin.card_origin(), skin.card_shape())
    skin._run_screen_fit()
    assert (skin.card_origin(), skin.card_shape()) == before


def test_skin_switch_from_narrow_to_wide_near_seam_slides_inward_on_original_monitor(env, monkeypatch):
    """Trocar de uma skin estreita perto da divisa entre monitores para uma bem mais larga desliza de volta para o
    monitor original em paralelo com o crescimento (nunca trava na divisa nem pula para o outro monitor)."""
    from app.core import widget_animator as wa
    from app.widgets.music import music_controller as mc

    monkeypatch.setattr(wa, "animations_enabled", lambda: env.state["anim"])
    monkeypatch.setattr(mc, "animations_enabled", lambda: env.state["anim"])

    # Capa Empilhada estreita (300 px) perto da borda direita do PRIMARY (0..2560); Ripple bem mais largo (700 px)
    config_manager.set_music_card_shape((300.0 / 0.45, 360.0 / 0.45), "card_shape_stacked")
    config_manager.set_music_card_shape((700.0 / 0.45, 360.0 / 0.45), "card_shape_ripple")

    class _DummyMedia:
        class _Sig:
            def connect(self, *_a): pass
            def disconnect(self, *_a): pass
        media_updated = _Sig()
        def send_command(self, *_a): pass

    ctrl = mc.MusicWidgetController(skin_name="capa_empilhada", media_worker=_DummyMedia())
    try:
        ctrl.skin.timer.stop()
        ctrl.skin.set_scale(0.45, save_preference=False)
        ctrl.skin.move_card_to(PRIMARY.r - 360, 400)                    # inteiro no PRIMARY, perto da divisa
        ctrl.skin.show()
        QApplication.processEvents()
        assert ef.inside(_vis(ctrl.skin), _avail(PRIMARY))

        env.state["anim"] = True
        ctrl.set_skin("ripple")
        # Conclui o overlay da troca de skin se estiver rodando para acionar `_settle` imediatamente
        overlay = getattr(ctrl.skin, "_skin_switch_overlay", None)
        if overlay is not None:
            overlay.finish()
        QApplication.processEvents()

        assert am.anchor_manager()._slide is not None
        assert am.anchor_manager()._clock.isActive()                    # deslize para dentro já começou em paralelo

        for _ in range(150):
            QTest.qWait(16)
            if (not ctrl.skin.is_shape_animating()
                    and am.anchor_manager()._slide is None
                    and not getattr(ctrl.skin, "_screen_fit_timer", None).isActive()):
                break

        assert not ctrl.skin.is_shape_animating()
        assert am.anchor_manager()._slide is None
        vis = _vis(ctrl.skin)
        assert ef.inside(vis, _avail(PRIMARY))                          # ficou no PRIMARY (não travou nem pulou)
        assert vis.r == pytest.approx(_avail(PRIMARY).r - MARGIN, abs=2.0)
    finally:
        if ctrl.skin is not None:
            ctrl.skin.hide()
            ctrl.skin.deleteLater()
        QApplication.processEvents()
