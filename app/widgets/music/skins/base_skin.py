import time
from PySide6.QtCore import Qt, QPoint, QPointF, QRectF, Signal
from PySide6.QtGui import QImage, QPixmap, QAction, QIcon, QPainter, QPen, QColor, QBrush, QCursor
from PySide6.QtWidgets import QWidget, QMenu
from app.core.typography import init_app_font
from app.core.anchor_manager import anchor_bar_items, anchor_manager
from app.core.config_manager import config_manager
from app.core.widget_animator import AnimatedSkinMixin, animations_enabled
from app.core.window_occlusion import window_occlusion_watcher
from app.core import desktop_layer
from app.core.desktop_pin import DesktopPinMixin
from app.core.scale_animator import ScaleAnimator
from app.core.position_glide import glide_widget_to
from app.core.refresh_rate import refresh_interval_ms
from app.core.i18n import t
from app.services.repeat_modes import next_repeat_mode
from app.core.colorimetry import (
    ThemePalette,
    get_default_palette,
    extract_palette_from_image,
    lerp_palette,
    palettes_are_close,
)
from app.ui_components.fluent_menu import FluentMusicMenu
from app.ui_components.menu_action_bar import ActionBarItem
from app.ui_components.resize_grip import (
    GripInk,
    ResizeCursorMixin,
    _HTCLIENT,
    _WM_SETCURSOR,
    _apply_win32_cursor,
    _win32_cursor_handle,
)
from app.widgets.music.skins.idle_cache import IdleCache
from app.widgets.music.skins.orb_magnet import OrbMagnet
from app.widgets.music.skins.free_layout import SNAP_PX, LayoutMotion, clamp_shape


class BaseMusicSkin(ResizeCursorMixin, DesktopPinMixin, AnimatedSkinMixin, QWidget):
    """
    Classe base para qualquer Skin do Music Widget.
    Fornece:
    - Configuração de janela flutuante transparente sem bordas
    - Sinal unificado `command_requested(action, value)` para enviar comandos ao MediaWorker
    - Sinal `skin_switch_requested(skin_name)` e menu de contexto (clique direito) para alternar skins
    - Sinal `scale_changed(scale)` para ajustes dinâmicos de proporção de resolução
    - Estado comum de faixa (título, artista, duração, tempo atual, capa do álbum e paleta adaptativa)
    """
    command_requested = Signal(str, object)
    skin_switch_requested = Signal(str)
    manage_skins_requested = Signal()
    close_requested = Signal()   # "Fechar widget" no menu de contexto
    configure_requested = Signal()   # "Configurar": abre o Hub na página do Music
    volume_wheel_requested = Signal(float)  # entalhes da roda (+ = sobe, fracionário em touchpads)
    desktop_mode_changed = Signal(bool)     # "Fixar na área de trabalho" no menu (o controller aplica e grava)

    # Ordem canônica das skins no menu: (id, chave i18n do título)
    SKIN_MENU_ENTRIES = (
        ("vinyl", "skin_vinyl_title"),
        ("fullcover", "skin_fullcover_title"),
        ("ripple", "skin_ripple_title"),
        ("capa_empilhada", "skin_stacked_title"),
    )

    @staticmethod
    def canonical_skin_id(skin_id: str) -> str:
        """Normaliza aliases legados da Capa Empilhada para o id canônico."""
        return "capa_empilhada" if skin_id in ("stacked", "capaEmpilhada") else skin_id
    scale_changed = Signal(float)

    ANCHOR_KEY = "music"          # chave na ancoragem: a mesma em todas as skins (trocar de skin mantém o grupo)
    MIN_SAFE_SCALE: float = 0.35  # ~70% do baseline 0.50 (tamanho seguro e legível)
    MAX_SAFE_SCALE: float = 0.80  # ~160% do baseline 0.50 (proporção segura sem estourar limites)
    CARD_RADIUS: float = 44.0
    USES_APP_IDLE_BACKDROP: bool = False  # True em Vinyl, Full Cover e Ripple (Capa Empilhada tem paleta própria)
    # Resolução da barra de progresso: mais fina que a barra em qualquer escala (movimento subpixel continua suave),
    # mas tocando só se redesenha quando a barra ou o tempo exibido muda, não 60x/s.
    PLAYHEAD_STEPS: int = 2000

    IDLE_WAVE_DURATION_S: float = 0.52
    ORB_FRAME_S: float = 0.0135
    _idle_dirty: bool = True         # algo além dos orbes mudou desde o último quadro
    _idle_only: str | None = None    # "front" enquanto se fotografa a frente do cartão ocioso
    _grip_held: bool = False
    _occluded: bool = False
    _occluded_at: float = 0.0

    def is_occluded(self) -> bool:
        return self._occluded

    def set_occluded(self, occluded: bool):
        """Pausa o loop de animação enquanto a skin está 100% coberta por outras janelas opacas."""
        occluded = bool(occluded)
        if occluded == self._occluded:
            return
        self._occluded = occluded
        timer = getattr(self, "timer", None)
        now = time.perf_counter()
        if occluded:
            self._occluded_at = now
            if timer is not None:
                timer.stop()
            return
        if self.is_playing and self.duration > 0 and self._occluded_at > 0.0:
            self.current_time = min(self.duration, self.current_time + max(0.0, now - self._occluded_at))
        if hasattr(self, "last_tick"):
            self.last_tick = now
        if hasattr(self, "_last_idle_drift_at"):
            self._last_idle_drift_at = now
        if timer is not None and self.isVisible() and not self._carry_live:
            self._dozing = False
            self._idle_paced = False
            self._frame_req_at = now
            self._non_orb_req_at = now
            timer.setInterval(refresh_interval_ms(self))
            timer.start()
        if self.isVisible():
            self.update()

    def update(self, *args):
        """Todo pedido de quadro descarta as fotos do fundo ocioso, menos o dos orbes (`_update_orbs`)."""
        self._idle_dirty = True
        if self._occluded:
            return
        self._frame_requested()
        super().update(*args)

    def _update_orbs(self, wake: bool = True):
        if self._occluded:
            return
        if wake:
            self._frame_requested()
        else:
            self._frame_req_at = time.perf_counter()
            if self._dozing:
                self._wake_clock()
        super().update()

    # --- Cochilo do relógio: parado (pausado, nada animando), a skin não acorda 60x/s à toa ---
    # Depois de DOZE_AFTER_S sem pedir quadro, o relógio passa a bater a cada DOZE_MS (ou IDLE_DRIFT_MS = 20 FPS
    # quando só os orbes ociosos orbitam sem hover/ímã): o que mudar sozinho aparece logo e qualquer pedido de quadro
    # (`update`, hover, ímã, faixa, tamanho) volta na hora à taxa do monitor. Tocando, nunca cochila (o tempo da
    # faixa anda por `dt`). Sem `event()` em Python aqui: ele roda para todo evento e a coleta de lixo dentro dele
    # derrubava o processo nos testes.

    DOZE_AFTER_S: float = 0.5
    DOZE_MS: int = 200
    IDLE_DRIFT_MS: int = 50   # 20 FPS: casa com IDLE_DRIFT_INTERVAL sem acordar o relógio a 60/144 Hz à toa
    _dozing: bool = False
    _idle_paced: bool = False
    _frame_req_at: float = 0.0
    _non_orb_req_at: float = 0.0
    _doze_hooked: bool = False

    def is_dozing(self) -> bool:
        return self._dozing

    def is_idle_paced(self) -> bool:
        return self._idle_paced

    def _has_active_physics(self) -> bool:
        """Hook para subclasses com física própria (ex.: agulha ou scrubbing do Vinil) manterem a taxa do monitor."""
        return False

    def _can_idle_pace(self) -> bool:
        """True quando só a deriva lenta de 20 FPS dos orbes ociosos precisa rodar (sem hover, ímã ou transição)."""
        motion = getattr(self, "_motion", None)
        return (
            self._uses_idle_backdrop()
            and animations_enabled()
            and not self.is_playing
            and not self._is_resizing
            and not getattr(self, "is_dragging_bar", False)
            and not self._hovered
            and self._orb_magnet.state() is None
            and not getattr(self, "_idle_trans_active", False)
            and not self._layout_tick()
            and palettes_are_close(self.current_palette, self.target_palette)
            and not (motion is not None and motion.busy)
            and not self._has_active_physics()
        )

    def _frame_requested(self):
        now = time.perf_counter()
        self._frame_req_at = now
        self._non_orb_req_at = now
        if self._dozing or self._idle_paced:
            self._wake_clock()

    def _wake_clock(self):
        self._dozing = False
        self._idle_paced = False
        timer = getattr(self, "timer", None)
        if timer is not None and timer.isActive():
            if hasattr(self, "last_tick"):
                self.last_tick = time.perf_counter()   # o cochilo não vira um `dt` grande
            timer.setInterval(refresh_interval_ms(self))

    def _doze_check(self):
        """Depois de cada quadro do relógio: reduz para 20 FPS na deriva ociosa ou para DOZE_MS quando parado."""
        if self._idle_paced:
            if not self._can_idle_pace():
                self._wake_clock()
            return
        if self._dozing or self.is_playing or self._is_resizing or getattr(self, "is_dragging_bar", False):
            return
        now = time.perf_counter()
        timer = getattr(self, "timer", None)
        if timer is None or not timer.isActive():
            return
        if self._can_idle_pace() and now - self._non_orb_req_at >= self.DOZE_AFTER_S:
            self._idle_paced = True
            timer.setInterval(self.IDLE_DRIFT_MS)
            return
        if now - self._frame_req_at < self.DOZE_AFTER_S:
            return
        self._dozing = True
        timer.setInterval(self.DOZE_MS)

    # --- Peças da troca de skin "Carry over" (carry_over.py) ---
    # Com `_carry_part` a skin pinta só uma peça: "bg", "back", "shade", "front", "title", "artist", "play" ou "bar".
    # `_carry_cover`: a capa está voando por fora, então nenhuma peça a pinta.

    _carry_part: str | None = None
    _carry_cover: bool = False
    _carry_live: bool = False

    def _draws(self, part: str) -> bool:
        return self._carry_part is None or self._carry_part == part

    def _sheet_radius(self, radius: float) -> float:
        """Fundo e vinheta sozinhos são pintados até os cantos: quem recorta é o cartão da troca, com outro raio."""
        return 0.0 if self._carry_part in ("bg", "shade") else radius

    def carry_ready(self) -> bool:
        """Parada o bastante para as peças voarem (sem troca de faixa, onda da capa ou arraste no meio)."""
        motion = getattr(self, "_motion", None)
        return not (self._is_resizing or getattr(self, "_idle_trans_active", False)
                    or (motion is not None and motion.busy))

    def carry_cover(self):
        """(retângulo no desenho, raio, ângulo em graus, âncora vertical do recorte) da capa."""
        raise NotImplementedError

    def skip_entrance(self):
        """Recém-montada numa troca de skin: já nasce com as cores da capa, sem transição própria."""
        self.current_palette = self.target_palette

    def carry_freeze(self):
        """Invisível por baixo da troca: para o relógio e a pintura (o formato anda sem refazer o fundo)."""
        self._carry_live = True
        self._carry_t0 = time.perf_counter()
        timer = getattr(self, "timer", None)
        if timer is not None:
            timer.stop()
        self.setUpdatesEnabled(False)

    def carry_thaw(self):
        if not self._carry_live:
            return
        self._carry_live = False
        now = time.perf_counter()
        self._carry_resumed(now - self._carry_t0)
        if hasattr(self, "last_tick"):
            self.last_tick = now
        self.setUpdatesEnabled(True)
        timer = getattr(self, "timer", None)
        if timer is not None and self.isVisible():
            self._dozing = False
            self._idle_paced = False
            self._frame_req_at = now
            self._non_orb_req_at = now   # volta acordado, na taxa do monitor
            timer.setInterval(refresh_interval_ms(self))
            timer.start()
        self.repaint()      # o quadro certo já está pronto quando a janela reaparece

    def _carry_resumed(self, paused_s: float):
        """Skins com animação marcada por hora de início a empurram pelo tempo parado."""

    def _uses_idle_backdrop(self) -> bool:
        """True quando a skin usa o fundo ocioso reativo ao tema do app (sem capa de álbum)."""
        return self.USES_APP_IDLE_BACKDROP and (self.album_pixmap is None or self.album_pixmap.isNull())

    @staticmethod
    def _ease_in_out_cubic(t: float) -> float:
        t = max(0.0, min(1.0, t))
        return 4.0 * t * t * t if t < 0.5 else 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0

    @staticmethod
    def _ease_out_cubic(t: float) -> float:
        t = max(0.0, min(1.0, t))
        return 1.0 - (1.0 - t) ** 3

    def _idle_wave_state(self) -> tuple[float, float, float, bool, bool]:
        """
        Estado unificado da onda Idle ↔ Capa (Play-Button / Disc-Center Origin Wave + Hide & Reveal):
        retorna `(p, text_alpha, text_dy, show_cover_content, use_dark_ink)`.
        `p=0.0` é ocioso puro; `p=1.0` é capa completa.
        """
        if not self.USES_APP_IDLE_BACKDROP:
            return (1.0, 1.0, 0.0, True, False)
        from app.widgets.music.skins.idle_backdrop import current_idle_hub
        is_light = not current_idle_hub().is_dark
        if not getattr(self, "_idle_trans_active", False):
            if self._uses_idle_backdrop():
                return (0.0, 1.0, 0.0, False, is_light)
            return (1.0, 1.0, 0.0, True, False)

        p = max(0.0, min(1.0, getattr(self, "_idle_trans_p", 0.0)))
        if p < 0.34:
            k = self._ease_out_cubic(p / 0.34)
            return (p, 1.0 - k, -10.0 * k, False, is_light)
        if p < 0.48:
            return (p, 0.0, 0.0, True, False)
        k = self._ease_out_cubic((p - 0.48) / 0.52)
        return (p, k, 12.0 * (1.0 - k), True, False)

    def _idle_light_mode(self) -> bool:
        """True quando texto/controles devem usar tinta escura (só na metade ociosa em tema Claro)."""
        return self._idle_wave_state()[4]

    def _idle_play_button_t(self) -> float:
        """Progresso suavizado [0=ocioso âmbar, 1=capa branco] para o botão Play/Pause."""
        return self._ease_in_out_cubic(self._idle_wave_state()[0])

    @classmethod
    def _clip_origin_wave(cls, painter: QPainter, origin: QPointF, max_radius: float, p: float) -> None:
        """Recorta o painter em um círculo expandindo a partir de `origin`."""
        from PySide6.QtGui import QPainterPath
        r = max(0.5, max_radius * cls._ease_in_out_cubic(p))
        path = QPainterPath()
        path.addEllipse(origin, r, r)
        painter.setClipPath(path, Qt.ClipOperation.IntersectClip)

    def _idle_drift_tick(self, now: float) -> bool:
        """Avança a órbita lenta dos orbes ociosos a 20 FPS sempre que o fundo sem capa está visível."""
        if not self._uses_idle_backdrop() or not animations_enabled():
            return False
        from app.widgets.music.skins.idle_backdrop import IDLE_DRIFT_INTERVAL
        last = getattr(self, "_last_idle_drift_at", 0.0)
        if last == 0.0:
            self._last_idle_drift_at = now
            return False
        elapsed = now - last
        min_gap = IDLE_DRIFT_INTERVAL - 0.004 if self._idle_paced else IDLE_DRIFT_INTERVAL
        if elapsed < min_gap:
            return False
        self._last_idle_drift_at = now
        self._idle_phase_sec = getattr(self, "_idle_phase_sec", 0.0) + min(elapsed, 0.25)
        return True

    def _orb_cursor(self) -> tuple[float, float] | None:
        """O mouse em coordenadas do desenho, só dentro do cartão e com os orbes à vista."""
        if not self._hovered or not self._uses_idle_backdrop():
            return None
        pos = self.mapFromGlobal(QCursor.pos())
        x, y = (pos.x() - self.art_margin) / self.scale, (pos.y() - self.art_margin) / self.scale
        return (x, y) if 0.0 <= x <= self.canvas_w and 0.0 <= y <= self.canvas_h else None

    def _orb_magnet_tick(self, dt: float) -> bool:
        """Orbes ociosos puxados pelo mouse (orb_magnet.py); True pede um quadro."""
        if not self.USES_APP_IDLE_BACKDROP:
            return False
        if not animations_enabled():
            had = self._orb_magnet.state() is not None
            self._orb_magnet.reset()
            return had
        # No máximo ~60 quadros por segundo: em monitor de 144 Hz, repintar o Vinil a cada quadro tomaria quase um núcleo
        self._orb_wait += dt
        if self._orb_wait < self.ORB_FRAME_S:
            return False
        dt, self._orb_wait = min(self._orb_wait, 0.05), 0.0
        return self._orb_magnet.step(self._orb_cursor(), dt)

    def _on_cover_transition(self, had_cover: bool, has_cover: bool, exit_covers: dict | None = None) -> None:
        """Dispara a onda direta Idle ↔ Capa (sem jamais passar pelo azul legado)."""
        if not self.USES_APP_IDLE_BACKDROP:
            return
        # Fora da tela (ex.: a skin nova montada numa troca de skin, que recebe a capa antes de aparecer) não há onda:
        # ela entraria já visível, com os botões ainda no estilo ocioso (claros) por meio segundo
        live = animations_enabled() and self.isVisible()
        if not had_cover and has_cover:
            self.current_palette = self.target_palette
            self._idle_trans_target = 1.0
            if live:
                self._idle_trans_p = min(getattr(self, "_idle_trans_p", 0.0), 0.99)
                self._idle_trans_active = True
            else:
                self._idle_trans_p = 1.0
                self._idle_trans_active = False
        elif had_cover and not has_cover:
            self._idle_exit_palette = self.current_palette
            if exit_covers:
                self._idle_exit_covers = dict(exit_covers)
            self._idle_trans_target = 0.0
            if live:
                self._idle_trans_p = max(getattr(self, "_idle_trans_p", 1.0), 0.01)
                self._idle_trans_active = True
            else:
                self._idle_trans_p = 0.0
                self._idle_trans_active = False
                self._idle_exit_covers = {}

    def _idle_blend_tick(self, dt: float) -> bool:
        """Avança a onda Idle ↔ Capa (520 ms) em passos determinísticos de `dt`."""
        if not self.USES_APP_IDLE_BACKDROP or not getattr(self, "_idle_trans_active", False):
            return False
        target = getattr(self, "_idle_trans_target", 0.0 if self._uses_idle_backdrop() else 1.0)
        if not animations_enabled():
            self._idle_trans_p = target
            self._idle_trans_active = False
            if target == 0.0:
                self._idle_exit_covers = {}
            return True
        step = max(0.001, dt / self.IDLE_WAVE_DURATION_S)
        cur = getattr(self, "_idle_trans_p", target)
        if target > cur:
            cur = min(target, cur + step)
        else:
            cur = max(target, cur - step)
        self._idle_trans_p = cur
        if abs(cur - target) <= 0.001:
            self._idle_trans_p = target
            self._idle_trans_active = False
            if target == 0.0:
                self._idle_exit_covers = {}
        return True

    def _sync_playback_position(self, pos: float, dur: float, track_changed: bool, now: float) -> bool:
        """
        Acerta o tempo exibido com o que o player informou: salto na faixa nova ou em desvio grande, correção suave
        em desvio pequeno. Parado enquanto o usuário arrasta a barra ou logo após um seek enviado. True se mudou.
        """
        can_sync = (
            not self.is_dragging_bar
            and self.pressed_btn != "bar"
            and (now - self._last_seek_sent > 1.5)
        )
        if not (can_sync and (dur > 0 or track_changed)):
            return False
        if track_changed:
            self.current_time = min(self.duration, max(0.0, pos))
            return True
        drift = pos - self.current_time
        if abs(drift) > 1.5:
            self.current_time = min(self.duration, max(0.0, pos))
            return True
        if abs(drift) > 0.15:
            self.current_time = min(self.duration, max(0.0, self.current_time + drift * 0.35))
            return True
        return False

    def _on_tick(self):
        """Quadro das skins de capa (Capa Completa, Ecos): cores, onda do app e avanço da barra. Skins com mais
        movimento (Capa Empilhada) sobrescrevem; o vinil tem a própria física."""
        now = time.perf_counter()
        dt = min(0.05, now - self.last_tick)
        self.last_tick = now
        needs_update = False

        if not palettes_are_close(self.current_palette, self.target_palette):
            self.current_palette = lerp_palette(self.current_palette, self.target_palette, min(1.0, dt * 4.5))
            needs_update = True

        if self._track_motion_tick(now):   # troca de faixa animada (track_motion.py)
            needs_update = True

        drifted = self._idle_drift_tick(now)
        magnet_moved = self._orb_magnet_tick(dt)
        if magnet_moved or drifted:
            self._update_orbs(wake=magnet_moved)

        if self._idle_blend_tick(dt):
            needs_update = True

        if self._layout_tick():   # peças ainda deslizando para a faixa nova do formato livre
            needs_update = True

        if self._transport_tick(dt):   # aleatório/repetir aparecendo ou sumindo
            needs_update = True

        if self._bar_hover_tick(now):   # transição da barra de progresso no hover
            needs_update = True

        self.soundwave.update(dt, self.is_playing)
        if self.provider == "generic" and self.is_playing:
            needs_update = True

        if self.is_playing and not self.is_dragging_bar:
            if self.duration > 0:
                self.current_time = min(self.duration, self.current_time + dt)
            if self._playhead_moved():   # só quando a barra/o tempo exibido mudam (não 60x/s inteiro)
                needs_update = True

        if needs_update:
            self.update()

    def _track_motion_tick(self, now: float) -> bool:
        """Skins com troca de faixa animada (TrackMotionMixin) sobrescrevem; True pede um quadro."""
        return False

    def _bar_hover_tick(self, now: float) -> bool:
        """Skins com barra animada no hover (FreeCoverMixin) sobrescrevem; True pede um quadro."""
        return False

    def _playhead_moved(self) -> bool:
        """True se o segundo exibido ou a posição da barra mudou desde o último quadro pedido por ela."""
        dur = float(getattr(self, "duration", 0.0) or 0.0)
        cur = float(getattr(self, "current_time", 0.0) or 0.0)
        key = (int(cur), int(cur / dur * self.PLAYHEAD_STEPS) if dur > 0 else 0)
        if key == getattr(self, "_playhead_key", None):
            return False
        self._playhead_key = key
        return True

    # Formato livre (free_layout.py). Cada skin lembra o seu (`SHAPE_KEY`): trocar de skin traz o tamanho dela.
    # `LEGACY_SHAPE_KEY`: o formato antigo, dividido por Vinil, Capa Completa e Ecos, vale até a skin gravar o dela.
    FREE_SHAPE: bool = False
    SHAPE_KEY: str = "card_shape"
    LEGACY_SHAPE_KEY: str | None = None

    def __init__(self, base_width: int, base_height: int, scale: float | None = None):
        super().__init__()
        init_app_font()
        self.default_shape = (float(base_width), float(base_height))
        self.canvas_w = base_width
        self.canvas_h = base_height
        self.scale = scale if scale is not None else config_manager.get_effective_music_scale()
        if self.FREE_SHAPE:
            self.canvas_w, self.canvas_h = self._fit_shape(*self.wanted_shape())
        self._layout_motion = LayoutMotion()
        self._shape_anim = None
        # Margem transparente (px, nos 4 lados) em volta do cartão: a folga fixa do brilho de ancorado e, em skins com
        # figurinhas que passam da borda, o que elas pedirem a mais (ver _effective_art_margin)
        self.art_margin = self.ANCHOR_GLOW_ROOM

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.SubWindow
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(*self._window_size())
        self.setMouseTracking(True)
        self._init_animator()
        self._init_desktop_pin(config_manager.get_widget_desktop_mode("music_widget"))

        # Estado base da mídia
        self.title_text = "Nenhuma mídia ativa"
        self.artist_text = "O que vamos ouvir hoje?"
        self.duration = 222.0
        self.current_time = 0.0
        self.is_playing = False
        self.album_pixmap = None
        self._last_thumb_bytes = b""
        self.provider = "generic"

        # Interações de mouse e redimensionamento proporcional fluido
        self._drag_pos = QPoint()
        self._is_resizing = False
        self._resize_start_pos = QPoint()
        self._resize_start_scale = self.scale
        self._hovered = False
        self._resize_hovered = False
        self._grip_ink = GripInk(self)   # cor da alça pelo que está embaixo dela (ui_components/resize_grip.py)

        # Estado de Colorimetria Dinâmica (Passo 4)
        self.current_palette: ThemePalette = get_default_palette()
        self.target_palette: ThemePalette = get_default_palette()
        self._idle_phase_sec: float = 0.0
        self._orb_magnet = OrbMagnet()
        self._orb_wait: float = 0.0
        self._idle_cache = IdleCache()   # o que não muda entre os quadros dos orbes (idle_cache.py)
        self._last_idle_drift_at: float = 0.0
        self._idle_trans_p: float = 0.0 if self.USES_APP_IDLE_BACKDROP else 1.0
        self._idle_trans_target: float = self._idle_trans_p
        self._idle_trans_active: bool = False
        self._idle_exit_covers: dict = {}
        self._idle_exit_palette: ThemePalette | None = None
        self._idle_exit_title: str = ""
        self._idle_exit_artist: str = ""
        self._idle_exit_provider: str = "generic"

    # Faixa nova que segue "sem capa" por este tempo volta à capa padrão (antes disso, segura a anterior: evita piscar
    # o padrão nas trocas normais, em que a capa nova chega logo)
    DEFAULT_COVER_GRACE_S = 1.0

    def _note_cover_for_track(self):
        """A faixa atual recebeu uma capa própria (não é mais a da faixa anterior)."""
        self._cover_track_key = (self.title_text, self.artist_text)

    def _default_cover_due(self) -> bool:
        """
        Deve mostrar a capa padrão? Sim sem mídia, ou quando uma faixa nova chega explicitamente sem capa (ex.: vídeo
        do navegador, cujo quadro 16:9 o MediaWorker descarta) e nenhuma capa dela chegou depois da carência. Sem
        isso, a capa da música ANTERIOR ficaria ao lado do título novo até o fim da faixa.
        """
        if self.title_text == "Nenhuma mídia ativa":
            return True
        key = (self.title_text, self.artist_text)
        if getattr(self, "_cover_track_key", None) == key:
            return False
        now = time.monotonic()
        if getattr(self, "_no_cover_key", None) != key:
            self._no_cover_key = key
            self._no_cover_since = now
        return now - self._no_cover_since >= self.DEFAULT_COVER_GRACE_S

    def _update_and_cache_cover(self, thumb_bytes: bytes) -> bool:
        """
        Atualiza o QPixmap da capa e extrai automaticamente a nova paleta de cores dominante.
        Retém a capa anterior durante trocas rápidas de faixa para evitar piscadas.
        """
        if thumb_bytes and thumb_bytes != self._last_thumb_bytes:
            self._last_thumb_bytes = thumb_bytes
            img = QImage.fromData(thumb_bytes)
            if not img.isNull():
                had_cover = self.album_pixmap is not None and not self.album_pixmap.isNull()
                self.album_pixmap = QPixmap.fromImage(img)
                self.target_palette = extract_palette_from_image(img)
                self._on_cover_transition(had_cover, True)
                self._note_cover_for_track()
                return True
        elif not thumb_bytes and self._default_cover_due():
            if self._last_thumb_bytes:
                had_cover = self.album_pixmap is not None and not self.album_pixmap.isNull()
                self._idle_exit_provider = self.provider
                self._last_thumb_bytes = b""
                self.album_pixmap = None
                self.target_palette = get_default_palette()
                self._on_cover_transition(had_cover, False)
                return True
        return False

    def apply_preview_look(self):
        """
        Aparência desta skin na miniatura do Hub. Sem capa, as skins pintam o fundo ocioso (parado, ver
        `idle_backdrop.still_preview`); só uma skin com visual próprio sem capa precisa sobrescrever.
        """

    def on_media_updated(
        self,
        title: str,
        artist: str,
        is_playing: bool,
        pos: float,
        dur: float,
        thumb_bytes: bytes,
        provider: str = "generic",
    ):
        """Implementado pelas subclasses para reagir à atualização do WindowsMediaWorker."""
        raise NotImplementedError

    @staticmethod
    def _fmt_time(seconds: float) -> str:
        s = max(0, int(seconds))
        return f"{s // 60}:{s % 60:02d}"

    @staticmethod
    def _build_minimal_skin_icon(kind: str, is_dark: bool = True) -> QIcon:
        """Gera ícones vetoriais minimalistas adaptáveis ao tema ativo para o menu de contexto."""
        pm = QPixmap(32, 32)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        
        # Cor base adaptativa para modo Claro e Escuro
        c = QColor(255, 255, 255, 230) if is_dark else QColor(31, 30, 29, 230)
        c_sub = QColor(255, 255, 255, 120) if is_dark else QColor(31, 30, 29, 120)
        c_sub2 = QColor(255, 255, 255, 155) if is_dark else QColor(31, 30, 29, 155)
        c_sub3 = QColor(255, 255, 255, 95) if is_dark else QColor(31, 30, 29, 95)
        stacked_bg = QColor(255, 255, 255, 25) if is_dark else QColor(31, 30, 29, 20)

        if kind == "vinyl":
            p.setPen(QPen(c, 2.0))
            p.drawEllipse(QPointF(16, 16), 11, 11)
            p.setPen(QPen(c_sub, 1.4))
            p.drawEllipse(QPointF(16, 16), 6.5, 6.5)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawEllipse(QPointF(16, 16), 2.2, 2.2)
        elif kind == "fullcover":
            p.setPen(QPen(c, 2.0))
            p.drawRoundedRect(QRectF(4, 6, 24, 20), 5, 5)
            p.setPen(QPen(c_sub, 1.6))
            p.drawLine(8, 21, 24, 21)
        elif kind == "ripple":
            # Semiótica minimalista de ondas concêntricas com opacidade progressiva
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawEllipse(QPointF(16, 16), 2.2, 2.2)
            base_rgb = (255, 255, 255) if is_dark else (31, 30, 29)
            for r, alpha, w in ((5.2, 220, 1.8), (8.6, 155, 1.5), (12.0, 95, 1.3)):
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(base_rgb[0], base_rgb[1], base_rgb[2], alpha), w))
                p.drawEllipse(QPointF(16, 16), r, r)
        elif kind == "stacked":
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(c_sub3, 1.5))
            p.drawRoundedRect(QRectF(12, 8, 15, 16), 3.5, 3.5)
            p.setPen(QPen(c_sub2, 1.7))
            p.drawRoundedRect(QRectF(8, 7, 16, 18), 4.0, 4.0)
            p.setPen(QPen(c, 1.9))
            p.setBrush(stacked_bg)
            p.drawRoundedRect(QRectF(4, 6, 16, 19), 4.0, 4.0)
        elif kind == "pin":
            # Ícone minimalista de pin / fixar posição favorita na tela
            p.setPen(QPen(c, 1.8))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(16, 11), 5.5, 5.5)
            p.setPen(QPen(c, 2.0))
            p.drawLine(16, 16.5, 16, 24)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawEllipse(QPointF(16, 11), 2.2, 2.2)
        elif kind == "skins":
            # Grade 2x2 de quadrados arredondados: coleção de aparências
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(c, 1.9))
            p.drawRoundedRect(QRectF(5, 5, 9.5, 9.5), 2.5, 2.5)
            p.drawRoundedRect(QRectF(17.5, 5, 9.5, 9.5), 2.5, 2.5)
            p.drawRoundedRect(QRectF(5, 17.5, 9.5, 9.5), 2.5, 2.5)
            p.setPen(QPen(c_sub, 1.6))
            p.drawRoundedRect(QRectF(17.5, 17.5, 9.5, 9.5), 2.5, 2.5)
        elif kind == "scale":
            # Ícone minimalista de escala/redimensionamento proporcional
            p.setPen(QPen(c, 1.8))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(5, 5, 22, 22), 4, 4)
            p.setPen(QPen(c_sub, 1.4))
            p.drawRoundedRect(QRectF(11, 11, 10, 10), 2, 2)
        elif kind == "anchor":
            # Âncora: argola no topo, haste e braços curvos embaixo
            pen = QPen(c, 1.8)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(16, 7.5), 2.6, 2.6)
            p.drawLine(QPointF(16, 10.2), QPointF(16, 26))
            p.drawLine(QPointF(11.5, 14), QPointF(20.5, 14))
            p.drawArc(QRectF(7, 13, 18, 13), 200 * 16, 140 * 16)
        elif kind == "close":
            # X de pontas arredondadas, no mesmo traço (1,8-2 px) dos demais ícones do menu
            pen = QPen(c, 2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawLine(QPointF(9.5, 9.5), QPointF(22.5, 22.5))
            p.drawLine(QPointF(22.5, 9.5), QPointF(9.5, 22.5))
        elif kind == "configure":
            # Engrenagem: aro com 6 dentes curtos e furo central, no mesmo traço dos demais
            import math
            pen = QPen(c, 2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(16, 16), 6.5, 6.5)
            p.drawEllipse(QPointF(16, 16), 2.4, 2.4)
            for k in range(6):
                a = math.radians(k * 60)
                p.drawLine(QPointF(16 + 6.5 * math.cos(a), 16 + 6.5 * math.sin(a)),
                           QPointF(16 + 9.5 * math.cos(a), 16 + 9.5 * math.sin(a)))

        p.end()
        return QIcon(pm)

    # --- Cartão x janela (margem transparente para arte que passa da borda) ---

    def _card_size(self) -> tuple[int, int]:
        """Tamanho do CARTÃO em px de tela."""
        return int(round(self.canvas_w * self.scale)), int(round(self.canvas_h * self.scale))

    def _window_size(self) -> tuple[int, int]:
        """Tamanho da JANELA: o cartão mais a margem transparente (0 quando o tema não tem arte para fora)."""
        w, h = self._card_size()
        return w + 2 * self.art_margin, h + 2 * self.art_margin

    def card_rect(self) -> QRectF:
        """O cartão em coordenadas da janela."""
        w, h = self._card_size()
        return QRectF(self.art_margin, self.art_margin, w, h)

    def anchor_card_radius(self) -> float:
        """Raio dos cantos na tela. Um skin cuja borda não é um retângulo arredondado sobrescreve
        `anchor_card_path()` (contorno em coordenadas da janela) e o brilho de ancorado segue esse contorno."""
        return float(self.CARD_RADIUS) * float(self.scale)

    def card_pos(self, event) -> QPointF:
        """Posição do mouse em coordenadas do CARTÃO (a janela tem uma margem transparente em volta dele)."""
        m = float(self.art_margin)
        return event.position() - QPointF(m, m)

    def card_origin(self) -> QPoint:
        """Canto superior esquerdo do cartão na tela, sem o deslocamento da animação de surgir/sumir."""
        return self.rest_pos() + QPoint(self.art_margin, self.art_margin)

    def move_card_to(self, x: int, y: int):
        """Põe o CARTÃO em (x, y): as posições salvas e trocas de skin/tema falam do cartão, não da janela."""
        self.move(x - self.art_margin, y - self.art_margin)

    def glide_card_to(self, x: int, y: int):
        """Como move_card_to, mas com o widget na tela o cartão desliza do lugar atual até (x, y)."""
        glide_widget_to(self, x - self.art_margin, y - self.art_margin)

    def _wanted_art_margin(self) -> int:
        """Margem que o tema atual pede nesta escala. Skins com tema de figurinhas sobrescrevem."""
        return 0

    def anchor_sticker_info(self):
        """Retorna `(stickers, logical_w, logical_h)` se a skin tem figurinhas de tema, ou `None`."""
        return None

    def visual_bounds_rect(self, y_band: tuple[float, float] | None = None) -> QRectF:
        """
        Retângulo visual exato (cartão + pixels opacos das figurinhas) em coordenadas da janela.
        Quando `y_band=(top, bottom)` é passado, expande apenas esquerda/direita para figurinhas que cruzam a faixa.
        """
        card = self.card_rect()
        info = self.anchor_sticker_info()
        if not info:
            return card
        stickers, lw, lh = info
        if not stickers:
            return card
        from app.core.theme_art import visual_bounds
        return visual_bounds(stickers, card, lw, lh, y_band=y_band)

    ANCHOR_GLOW_ROOM = 16      # px de janela em volta do cartão enquanto o brilho de "ancorado" está aceso
    _anchor_room = False

    def _effective_art_margin(self) -> int:
        """
        Margem da janela: a do tema, e sempre pelo menos a folga do brilho de ancorado. A folga é fixa (não só com o
        brilho aceso): a janela é translúcida (layered no Windows) e, ao mudar de tamanho, mostra por um quadro a
        imagem antiga no tamanho novo, o cartão "pulando" ao ancorar. Pixels transparentes não pegam cliques.
        """
        wanted = self._wanted_art_margin()
        held = getattr(self, "_crossfade_min_margin", 0)
        if not self._glow_room:
            return max(wanted, held)
        from app.core.anchor_manager import shape_overhang
        if wanted > 0:
            return max(wanted + self.ANCHOR_GLOW_ROOM, held)
        return max(wanted, self.ANCHOR_GLOW_ROOM + shape_overhang(self), held)

    _glow_room = True

    def set_glow_room(self, enabled: bool):
        """Miniaturas do Hub (skins headless, nunca ancoradas) desligam a folga: a imagem é só o cartão e a arte."""
        self._glow_room = bool(enabled)
        self._apply_art_margin()

    def anchor_glow_room(self, on: bool):
        """O gerenciador de ancoragem avisa que o brilho acendeu/apagou; a folga já existe, então nada se move."""
        self._anchor_room = bool(on)
        self._apply_art_margin()

    def _apply_art_margin(self):
        """
        Confere a margem que o tema pede e, se mudou, redimensiona a janela mantendo o cartão exatamente onde está.
        Devolve True se a janela mudou.
        """
        wanted = self._effective_art_margin()
        if wanted == self.art_margin:
            return False
        old = self.art_margin
        self.art_margin = wanted
        self._resize_window_keeping_card(old)   # o cartão fica onde estava, sem um quadro fora do lugar
        self._update_hitboxes()
        if self.isVisible() and self.updatesEnabled():
            self.repaint()   # síncrono: envia UpdateLayeredWindow junto com o SetWindowPos (evita 1 frame deslocado)
        else:
            self.update()
        return True

    def _resize_window_keeping_card(self, old_margin: int):
        """
        A margem mudou de `old_margin` para `self.art_margin`: tamanho e posição da janela num passo só (antes era
        setFixedSize e depois move, e entre os dois o cartão aparecia um quadro deslocado: a "tremida" ao ancorar).
        Usa a posição de repouso, então vale também no meio da animação de surgir/sumir.
        """
        delta = self.art_margin - old_margin
        rest = self.rest_pos()
        w, h = self._window_size()
        animator = getattr(self, "animator", None)
        if animator is not None and hasattr(animator, "set_rest_geometry"):
            animator.set_rest_geometry(rest.x() - delta, rest.y() - delta, w, h)
        else:
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16777215, 16777215)
            self.setGeometry(rest.x() - delta, rest.y() - delta, w, h)
            self.setFixedSize(w, h)

    def set_scale(self, new_scale: float, save_preference: bool = True):
        """Aplica novo fator de escala ao widget e reposiciona os elementos."""
        new_scale = max(self.MIN_SAFE_SCALE, min(self.MAX_SAFE_SCALE, round(float(new_scale), 4)))
        if abs(self.scale - new_scale) < 0.00005:
            return
        self.scale = new_scale
        old_margin = self.art_margin
        self.art_margin = self._effective_art_margin()
        if self.art_margin != old_margin:   # a margem acompanha a escala: o canto do cartão não pode andar
            self._resize_window_keeping_card(old_margin)
        else:
            self.setFixedSize(*self._window_size())
        self._update_hitboxes()
        if save_preference:
            config_manager.set_music_scale(new_scale)
        if self.isVisible():
            anchor_manager().member_resized(self)   # num grupo, os vizinhos acompanham o tamanho novo
            if not self._is_resizing:
                self.schedule_screen_fit()          # texto maior = figurinhas mais longe do cartão
        self.scale_changed.emit(new_scale)
        self.update()

    def set_scale_auto(self):
        """Restaura a escala para o modo de detecção automática proporcional à tela."""
        config_manager.set_music_scale(None)
        auto_s = config_manager.get_effective_music_scale()
        self.animate_scale_to(auto_s)

    # --- Mudança de tamanho com movimento (automático, presets, troca de tela) ---

    def animate_scale_to(self, target: float, save_preference: bool = False):
        """
        Leva a escala até `target` com uma mola, em vez de trocar de tamanho no corte. Sem animações do Windows, com o
        widget oculto ou com a mudança minúscula, vale na hora. Cada quadro passa por `set_scale` (janela, vizinhos
        ancorados e sinais acompanham o tamanho).
        """
        target = max(self.MIN_SAFE_SCALE, min(self.MAX_SAFE_SCALE, round(float(target), 4)))
        if save_preference:
            config_manager.set_music_scale(target)   # grava já; os quadros intermediários não regravam
        if not animations_enabled() or not self.isVisible() or abs(self.scale - target) < 0.004:
            self.stop_scale_animation()
            self.set_scale(target, save_preference=False)
            return
        if getattr(self, "_scale_animator", None) is None:
            self._scale_animator = ScaleAnimator(self, lambda v: self.set_scale(v, save_preference=False), tolerance=0.0004)
        self._scale_animator.start(self.scale, target)

    def is_scale_animating(self) -> bool:
        """O tamanho do cartão ainda anda (a escala ou o formato livre): o alinhador da ancoragem espera."""
        anim = getattr(self, "_scale_animator", None)
        return (anim is not None and anim.is_active()) or self.is_shape_animating()

    def stop_scale_animation(self):
        """Interrompe a animação de tamanho onde está (o usuário assumiu o controle)."""
        anim = getattr(self, "_scale_animator", None)
        if anim is not None:
            anim.stop()
        if self._shape_anim is not None:
            self._shape_anim.stop()

    # --- Formato livre do cartão (Vinil, Capa Completa, Ecos; ver free_layout.py) ---

    def _fit_shape(self, w: float, h: float) -> tuple[float, float]:
        """Limites do formato desta skin. O Vinil sobrescreve (disco ao lado do texto precisa de largura)."""
        return clamp_shape(w, h)

    def card_shape(self) -> tuple[float, float]:
        """Largura e altura do cartão no desenho (960x540 = o 16:9 de antes)."""
        return float(self.canvas_w), float(self.canvas_h)

    def remembered_shape(self) -> tuple[float, float]:
        """O tamanho que esta skin lembra (o do canto do widget), ou o de sempre dela."""
        saved = config_manager.get_music_card_shape(self.SHAPE_KEY)
        if saved is None and self.LEGACY_SHAPE_KEY:
            saved = config_manager.get_music_card_shape(self.LEGACY_SHAPE_KEY)
        return saved or self.default_shape

    def set_group_side(self, side: tuple[str, float] | None):
        """Contrato polimórfico da ancoragem: grava/limpa o lado imposto pelo grupo sem alterar a memória da skin."""
        config_manager.set_music_group_side(side)

    def wanted_shape(self) -> tuple[float, float]:
        """
        O formato em que a skin deve ficar: o lembrado, mas, com o Music num grupo que igualou o tamanho, o lado do
        grupo vence (só enquanto agrupado; o lembrado não muda). Fora de grupo o registro do lado é esquecido.
        """
        from app.core.skin_lifecycle import resolve_group_side
        w, h = self.remembered_shape()
        side = resolve_group_side(
            self.ANCHOR_KEY,
            config_manager.get_music_group_side,
            self.set_group_side,
            in_group=self._in_anchor_group,
        )
        if side is None:
            return w, h
        s = float(self.scale) or 1.0
        return (side[1] / s, h) if side[0] == "w" else (w, side[1] / s)

    def _in_anchor_group(self) -> bool:
        from app.core.skin_lifecycle import in_anchor_group
        return in_anchor_group(self.ANCHOR_KEY)

    def has_custom_shape(self) -> bool:
        """O tamanho lembrado difere do de sempre (o menu só oferece "Tamanho padrão" nesse caso)."""
        if not self.FREE_SHAPE:
            return False
        w, h = self._fit_shape(*self.remembered_shape())
        dw, dh = self._fit_shape(*self.default_shape)
        return abs(w - dw) > 0.5 or abs(h - dh) > 0.5

    def reset_card_shape(self):
        """"Tamanho padrão": esquece o tamanho desta skin e volta ao de sempre com a mola (num grupo, o lado dele fica)."""
        if not self.FREE_SHAPE:
            return
        # Com formato antigo dividido, grava o de sempre (None faria o antigo voltar a valer)
        config_manager.set_music_card_shape(tuple(self.default_shape) if self.LEGACY_SHAPE_KEY else None,
                                            self.SHAPE_KEY)
        self.animate_shape_to(*self.screen_fit_shape(*self.wanted_shape()), save=False)
        self.schedule_screen_fit()

    def set_card_shape(self, w: float, h: float, save: bool = False):
        """Aplica o formato na hora: janela, áreas de clique e vizinhos ancorados acompanham."""
        if not self.FREE_SHAPE:
            return
        w, h = self._fit_shape(w, h)
        if abs(w - self.canvas_w) < 0.01 and abs(h - self.canvas_h) < 0.01:
            self.canvas_w, self.canvas_h = w, h
            if save:
                config_manager.set_music_card_shape((w, h), self.SHAPE_KEY)
            return
        self.canvas_w, self.canvas_h = w, h
        old_margin = self.art_margin
        self.art_margin = self._effective_art_margin()
        if self.art_margin != old_margin:
            self._resize_window_keeping_card(old_margin)
        else:
            self.setFixedSize(*self._window_size())
        self._update_hitboxes()
        if save:
            config_manager.set_music_card_shape((w, h), self.SHAPE_KEY)
        if self.isVisible():
            anchor_manager().member_resized(self)
        self.update()

    def is_shape_animating(self) -> bool:
        return self._carry_live or (self._shape_anim is not None and self._shape_anim.is_active())

    def animate_shape_to(self, w: float, h: float, save: bool = True):
        """Leva o formato até (w, h) com a mola de tamanho. Sem animações do Windows ou oculto, vale na hora."""
        if not self.FREE_SHAPE:
            return
        w, h = self._fit_shape(w, h)
        if save:
            config_manager.set_music_card_shape((w, h), self.SHAPE_KEY)   # grava já; os quadros do meio não regravam
        w0, h0 = self.card_shape()
        if not animations_enabled() or not self.isVisible() or (abs(w - w0) < 1.0 and abs(h - h0) < 1.0):
            if self._shape_anim is not None:
                self._shape_anim.stop()
            self.set_card_shape(w, h)
            return
        if self._shape_anim is not None and self._shape_anim.is_active():
            self._shape_anim.stop()
        self._shape_from, self._shape_to = (w0, h0), (w, h)
        if self._shape_anim is None:
            def apply(t: float):
                (a, b), (c, d) = self._shape_from, self._shape_to
                self.set_card_shape(a + (c - a) * t, b + (d - b) * t)
            self._shape_anim = ScaleAnimator(self, apply, tolerance=0.0008)
        self._shape_anim.start(0.0, 1.0)

    def match_card_size(self, target_w: float | None = None, target_h: float | None = None, animate: bool = False):
        """
        "Igualar tamanho" da ancoragem: com formato livre muda só a largura OU a altura (em px de tela, o cartão do
        vizinho), sem mexer no tamanho do texto. Skins sem formato livre seguem igualando pela escala.
        """
        if target_w is None and target_h is None:
            return
        if not self.FREE_SHAPE:
            base = float(self.canvas_w) if target_w is not None else float(self.canvas_h)
            scale = float(target_w if target_w is not None else target_h) / base
            if animate:
                self.animate_scale_to(scale, save_preference=True)
            else:
                self.set_scale(scale, save_preference=True)
            return
        # O lado do grupo vale para todas as skins enquanto o Music está agrupado; o tamanho lembrado de cada skin
        # não muda (ver wanted_shape)
        s = float(self.scale) or 1.0
        w, h = self.card_shape()
        if target_w is not None:
            w = float(target_w) / s
            self.set_group_side(("w", float(target_w)))
        if target_h is not None:
            h = float(target_h) / s
            self.set_group_side(("h", float(target_h)))
        if animate:
            self.animate_shape_to(w, h, save=False)
        else:
            self.set_card_shape(w, h)

    def _neighbor_card_sizes(self) -> list[tuple[float, float]]:
        """Largura e altura (px de tela) dos outros widgets visíveis: o canto gruda nelas ao redimensionar."""
        from app.core.anchor_manager import KNOWN_KEYS, card_rect
        mgr = anchor_manager()
        out = []
        for k in KNOWN_KEYS:
            w = mgr.window(k)
            if w is None or w is self or not w.isVisible():
                continue
            r = card_rect(w)
            out.append((float(r.r - r.l), float(r.b - r.t)))
        return out

    def _snapped_shape(self, w_px: float, h_px: float) -> tuple[float, float]:
        """O canto livre gruda (a `SNAP_PX` px) na largura/altura dos vizinhos e no 16:9 de sempre."""
        sizes = self._neighbor_card_sizes()
        snapped_w = snapped_h = False
        for ow, oh in sizes:
            if not snapped_w and abs(w_px - ow) <= SNAP_PX:
                w_px, snapped_w = ow, True
            if not snapped_h and abs(h_px - oh) <= SNAP_PX:
                h_px, snapped_h = oh, True
        if not snapped_w and not snapped_h:
            dw, dh = self.default_shape
            if abs(h_px - w_px * dh / dw) <= SNAP_PX:
                h_px = w_px * dh / dw
        return w_px, h_px

    # --- Aleatório / repetir só quando o player aceita ---

    can_shuffle: bool = True
    can_repeat: bool = True

    def set_transport_caps(self, shuffle: bool, repeat: bool):
        """
        O player atual aceita mudar aleatório e repetir? Botão que não faz nada é pior que nenhum botão: sem suporte
        (ex.: YouTube Music no navegador) eles somem com fade, e voltam quando um player que aceita assume.
        """
        shuffle, repeat = bool(shuffle), bool(repeat)
        if (shuffle, repeat) == (self.can_shuffle, self.can_repeat):
            return
        self.can_shuffle, self.can_repeat = shuffle, repeat
        if not (animations_enabled() and self.isVisible()):
            self._transport_alpha = {"shuffle": float(shuffle), "repeat": float(repeat)}
        if getattr(self, "hovered_btn", None) in ("shuffle", "repeat"):
            self.hovered_btn = None
        self._update_hitboxes()
        self.update()

    def transport_alpha(self, key: str) -> float:
        """Opacidade do botão aleatório/repetir (some/aparece em ~250 ms quando o suporte do player muda)."""
        return getattr(self, "_transport_alpha", {}).get(key, 1.0)

    def _transport_tick(self, dt: float) -> bool:
        alphas = getattr(self, "_transport_alpha", None)
        if alphas is None:
            alphas = self._transport_alpha = {"shuffle": 1.0, "repeat": 1.0}
        changed = False
        for key, on in (("shuffle", self.can_shuffle), ("repeat", self.can_repeat)):
            want = 1.0 if on else 0.0
            cur = alphas[key]
            if cur == want:
                continue
            if not animations_enabled():
                cur = want
            else:
                cur += (want - cur) * min(1.0, dt * 14.0)
                if abs(cur - want) < 0.01:
                    cur = want
            alphas[key] = cur
            changed = True
        return changed

    def _layout_tick(self) -> bool:
        """True enquanto peças do layout livre ainda deslizam/aparecem depois de uma troca de faixa de tamanho."""
        return self.FREE_SHAPE and self._layout_motion.busy()

    def get_resize_grip_margin(self) -> float:
        """
        Retorna o recuo seguro da alça em relação ao canto inferior direito da janela,
        calculado proporcionalmente ao raio de curvatura do card para evitar que os pontos
        vazem para fora da borda arredondada.
        """
        corner_r_canvas = getattr(self, "CARD_RADIUS", 44.0)
        corner_r_screen = corner_r_canvas * self.scale
        # Posiciona os pontos confortavelmente dentro da curva circular (recuo de ~54% do raio)
        return max(13.0, corner_r_screen * 0.54)

    def get_resize_grip_rect(self) -> QRectF:
        """Retorna a área de clique interativa para redimensionamento no canto inferior direito."""
        margin = self.get_resize_grip_margin()
        grip_size = max(28.0, margin + 16.0)
        card = self.card_rect()
        return QRectF(card.right() - grip_size, card.bottom() - grip_size, grip_size, grip_size)

    def is_in_resize_grip(self, pos: QPointF | QPoint) -> bool:
        """Verifica se a posição do ponteiro está sobre a área da alça."""
        return self.get_resize_grip_rect().contains(pos)

    def paint_resize_grip(self, painter: QPainter):
        """
        Desenha o indicador de redimensionamento no canto inferior direito (3 pontos diagonais, como no Timer).
        A cor vem do que está pintado embaixo dele (capa, gradiente, tema pastel): ver `GripInk`.
        Oculto quando não em hover ou não em redimensionamento ativo.
        """
        if self._carry_part is not None or not self._hovered and not self._is_resizing or self._grip_held:
            return

        painter.save()
        painter.resetTransform()

        from app.ui_components.resize_grip import paint_resize_grip
        alpha = 240 if self._resize_hovered else 145
        margin = self.get_resize_grip_margin()
        card = self.card_rect()
        paint_resize_grip(painter, self._grip_ink, card.right() - margin, card.bottom() - margin, alpha=alpha)

        painter.restore()

    def handle_resize_press(self, event) -> bool:
        """Inicia redimensionamento se o clique do mouse for na alça inferior direita."""
        if event.button() == Qt.MouseButton.LeftButton:
            if self.is_in_resize_grip(event.position()):
                self.stop_scale_animation()
                self._is_resizing = True
                self._resize_start_pos = event.globalPosition().toPoint()
                self._resize_start_scale = self.scale
                self._resize_start_shape = self.card_shape()
                # O monitor (e a folga) vale para o arraste inteiro: é o que tem mais do widget agora
                self._resize_room = anchor_manager().fit_room(self) if self.FREE_SHAPE else None
                return True
        return False

    def _braked_size(self, w_px: float, h_px: float) -> tuple[float, float]:
        """
        "Freio antes da borda" (mockups/widget-edge-stop-resize.html, estilo 01): o canto de baixo-direita para onde a
        figurinha mais de fora fica à folga da borda do monitor; nos últimos BRAKE_PX ele anda cada vez menos.
        """
        room = getattr(self, "_resize_room", None)
        if room is None:
            return w_px, h_px
        from app.core import edge_fit
        from app.core.anchor_manager import visual_overhang
        area, _ = room
        ov = visual_overhang(self)          # a de agora: figurinhas encolhem um pouco em cartões pequenos
        o = self.card_origin()
        return (edge_fit.brake(w_px, area.r - ov[2] - o.x()), edge_fit.brake(h_px, area.b - ov[3] - o.y()))

    # --- Sempre inteiro na tela (EdgeFit com as figurinhas) ---

    SCREEN_FIT_DELAY_MS = 120   # espera o tamanho parar de mudar (mola de escala, slider do Hub) antes de conferir

    def screen_fit_shape(self, w: float, h: float) -> tuple[float, float]:
        """
        O formato (w, h) do desenho limitado ao maior cartão cujas figurinhas cabem no monitor do widget, com a folga.
        Só para mostrar: o tamanho lembrado da skin não muda (como o lado do grupo em `wanted_shape`).
        """
        size = anchor_manager().max_card_size(self)
        if size is None:
            return w, h
        s = float(self.scale) or 1.0
        return self._fit_shape(min(w, size[0] / s), min(h, size[1] / s))

    def schedule_screen_fit(self, area=None):
        """Pede uma conferência de borda assim que o tamanho, a arte ou o monitor pararem de mudar."""
        if area is not None:
            self._preferred_screen_area = area
        timer = getattr(self, "_screen_fit_timer", None)
        if timer is None:
            from PySide6.QtCore import QTimer
            timer = self._screen_fit_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(self.SCREEN_FIT_DELAY_MS)
            timer.timeout.connect(self._run_screen_fit)
        timer.start()

    def _run_screen_fit(self):
        """
        Algo que não é o canto mudou o tamanho, a arte ou o monitor. Se as figurinhas não cabem no monitor, o cartão
        encolhe até caber (mola de formato, sem gravar); depois, se ainda passa da borda, desliza para dentro como ao
        soltar (SLIDE). Enquanto o usuário arrasta ou o tamanho ainda anda, espera.
        """
        if not self.isVisible() or anchor_manager().window(self.ANCHOR_KEY) is not self:
            return          # oculto, ou uma miniatura do Hub (nunca está na tela de verdade)
        if self._is_resizing or self.is_scale_animating():
            self.schedule_screen_fit()
            return
        if self.FREE_SHAPE:
            w, h = self.card_shape()
            fw, fh = self.screen_fit_shape(w, h)
            if fw < w - 0.5 or fh < h - 0.5:
                self.animate_shape_to(fw, fh, save=False)
                self.schedule_screen_fit()     # termina de encolher; a próxima conferência só desliza
                return
        area = getattr(self, "_preferred_screen_area", None)
        self._preferred_screen_area = None
        anchor_manager().keep_on_screen(self, area=area)

    def handle_resize_move(self, event) -> bool:
        """
        Canto arrastado. Formato livre: largura e altura seguem o ponteiro, cada uma por si (o texto não muda de
        tamanho), e grudam no tamanho dos vizinhos e no 16:9. Sem formato livre: escala proporcional, como antes.
        """
        if self._is_resizing and (event.buttons() & Qt.MouseButton.LeftButton):
            delta = event.globalPosition().toPoint() - self._resize_start_pos
            if self.FREE_SHAPE:
                s = float(self.scale) or 1.0
                w0, h0 = self._resize_start_shape
                w_px, h_px = self._braked_size(*self._snapped_shape(w0 * s + delta.x(), h0 * s + delta.y()))
                self.set_card_shape(w_px / s, h_px / s)
                return True
            delta_scale = (delta.x() / self.canvas_w + delta.y() / self.canvas_h) / 2.0
            new_scale = max(self.MIN_SAFE_SCALE, min(self.MAX_SAFE_SCALE, self._resize_start_scale + delta_scale))
            self.set_scale(new_scale, save_preference=False)
            return True
        return False

    def handle_resize_hover(self, pos: QPointF | QPoint) -> bool:
        """Atualiza o cursor e o estado de hover da alça de redimensionamento."""
        in_grip = self.is_in_resize_grip(pos)
        if in_grip:
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            if not self._resize_hovered:
                self._resize_hovered = True
                if getattr(self, "hovered_btn", None) is not None:
                    self.hovered_btn = None
                self.update()
            return True
        if self._resize_hovered:
            self._resize_hovered = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
        return False

    def handle_resize_release(self, event) -> bool:
        """Finaliza o redimensionamento e persiste a escala customizada."""
        if event.button() == Qt.MouseButton.LeftButton and self._is_resizing:
            self._is_resizing = False
            self._resize_room = None
            if self.FREE_SHAPE:
                # Grava o que se vê: o freio já deixou as figurinhas dentro do monitor
                config_manager.set_music_card_shape(self.card_shape(), self.SHAPE_KEY)
                config_manager.set_music_group_side(None)   # o canto é escolha do usuário: o lado do grupo sai
                self.schedule_screen_fit()   # cartão pequeno perto da borda (o mínimo não cabe): desliza para dentro
                self.update()
                return True
            config_manager.set_music_scale(round(self.scale, 4))
            self.scale_changed.emit(self.scale)
            self.update()
            return True
        return False

    def showEvent(self, event):
        """Liga o loop de animação (~60 FPS) só enquanto o widget está visível."""
        self._occluded = False
        timer = getattr(self, "timer", None)
        if timer is not None and not self._doze_hooked:
            timer.timeout.connect(self._doze_check)   # depois do quadro da skin (ligado antes, no __init__)
            self._doze_hooked = True
        if timer is not None and not timer.isActive():
            if hasattr(self, "last_tick"):
                self.last_tick = time.perf_counter()  # evita um dt grande no primeiro frame
            self._dozing = False
            self._idle_paced = False
            now = time.perf_counter()
            self._frame_req_at = now
            self._non_orb_req_at = now
            timer.setInterval(refresh_interval_ms(self))   # na taxa do monitor onde o widget está (não 16 ms fixos)
            timer.start()
        super().showEvent(event)
        self._desktop_pin_shown()          # camada: logo acima do desktop (fixado) ou sempre no topo
        anchor_manager().register(self)   # num grupo, volta ao lugar dele em relação aos outros widgets
        window_occlusion_watcher().register(self)
        self.schedule_screen_fit()        # o tamanho lembrado pode não caber neste monitor (outro, menor)

    def hideEvent(self, event):
        """Pausa o loop de animação enquanto oculto: zero wakeups de CPU em segundo plano."""
        window_occlusion_watcher().unregister(self)
        self._occluded = False
        self._orb_magnet.reset()   # ao reaparecer, os orbes partem da órbita
        timer = getattr(self, "timer", None)
        if timer is not None:
            timer.stop()
        anim = getattr(self, "_scale_animator", None)
        if anim is not None and anim.is_active():   # oculto não anima: assenta no tamanho final
            anim.finish()
        if self._shape_anim is not None and self._shape_anim.is_active():
            self._shape_anim.finish()
        self._desktop_pin_hidden()
        super().hideEvent(event)

    def nativeEvent(self, event_type, message):
        if self._handle_wm_setcursor(message):
            return True, 1
        return self.desktop_pin_native_event(event_type, message)

    def _apply_native_cursor(self, shape: Qt.CursorShape) -> bool:
        return _apply_win32_cursor(shape)

    def _on_hover_point(self, pos: QPointF) -> None:
        self.handle_resize_hover(pos)

    def enterEvent(self, event):
        window_occlusion_watcher().mark_visible(self)
        super().enterEvent(event)
        self._hovered = True
        self._sync_enter_hover(event)
        self.update()

    def leaveEvent(self, event):
        self._hovered = False
        self._resize_hovered = False
        if getattr(self, "hovered_btn", None) is not None:
            self.hovered_btn = None
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()
        super().leaveEvent(event)

    def _update_hitboxes(self):
        """Hook sobrescrito pelas subclasses para atualizar retângulos de colisão."""
        pass

    # O texto "sem mídia" também é um marcador de dados (o worker, o controller e as skins o comparam): fica em PT
    # internamente e só é traduzido na hora de desenhar.
    def shown_title(self) -> str:
        return t("music_no_media_title") if self.title_text == "Nenhuma mídia ativa" else self.title_text

    def shown_artist(self) -> str:
        if self.title_text == "Nenhuma mídia ativa" and self.artist_text == "O que vamos ouvir hoje?":
            return t("music_no_media_artist")
        return self.artist_text

    def _get_skin_effects_title(self) -> str:
        """Título do submenu de efeitos da skin (ex: 'Efeitos da Capa' ou 'Efeitos da Skin')."""
        return t("music_menu_effects_skin")

    def _get_skin_effects_icon(self, is_dark: bool = True) -> QIcon | None:
        """Ícone minimalista para o submenu de efeitos."""
        return None

    def _populate_skin_effects_menu(self, menu: QMenu, is_dark: bool = True) -> bool:
        """
        Adiciona os efeitos específicos desta skin ao submenu.
        Retorna True se foram adicionadas opções (o submenu será exibido no menu de contexto).
        Retorna False se esta skin não possui efeitos extras (o submenu não será exibido).
        """
        return False

    def _populate_extra_context_menu(self, menu: QMenu, is_dark: bool = True):
        """Hook opcional para skins adicionarem itens diretamente ao menu de contexto."""
        pass

    def wheelEvent(self, event):
        """Rolar sobre qualquer parte do widget ajusta o volume (a lógica fica no bridge)."""
        dy = event.angleDelta().y()
        if dy and config_manager.is_music_wheel_volume_enabled():
            self.volume_wheel_requested.emit(dy / 120.0)
            event.accept()
        else:
            super().wheelEvent(event)

    def contextMenuEvent(self, event):
        menu = FluentMusicMenu(self)
        is_dark = menu._theme.is_dark

        # Barra superior Fluent Rail: ações rápidas sem submenu (Lembrar posição, Ancorar...)
        is_remembered = config_manager.is_music_position_remembered()
        bar_items = [
            ActionBarItem(
                key="pin",
                icon="pin",
                tooltip=t("menu_remember_position"),
                toggle=True,
                checked=is_remembered,
                on_trigger=self._toggle_remember_position,
            ),
            ActionBarItem(
                key="desktop",
                icon="desktop",
                tooltip=t("weather_menu_desktop"),     # "Fixar na área de trabalho" (o mesmo texto em todo widget)
                toggle=True,
                checked=self.desktop_mode_target(),
                on_trigger=self.desktop_mode_changed.emit,
            ),
            *anchor_bar_items(self),
        ]
        menu.add_action_bar(bar_items)

        # Submenu "Skins": apenas as skins ativas no Hub, com check na skin em uso
        skins_menu = FluentMusicMenu(t("menu_skins"), menu)
        skins_icon = self._build_minimal_skin_icon("skins", is_dark)
        if not skins_icon.isNull():
            skins_menu.setIcon(skins_icon)

        active_ids = set(config_manager.get_active_widget_skins())
        curr_skin = self.canonical_skin_id(config_manager.get_active_skin("vinyl"))
        for skin_id, title_key in self.SKIN_MENU_ENTRIES:
            if skin_id not in active_ids:
                continue
            act = QAction(t(title_key), self)
            skins_menu.set_trailing_check(act, skin_id == curr_skin)
            act.triggered.connect(lambda chk=False, sid=skin_id: self.skin_switch_requested.emit(sid))
            skins_menu.addAction(act)

        skins_menu.addSeparator()
        if self.has_custom_shape():   # só aparece quando há o que desfazer
            act_reset = QAction(t("menu_reset_size"), self)
            act_reset.triggered.connect(self.reset_card_shape)
            skins_menu.addAction(act_reset)
        act_manage = QAction(t("menu_manage_skins"), self)
        act_manage.triggered.connect(self.manage_skins_requested.emit)
        skins_menu.addAction(act_manage)
        menu.addMenu(skins_menu)

        # Submenu minimalista com seta indicadora para efeitos da skin ativa
        effects_menu = FluentMusicMenu(self._get_skin_effects_title(), menu)
        eff_icon = self._get_skin_effects_icon(is_dark)
        if eff_icon is not None and not eff_icon.isNull():
            effects_menu.setIcon(eff_icon)

        has_effects = self._populate_skin_effects_menu(effects_menu, is_dark)
        if has_effects and len(effects_menu.actions()) > 0:
            menu.addMenu(effects_menu)

        self._populate_extra_context_menu(menu, is_dark)

        # Fechar o widget (como no Timer): última opção, separada das preferências
        menu.addSeparator()
        act_configure = QAction(self._build_minimal_skin_icon("configure", is_dark), t("menu_configure_widget"), self)
        act_configure.triggered.connect(self.configure_requested.emit)
        menu.addAction(act_configure)
        act_close = QAction(self._build_minimal_skin_icon("close", is_dark), t("menu_close_widget"), self)
        act_close.triggered.connect(self.close_requested.emit)
        menu.addAction(act_close)

        menu.exec(event.globalPos())

        # Ao fechar o menu de contexto, reavalia o cursor sobre o widget (ex.: se fechou sobre a alça de redimensionamento)
        local_pos = QPointF(self.mapFromGlobal(QCursor.pos()))
        self._resize_hovered = False
        self.setCursor(Qt.CursorShape.ArrowCursor)
        if self.rect().contains(local_pos.toPoint()):
            self._hovered = True
            self.handle_resize_hover(local_pos)
        else:
            self._hovered = False
        self.update()

    # --- Repetição ---

    REPEAT_SYNC_GRACE_S = 1.5   # após um clique, ignora leituras antigas do player

    def next_repeat_mode(self) -> int:
        """Próximo modo ao clicar em repetir, na ordem do player atual (Spotify difere dos demais)."""
        import time

        self._repeat_clicked_at = time.monotonic()
        return next_repeat_mode(getattr(self, "provider", "generic"), getattr(self, "repeat_mode", 0))

    def on_repeat_state(self, mode: int):
        """Sincroniza o ícone com o modo de repetição real do player (-1 = player não informa)."""
        import time

        if mode < 0 or not hasattr(self, "repeat_mode"):
            return
        if time.monotonic() - getattr(self, "_repeat_clicked_at", 0.0) < self.REPEAT_SYNC_GRACE_S:
            return  # o clique acabou de acontecer: o player ainda pode reportar o valor anterior
        if mode != self.repeat_mode:
            self.repeat_mode = mode
            self.update()

    def _toggle_remember_position(self, checked: bool):
        """Salva a posição atual do cartão como favorita ou remove a preferência se desmarcado."""
        if checked:
            origin = self.card_origin()
            config_manager.set_music_position_remembered(True, origin.x(), origin.y())
        else:
            config_manager.set_music_position_remembered(False)

    def _drag_window_to(self, pos: QPoint):
        """Arraste da janela (todas as skins): move o grupo ancorado inteiro e aplica o ímã de alinhamento."""
        anchor_manager().drag_to(self, pos)

    def anchor_position_committed(self):
        """Num grupo, este widget foi movido junto com outro: grava a posição se ela é lembrada."""
        if config_manager.is_music_position_remembered():
            origin = self.card_origin()
            config_manager.save_music_position(origin.x(), origin.y())

    def _on_window_drag_finished(self):
        """Atualiza a posição memorizada e ajusta escala automática se trocou de tela."""
        anchor_manager().drag_end(self)   # firma o ímã (e junta ao grupo, se estava travado) antes de salvar
        if config_manager.is_music_position_remembered():
            origin = self.card_origin()
            config_manager.save_music_position(origin.x(), origin.y())
        if config_manager.is_music_scale_auto():
            from app.core.screen_metrics import get_auto_music_scale
            target_scale = get_auto_music_scale(widget=self)
            if abs(self.scale - target_scale) >= 0.02:
                self.animate_scale_to(target_scale)
