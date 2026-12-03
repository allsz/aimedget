from PySide6.QtCore import QObject, QRect, QTimer, Signal
from PySide6.QtWidgets import QApplication
from app.core.config_manager import config_manager
from app.core.widget_animator import AnimatedVisibilityMixin, animations_enabled, swap_skin_windows
from app.services.media_worker import WindowsMediaWorker
from app.widgets.music.auto_open_guard import AutoOpenDismissal
from app.widgets.music.skins.vinyl_skin import VinylMusicSkin
from app.widgets.music.skins.fullcover_skin import FullCoverSkin
from app.widgets.music.skins.ripple_skin import RippleSkin
from app.widgets.music.skins.capa_empilhada_skin import CapaEmpilhadaSkin


class MusicWidgetController(AnimatedVisibilityMixin, QObject):
    """
    Controlador do Music Widget:
    - Instancia o `WindowsMediaWorker` (único serviço em background).
    - Gerencia a skin ativa (`VinylMusicSkin`, `FullCoverSkin`, `RippleSkin` ou `CapaEmpilhadaSkin`) preservando estado de mídia e posição na tela.
    - Conecta os sinais de mídia, comandos e troca de skin.
    - Suporta memorização da posição favorita na tela persistida via ConfigManager.
    """
    skin_changed = Signal(str)
    configure_requested = Signal()   # "Configurar" no menu do widget
    scale_changed = Signal(object)

    manage_skins_requested = Signal()
    volume_wheel_requested = Signal(float)
    desktop_mode_changed = Signal(bool)   # o widget foi (ou saiu) para a área de trabalho: o Hub acompanha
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

    def set_skin(self, skin_name: str):
        skin_cls = self.AVAILABLE_SKINS.get(skin_name, FullCoverSkin)
        self.active_skin_name = skin_name
        config_manager.set_active_skin(skin_name)
        old_skin = self.skin
        old_pos = None
        old_area = None
        was_visible = False
        last_state = None

        if old_skin is not None:
            running = getattr(old_skin, "_skin_switch_overlay", None)
            if running is not None:      # troca no meio de outra: a anterior assenta antes de medir a antiga
                try:
                    running.finish()
                except RuntimeError:
                    pass
            old_pos = old_skin.card_origin()   # posição do CARTÃO: a skin nova pode ter margem diferente
            was_visible = self._is_shown()
            if was_visible:
                from app.core.anchor_manager import anchor_manager
                old_area = anchor_manager().screen_area_of(old_skin)
            last_state = (
                old_skin.title_text,
                old_skin.artist_text,
                old_skin.is_playing,
                old_skin.current_time,
                old_skin.duration,
                old_skin._last_thumb_bytes,
                old_skin.provider,
            )
            try:
                self.media_worker.media_updated.disconnect(old_skin.on_media_updated)
                old_skin.command_requested.disconnect(self.media_worker.send_command)
                old_skin.skin_switch_requested.disconnect(self.set_skin)
                old_skin.manage_skins_requested.disconnect(self.manage_skins_requested.emit)
                old_skin.close_requested.disconnect(self._on_skin_close_requested)
                old_skin.configure_requested.disconnect(self.configure_requested.emit)
                old_skin.volume_wheel_requested.disconnect(self.volume_wheel_requested.emit)
                repeat_signal = getattr(self.media_worker, "repeat_state_changed", None)
                if repeat_signal is not None:
                    repeat_signal.disconnect(old_skin.on_repeat_state)
                caps_signal = getattr(self.media_worker, "transport_caps_changed", None)
                if caps_signal is not None:
                    caps_signal.disconnect(old_skin.set_transport_caps)
                old_skin.scale_changed.disconnect(self._on_skin_scale_changed)
                old_skin.desktop_mode_changed.disconnect(self.set_desktop_mode)
            except Exception:
                pass

        self.skin = skin_cls()
        self.media_worker.media_updated.connect(self.skin.on_media_updated)
        self.skin.command_requested.connect(self.media_worker.send_command)
        self.skin.skin_switch_requested.connect(self.set_skin)
        self.skin.manage_skins_requested.connect(self.manage_skins_requested.emit)
        self.skin.close_requested.connect(self._on_skin_close_requested)
        self.skin.configure_requested.connect(self.configure_requested.emit)
        self.skin.volume_wheel_requested.connect(self.volume_wheel_requested.emit)
        repeat_signal = getattr(self.media_worker, "repeat_state_changed", None)
        if repeat_signal is not None:
            repeat_signal.connect(self.skin.on_repeat_state)
            self.skin.on_repeat_state(getattr(self.media_worker, "_last_repeat_ui", -1))
        caps_signal = getattr(self.media_worker, "transport_caps_changed", None)
        if caps_signal is not None:   # aleatório/repetir só aparecem se o player aceita mudá-los
            caps_signal.connect(self.skin.set_transport_caps)
        self.skin.set_transport_caps(*getattr(self.media_worker, "last_transport_caps", (True, True)))
        self.skin.scale_changed.connect(self._on_skin_scale_changed)
        self.skin.desktop_mode_changed.connect(self.set_desktop_mode)   # a skin nova já nasce na camada gravada

        if last_state is not None:
            self.skin.on_media_updated(*last_state)
            if was_visible:
                self.skin.skip_entrance()

        # Cada skin lembra o seu tamanho. Na tela, a nova nasce do tamanho da antiga (o efeito de troca vê dois
        # cartões iguais, nada é esticado) e depois vai ao dela re-arranjando ao vivo, como no canto do widget.
        # Protótipo: mockups/skin-size-memory-switch.html ("Live settle").
        settle_to = None
        if old_skin is not None and was_visible and getattr(self.skin, "FREE_SHAPE", False) and animations_enabled():
            settle_to = self.skin.card_shape()
            r = old_skin.card_rect()
            s = float(self.skin.scale) or 1.0
            self.skin.set_card_shape(r.width() / s, r.height() / s)

        if old_pos is not None:
            self.skin.move_card_to(old_pos.x(), old_pos.y())
            if config_manager.is_music_position_remembered():
                config_manager.save_music_position(old_pos.x(), old_pos.y())
        else:
            self.restore_or_center_position()

        def _settle(skin=self.skin, target=settle_to, area=old_area):
            if self.skin is not skin:
                return
            try:
                from app.core.anchor_manager import anchor_manager
                if target is None:
                    if area is not None:
                        anchor_manager().keep_on_screen(skin, area=area)
                    return
                # Vai ao tamanho dela, mas só até onde as figurinhas cabem no monitor (o lembrado não muda).
                # Já inicia o deslize para dentro do monitor original em paralelo com o crescimento.
                fit_w, fit_h = skin.screen_fit_shape(*target)
                skin.animate_shape_to(fit_w, fit_h, save=False)
                s = float(skin.scale) or 1.0
                anchor_manager().keep_on_screen(skin, area=area, target_size=(fit_w * s, fit_h * s))
                skin.schedule_screen_fit(area=area)
            except RuntimeError:
                pass

        carry = None
        if settle_to is not None:
            def carry(old=old_skin, skin=self.skin, target=settle_to, area=old_area):
                """Efeito "Mola": as peças voam e o tamanho anda junto (carry_over.py)."""
                from app.core.anchor_manager import anchor_manager
                from app.widgets.music.skins import carry_over
                final = skin.screen_fit_shape(*target)
                s = float(skin.scale) or 1.0

                def begin():
                    anchor_manager().keep_on_screen(skin, area=area, target_size=(final[0] * s, final[1] * s))

                return carry_over.build(old, skin, final, begin, lambda: skin.schedule_screen_fit(area=area))

        swap_skin_windows(old_skin, self.skin, was_visible, after=_settle, carry=carry)

        self.skin_changed.emit(skin_name)

    def set_desktop_mode(self, enabled: bool):
        """"Fixar na área de trabalho" (menu do widget ou Hub): aplica com a onda de pontos, grava e avisa o Hub."""
        config_manager.set_widget_desktop_mode("music_widget", bool(enabled))
        if self.skin:
            self.skin.set_desktop_mode(enabled)
        self.desktop_mode_changed.emit(bool(enabled))

    def is_desktop_mode(self) -> bool:
        return bool(self.skin.desktop_mode_target()) if self.skin else False

    def _on_skin_scale_changed(self, scale: float):
        self.scale_changed.emit(scale)

    def set_scale(self, scale: float | None):
        """Atualiza a escala da skin ativa e persiste a preferência."""
        config_manager.set_music_scale(scale)
        if self.skin:
            effective = config_manager.get_effective_music_scale(screen=self.skin.screen() if hasattr(self.skin, "screen") else None)
            self.skin.animate_scale_to(effective)   # anima (sem animações do Windows, vale na hora)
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
