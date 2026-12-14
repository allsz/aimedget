"""
Especificações declarativas para as Skins do Timer & Focus Widget.
Permite renderizar miniaturas vetoriais reais e precisas no Hub,
com zero timers ativos e sem overhead de CPU.
"""

from PySide6.QtCore import QPointF, QRectF, QSizeF, Qt
from PySide6.QtGui import QColor, QPainter, QPen

from functools import partial

from app.core.i18n import i18n, t
from app.core.preview_registry import SkinSpec, get_skins_for_widget, register_skin
from app.hub.theme import HubTheme, THEME_DARK
from app.core.skin_packs import discover
from app.widgets.timer.skins.art_skin import paint_art_timer
from app.widgets.timer.skins.focus_ring_skin import paint_focus_ring_timer
from app.widgets.timer.skins.nothing_dot_skin import paint_nothing_dot_timer
from app.widgets.timer.skins.skin import TimerState, paint_windows_timer


def paint_tba_timer(
    p: QPainter,
    rect: QRectF,
    state: TimerState | None = None,
    theme: HubTheme | None = None,
):
    """Vaga de uma skin ainda não implementada: só um X desenhado, sem mockup do que virá."""
    if theme is None:
        theme = THEME_DARK

    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    color = QColor(theme.mute)
    color.setAlphaF(0.75)
    arm = min(rect.width(), rect.height()) * 0.11
    c = rect.center()
    p.setPen(QPen(color, max(2.0, arm * 0.28), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(c.x() - arm, c.y() - arm), QPointF(c.x() + arm, c.y() + arm))
    p.drawLine(QPointF(c.x() - arm, c.y() + arm), QPointF(c.x() + arm, c.y() - arm))
    p.restore()


def _themed_state(loader, **kw) -> TimerState:
    """Estado da miniatura com o tema em uso (`preview_theme`; None = o visual padrão). Trocar de tema = estado novo:
    a miniatura redesenha e dissolve (app/hub/components/skin_previews.py)."""
    from app.core.theme_loader import DEFAULT_ID

    state = TimerState(current_seconds=300.0, mode="timer", **kw)
    state.preview_theme = loader.load() if loader.active_id() != DEFAULT_ID else None
    return state


def _windows_state() -> TimerState:
    from app.widgets.timer.theme import loader
    return _themed_state(loader)


def _nothing_state() -> TimerState:
    from app.widgets.timer.theme import nothing_loader
    return _themed_state(nothing_loader)


def _paint_windows(p, rect, state, theme):
    art = getattr(state, "preview_theme", None)
    if art is None:
        paint_windows_timer(p, rect, state or TimerState(current_seconds=300.0), theme)
        return
    from app.widgets.timer.theme_specs import _paint
    _paint(p, rect, art, theme)   # a mesma miniatura da galeria de temas (margem das figurinhas inclusa)


def _natural_windows(state) -> QSizeF:
    art = getattr(state, "preview_theme", None)
    if art is None:
        return QSizeF(164, 164)
    from app.widgets.timer.theme_specs import _natural
    return _natural(art)


def _paint_nothing(p, rect, state, theme):
    art = getattr(state, "preview_theme", None)
    hub = theme or THEME_DARK
    state = state or TimerState(current_seconds=300.0)
    if art is None:
        paint_nothing_dot_timer(p, rect, state, hub)
    else:
        paint_nothing_dot_timer(p, rect, state, art.apply_to(hub), art=art)


def init_timer_skin_specs() -> list[SkinSpec]:
    """Inicializa e registra as especificações visuais das skins do Timer Widget."""
    existing = get_skins_for_widget("timer")
    if existing:
        return existing

    def _make_paint(paint_func):
        def _fn(p, rect, state, theme):
            paint_func(p, rect, state or TimerState(current_seconds=300.0), theme)
        return _fn

    def _pack_spec(pack) -> SkinSpec:
        title, subtitle = pack.texts(i18n.current_language)
        return SkinSpec(
            id=pack.id,
            widget_id="timer",
            title=title,
            subtitle=subtitle,
            natural_size=QSizeF(164, 164),
            paint=_make_paint(partial(paint_art_timer, pack=pack)),
            mock_state=lambda: TimerState(current_seconds=300.0, mode="timer"),
            supports_themes=False,   # a arte é do pacote: os temas do Timer não se aplicam
        )

    specs = [
        SkinSpec(
            id="windows",
            widget_id="timer",
            title=t("theme_default_timer"),
            subtitle=t("skin_windows_sub"),
            natural_size=_natural_windows,
            paint=_paint_windows,
            mock_state=_windows_state,
        ),
        SkinSpec(
            id="nothing_dot",
            widget_id="timer",
            title="Nothing Dot",
            subtitle=t("skin_nothing_dot_timer_sub"),
            natural_size=QSizeF(164, 164),
            paint=_paint_nothing,
            mock_state=_nothing_state,
            supports_themes=True,
        ),
        SkinSpec(
            id="focus_ring",
            widget_id="timer",
            title=t("skin_focus_ring_title"),
            subtitle=t("skin_focus_ring_timer_sub"),
            natural_size=QSizeF(164, 164),
            paint=_make_paint(paint_focus_ring_timer),
            mock_state=lambda: TimerState(current_seconds=1020.0, is_running=True, mode="timer"),
            supports_themes=False,
        ),
        *[_pack_spec(pack) for pack in discover("timer")],   # skins com arte própria: só as que estão em disco
    ]

    for s in specs:
        register_skin(s)

    return specs
