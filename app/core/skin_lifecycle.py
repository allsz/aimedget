"""
Hierarquia e ciclo de vida compartilhados para widgets com múltiplas skins (Music, Timer e futuros widgets).

`BaseSkinController` implementa o fluxo completo de troca de skin (Template Method):
- Assentar trocas/animações anteriores em curso (evita drift de posição em cliques rápidos)
- Fixar o monitor de origem (`screen_area_of`) antes de crescer ou trocar para arte com pontas
- Resolver precedência de tamanho (stack ancorada com auto-resize > automático > memória por skin)
- Limitar tamanho visualmente ao monitor atual sem sobrescrever a preferência lembrada da skin
- Executar `swap_skin_windows` preservando `desktop_mode`, posição e `keep_on_screen` (sozinho ou em grupo)

Subclasses (`MusicWidgetController`, `TimerWidgetController`, etc.) herdam `set_skin`, `set_desktop_mode`,
`is_desktop_mode`, `group_side` e sinais comuns, sobrescrevendo apenas os ganchos específicos do seu domínio.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QPoint, Signal

from app.core.anchor_geometry import Rect
from app.core.config_manager import config_manager
from app.core.widget_animator import AnimatedVisibilityMixin, animations_enabled, swap_skin_windows


@dataclass
class SwitchContext:
    """Snapshot do estado geométrico da skin antiga antes da troca."""

    old_pos: Optional[QPoint] = None
    old_area: Optional[Rect] = None
    was_visible: bool = False
    old_card_size: Optional[tuple[float, float]] = None
    old_screen: object = None


def skin_origin(widget) -> QPoint:
    """Canto superior esquerdo do cartão visível na tela (contrato unificado `card_origin`)."""
    fn = getattr(widget, "card_origin", None)
    if fn is not None:
        return fn()
    rest = getattr(widget, "rest_pos", None)
    return rest() if rest is not None else widget.pos()


def move_skin_origin(widget, x: int, y: int) -> None:
    """Posiciona o cartão visível em `(x, y)` na tela (contrato unificado `move_card_to`)."""
    fn = getattr(widget, "move_card_to", None)
    if fn is not None:
        fn(x, y)
    else:
        widget.move(x, y)


def skin_card_size(widget) -> Optional[tuple[float, float]]:
    """Dimensões visíveis do cartão da skin em px de tela (contrato unificado `card_rect`)."""
    fn = getattr(widget, "card_rect", None) or getattr(widget, "get_card_rect", None)
    if fn is None:
        return None
    r = fn()
    return float(r.width()), float(r.height())


def settle_in_flight_switch(old_skin) -> None:
    """Finaliza overlay/animações em curso antes de medir posição, tela e tamanho da skin antiga."""
    if old_skin is None:
        return
    running = getattr(old_skin, "_skin_switch_overlay", None)
    if running is not None:
        try:
            running.finish()
        except RuntimeError:
            pass
    animator = getattr(old_skin, "animator", None)
    if animator is not None:
        try:
            animator.settle()
        except RuntimeError:
            pass
    for attr in ("_align_side_anim",):
        anim = getattr(old_skin, attr, None)
        if anim is not None:
            try:
                anim.stop()
            except RuntimeError:
                pass
    stop_scale = getattr(old_skin, "stop_scale_animation", None)
    if stop_scale is not None:
        try:
            stop_scale()
        except RuntimeError:
            pass


def capture_switch_context(old_skin, is_shown: Callable[[], bool]) -> SwitchContext:
    """Assenta `old_skin` e captura posição do cartão, monitor original, visibilidade e tamanho."""
    if old_skin is None:
        return SwitchContext()
    settle_in_flight_switch(old_skin)
    was_visible = bool(is_shown())
    old_pos = skin_origin(old_skin)
    old_card_size = skin_card_size(old_skin)
    old_area = None
    if was_visible:
        from app.core.anchor_manager import anchor_manager
        old_area = anchor_manager().screen_area_of(old_skin)
    old_screen = old_skin.screen() if hasattr(old_skin, "screen") else None
    return SwitchContext(
        old_pos=old_pos,
        old_area=old_area,
        was_visible=was_visible,
        old_card_size=old_card_size,
        old_screen=old_screen,
    )


def in_anchor_group(anchor_key: str) -> bool:
    """Indica se o widget faz parte de um grupo ancorado com 2+ membros."""
    try:
        from app.core.anchor_manager import anchor_manager
        return len(anchor_manager().group_of(anchor_key).keys()) > 1
    except Exception:
        return False


def resolve_group_side(
    anchor_key: str,
    get_group_side: Callable[[], Optional[tuple[str, float]]],
    set_group_side: Callable[[Optional[tuple[str, float]]], None],
    in_group: Optional[Callable[[], bool]] = None,
) -> Optional[tuple[str, float]]:
    """
    Devolve o lado imposto por uma stack ancorada com "Igualar tamanho" (`("w"|"h", px)`), se o widget ainda
    estiver agrupado. Fora de grupo, limpa o registro antigo para devolver autonomia à memória de cada skin.
    `in_group`: a pergunta "está num grupo?" do próprio widget (padrão: a ancoragem pela chave).
    """
    side = get_group_side()
    if side is None:
        return None
    if not (in_group() if in_group is not None else in_anchor_group(anchor_key)):
        set_group_side(None)
        return None
    return side


def fit_square_side_to_screen(
    skin,
    wanted_side: int,
    min_side: int,
    max_side: int,
    area: Optional[Rect] = None,
    art_free_pad: float = 8.0,
) -> int:
    """
    Limita o lado de um widget quadrado ao espaço útil do monitor (considerando figurinhas e pontas da arte),
    sem sobrescrever o tamanho lembrado na configuração.
    """
    clamped = max(min_side, min(max_side, int(round(wanted_side))))
    from app.core import edge_fit
    from app.core.anchor_manager import anchor_manager, visual_overhang

    mgr = anchor_manager()
    room = mgr.fit_room(skin)
    if room is None and area is None:
        return clamped
    if area is not None:
        key = getattr(skin, "ANCHOR_KEY", None)
        g = mgr.group_of(key) if key else None
        gap = mgr._inherited_gap(g, g) if g is not None else 12.0
        usable = edge_fit.inset(area, edge_fit.edge_margin(gap))
        ov = visual_overhang(skin)
    else:
        usable, ov = room

    cur_side = max(1.0, float(skin.square_side()) if hasattr(skin, "square_side") else float(clamped))
    scale_ratio = clamped / cur_side
    ov_w = (ov[0] + ov[2]) * scale_ratio
    ov_h = (ov[1] + ov[3]) * scale_ratio
    max_card_w = max(0.0, usable.w - ov_w)
    max_card_h = max(0.0, usable.h - ov_h)
    max_fit_side = int(min(max_card_w, max_card_h) + 2.0 * art_free_pad)
    if max_fit_side <= 0:
        return min_side
    return max(min_side, min(clamped, max_fit_side))


def schedule_keep_on_screen(
    skin,
    area: Optional[Rect] = None,
    is_busy: Optional[Callable[[], bool]] = None,
    delay_ms: int = 120,
) -> None:
    """
    Agenda uma conferência final de `keep_on_screen` quando uma animação de tamanho/escala terminar
    (importante para skins com pontas/figurinhas cujo overhang cresce junto com o cartão).
    """
    from PySide6.QtCore import QTimer

    skin._lifecycle_fit_area = area
    skin._lifecycle_fit_busy = is_busy
    timer = getattr(skin, "_lifecycle_fit_timer", None)
    if timer is None:
        timer = skin._lifecycle_fit_timer = QTimer(skin)
        timer.setSingleShot(True)

        def _run(w=skin):
            try:
                if not w.isVisible():
                    return
                busy = getattr(w, "_lifecycle_fit_busy", None)
                if busy is not None and busy():
                    timer.start(delay_ms)
                    return
                from app.core.anchor_manager import anchor_manager
                anchor_manager().keep_on_screen(w, area=getattr(w, "_lifecycle_fit_area", None))
            except RuntimeError:
                pass

        timer.timeout.connect(_run)
    timer.start(delay_ms)


def complete_skin_switch(
    old_skin,
    new_skin,
    ctx: SwitchContext,
    *,
    is_current: Callable[[object], bool],
    place_initial: Callable[[], None],
    remember_position: Callable[[], bool],
    save_position: Callable[[], None],
    on_start: Optional[Callable[[object, Optional[Rect]], None]] = None,
    on_settle: Optional[Callable[[object, Optional[Rect]], None]] = None,
    carry: Optional[Callable[[], object]] = None,
    target_card_size: Optional[tuple[float, float]] = None,
) -> None:
    """
    Conclui a troca entre `old_skin` e `new_skin`:
    - Posiciona o cartão de `new_skin` na origem anterior (ou inicial)
    - Persiste a posição se "lembrar posição" estiver ativo
    - Executa `swap_skin_windows` preservando foco, desktop_mode e efeito escolhido
    - Permite iniciar `keep_on_screen` em paralelo (`on_start`) e confirmar ao assentar (`on_settle`)
    """
    if ctx.old_pos is not None:
        move_skin_origin(new_skin, ctx.old_pos.x(), ctx.old_pos.y())
        if remember_position():
            save_position()
    else:
        place_initial()

    def _start(skin=new_skin, area=ctx.old_area, was_visible=ctx.was_visible):
        if not was_visible or not is_current(skin) or on_start is None:
            return
        try:
            on_start(skin, area)
        except RuntimeError:
            pass

    def _after(skin=new_skin, area=ctx.old_area, was_visible=ctx.was_visible, t_size=target_card_size):
        if not is_current(skin):
            return
        try:
            if on_settle is not None:
                on_settle(skin, area)
                return
            if was_visible:
                from app.core.anchor_manager import anchor_manager
                anchor_manager().keep_on_screen(skin, area=area, target_size=t_size)
        except RuntimeError:
            pass

    swap_skin_windows(
        old_skin,
        new_skin,
        ctx.was_visible,
        after=_after,
        carry=carry,
        on_start=_start if on_start is not None else None,
    )


class BaseSkinController(AnimatedVisibilityMixin, QObject):
    """
    Classe base (Template Method) para controladores de widgets com múltiplas skins.

    Fornece por herança:
    - Sinais comuns (`skin_changed`, `configure_requested`, `desktop_mode_changed`)
    - Fluxo completo de `set_skin` com captura de monitor, preservação de posição e `keep_on_screen`
    - Camada de desktop (`set_desktop_mode` / `is_desktop_mode`)
    - Consulta/limpeza automática do lado de grupo ancorado (`group_side`)
    """

    WIDGET_CONFIG_KEY: str = ""
    ANCHOR_KEY: str = ""
    DEFAULT_SKIN: str = ""

    skin_changed = Signal(str)
    configure_requested = Signal()
    desktop_mode_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        self.skin: Any = None
        self.active_skin_name: str = self.DEFAULT_SKIN

    # --- Herança direta: camada de desktop e grupo ancorado ---

    def set_desktop_mode(self, enabled: bool):
        """"Fixar na área de trabalho" (menu do widget ou Hub): aplica com a onda de pontos, grava e avisa o Hub."""
        config_manager.set_widget_desktop_mode(self.WIDGET_CONFIG_KEY, bool(enabled))
        if self.skin is not None:
            self.skin.set_desktop_mode(enabled)
        self.desktop_mode_changed.emit(bool(enabled))

    def is_desktop_mode(self) -> bool:
        return bool(self.skin.desktop_mode_target()) if self.skin is not None else False

    def group_side(self) -> Optional[tuple[str, float]]:
        """Lado imposto por uma stack ancorada com "Igualar tamanho", ou None fora de grupo."""
        return resolve_group_side(
            self.ANCHOR_KEY,
            lambda: config_manager.get_widget_group_side(self.WIDGET_CONFIG_KEY),
            lambda side: config_manager.set_widget_group_side(self.WIDGET_CONFIG_KEY, side),
        )

    # --- Template Method: troca de skin ---

    def set_skin(self, skin_name: str):
        skin_cls = self._resolve_skin_class(skin_name)
        self.active_skin_name = skin_name
        config_manager.set_widget_active_skin(self.WIDGET_CONFIG_KEY, skin_name)

        old_skin = self.skin
        ctx = capture_switch_context(old_skin, self._is_shown)
        carried = self._snapshot_old_skin(old_skin, ctx)
        if old_skin is not None:
            self._disconnect_skin(old_skin)

        self.skin = self._create_skin(skin_cls, skin_name, old_skin, ctx)
        self._connect_skin(self.skin)
        self._restore_new_skin(self.skin, carried, old_skin, ctx)

        on_start, on_settle, carry = self._prepare_skin_transition(old_skin, self.skin, ctx)
        complete_skin_switch(
            old_skin,
            self.skin,
            ctx,
            is_current=lambda s: self.skin is s,
            place_initial=self._place_initial_skin,
            remember_position=self._is_position_remembered,
            save_position=self._save_current_position,
            on_start=on_start,
            on_settle=on_settle,
            carry=carry,
        )
        self._after_skin_switched(skin_name, old_skin, self.skin, ctx)
        self.skin_changed.emit(skin_name)

    # --- Sinais comuns a todas as skins ---

    def _connect_skin(self, skin):
        skin.configure_requested.connect(self.configure_requested.emit)
        skin.skin_switch_requested.connect(self.set_skin)
        skin.desktop_mode_changed.connect(self.set_desktop_mode)
        skin.close_requested.connect(self._handle_skin_close)

    def _disconnect_skin(self, skin):
        for sig, slot in (
            (skin.configure_requested, self.configure_requested.emit),
            (skin.skin_switch_requested, self.set_skin),
            (skin.desktop_mode_changed, self.set_desktop_mode),
            (skin.close_requested, self._handle_skin_close),
        ):
            try:
                sig.disconnect(slot)
            except Exception:
                pass

    # --- Ganchos (hooks) para subclasses ---

    def _resolve_skin_class(self, skin_name: str):
        raise NotImplementedError

    def _snapshot_old_skin(self, old_skin, ctx: SwitchContext) -> Any:
        return None

    def _create_skin(self, skin_cls, skin_name: str, old_skin, ctx: SwitchContext):
        return skin_cls()

    def _restore_new_skin(self, new_skin, carried: Any, old_skin, ctx: SwitchContext) -> None:
        pass

    def _prepare_skin_transition(self, old_skin, new_skin, ctx: SwitchContext):
        """Retorna `(on_start, on_settle, carry)`. Padrão: `keep_on_screen` ao iniciar e ao assentar."""
        if not ctx.was_visible:
            return None, None, None

        def _keep(skin, area):
            from app.core.anchor_manager import anchor_manager
            anchor_manager().keep_on_screen(skin, area=area)

        return _keep, _keep, None

    def _after_skin_switched(self, skin_name: str, old_skin, new_skin, ctx: SwitchContext) -> None:
        pass

    def _place_initial_skin(self) -> None:
        raise NotImplementedError

    def _is_position_remembered(self) -> bool:
        return False

    def _save_current_position(self) -> None:
        pass

    def _handle_skin_close(self) -> None:
        self.hide()
