"""
Miniaturas do Weather Widget para o Hub (cartão da Personalização e galeria de skins).

Usa o mesmo `paint_card` do widget vivo, com um estado de exemplo e o tempo parado: nenhum timer, nenhuma rede.
"""

from PySide6.QtCore import QRectF, QSizeF
from PySide6.QtGui import QPainter

from app.core.i18n import t
from app.core.preview_registry import SkinSpec, WidgetSpec, get_widget_spec, register_skin, register_widget
from app.widgets.weather import conditions as cond
from app.widgets.weather import font_skins
from app.widgets.weather.card_painter import paint_card
from app.widgets.weather.card_state import PAST, CardState, DayView
from app.widgets.weather.minimal_painter import DEFAULT_SHAPE as MINIMAL_SHAPE
from app.widgets.weather.sky_painter import CARD_H, CARD_W

PREVIEW_NOW = 3.2   # instante fixo da miniatura (a deriva e as gotas param num ponto bonito)
FALLBACK_CITY = "San Francisco"   # só com a lista de cidades vazia


_city_service = None   # serviço de clima que o Hub usa (no processo do Hub, o espelho via IPC)
_midnight_theme_getter = None   # tema ativo da Meia-noite (no processo do Hub, vem do controlador via IPC)


def use_city_service(service) -> None:
    """O Hub passa o serviço de clima dele: as miniaturas leem a lista de lá (no processo do Hub, o aviso de cidades
    mudadas chega antes da cópia da configuração)."""
    global _city_service
    _city_service = service


def use_midnight_theme(getter) -> None:
    """O Hub passa o leitor do tema ativo da skin Meia-noite (evita ler config_manager defasado no processo IPC)."""
    global _midnight_theme_getter
    _midnight_theme_getter = getter


def preview_midnight_theme() -> str:
    from app.widgets.weather import midnight_themes
    if _midnight_theme_getter is not None:
        raw = _midnight_theme_getter()
        if raw:
            return midnight_themes.normalize_theme(raw)
    from app.core.config_manager import config_manager
    return midnight_themes.normalize_theme(config_manager.get_weather("midnight_theme", midnight_themes.CLASSIC_THEME))


def preview_city() -> str:
    """Nome da 1ª cidade da lista do usuário: as miniaturas mostram a cidade dele, e San Francisco só com a lista
    vazia. O automático ainda sem local vira "Minha localização". Nada de rede."""
    if _city_service is not None:
        cities = _city_service.cities()
        if not cities:
            return FALLBACK_CITY
        return _city_service.city_name(cities[0]) or t("weather_my_location")
    from app.core.config_manager import config_manager
    from app.services.weather_service import AUTO, _valid_city

    raw = config_manager.get_weather("cities", None)
    first = next((c for c in raw if _valid_city(c)), None) if isinstance(raw, list) else None
    if first is None:
        return FALLBACK_CITY
    if first.get("kind") == AUTO:
        auto = config_manager.get_weather("auto_location", None) or {}
        name = auto.get("name", "") if isinstance(auto, dict) else ""
        return str(name) or t("weather_my_location")
    return str(first.get("name", "")) or FALLBACK_CITY


def mock_state(font_family: str = "", skin_id: str = font_skins.DEFAULT_SKIN) -> CardState:
    if skin_id == font_skins.MIDNIGHT_SKIN:
        now_lbl = t("weather_now")
        sample = (
            (now_lbl, now_lbl, cond.SUNNY, 26, 28, 18),
            ("16h", "16:00", cond.SUNNY, 28, 28, 18),
            ("19h", "19:00", cond.CLOUDY, 22, 28, 18),
            ("22h", "22:00", cond.CLEAR_NIGHT, 19, 28, 18),
            ("01h", "01:00", cond.CLEAR_NIGHT, 18, 28, 18),
        )
        days = [DayView(sh, fl, c, tp, hi, lo) for sh, fl, c, tp, hi, lo in sample]
    else:
        short = [t(f"weather_wd_short_{i}") for i in range(7)]
        full = [t(f"weather_wd_{i}") for i in range(7)]
        sample = ((cond.SUNNY, 24, 26, 17), (cond.CLOUDY, 19, 21, 14), (cond.LIGHT_RAIN, 16, 18, 12),
                  (cond.THUNDERSTORM, 15, 17, 11), (cond.SUNNY, 22, 25, 15))
        days = [DayView(short[i], full[i], c, tp, hi, lo) for i, (c, tp, hi, lo) in enumerate(sample)]
    state = CardState(font_family=font_family, skin_id=skin_id, animated=False)
    if skin_id == font_skins.MIDNIGHT_SKIN:
        from app.widgets.weather import midnight_themes
        mt_id = preview_midnight_theme()
        state.midnight_theme = mt_id
        if mt_id == midnight_themes.SKY_HOURS_THEME:
            state.midnight_preview_minute = 18 * 60 + 12
    names = {key: t(f"weather_cond_{key}") for key in cond.ALL_CONDITIONS}
    state.set_days(preview_city(), days, names, PAST, animate=False)
    if skin_id == font_skins.MINIMAL_SKIN:
        state.preview_hover = True   # a miniatura mostra o que o hover revela
    if font_skins.is_nothing_skin(skin_id):
        from app.widgets.weather.theme import load_user_theme
        # o tema em uso fica no estado: trocar de tema = estado novo = a miniatura redesenha (e pode dissolver)
        state.preview_nothing_theme = load_user_theme()
    return state


def paint_weather(p: QPainter, rect: QRectF, state, theme=None):
    """Encaixa o cartão (300:262; a skin Mínima, 280:252) no retângulo, centralizado."""
    state = state or mock_state()
    minimal = state.skin_id == font_skins.MINIMAL_SKIN
    cw, ch = MINIMAL_SHAPE if minimal else (CARD_W, CARD_H)
    scale = min(rect.width() / cw, rect.height() / ch)
    w, h = cw * scale, ch * scale
    target = QRectF(rect.x() + (rect.width() - w) / 2, rect.y() + (rect.height() - h) / 2, w, h)
    paint_card(p, target, state, PREVIEW_NOW, nothing_theme=getattr(state, "preview_nothing_theme", None),
               hub_theme=theme, shape=(cw, ch))


def init_weather_spec() -> WidgetSpec:
    spec = get_widget_spec("weather")
    if spec:
        return spec
    spec = WidgetSpec(
        id="weather",
        title=t("overview_card_weather"),
        subtitle="Aimedget",
        natural_size=QSizeF(CARD_W, CARD_H),
        paint=paint_weather,
        mock_state=mock_state,
        category="widget",
    )
    register_widget(spec)
    return spec


def init_weather_skin_specs() -> list:
    """Uma skin por fonte (relê a pasta de fontes a cada chamada) + uma vaga TBA enquanto só houver a padrão."""
    skins = font_skins.discover()
    specs = []
    for skin in skins:
        family = skin.family
        sid = skin.id
        if skin.id == font_skins.DEFAULT_SKIN:
            title = t("weather_skin_glass")
        elif skin.id == font_skins.MIDNIGHT_SKIN:
            title = t("weather_skin_midnight")
        elif skin.id == font_skins.MINIMAL_SKIN:
            title = t("skin_minimal")
        else:
            title = skin.title
        specs.append(SkinSpec(
            id=skin.id,
            widget_id="weather",
            title=title,
            subtitle="",
            natural_size=QSizeF(*MINIMAL_SHAPE) if sid == font_skins.MINIMAL_SKIN else QSizeF(CARD_W, CARD_H),
            paint=paint_weather,
            mock_state=lambda f=family, s=sid: mock_state(f, s),
        ))
    if len(skins) == 1:
        from app.widgets.timer.skins.specs import paint_tba_timer
        specs.append(SkinSpec(
            id="weather_font_tba",
            widget_id="weather",
            title="TBA",
            subtitle="",
            natural_size=QSizeF(CARD_W, CARD_H),
            paint=lambda p, rect, state, theme: paint_tba_timer(p, rect, None, theme),
            mock_state=lambda: None,
            available=False,
        ))
    for s in specs:
        register_skin(s)
    return specs
