"""
Miniaturas do Clima no Hub:
- o cartão da Visão geral mostra a skin que o sinal traz (no processo do Hub, o estado do controller chega depois);
- as miniaturas mostram a 1ª cidade da lista do usuário (San Francisco só com a lista vazia) e dissolvem na nova.
"""

import sys
import time
from types import SimpleNamespace
from unittest import mock

from PySide6.QtWidgets import QApplication

from app.core.i18n import t
from app.hub.theme import THEME_LIGHT as THEME
from app.widgets.weather import font_skins, specs
from app.widgets.weather.specs import FALLBACK_CITY, init_weather_skin_specs, mock_state, preview_city


def _app():
    return QApplication.instance() or QApplication(sys.argv)


class _Service:
    def __init__(self, cities, names=None):
        self._cities = cities
        self._names = names or {}

    def cities(self):
        return list(self._cities)

    def city_name(self, entry):
        if entry.get("kind") == "auto":
            return self._names.get("auto", "")
        return entry.get("name", "")


def _with_service(service):
    return mock.patch.object(specs, "_city_service", service)


# --- 1ª cidade da lista ---

def test_preview_uses_the_first_city_of_the_list():
    svc = _Service([{"kind": "place", "name": "Gurupi"}, {"kind": "place", "name": "Bragança Paulista"}])
    with _with_service(svc):
        assert preview_city() == "Gurupi"
        for skin in (font_skins.DEFAULT_SKIN, font_skins.NOTHING_DOT_SKIN, font_skins.MINIMAL_SKIN):
            assert mock_state("", skin).place == "Gurupi"


def test_preview_falls_back_only_with_an_empty_list():
    with _with_service(_Service([])):
        assert preview_city() == FALLBACK_CITY == "San Francisco"


def test_preview_auto_location_uses_its_name_or_my_location():
    with _with_service(_Service([{"kind": "auto"}], {"auto": "Palmas"})):
        assert preview_city() == "Palmas"
    with _with_service(_Service([{"kind": "auto"}])):
        assert preview_city() == t("weather_my_location")


def test_preview_without_a_service_reads_the_config():
    data = {"cities": [{"kind": "place", "name": "Gurupi", "lat": -11.7, "lon": -49.1}]}
    with _with_service(None), mock.patch("app.core.config_manager.config_manager.get_weather",
                                         side_effect=lambda k, d=None: data.get(k, d)):
        assert preview_city() == "Gurupi"
    with _with_service(None), mock.patch("app.core.config_manager.config_manager.get_weather",
                                         side_effect=lambda k, d=None: d):
        assert preview_city() == FALLBACK_CITY


# --- Cartão da Visão geral: a skin certa ---

def _overview(controller_skin: str):
    """Visão geral de verdade, com o controller do Clima "atrasado" numa skin (como no processo do Hub)."""
    _app()
    from app.hub.pages import OverviewPage

    page = OverviewPage()
    ctrl = page.bridge.weather_controller
    patch = mock.patch.object(ctrl, "active_skin_name", controller_skin)
    patch.start()
    return page, patch


def _spec(skin_id):
    return next(s for s in init_weather_skin_specs() if s.id == skin_id)


def test_overview_card_follows_the_skin_in_the_signal_not_the_stale_controller():
    """No processo do Hub, "bridge.weather_skin_changed" chega antes do estado do controller: o cartão mostrava a skin
    anterior (Nothing Dot com o Vidro escolhido)."""
    page, patch = _overview(controller_skin=font_skins.NOTHING_DOT_SKIN)
    try:
        page._on_weather_skin_changed(font_skins.DEFAULT_SKIN)
        assert page.weather_card._spec.id == font_skins.DEFAULT_SKIN
        assert page.weather_card.skin_label == _spec(font_skins.DEFAULT_SKIN).title   # Vidro não aceita temas
    finally:
        patch.stop()
        page.deleteLater()


def test_overview_label_shows_the_theme_of_a_themable_skin_and_follows_it():
    page, patch = _overview(controller_skin=font_skins.NOTHING_DOT_SKIN)
    try:
        with mock.patch("app.hub.components.theme_gallery.active_theme_title", return_value="Aimedget"):
            page._on_weather_skin_changed(font_skins.NOTHING_DOT_SKIN)
        assert page.weather_card.skin_label == f"{_spec(font_skins.NOTHING_DOT_SKIN).title} - Aimedget"
        before = page.weather_card._spec
        # Tema trocado na página do Clima: ao voltar à Visão geral, rótulo e miniatura acompanham
        with mock.patch("app.hub.components.theme_gallery.active_theme_title", return_value="Nothing Vermelho"):
            page._refresh_widget_card("weather")
        assert page.weather_card.skin_label.endswith(" - Nothing Vermelho")
        assert page.weather_card._spec is not before
        # Nada mudou: o cartão não é refeito à toa
        same = page.weather_card._spec
        with mock.patch("app.hub.components.theme_gallery.active_theme_title", return_value="Nothing Vermelho"):
            page._refresh_widget_card("weather")
        assert page.weather_card._spec is same
    finally:
        patch.stop()
        page.deleteLater()


def test_remote_bridge_updates_the_controller_before_the_bridge_signal():
    from app.hub.ipc.remote_bridge import RemoteServiceBridge

    seen = []
    ctrl = SimpleNamespace(_state={"active_skin_name": font_skins.NOTHING_DOT_SKIN})
    fake = SimpleNamespace(
        _controllers={"weather": ctrl},
        _states={},
        weather_skin_changed=SimpleNamespace(emit=lambda sid: seen.append((sid, ctrl._state["active_skin_name"]))),
    )
    RemoteServiceBridge._handle_event(fake, {"event": "bridge.weather_skin_changed", "args": ["glass"]})
    assert seen == [("glass", "glass")]


# --- A troca de cidade dissolve (não corta) ---

def _wait(pred, limit=1.5):
    t0 = time.perf_counter()
    while not pred() and time.perf_counter() - t0 < limit:
        QApplication.processEvents()
        time.sleep(0.004)
    return time.perf_counter() - t0


def test_preview_card_fades_to_the_new_city_and_ends_clean():
    _app()
    from app.core.preview_card import PreviewCard

    spec = next(s for s in init_weather_skin_specs() if s.id == font_skins.DEFAULT_SKIN)
    card = PreviewCard(spec=spec)
    card.resize(200, 200)
    card.show()
    card.grab()   # primeira pintura: guarda a miniatura atual
    with _with_service(_Service([{"kind": "place", "name": "Gurupi"}])):
        card.fade_to_state(spec.mock_state())
    assert card.is_fading()
    took = _wait(lambda: not card.is_fading())
    assert took >= 0.1   # animou, não pulou
    assert not card.is_fading() and card._fade_from is None
    assert card._state.place == "Gurupi"
    card.grab()          # pinta parado sem erro (cache de volta)
    assert card._card_pixmap is not None
    card.close()


def test_preview_card_without_animations_swaps_at_once():
    _app()
    from app.core.preview_card import PreviewCard

    spec = next(s for s in init_weather_skin_specs() if s.id == font_skins.DEFAULT_SKIN)
    card = PreviewCard(spec=spec)
    card.resize(200, 200)
    card.show()
    card.grab()
    with mock.patch("app.core.widget_animator.animations_enabled", return_value=False):
        card.fade_to_state(spec.mock_state())
    assert not card.is_fading()
    card.close()


def test_preview_stage_fades_to_the_new_city_and_ends_clean():
    _app()
    from app.hub.components.preview_stage import PreviewStage

    spec = next(s for s in init_weather_skin_specs() if s.id == font_skins.DEFAULT_SKIN)
    stage = PreviewStage(spec=spec)
    stage.resize(240, 200)
    stage.show()
    stage.grab()
    stage.fade_to_state(spec.mock_state())
    assert stage._prev_pixmap is not None and stage._swap_progress < 1.0
    took = _wait(lambda: stage._prev_pixmap is None)
    assert took >= 0.1
    assert stage._swap_progress == 1.0
    stage.close()


def test_weather_page_thumbnails_follow_the_first_city():
    from app.hub import weather_page as wp

    grid = object()
    page = SimpleNamespace(_preview_city="Gurupi", _skin_grid=grid)
    with mock.patch.object(wp, "refresh_skin_previews") as refresh:
        with _with_service(_Service([{"kind": "place", "name": "Gurupi"}])):
            wp.WeatherPage._sync_preview_city(page)
        refresh.assert_not_called()                       # nada mudou
        with _with_service(_Service([{"kind": "place", "name": "Palmas"}])):
            wp.WeatherPage._sync_preview_city(page)
    refresh.assert_called_once_with(grid)                 # o módulo comum decide quem dissolve
    assert page._preview_city == "Palmas"


def test_nothing_dot_preview_state_carries_the_active_theme():
    from app.widgets.weather import theme as weather_theme

    marker = object()
    with mock.patch.object(weather_theme, "load_user_theme", return_value=marker):
        state = mock_state("", font_skins.NOTHING_DOT_SKIN)
    assert state.preview_nothing_theme is marker
    assert not hasattr(mock_state("", font_skins.DEFAULT_SKIN), "preview_nothing_theme")


def test_gallery_announces_the_chosen_theme():
    _app()
    from app.hub.components.theme_gallery import ThemeGalleryCard
    from app.widgets.weather.theme import loader
    from app.widgets.weather.theme_specs import make_theme_spec

    applied, changed = [], []
    with mock.patch.object(loader, "set_active"):
        gallery = ThemeGalleryCard(loader, "weather", make_theme_spec, lambda: applied.append(1), THEME)
        gallery.theme_changed.connect(changed.append)
        gallery._choose("app")
    assert applied == [1] and changed == ["app"]
    gallery.deleteLater()


def test_performance_nothing_dot_preview_carries_the_theme():
    _app()
    from app.widgets.performance import specs as perf_specs
    from app.widgets.performance import theme as perf_theme
    from app.widgets.performance.card_state import SKIN_FLUENT, SKIN_NOTHING_DOT

    marker = object()
    with mock.patch.object(perf_theme, "load_user_theme", return_value=marker):
        assert perf_specs.mock_state(SKIN_NOTHING_DOT).preview_nothing_theme is marker
    assert not hasattr(perf_specs.mock_state(SKIN_FLUENT), "preview_nothing_theme")


def test_midnight_preview_uses_live_controller_theme_even_with_stale_config():
    """No processo IPC do Hub o config_manager pode estar defasado: a miniatura da Meia-noite lê o tema vivo
    do controlador e atualiza seu estado ao trocar entre Clássico e Cores do Céu."""
    _app()
    from app.core.config_manager import config_manager
    from app.hub.weather_page import WeatherPage
    from app.widgets.weather import font_skins, midnight_themes, specs as weather_specs

    page = WeatherPage()
    try:
        orig_theme = page.controller.active_midnight_theme
        try:
            # Simula config_manager defasado em sky_hours enquanto o controlador troca para classic
            with mock.patch.object(config_manager, "get_weather", side_effect=lambda k, d=None:
                                   midnight_themes.SKY_HOURS_THEME if k == "midnight_theme" else d):
                page.controller.set_midnight_theme(midnight_themes.CLASSIC_THEME, save=False)
                mid_card = page._skin_cards[font_skins.MIDNIGHT_SKIN]
                assert mid_card._state.midnight_theme == midnight_themes.CLASSIC_THEME

                page.controller.set_midnight_theme(midnight_themes.SKY_HOURS_THEME, save=False)
                assert mid_card._state.midnight_theme == midnight_themes.SKY_HOURS_THEME
        finally:
            page.controller.set_midnight_theme(orig_theme, save=False)
    finally:
        weather_specs.use_midnight_theme(None)
        page.close()


def test_sky_hours_theme_is_translated_to_cores_do_ceu_in_pt():
    from app.core.i18n import i18n, t

    prev = i18n.current_language
    try:
        i18n.set_language("pt")
        assert t("weather_midnight_theme_sky_hours") == "Cores do Céu"
        i18n.set_language("en")
        assert t("weather_midnight_theme_sky_hours") == "Sky Hours"
    finally:
        i18n.set_language(prev)


