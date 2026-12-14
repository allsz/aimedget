"""
Miniaturas das skins acompanham o tema escolhido em TODA página de widget (app/hub/components/skin_previews.py):
`skin_and_theme_block` liga a área das skins a qualquer seletor com `theme_changed`; cada miniatura refaz o estado
pela própria spec e dissolve (160 ms) só se o desenho mudou.
"""

import sys
import time
from unittest import mock

from PySide6.QtCore import QRectF, QSizeF, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QFrame, QVBoxLayout, QWidget

from app.core.preview_card import PreviewCard
from app.core.preview_registry import SkinSpec
from app.hub.components.collapsible_section import skin_and_theme_block
from app.hub.components.skin_previews import refresh_skin_previews, theme_pickers


def _app():
    return QApplication.instance() or QApplication(sys.argv)


CURRENT = {"color": "#3366ff"}   # o "tema em uso" do teste


def _paint(p, rect: QRectF, state, theme=None):
    p.fillRect(rect, QColor(state if isinstance(state, str) else "#888888"))


def _spec(sid, themed: bool) -> SkinSpec:
    return SkinSpec(id=sid, widget_id="test", title=sid, subtitle="", natural_size=QSizeF(100, 80), paint=_paint,
                    mock_state=(lambda: CURRENT["color"]) if themed else (lambda: "#22aa22"))


class _Picker(QFrame):
    theme_changed = Signal(str)


def _page():
    """Uma página mínima: área de skins (uma com tema, outra sem) + área de temas com um seletor dentro."""
    _app()
    CURRENT["color"] = "#3366ff"
    root = QWidget()
    lay = QVBoxLayout(root)
    skins = QFrame()
    s_lay = QVBoxLayout(skins)
    themed = PreviewCard(spec=_spec("themed", True), parent=skins)
    plain = PreviewCard(spec=_spec("plain", False), parent=skins)
    for c in (themed, plain):
        c.setFixedSize(160, 150)
        s_lay.addWidget(c)
    theme_area = QFrame()
    picker = _Picker(theme_area)
    block, _section = skin_and_theme_block(skins, theme_area, 12, opened=True)
    lay.addWidget(block)
    root.resize(300, 600)
    root.show()
    for c in (themed, plain):
        c.grab()   # primeira pintura: guarda as miniaturas atuais
    return root, picker, themed, plain


def _wait(pred, limit=1.5):
    t0 = time.perf_counter()
    while not pred() and time.perf_counter() - t0 < limit:
        QApplication.processEvents()
        time.sleep(0.004)
    return time.perf_counter() - t0


def test_any_picker_inside_the_theme_area_is_found():
    root, picker, _t, _p = _page()
    try:
        assert picker in theme_pickers(picker.parentWidget())
    finally:
        root.close()


def test_choosing_a_theme_fades_only_the_thumbnails_that_changed_and_ends_clean():
    root, picker, themed, plain = _page()
    try:
        CURRENT["color"] = "#ff8800"
        picker.theme_changed.emit("novo")
        assert themed.is_fading()           # o desenho mudou: dissolve
        assert not plain.is_fading()        # a skin sem tema fica parada (nada de piscar)
        took = _wait(lambda: not themed.is_fading())
        assert took >= 0.1                  # animou, não pulou
        assert themed._fade_from is None and themed._state == "#ff8800"
        themed.grab()
        assert themed._card_pixmap is not None   # parada de novo: volta ao cache
    finally:
        root.close()


def test_without_windows_animations_it_swaps_at_once():
    root, picker, themed, _plain = _page()
    try:
        CURRENT["color"] = "#ff8800"
        with mock.patch("app.core.widget_animator.animations_enabled", return_value=False):
            picker.theme_changed.emit("novo")
        assert not themed.is_fading()
        assert themed._state == "#ff8800"
    finally:
        root.close()


def test_refresh_counts_only_real_changes():
    root, _picker, _themed, _plain = _page()
    try:
        skins = _themed.parentWidget()
        assert refresh_skin_previews(skins) == 0      # nada mudou
        CURRENT["color"] = "#00ffaa"
        assert refresh_skin_previews(skins) == 1
    finally:
        root.close()


# --- As skins com tema de cada widget levam o tema no estado (o módulo comum não sabe nada delas) ---

def test_timer_skins_carry_their_theme():
    from app.widgets.timer import theme as timer_theme
    from app.widgets.timer.skins import specs as timer_specs

    marker = object()
    for loader, make in ((timer_theme.loader, timer_specs._windows_state),
                         (timer_theme.nothing_loader, timer_specs._nothing_state)):
        with mock.patch.object(loader, "active_id", return_value="algum"), \
                mock.patch.object(loader, "load", return_value=marker):
            assert make().preview_theme is marker
        with mock.patch.object(loader, "active_id", return_value="default"):
            assert make().preview_theme is None   # padrão: o desenho de sempre


def test_music_stacked_cover_carries_its_theme():
    from app.widgets.music.skins import specs as music_specs
    from app.widgets.music.skins import stack_theme

    marker = object()
    with mock.patch.object(stack_theme.loader, "active_id", return_value="algum"), \
            mock.patch.object(stack_theme, "load_user_theme", return_value=marker):
        assert music_specs._stacked_state() is marker
    with mock.patch.object(stack_theme.loader, "active_id", return_value="default"):
        assert music_specs._stacked_state() is None


def test_timer_nothing_dot_thumbnail_changes_with_the_theme():
    _app()
    from PySide6.QtGui import QImage, QPainter

    from app.hub.theme import THEME_LIGHT
    from app.widgets.timer import theme as timer_theme
    from app.widgets.timer.skins.specs import init_timer_skin_specs

    spec = next(s for s in init_timer_skin_specs() if s.id == "nothing_dot")

    def render(theme_id):
        with mock.patch.object(timer_theme.nothing_loader, "active_id", return_value=theme_id):
            state = spec.mock_state()
        img = QImage(200, 200, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(0)
        p = QPainter(img)
        spec.paint(p, QRectF(0, 0, 200, 200), state, THEME_LIGHT)
        p.end()
        return img

    assert render("default") != render("app")


def test_overview_timer_card_preview_follows_the_theme_in_its_label():
    """Timer e Música reaproveitam a mesma spec: o cartão da Visão geral trocava o rótulo ("Padrão - Exclusivo") e
    a miniatura continuava no visual padrão."""
    _app()
    from app.hub.pages import OverviewPage
    from app.widgets.timer import theme as timer_theme

    page = OverviewPage()
    ctrl = page.bridge.timer_controller
    marker = timer_theme.DEFAULT_THEME
    try:
        with mock.patch.object(ctrl, "active_skin_name", "windows"):
            with mock.patch.object(timer_theme.loader, "active_id", return_value="default"):
                page._refresh_widget_card("timer")
            assert page.timer_card.stage_preview._state.preview_theme is None
            with mock.patch.object(timer_theme.loader, "active_id", return_value="exclusivo"), \
                    mock.patch.object(timer_theme.loader, "load", return_value=marker), \
                    mock.patch("app.hub.components.theme_gallery.active_theme_title", return_value="Exclusivo"):
                page._refresh_widget_card("timer")
            assert page.timer_card.skin_label.endswith(" - Exclusivo")
            assert page.timer_card.stage_preview._state.preview_theme is marker
    finally:
        page.deleteLater()
