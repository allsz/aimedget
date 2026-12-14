from PySide6.QtCore import QRect, QTimer, Signal
from PySide6.QtWidgets import QApplication
from app.core.config_manager import config_manager
from app.core.skin_lifecycle import BaseSkinController, SwitchContext
from app.core.widget_animator import animations_enabled
from app.services.media_worker import WindowsMediaWorker
from app.widgets.music.auto_open_guard import AutoOpenDismissal
from app.widgets.music.skins.vinyl_skin import VinylMusicSkin
from app.widgets.music.skins.fullcover_skin import FullCoverSkin
from app.widgets.music.skins.ripple_skin import RippleSkin
from app.widgets.music.skins.capa_empilhada_skin import CapaEmpilhadaSkin


class MusicWidgetController(BaseSkinController):
    """
    Controlador do Music Widget:
    - Instancia o `WindowsMediaWorker` (único serviço em background).
    - Herda troca de skin, `desktop_mode`, preservação de posição e `keep_on_screen` de `BaseSkinController`.
    - Conecta os sinais de mídia, comandos e carry-over específicos do Music.
    """
    WIDGET_CONFIG_KEY = "music_widget"
    ANCHOR_KEY = "music"
    DEFAULT_SKIN = "vinyl"

    scale_changed = Signal(object)
    manage_skins_requested = Signal()
    volume_wheel_requested = Signal(float)
    AVAILABLE_SKINS = {
        "vinyl": VinylMusicSkin,
        "fullcover": FullCoverSkin,
        "ripple": RippleSkin,
        "capa_empilhada": CapaEmpilhadaSkin,
        "capaEmpilhada": CapaEmpilhadaSkin,
    }

    def __init__(self, skin_name: str | None = None, media_worker: WindowsMediaWorker | None = None):
        super().__init__()
        self.media_worker = media_worker or WindowsMediaWorker()
        self.skin = None
        self.is_enabled = config_manager.is_music_enabled()
        # Controla se o widget foi aberto pelo usuário intencionalmente
        # e se alguma música já foi reproduzida nesta sessão de exibição
        self._manually_opened = False
        self._has_played_since_shown = False
        # Dispensa da abertura automática (usuário escondeu o widget com música em andamento)
        self._dismissal = AutoOpenDismissal()
        self._media_has_session = False
        self._media_playing = False
        saved_skin = config_manager.get_active_skin("vinyl")
        initial_skin = skin_name or saved_skin
        if initial_skin not in self.AVAILABLE_SKINS:
            initial_skin = "vinyl"
        initial_skin = self._resolve_active_skin(initial_skin)
        self.active_skin_name = initial_skin
        self.set_skin(initial_skin)

        # Timer de auto-hide com histerese (4 segundos de música pausada)
        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.setInterval(4000)
        self._auto_hide_timer.timeout.connect(self._on_auto_hide_timeout)

        # Monitora ciclo de vida de reprodução para suporte ao Launch Automático por detecção
        self.media_worker.media_updated.connect(self._handle_auto_launch_lifecycle)

    def _resolve_active_skin(self, skin_name: str) -> str:
        """Retorna a skin informada se estiver ativa no Hub; senão, a primeira skin ativa."""
        canon = CapaEmpilhadaSkin.canonical_skin_id(skin_name)
        active = config_manager.get_active_widget_skins()
        if canon in active:
            return skin_name
        for skin_id, _ in CapaEmpilhadaSkin.SKIN_MENU_ENTRIES:
            if skin_id in active and skin_id in self.AVAILABLE_SKINS:
                return skin_id
        return skin_name

    def ensure_active_skin_valid(self):
        """Fallback: se a skin em uso foi desativada no Hub, aplica a primeira skin ativa."""
        target = self._resolve_active_skin(self.active_skin_name)
        if target != self.active_skin_name:
            self.set_skin(target)

    def _resolve_skin_class(self, skin_name: str):
        return self.AVAILABLE_SKINS.get(skin_name, FullCoverSkin)

    def _snapshot_old_skin(self, old_skin, ctx: SwitchContext):
        if old_skin is None:
            return None
        return (
            old_skin.title_text,
            old_skin.artist_text,
            old_skin.is_playing,
            old_skin.current_time,
            old_skin.duration,
            old_skin._last_thumb_bytes,
            old_skin.provider,
        )

    def _connect_skin(self, skin):
        super()._connect_skin(skin)
        self.media_worker.media_updated.connect(skin.on_media_updated)
        skin.command_requested.connect(self.media_worker.send_command)
        skin.manage_skins_requested.connect(self.manage_skins_requested.emit)
        skin.volume_wheel_requested.connect(self.volume_wheel_requested.emit)
        repeat_signal = getattr(self.media_worker, "repeat_state_changed", None)
        if repeat_signal is not None:
            repeat_signal.connect(skin.on_repeat_state)
            skin.on_repeat_state(getattr(self.media_worker, "_last_repeat_ui", -1))
        caps_signal = getattr(self.media_worker, "transport_caps_changed", None)
        if caps_signal is not None:   # aleatório/repetir só aparecem se o player aceita mudá-los
            caps_signal.connect(skin.set_transport_caps)
        skin.set_transport_caps(*getattr(self.media_worker, "last_transport_caps", (True, True)))
        skin.scale_changed.connect(self._on_skin_scale_changed)

    def _disconnect_skin(self, skin):
        super()._disconnect_skin(skin)
        for sig, slot in (
            (self.media_worker.media_updated, skin.on_media_updated),
            (skin.command_requested, self.media_worker.send_command),
            (skin.manage_skins_requested, self.manage_skins_requested.emit),
            (skin.volume_wheel_requested, self.volume_wheel_requested.emit),
            (getattr(self.media_worker, "repeat_state_changed", None), skin.on_repeat_state),
            (getattr(self.media_worker, "transport_caps_changed", None), skin.set_transport_caps),
            (skin.scale_changed, self._on_skin_scale_changed),
        ):
            if sig is not None:
                try:
                    sig.disconnect(slot)
                except Exception:
                    pass

    def _restore_new_skin(self, new_skin, carried, old_skin, ctx: SwitchContext) -> None:
        if carried is not None:
            new_skin.on_media_updated(*carried)
            if ctx.was_visible:
                new_skin.skip_entrance()

    def _prepare_skin_transition(self, old_skin, new_skin, ctx: SwitchContext):
        # Cada skin do Music lembra o seu formato livre. Na tela, a nova nasce do tamanho da antiga para o "Carry over"
        # (efeito Mola) voar peças e mudar tamanho juntos, ou para o "Live settle" re-arranjar sem esticar retângulos.
        settle_to = None
        if old_skin is not None and ctx.was_visible and getattr(new_skin, "FREE_SHAPE", False) and animations_enabled():
            settle_to = new_skin.card_shape()
            r = old_skin.card_rect()
            s = float(new_skin.scale) or 1.0
            new_skin.set_card_shape(r.width() / s, r.height() / s)

        def _on_settle(skin, area, target=settle_to):
            from app.core.anchor_manager import anchor_manager
            if target is None:
                if area is not None:
                    anchor_manager().keep_on_screen(skin, area=area)
                return
            fit_w, fit_h = skin.screen_fit_shape(*target)
            skin.animate_shape_to(fit_w, fit_h, save=False)
            s = float(skin.scale) or 1.0
            anchor_manager().keep_on_screen(skin, area=area, target_size=(fit_w * s, fit_h * s))
            skin.schedule_screen_fit(area=area)

        carry = None
        if settle_to is not None:
            def carry(old=old_skin, skin=new_skin, target=settle_to, area=ctx.old_area):
                """Efeito "Mola": as peças voam e o tamanho anda junto (carry_over.py)."""
                from app.core.anchor_manager import anchor_manager
                from app.widgets.music.skins import carry_over
                final = skin.screen_fit_shape(*target)
                s = float(skin.scale) or 1.0

                def begin():
                    anchor_manager().keep_on_screen(skin, area=area, target_size=(final[0] * s, final[1] * s))

                return carry_over.build(old, skin, final, begin, lambda: skin.schedule_screen_fit(area=area))

        return None, (_on_settle if ctx.was_visible else None), carry

    def _place_initial_skin(self) -> None:
        self.restore_or_center_position()

    def _is_position_remembered(self) -> bool:
        return config_manager.is_music_position_remembered()

    def _save_current_position(self) -> None:
        if self.skin is not None:
            pos = self.skin.card_origin()
            config_manager.save_music_position(pos.x(), pos.y())

    def _handle_skin_close(self) -> None:
        self._on_skin_close_requested()

    def _on_skin_scale_changed(self, scale: float):
        self.scale_changed.emit(scale)

    def set_scale(self, scale: float | None):
        """Atualiza a escala da skin ativa e persiste a preferência."""
        config_manager.set_music_scale(scale)
        if self.skin:
            effective = config_manager.get_effective_music_scale(screen=self.skin.screen() if hasattr(self.skin, "screen") else None)
            self.skin.animate_scale_to(effective)   # anima (sem animações do Windows, vale na hora)
            self.skin.finish_interactive_resize()
        self.scale_changed.emit(scale)

    def apply_scale_live(self, scale: float):
        """Arraste do controle de tamanho: aplica na hora (sem mola, o ponteiro já é o movimento) e sem gravar."""
        if self.skin:
            self.skin.stop_scale_animation()
            self.skin.set_scale(scale, save_preference=False)

    def restore_or_center_position(self):
        """Restaura a posição favorita salva pelo usuário ou centraliza na tela primária."""
        if not self.skin:
            return
        self.settle()
        if config_manager.is_music_position_remembered():
            pos = config_manager.get_music_saved_position()
            card_w, card_h = self.skin._card_size()
            if pos is not None and self._is_position_on_screen(pos[0], pos[1], card_w, card_h):
                self.skin.move_card_to(pos[0], pos[1])
                return
        self.center_on_screen()

    def _is_position_on_screen(self, x: int, y: int, w: int, h: int) -> bool:
        """Verifica se uma porção substancial do widget estará visível em monitores ativos."""
        app = QApplication.instance()
        if not app:
            return True
        widget_rect = QRect(x, y, max(1, w), max(1, h))
        for screen in app.screens():
            inter = screen.geometry().intersected(widget_rect)
            if inter.width() >= min(w, 60) and inter.height() >= min(h, 60):
                return True
        return False

    def center_on_screen(self):
        app = QApplication.instance()
        if app and app.primaryScreen() and self.skin:
            self.settle()
            # Coordenadas virtuais: com o monitor primário fora da origem (ex.: à direita de outro), x/y não são 0
            screen = app.primaryScreen().geometry()
            card_w, card_h = self.skin._card_size()
            x = screen.x() + (screen.width() - card_w) // 2
            y = screen.y() + (screen.height() - card_h) // 2
            self.skin.move_card_to(x, y)

    def set_enabled(self, enabled: bool):
        """Ativa ou desativa o módulo do Music Widget pelo Hub."""
        self.is_enabled = enabled
        self._dismissal.clear()
        config_manager.set_music_enabled(enabled)
        if not enabled:
            self._auto_hide_timer.stop()
            self.hide()
        else:
            if config_manager.is_auto_launch_enabled():
                last_is_playing = getattr(self.media_worker, "_last_is_playing", False)
                last_title = getattr(self.media_worker, "_last_title", "")
                if last_is_playing and last_title and last_title != "Nenhuma mídia ativa":
                    self.restore_or_center_position()
                    self.show()
            else:
                self.restore_or_center_position()
                self.show()

    def start(self):
        """
        Ponto de entrada do ciclo de vida:
        - Se widget estiver desativado: permanece recolhido.
        - Se launch_mode == 'auto': permanece em standby até que reprodução ativa seja detectada.
        - Se launch_mode == 'manual': abre o widget imediatamente na tela.
        """
        if not self.is_enabled:
            return

        if config_manager.is_auto_launch_enabled():
            # Standby: só abre se já houver música tocando ativamente no momento da inicialização
            last_is_playing = getattr(self.media_worker, "_last_is_playing", False)
            last_title = getattr(self.media_worker, "_last_title", "")
            if last_is_playing and last_title and last_title != "Nenhuma mídia ativa":
                self.show()
        else:
            self.show()

    def _handle_auto_launch_lifecycle(
        self,
        title: str,
        artist: str,
        is_playing: bool,
        pos: float,
        dur: float,
        thumb_bytes: bytes,
        provider: str = "generic",
    ):
        """Gerencia exibição/ocultação dinâmica baseada em auto_launch e auto_hide."""
        has_media = bool(title) and title != "Nenhuma mídia ativa"
        self._media_has_session = has_media
        self._media_playing = bool(is_playing and has_media)
        self._dismissal.observe(has_media, self._media_playing, self._current_source())

        if not self.is_enabled:
            return

        auto_launch = config_manager.is_auto_launch_enabled()
        auto_hide = config_manager.is_auto_hide_enabled()

        has_active_music = is_playing and title != "Nenhuma mídia ativa"
        if has_active_music:
            self._auto_hide_timer.stop()
            self._has_played_since_shown = True
            # Se uma música tocou, a abertura manual cumpriu seu papel de espera
            self._manually_opened = False

            # Nível C (Work Adventure, Kick, vídeos...): aparece se o usuário abrir o widget, mas nunca o abre sozinho
            auto_open_ok = getattr(self.media_worker, "current_auto_open_ok", True)
            if auto_launch and auto_open_ok and self.skin and not self._is_shown() and not self._dismissal.active:
                if not self.is_hiding():
                    self.restore_or_center_position()
                self.show()
        else:
            # Ausência de reprodução ativa (música pausada ou nenhuma mídia)
            # Se foi aberto manualmente e nenhuma música tocou ainda, respeita a intenção do usuário e NÃO fecha!
            if self._manually_opened and not self._has_played_since_shown:
                self._auto_hide_timer.stop()
                return

            if auto_hide:
                if title == "Nenhuma mídia ativa":
                    self._auto_hide_timer.stop()
                    # Só oculta se o widget já estava aberto após ter tocado alguma música
                    if self._has_played_since_shown and self._is_shown():
                        self.hide(soft=True)
                elif not is_playing and self._is_shown():
                    # Pausado após reprodução: inicia contagem regressiva de tolerância de 4s
                    if self._has_played_since_shown and not self._auto_hide_timer.isActive():
                        self._auto_hide_timer.start()
            else:
                self._auto_hide_timer.stop()

    def _on_auto_hide_timeout(self):
        if config_manager.is_auto_hide_enabled() and self._is_shown():
            if not self._manually_opened or self._has_played_since_shown:
                self.hide(soft=True)

    def on_auto_hide_changed(self, enabled: bool):
        """Reage imediatamente à alteração da preferência de auto-hide no Hub."""
        if not self.is_enabled:
            return
        if enabled:
            # Se foi aberto manualmente sem música, continua aberto
            if self._manually_opened and not self._has_played_since_shown:
                return

            last_is_playing = getattr(self.media_worker, "_last_is_playing", False)
            last_title = getattr(self.media_worker, "_last_title", "")
            if (not last_is_playing or last_title == "Nenhuma mídia ativa") and self._is_shown():
                if self._has_played_since_shown and not self._auto_hide_timer.isActive():
                    self._auto_hide_timer.start()
        else:
            self._auto_hide_timer.stop()

    def on_auto_launch_changed(self, enabled: bool):
        """Reage imediatamente à alteração da preferência de abertura automática no Hub."""
        self._dismissal.clear()
        if not self.is_enabled:
            return
        if enabled:
            last_is_playing = getattr(self.media_worker, "_last_is_playing", False)
            last_title = getattr(self.media_worker, "_last_title", "")
            has_active = last_is_playing and last_title and (last_title != "Nenhuma mídia ativa")
            if not has_active and self._is_shown():
                # Só fecha se não foi aberto intencionalmente pelo usuário
                if not (self._manually_opened and not self._has_played_since_shown):
                    self._auto_hide_timer.stop()
                    self.hide()
        else:
            self._auto_hide_timer.stop()
            if self.skin and not self._is_shown():
                if not self.is_hiding():
                    self.restore_or_center_position()
                self.show()

    # --- Visibilidade animada ---

    def show(self, is_manual: bool = False):
        if is_manual:
            self._manually_opened = True
            self._has_played_since_shown = False
            self._auto_hide_timer.stop()
            self._dismissal.clear()  # o manual sempre vence
        self._animate_show()

    def _current_source(self) -> str:
        """Identificador do app/player de origem da mídia atual."""
        worker = self.media_worker
        return getattr(worker, "current_source_app_id", "") or getattr(worker, "_last_provider", "") or ""

    def _on_skin_close_requested(self):
        """"Fechar widget" no menu de contexto: mesmo caminho do atalho (a música atual não o reabre sozinha)."""
        self.hide(by_user=True)

    def hide(self, soft: bool = False, by_user: bool = False):
        """
        Oculta com animação. `soft=True` (timeout sem música) usa a saída mais lenta.
        `by_user=True` (atalho): se há uma sessão de escuta, a abertura automática fica suspensa
        até ela terminar, para o widget não reaparecer porque "a música está tocando".
        """
        if by_user and self._media_has_session:
            self._dismissal.dismiss(self._current_source(), self._media_playing)
        self._auto_hide_timer.stop()
        self._manually_opened = False
        self._has_played_since_shown = False
        self._animate_hide(soft)
