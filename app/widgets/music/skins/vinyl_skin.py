import math
import os
import time
from PySide6.QtCore import Qt, QPoint, QPointF, QRectF, QTimer, Signal
from PySide6.QtGui import QPainter, QPainterPath, QColor, QPen, QFont, QFontMetrics, QPixmap
from PySide6.QtSvg import QSvgRenderer

from app.core.paths import get_vinyl_asset, get_provider_icon_path
from app.core.typography import get_ui_font, set_text_opacity
from app.core.colorimetry import (
    lerp_palette,
    palettes_are_close,
    render_adaptive_card_background,
)
from app.ui_components.soundwave_visualizer import SoundWaveVisualizer
from app.ui_components.tactile_button import draw_tactile_physical_button
from app.widgets.music.skins.base_skin import BaseMusicSkin
from app.widgets.music.skins.free_layout import Layout, Placed, vinyl_fit_shape, vinyl_layout
from app.widgets.music.skins.spin_cache import SpinCache, render_disc_combo, render_rotated_arm, render_svg_pixmap
from app.widgets.music.skins.idle_backdrop import (
    current_idle_hub,
    draw_idle_vinyl_label,
    idle_backdrop_palette,
    render_idle_card_border,
    render_idle_dot_dual_aura,
)
from app.widgets.music.skins.track_motion import (
    LIFT, MORPH, SETTLE, TrackMotionMixin, bump, clamp, ease_in, ease_in_out, ease_out, lerp, smooth, span, spring,
)
from app.core.frame_clock import FrameTimer
from app.core.widget_animator import animations_enabled

# Dimensões nativas do canvas 16:9
CANVAS_W = 960
CANVAS_H = 540
DISC_CENTER = QPointF(690.0, 270.0)
DISC_SIZE = 420.0
LABEL_SIZE = DISC_SIZE * 0.36
DISC_SUPERSAMPLE = 2.0   # o disco que gira vem de um raster 2x (1x deixa os sulcos um pouco mais moles no giro)
HOP_ANGLE = 9.0   # "Salto da agulha": o braço sai do sulco até aqui (fora do disco, que começa em ~11,5°)


class VinylMusicSkin(TrackMotionMixin, BaseMusicSkin):
    """
    Skin de Vinil (Wide Vinyl Edition):
    - Toca-discos interativo com giro 33 RPM e scrubbing DJ na barra de progresso.
    - Física e keyframes exclusivos do braço da agulha (tonearm).
    - Listener exclusivo `tonearm_landed`: ao clicar Play no widget, aguarda a agulha pousar no disco antes de tocar.
    - Colorimetria Dinâmica (Passo 4): gradiente adaptativo extraído da capa do álbum com transição suave a 60 FPS.
    """
    tonearm_landed = Signal()
    CARD_RADIUS: float = 40.0
    TRACK_MOTION_SKIN = "vinyl"
    USES_APP_IDLE_BACKDROP = True
    # Formato livre (free_layout.py): disco e braço são um grupo escalado pela altura; alto e estreito, o disco vai
    # para cima do texto; baixo, os botões viram uma fileira ao lado da barra
    FREE_SHAPE = True
    SHAPE_KEY = "card_shape_vinyl"        # cada skin lembra o seu tamanho
    LEGACY_SHAPE_KEY = "card_shape"

    def __init__(self, scale: float | None = None):
        super().__init__(CANVAS_W, CANVAS_H, scale=scale)
        self._init_track_motion()

        # Renderizadores SVG exclusivos da skin de Vinil
        self.svg_cover = QSvgRenderer(get_vinyl_asset("cover-placeholder.svg"))
        self.svg_vinyl = QSvgRenderer(get_vinyl_asset("vinyl.svg"))
        self.svg_glare = QSvgRenderer(get_vinyl_asset("vinyl-glare.svg"))
        self.svg_arm_base = QSvgRenderer(get_vinyl_asset("tonearm-base.svg"))
        self.svg_arm = QSvgRenderer(get_vinyl_asset("tonearm.svg"))
        # SVGs rasterizados uma vez no tamanho real em pixels (ver _svg_pixmap); disco e braço usam supersample 2x
        # para manter sulcos e haste nítidos girando sem redesenhar o vetor a cada quadro.
        self._svg_cache: dict[tuple, QPixmap] = {}
        self._disc_combo_key: tuple | None = None
        self._disc_combo_pm: QPixmap | None = None
        self._arm_rot_key: tuple | None = None
        self._arm_rot_entry: tuple[QPixmap, QPointF] | None = None
        self._cached_layout_key: tuple | None = None
        self._cached_layout: Layout | None = None

        # Visualizador de Onda Sonora Animada (Fallback reativo da imagem do usuário)
        self.soundwave = SoundWaveVisualizer()

        # Renderizadores SVG dos provedores oficiais de streaming
        self.provider_renderers = {}
        for p_name in ("spotify", "youtube_music", "apple_music", "deezer", "tidal", "amazon_music", "soundcloud"):
            p_path = get_provider_icon_path(p_name)
            if os.path.exists(p_path):
                self.provider_renderers[p_name] = QSvgRenderer(p_path)

        self.provider_display_names = {
            "spotify": "Spotify",
            "youtube_music": "YouTube Music",
            "apple_music": "Apple Music",
            "deezer": "Deezer",
            "tidal": "Tidal",
            "amazon_music": "Amazon Music",
            "soundcloud": "SoundCloud",
            "generic": "Áudio",
        }

        # Parâmetros de ângulo da agulha
        self.park_angle = 0.0
        self.play_angle = 17.7
        self.drift_max = 4.5

        # Estado da Física do Toca-Discos
        self.arm_state = "parked"
        self.arm_anim_start = 0.0
        self.arm_anim_from = self.park_angle
        self.arm_current_angle = self.park_angle
        self._pending_play_on_land = False
        self._ignore_external_state_until = 0.0
        self._last_seek_sent = 0.0

        # Listener exclusivo da skin Vinyl: dispara quando o tonearm conclui a descida no vinil
        self.tonearm_landed.connect(self._on_tonearm_landed)

        self.vinyl_angle = 0.0
        self.scrub_velocity = 0.0

        # Estado de interação do Mouse e Arraste do Braço (Tonearm)
        self.hovered_btn = None
        self.pressed_btn = None
        self.is_dragging_bar = False
        self.press_bar_x = 0.0
        self.last_scrub_x = 0.0
        self.last_scrub_t = 0.0

        self._arm_drag_started = False
        self._arm_press_pos = QPointF()
        self._arm_mouse_initial_angle = 0.0
        self._arm_drag_initial_angle = self.park_angle
        self._arm_started_on_disc = False

        # Retângulos de colisão para os botões físicos e barra de progresso expandida
        self._update_hitboxes()

        # Tocando, o que não gira vira foto (spin_cache.py). `_spin_layer`: None = tudo, "still" = só o parado
        # (a foto), "live" = só o que anda (disco, braço, barra, tempo, alça)
        self._spin_cache = SpinCache()
        self._spin_dirty = True
        self._spin_layer = None

        # Loop de física a ~60 FPS
        self.last_tick = time.perf_counter()
        self.timer = FrameTimer(self)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self._on_physics_tick)  # iniciado/pausado pela base (show/hide)

    def update(self, *args):
        """Todo pedido de quadro descarta a foto do giro; só o do próprio giro (`_update_spin`) a mantém."""
        self._spin_dirty = True
        super().update(*args)

    def _update_spin(self):
        """Quadro em que só o disco, o braço, a barra e o tempo andaram. A janela inteira: marcar só o disco saiu mais
        caro (o recorte parcial somado ao de cantos redondos, numa janela translúcida, custou mais do que poupou)."""
        BaseMusicSkin.update(self)

    # --- Formato livre ---

    def _has_active_physics(self) -> bool:
        return self.arm_state not in ("parked", "on") or abs(self.scrub_velocity) > 0.05

    def _fit_shape(self, w: float, h: float) -> tuple[float, float]:
        return vinyl_fit_shape(w, h)

    def _layout(self) -> Layout:
        key = (float(self.canvas_w), float(self.canvas_h))
        if key != self._cached_layout_key or self._cached_layout is None:
            self._cached_layout_key = key
            self._cached_layout = vinyl_layout(*key)
        return self._cached_layout

    def _pl(self, key: str) -> Placed:
        return self._layout_motion.place(key)

    def carry_cover(self):
        disc = self._layout()["disc"]
        d = LABEL_SIZE * disc.w
        return QRectF(disc.x - d / 2.0, disc.y - d / 2.0, d, d), d / 2.0, float(self.vinyl_angle), 0.5

    def _carry_resumed(self, paused_s: float):
        self.arm_anim_start += paused_s   # a agulha desce depois que o disco chegou

    def _update_hitboxes(self):
        lay = self._layout()
        s = self.scale

        def btn(key: str) -> QRectF:
            b = lay[key]
            return QRectF(b.x * s, b.y * s, b.w * s, b.h * s) if b.show else QRectF()

        self.rect_main = btn("main")
        self.rect_prev = btn("prev")
        self.rect_next = btn("next")
        bar = lay["bar"]
        self.rect_bar_hit = QRectF(bar.x * s, (bar.y - 16) * s, bar.w * s, 36 * s)
        self._bar_span = (bar.x, bar.w)
        disc = lay["disc"]
        self._disc_at = (disc.x, disc.y, disc.w)   # centro e escala do grupo disco + braço (alvo, para os cliques)

    def _to_disc_space(self, pos) -> tuple[float, float]:
        """Ponto do cartão (px de tela) no desenho de sempre do disco (centro 690,270, 420 px): o braço usa este."""
        cx, cy, k = getattr(self, "_disc_at", (DISC_CENTER.x(), DISC_CENTER.y(), 1.0))
        return ((pos.x() / self.scale - cx) / k + DISC_CENTER.x(), (pos.y() / self.scale - cy) / k + DISC_CENTER.y())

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
        pre = self._motion_snapshot()   # o que está na tela antes desta atualização (troca de faixa animada)
        changed = False
        track_changed = (title != self.title_text or artist != self.artist_text)
        if track_changed:
            self.title_text = title
            self.artist_text = artist
            changed = True

        if provider != self.provider:
            self.provider = provider
            changed = True

        cover_changed = self._update_and_cache_cover(thumb_bytes)
        if cover_changed:
            changed = True

        now = time.perf_counter()
        if not self._pending_play_on_land and now >= self._ignore_external_state_until and self.arm_state != "dragging":
            if is_playing != self.is_playing:
                self._set_playing_state(is_playing)
                changed = True

        # Faixa nova sem duração (o player ainda não mandou a dela): zera em vez de herdar a da faixa anterior
        if dur > 0 or track_changed:
            self.duration = dur

        # Sincronização refinada da barra de progresso (sem saltos entre snapshots antigos e novos)
        can_sync_pos = (
            not self.is_dragging_bar
            and self.pressed_btn not in ("bar", "arm")
            and not self._pending_play_on_land
            and (now - self._last_seek_sent > 1.5)
        )
        if can_sync_pos and (dur > 0 or track_changed):
            if track_changed:
                self.current_time = min(self.duration, max(0.0, pos))
                changed = True
            else:
                drift = pos - self.current_time
                if abs(drift) > 1.5:
                    # Salto real (ex: usuário avançou a música direto no Spotify/YouTube)
                    self.current_time = min(self.duration, max(0.0, pos))
                    changed = True
                elif abs(drift) > 0.15:
                    # Correção suave de micro-deriva sem causar tranco visual na barra
                    self.current_time = min(self.duration, max(0.0, self.current_time + drift * 0.35))
                    changed = True

        self._motion_after_update(pre, track_changed, cover_changed)
        if changed:
            self.update()

    # --- Troca de faixa animada (protótipo: mockups/music-track-change.html, aba Vinyl) ---

    def _motion_covers(self) -> dict:
        return {"album": self.album_pixmap}

    def _motion_arm(self):
        """Ângulo do braço antes da troca, só se ele estava tocando no disco (parado ou arrastado, ele não se move)."""
        return self.arm_current_angle if self.arm_state == "on" else None

    def _arm_with_motion(self, target: float) -> float:
        """Braço no disco durante a troca: sai e volta (salto/troca de disco) ou desliza até o começo da faixa nova."""
        m = self._motion
        if not m.busy or m.frm.arm is None:
            return target
        p, a0 = m.p, m.frm.arm
        if m.effect in ("hop", "drop"):
            out = HOP_ANGLE if m.effect == "hop" else self.park_angle
            lift_end, land_at = (0.30, 0.46) if m.effect == "hop" else (0.28, 0.62)
            if p < lift_end:
                return lerp(a0, out, ease_in_out(p / lift_end))
            if p < land_at:
                return out
            return lerp(out, target, spring(span(p, land_at, 1.0), SETTLE))
        return lerp(a0, target, ease_in_out(span(p, 0.1, 0.9)))

    def _spin_multiplier(self) -> float:
        """O disco acelera durante o salto da agulha e o selo crescendo."""
        m = self._motion
        if not m.busy or m.started is None:
            return 1.0
        if m.effect == "hop":
            return 1.0 + 5.0 * bump(span(m.p, 0.1, 0.9))
        if m.effect == "bloom":
            return 1.0 + 2.5 * bump(m.p)
        return 1.0

    def _draw_label(self, painter: QPainter, pm: QPixmap | None, scx: float = 1.0, grow: float = 1.0,
                    alpha: float = 1.0):
        """O selo (capa redonda) no centro do disco, girando com ele. Coordenadas: centro do disco."""
        r = LABEL_SIZE / 2.0
        painter.save()
        if scx != 1.0:
            painter.scale(scx, 1.0)
        painter.rotate(self.vinyl_angle)
        clip = QPainterPath()
        clip.addEllipse(QPointF(0.0, 0.0), max(0.01, r * grow), max(0.01, r * grow))
        painter.setClipPath(clip, Qt.ClipOperation.IntersectClip)
        painter.setOpacity(painter.opacity() * alpha)
        cover_rect = QRectF(-r, -r, LABEL_SIZE, LABEL_SIZE)
        if pm is not None and not pm.isNull():
            pw, ph = pm.width(), pm.height()
            side = min(pw, ph)
            painter.drawPixmap(cover_rect, pm, QRectF((pw - side) / 2.0, (ph - side) / 2.0, side, side))
        else:
            draw_idle_vinyl_label(painter, cover_rect)
        painter.restore()

    def _disc_combo_pixmap(self, pm: QPixmap | None) -> QPixmap:
        """
        Disco + selo central (capa recortada em círculo ou selo ocioso) combinados num único raster 2× supersampled:
        como ambos giram juntos em `vinyl_angle`, o giro normal a 60 FPS vira um único `drawPixmap` sem `setClipPath`.
        """
        dpr = self.devicePixelRatioF() or 1.0
        k = self.scale * getattr(self, "_svg_extra", 1.0)
        pw = max(1, int(round(DISC_SIZE * DISC_SUPERSAMPLE * k * dpr)))
        ph = max(1, int(round(DISC_SIZE * DISC_SUPERSAMPLE * k * dpr)))
        cover_key = pm.cacheKey() if (pm is not None and not pm.isNull()) else ("idle", current_idle_hub())
        key = (cover_key, pw, ph)
        if key == self._disc_combo_key and self._disc_combo_pm is not None:
            return self._disc_combo_pm
        combo = render_disc_combo(self.svg_vinyl, pm, DISC_SIZE, LABEL_SIZE, pw, ph)
        self._disc_combo_key = key
        self._disc_combo_pm = combo
        return combo

    def _draw_disc(self, painter: QPainter, label, sc: float = 1.0, alpha: float = 1.0, dx: float = 0.0,
                   dy: float = 0.0, lift: float = 0.0, with_shadow: bool = True, combo_pm: QPixmap | None = None):
        """Sombra, selo (`label(painter)`, no centro do disco), disco e brilho. `lift` afasta a sombra (disco no ar)."""
        cx, cy = DISC_CENTER.x() + dx, DISC_CENTER.y() + dy
        painter.save()
        painter.setOpacity(painter.opacity() * alpha)
        if with_shadow:
            painter.setBrush(QColor(0, 10, 30, int(130 * (1.0 - 0.45 * lift))))
            painter.setPen(Qt.PenStyle.NoPen)
            shadow_r = (DISC_SIZE - 16.0) / 2.0 * sc
            painter.drawEllipse(QPointF(cx + lift * 12.0, cy + 8.0 + lift * 24.0), shadow_r, shadow_r)
        painter.translate(cx, cy)
        if sc != 1.0:
            painter.scale(sc, sc)
        disc_rect = QRectF(-DISC_SIZE / 2.0, -DISC_SIZE / 2.0, DISC_SIZE, DISC_SIZE)
        if combo_pm is not None:
            painter.save()
            painter.rotate(self.vinyl_angle)
            painter.drawPixmap(disc_rect, combo_pm, QRectF(0, 0, combo_pm.width(), combo_pm.height()))
            painter.restore()
        else:
            label(painter)
            painter.save()
            painter.rotate(self.vinyl_angle)
            # O disco gira a partir de um raster em cache com o DOBRO da resolução da tela: os sulcos são concêntricos,
            # então girar a imagem fica igual ao vetor (diferença média < 1/255), e cada quadro custa ~0,25 ms em vez dos
            # ~4,5 ms de redesenhar o SVG (que levava o Vinil a ~90% de um núcleo a 144 Hz). O tamanho do cache não
            # acompanha `sc` (salto/queda do disco): a imagem 2x só é reduzida, nunca redesenhada no meio do efeito.
            self._draw_svg(painter, self.svg_vinyl, disc_rect, supersample=DISC_SUPERSAMPLE)
            painter.restore()
        self._draw_svg(painter, self.svg_glare, disc_rect)
        painter.restore()

    def _paint_discs(self, painter: QPainter, with_shadow: bool = True):
        m = self._motion
        new = self.album_pixmap
        if not m.busy:
            flying = self._carry_part is not None and self._carry_cover
            if flying:
                self._draw_disc(painter, lambda pa: None, with_shadow=with_shadow)
            else:
                self._draw_disc(painter, None, with_shadow=with_shadow, combo_pm=self._disc_combo_pixmap(new))
            return
        p, d, effect = m.p, m.direction, m.effect
        old = m.frm.covers.get("album")
        if effect == "drop":
            # Como trocar o disco: o antigo sobe e some, o novo cai no prato (mola LIFT)
            old_k, new_k = span(p, 0.10, 0.50), span(p, 0.36, 0.84)
            if old_k < 1.0:
                self._draw_disc(painter, lambda pa: self._draw_label(pa, old), sc=1.0 + 0.12 * ease_in(old_k),
                                alpha=1.0 - ease_in(old_k), dx=-d * 40.0 * ease_out(old_k), dy=-30.0 * ease_out(old_k),
                                lift=ease_out(old_k))
            if new_k > 0.0:
                s = spring(new_k, LIFT)
                self._draw_disc(painter, lambda pa: self._draw_label(pa, new), sc=1.0 + 0.14 * (1.0 - s),
                                alpha=smooth(span(new_k, 0.0, 0.4)), dx=d * 40.0 * (1.0 - s), dy=-34.0 * (1.0 - s),
                                lift=clamp(1.0 - s))
        elif effect == "flip":
            # Só o selo vira, como uma moeda, com uma leve subida
            phi = math.pi * spring(p, MORPH)
            scx = max(0.02, abs(math.cos(phi)))
            pm = new if phi > math.pi / 2.0 else old

            def flip_label(pa):
                pa.setPen(Qt.PenStyle.NoPen)
                pa.setBrush(QColor("#0d0d10"))
                pa.drawEllipse(QPointF(0.0, 0.0), LABEL_SIZE / 2.0, LABEL_SIZE / 2.0)
                self._draw_label(pa, pm, scx=scx)
            self._draw_disc(painter, flip_label, sc=1.0 + 0.02 * bump(p))
        elif effect == "bloom":
            # O selo novo cresce do pino e manda um anel pelos sulcos
            q = clamp(spring(span(p, 0.0, 0.8), MORPH))

            def bloom_label(pa):
                self._draw_label(pa, old)
                if q > 0.001:
                    self._draw_label(pa, new, grow=q)
            self._draw_disc(painter, bloom_label)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for delay, strength in ((0.0, 1.0), (0.12, 0.6)):
                u = span(p, delay, 0.8 + delay * 0.5)
                if 0.0 < u < 1.0:
                    painter.setPen(QPen(QColor(255, 255, 255, int(102 * (1.0 - u) * strength)), 3.0))
                    r = LABEL_SIZE / 2.0 + (DISC_SIZE / 2.0 - LABEL_SIZE / 2.0) * ease_out(u)
                    painter.drawEllipse(DISC_CENTER, r, r)
        else:   # "hop": o selo troca enquanto a agulha está fora e o disco acelera
            swap = smooth(span(p, 0.34, 0.52))

            def hop_label(pa):
                self._draw_label(pa, old)
                self._draw_label(pa, new, alpha=swap)
            self._draw_disc(painter, hop_label, sc=1.0 + 0.014 * bump(p))

    @staticmethod
    def _cubic_ease(t: float) -> float:
        return 3 * (t ** 2) - 2 * (t ** 3)

    def _compute_target_play_angle(self) -> float:
        progress = max(0.0, min(1.0, self.current_time / self.duration)) if self.duration > 0 else 0.0
        return self.play_angle + progress * self.drift_max

    def _set_playing_state(self, play_on: bool):
        self.is_playing = play_on
        self.arm_anim_start = time.perf_counter()
        self.arm_anim_from = self.arm_current_angle
        self.arm_state = "in" if self.is_playing else "out"
        self.update()

    def toggle_play(self):
        target_play_state = not self.is_playing
        self._set_playing_state(target_play_state)

        if target_play_state:
            # Na skin de Vinil: aguarda o listener tonearm_landed concluir a animação da agulha para tocar
            self._pending_play_on_land = True
        else:
            # Ao pausar: cancela qualquer play pendente e pausa o áudio imediatamente ao levantar a agulha
            self._pending_play_on_land = False
            self._ignore_external_state_until = time.perf_counter() + 1.2
            self.command_requested.emit("pause", None)

    def _on_tonearm_landed(self):
        """Listener exclusivo da skin de Vinil: acionado no exato frame em que o tonearm pousa no disco."""
        if self._pending_play_on_land and self.is_playing:
            self._pending_play_on_land = False
            self._ignore_external_state_until = time.perf_counter() + 1.2
            self.command_requested.emit("play", None)

    def _on_physics_tick(self):
        now = time.perf_counter()
        dt = min(0.05, now - self.last_tick)
        self.last_tick = now
        needs_update = False
        spun = False

        # --- 0. Transição Suave da Colorimetria Dinâmica (Passo 4) ---
        if not palettes_are_close(self.current_palette, self.target_palette):
            self.current_palette = lerp_palette(self.current_palette, self.target_palette, min(1.0, dt * 4.5))
            needs_update = True

        # --- 0.1 Atualização da Onda Sonora Animada (Fallback) ---
        self.soundwave.update(dt, self.is_playing)
        if self.provider == "generic" and self.is_playing:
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

        target_play = self._compute_target_play_angle()

        # --- 1. Animação de Keyframes da Agulha ---
        if self.arm_state == "in":
            elapsed = now - self.arm_anim_start
            dur = 1.15
            p = min(1.0, elapsed / dur)

            if p < 0.18:
                self.arm_current_angle = self.arm_anim_from
            elif p < 0.74:
                sub = self._cubic_ease((p - 0.18) / (0.74 - 0.18))
                self.arm_current_angle = self.arm_anim_from + (target_play + 1.6 - self.arm_anim_from) * sub
            elif p < 0.88:
                sub = self._cubic_ease((p - 0.74) / (0.88 - 0.74))
                self.arm_current_angle = (target_play + 1.6) + ((target_play - 0.4) - (target_play + 1.6)) * sub
            else:
                sub = self._cubic_ease((p - 0.88) / (1.0 - 0.88))
                self.arm_current_angle = (target_play - 0.4) + (target_play - (target_play - 0.4)) * sub

            if p >= 1.0:
                self.arm_state = "on"
                self.arm_current_angle = target_play
                self.tonearm_landed.emit()
            needs_update = True

        elif self.arm_state == "landing":
            elapsed = now - self.arm_anim_start
            dur = 0.16
            p = min(1.0, elapsed / dur)
            sub = self._cubic_ease(p)
            self.arm_current_angle = self.arm_anim_from + (target_play - self.arm_anim_from) * sub

            if p >= 1.0:
                self.arm_state = "on"
                self.arm_current_angle = target_play
                self.tonearm_landed.emit()
            needs_update = True

        elif self.arm_state == "out":
            elapsed = now - self.arm_anim_start
            dur = 0.90
            p = min(1.0, elapsed / dur)

            if p < 0.18:
                self.arm_current_angle = self.arm_anim_from
            else:
                sub = self._cubic_ease((p - 0.18) / (1.0 - 0.18))
                self.arm_current_angle = self.arm_anim_from + (self.park_angle - self.arm_anim_from) * sub

            if p >= 1.0:
                self.arm_state = "parked"
                self.arm_current_angle = self.park_angle
            needs_update = True

        elif self.arm_state == "on":
            self.arm_current_angle = self._arm_with_motion(target_play)

        # --- 2. Giro do Vinil e Avanço Contínuo do Tempo ---
        if self.is_dragging_bar:
            if abs(self.scrub_velocity) > 0.05:
                self.vinyl_angle = (self.vinyl_angle + self.scrub_velocity * dt) % 360.0
                self.scrub_velocity *= 0.82
                needs_update = True
        else:
            if abs(self.scrub_velocity) > 0.5:
                self.vinyl_angle = (self.vinyl_angle + self.scrub_velocity * dt) % 360.0
                self.scrub_velocity *= 0.85
                spun = True
            else:
                self.scrub_velocity = 0.0

            if self.is_playing and self.arm_state == "on":
                self.vinyl_angle = (self.vinyl_angle + 105.88 * self._spin_multiplier() * dt) % 360.0
                if self.duration > 0:
                    self.current_time = min(self.duration, self.current_time + dt)
                spun = True

        if needs_update:
            self.update()
        elif spun:
            self._update_spin()   # o resto do cartão segue na foto (spin_cache.py)

    def _svg_pixmap(self, renderer: QSvgRenderer, w: float, h: float) -> QPixmap:
        """
        O SVG rasterizado no tamanho que ele ocupa na tela (canvas x escala do widget x DPI do monitor). Muda a escala
        ou o monitor, muda o tamanho em pixels e o cache refaz sozinho; o vetor nunca é redesenhado a cada quadro.
        """
        dpr = self.devicePixelRatioF() or 1.0
        k = self.scale * getattr(self, "_svg_extra", 1.0)   # dentro do grupo do disco, a escala dele também conta
        pw = max(1, int(round(w * k * dpr)))
        ph = max(1, int(round(h * k * dpr)))
        key = (id(renderer), pw, ph)
        pm = self._svg_cache.get(key)
        if pm is None:
            if len(self._svg_cache) > 24:   # trocas de escala/monitor deixam tamanhos velhos para trás
                self._svg_cache.clear()
            pm = render_svg_pixmap(renderer, pw, ph)
            self._svg_cache[key] = pm
        return pm

    def _draw_svg(self, painter: QPainter, renderer: QSvgRenderer, rect: QRectF, supersample: float = 1.0):
        """Desenha o SVG em `rect` (coordenadas do canvas, mesma semântica de QSvgRenderer.render) usando o cache.
        `supersample` rasteriza maior que a tela (para o que gira: o raster reduzido segura os detalhes finos)."""
        pm = self._svg_pixmap(renderer, rect.width() * supersample, rect.height() * supersample)
        painter.drawPixmap(rect, pm, QRectF(0, 0, pm.width(), pm.height()))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        painter.translate(self.art_margin, self.art_margin)   # o cartão começa depois da margem da janela
        painter.scale(self.scale, self.scale)
        lay = self._layout()
        self._layout_motion.frame(lay, animations_enabled() and self.isVisible())
        self._cur_layout = lay

        # --- 1. Card Arredondado (formato livre; 960x540 de sempre, radius 40) com Colorimetria Dinâmica ---
        W, H = float(self.canvas_w), float(self.canvas_h)
        card_rect = QRectF(0, 0, W, H)
        clip_path = QPainterPath()
        radius = self._sheet_radius(40.0)
        clip_path.addRoundedRect(card_rect, radius, radius)
        painter.setClipPath(clip_path)

        if self._carry_part is not None or not self._idle_cache.paint(self, painter, card_rect, 40.0):
            if not self._spin_cache.paint(self, painter, card_rect, radius):
                self._paint_card(painter, card_rect)

    def _paint_card(self, painter: QPainter, card_rect: QRectF):
        """O cartão inteiro, já recortado; com `_idle_only`, só o que fica na frente dos orbes (idle_cache.py)."""
        W, H = float(self.canvas_w), float(self.canvas_h)
        p, text_alpha, text_dy, show_cover, use_dark_ink = self._idle_wave_state()
        idle_hub = current_idle_hub() if (p < 0.998 or not show_cover) else None
        idle_pal = idle_backdrop_palette(idle_hub) if idle_hub is not None else None
        exiting = getattr(self, "_idle_trans_active", False) and getattr(self, "_idle_trans_target", 1.0) == 0.0
        cover_pal = self._idle_exit_palette if (exiting and self._idle_exit_palette is not None) else self.current_palette
        still = self._spin_layer != "live"   # fundo, borda, logo, textos e botões (a foto do giro)
        live = self._spin_layer != "still"   # barra, tempo, disco, braço e alça

        if self._draws("bg") and still:
            if p < 0.998:
                render_idle_dot_dual_aura(
                    painter, card_rect, self._idle_phase_sec, hub=idle_hub, animate=animations_enabled(),
                    magnet=self._orb_magnet.state(), only=self._idle_only,
                )
                if p > 0.002:
                    disc = self._pl("disc")
                    origin = QPointF(disc.x, disc.y)
                    max_r = math.hypot(W, H)
                    painter.save()
                    self._clip_origin_wave(painter, origin, max_r, p)
                    render_adaptive_card_background(painter, card_rect, cover_pal)
                    painter.restore()
                if p < 0.5:
                    render_idle_card_border(painter, card_rect, 40.0, hub=idle_hub)
                else:
                    painter.setPen(QPen(QColor(255, 255, 255, 26), 2.0))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawRoundedRect(QRectF(1, 1, W - 2, H - 2), 39, 39)
            else:
                render_adaptive_card_background(painter, card_rect, self.current_palette)
        if self._draws("front") and p >= 0.998 and still:
            painter.setPen(QPen(QColor(255, 255, 255, 26), 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(1, 1, W - 2, H - 2), 39, 39)

        # --- 2. Logo Monocromático do Provedor ou Onda Sonora Animada (Hide & Reveal) ---
        logo = self._pl("logo")
        if logo.visible and text_alpha > 0.004 and self._draws("front") and still:
            painter.save()
            painter.setOpacity(logo.a * text_alpha)
            painter.translate(0.0, text_dy * 0.4)
            icon_rect = QRectF(logo.x, logo.y, 44.0, 44.0)
            prov = self.provider
            if show_cover and prov == "generic" and getattr(self, "_idle_trans_active", False):
                prov = getattr(self, "_idle_exit_provider", "generic")
            if show_cover and prov in self.provider_renderers:
                self._draw_svg(painter, self.provider_renderers[prov], icon_rect)
            else:
                wave_col = QColor(idle_pal.text) if (use_dark_ink and idle_pal is not None) else QColor(255, 255, 255, 240)
                if use_dark_ink and idle_pal is not None:
                    wave_col.setAlpha(235)
                self.soundwave.render(painter, icon_rect, wave_col)
            painter.restore()

        # --- 3. Título e artista ---
        if still:
            self._paint_track_text(painter)

        # --- 3. Barra de Progresso ---
        progress_ratio = self._shown_progress(self._live_progress())
        bar = self._pl("bar")
        bar_x, bar_y, bar_w, bar_h = bar.x, bar.y, bar.w, 6.0

        chrome_alpha = (0.35 + 0.65 * text_alpha) if getattr(self, "_idle_trans_active", False) else 1.0
        track_bg = idle_pal.track_bg if (use_dark_ink and idle_pal is not None) else QColor(255, 255, 255, 56)
        track_fill = idle_pal.track_fill if (use_dark_ink and idle_pal is not None) else QColor("#FFFFFF")

        painter.save()
        painter.setOpacity(painter.opacity() * chrome_alpha)
        if self._draws("bar") and live:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(track_bg)
            painter.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, bar_h), 3, 3)

            fill_w = bar_w * progress_ratio
            painter.setBrush(track_fill)
            if fill_w > 0:
                painter.drawRoundedRect(QRectF(bar_x, bar_y, fill_w, bar_h), 3, 3)

            knob_x = bar_x + fill_w
            knob_y = bar_y + bar_h / 2.0
            knob_r = 9.5 if (self.hovered_btn == "bar" or self.pressed_btn == "bar") else 7.0

            painter.setBrush(QColor(0, 0, 0, 42 if use_dark_ink else 90))
            painter.drawEllipse(QPointF(knob_x, knob_y + 2), knob_r, knob_r)
            painter.setBrush(track_fill)
            painter.drawEllipse(QPointF(knob_x, knob_y), knob_r, knob_r)

        font_time = get_ui_font(22, QFont.Weight.DemiBold)
        time_col = QColor(idle_pal.mute) if (use_dark_ink and idle_pal is not None) else QColor(255, 255, 255, 190)
        for key, align, text in (("time_l", Qt.AlignmentFlag.AlignLeft, self._fmt_time(self.current_time)),
                                 ("time_r", Qt.AlignmentFlag.AlignRight, self._fmt_time(self.duration))):
            r = self._pl(key)
            if not r.visible or not self._draws("front") or not live:
                continue
            painter.save()
            set_text_opacity(painter, painter.opacity() * r.a)
            painter.setFont(font_time)
            painter.setPen(time_col)
            x = r.x if key == "time_l" else r.x - r.w
            painter.drawText(QRectF(x, r.y - r.h / 2.0, r.w, r.h), align | Qt.AlignmentFlag.AlignVCenter, text)
            painter.restore()

        # --- 4. Botões Físicos Estilizados (Fiel aos SVGs e Mockup do Usuário) ---
        main_kind = "pause" if self.is_playing else "play"
        btn_idle_hub = idle_hub if not show_cover else None
        for key, kind in (("main", main_kind), ("prev", "prev"), ("next", "next")):
            r = self._pl(key)
            if not r.visible or not self._draws("play" if key == "main" else "front") or not still:
                continue
            painter.save()
            painter.setOpacity(painter.opacity() * r.a)
            draw_tactile_physical_button(
                painter, QRectF(r.x, r.y, r.w, r.h), cover_pal, kind,
                is_hovered=(self.hovered_btn == key), is_pressed=(self.pressed_btn == key),
                idle_hub=btn_idle_hub,
            )
            painter.restore()
        painter.restore()

        # --- 5-7. Disco, base e braço: um grupo desenhado no lugar de sempre (centro 690,270) e levado ao lugar e ao
        # tamanho da faixa atual. A base do braço e a sombra fixa do disco entram na foto do giro (`still`) quando não
        # há troca de faixa, poupando um blit e uma elipse grande em todo quadro a 60 FPS.
        disc = self._pl("disc")
        k = disc.w
        painter.save()
        painter.translate(disc.x, disc.y)
        painter.scale(k, k)
        painter.translate(-DISC_CENTER.x(), -DISC_CENTER.y())
        self._svg_extra = k
        try:
            static_disc_baked = (self._spin_layer == "live" and not self._motion.busy)
            if self._draws("back"):
                if still:
                    self._draw_svg(painter, self.svg_arm_base, QRectF(821.5, 74.9, 99.5, 148.8))
                    if self._spin_layer == "still" and not self._motion.busy:
                        painter.setBrush(QColor(0, 10, 30, 130))
                        painter.setPen(Qt.PenStyle.NoPen)
                        shadow_r = (DISC_SIZE - 16.0) / 2.0
                        painter.drawEllipse(QPointF(DISC_CENTER.x(), DISC_CENTER.y() + 8.0), shadow_r, shadow_r)
                if live:
                    self._paint_discs(painter, with_shadow=not static_disc_baked)
            arm_left, arm_top, arm_w, arm_h = 800.2, 70.0, 158.6, 399.3
            origin_x, origin_y = 67.34, 57.04
            if self._draws("front") and live:
                self._paint_arm(painter, disc, k, arm_left, arm_top, arm_w, arm_h, origin_x, origin_y)
        finally:
            self._svg_extra = 1.0
        painter.restore()

        if live:
            self.paint_resize_grip(painter)

    def _paint_arm(self, painter: QPainter, disc, k: float, arm_left: float, arm_top: float,
                   arm_w: float, arm_h: float, origin_x: float, origin_y: float):
        """
        Braço do toca-discos:
        - Em repouso ou tocando (`parked`/`on`, deriva ~0,02°/s): vetor pré-rotacionado em cache 1:1 (quantizado em 0,05°),
          evitando filtro bilinear de rotação em 60 FPS sem perder nitidez vetorial.
        - Animando/arrastando (`in`/`out`/`landing`/`dragging`): raster 1.5x em cache girado suavemente.
        """
        rect = QRectF(-origin_x, -origin_y, arm_w, arm_h)
        if self.arm_state in ("on", "parked") and not self._motion.busy:
            dpr = painter.device().devicePixelRatioF() or 1.0
            total_scale = self.scale * k
            tr = painter.deviceTransform()
            # Só usa o blit 1:1 em tela quando o painter não está escalado externamente (ex.: miniatura do Hub)
            if abs(tr.m11() - total_scale * dpr) <= 1e-4 and abs(tr.m12()) <= 1e-6:
                ang = round(self.arm_current_angle * 20.0) / 20.0   # passo 0,05° (<0,15 px na ponta da agulha)
                key = (ang, round(total_scale, 5), dpr)
                if key != self._arm_rot_key or self._arm_rot_entry is None:
                    self._arm_rot_entry = render_rotated_arm(self.svg_arm, ang, rect, total_scale, dpr)
                    self._arm_rot_key = key
                pm, off = self._arm_rot_entry
                piv_x = self.art_margin + (disc.x + (arm_left + origin_x - DISC_CENTER.x()) * k) * self.scale
                piv_y = self.art_margin + (disc.y + (arm_top + origin_y - DISC_CENTER.y()) * k) * self.scale
                painter.save()
                painter.resetTransform()
                painter.drawPixmap(QPointF(piv_x + off.x(), piv_y + off.y()), pm)
                painter.restore()
                return
        painter.save()
        painter.translate(arm_left + origin_x, arm_top + origin_y)
        painter.rotate(self.arm_current_angle)
        self._draw_svg(painter, self.svg_arm, rect, supersample=1.5)
        painter.restore()

    def _draw_text_line(self, painter: QPainter, key: str, text: str, alpha: float, dy: float, weight,
                        box_h: float, color: QColor, spacing: float | None = None):
        r = self._pl(key)
        target = self._cur_layout[key]
        if not r.visible or alpha <= 0.004 or not self._draws(key):
            return
        font = get_ui_font(int(round(target.h)), weight)
        if spacing is not None:
            font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, spacing)
        f = r.h / target.h if target.h > 0 else 1.0   # entre faixas o texto cresce/encolhe junto com a peça
        painter.save()
        set_text_opacity(painter, alpha * r.a)
        painter.setFont(font)
        painter.setPen(color)
        painter.translate(r.x, r.y + dy)
        if abs(f - 1.0) > 0.002:
            painter.scale(f, f)
        width = max(10.0, r.w / f)
        elided = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, int(width))
        painter.drawText(QRectF(0.0, -box_h / 2.0, width, box_h),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided)
        painter.restore()

    def _draw_title_line(self, painter: QPainter, text: str, alpha: float, dy: float):
        title_col = idle_backdrop_palette(current_idle_hub()).text if self._idle_light_mode() else QColor("#FFFFFF")
        self._draw_text_line(painter, "title", text, alpha, dy, QFont.Weight.Bold, 54.0, title_col, spacing=98.0)

    def _draw_artist_line(self, painter: QPainter, text: str, alpha: float, dy: float):
        artist_col = idle_backdrop_palette(current_idle_hub()).mute if self._idle_light_mode() else QColor(255, 255, 255, 175)
        self._draw_text_line(painter, "artist", text, alpha, dy, QFont.Weight.Medium, 34.0, artist_col)

    def _is_pos_on_arm(self, pos) -> bool:
        """Verifica se o ponto (em coordenadas do widget) colide com a geometria do tonearm."""
        cx, cy = self._to_disc_space(pos)
        dx = cx - 857.54
        dy = cy - 127.04

        rad = math.radians(-self.arm_current_angle)
        lx = dx * math.cos(rad) - dy * math.sin(rad)
        ly = dx * math.sin(rad) + dy * math.cos(rad)

        return (-45.0 <= lx <= 65.0) and (-45.0 <= ly <= 390.0)

    def _hit_test(self, pos):
        if self._is_pos_on_arm(pos):
            return "arm"
        if self.rect_main.contains(pos):
            return "main"
        if self.rect_prev.contains(pos):
            return "prev"
        if self.rect_next.contains(pos):
            return "next"
        if self.rect_bar_hit.contains(pos):
            return "bar"
        return None

    def mousePressEvent(self, event):
        if self.handle_resize_press(event):
            return

        if event.button() == Qt.MouseButton.LeftButton:
            pos = self.card_pos(event)   # coordenadas do cartão (sem a margem da janela)
            hit = self._hit_test(pos)

            if hit == "arm":
                self.pressed_btn = "arm"
                self._arm_press_pos = pos
                self._arm_drag_started = False

                cx, cy = self._to_disc_space(pos)
                self._arm_mouse_initial_angle = math.degrees(math.atan2(cy - 127.04, cx - 857.54))
                self._arm_drag_initial_angle = self.arm_current_angle

                # Detecta se a agulha estava sobre o disco de vinil
                arm_on_disc = (self.arm_current_angle >= 11.5 or self.is_playing or self.arm_state in ("on", "in"))
                self._arm_started_on_disc = arm_on_disc

                if arm_on_disc:
                    # Pausa imediata da reprodução
                    self.is_playing = False
                    self._pending_play_on_land = False
                    self._ignore_external_state_until = time.perf_counter() + 1.2
                    self.command_requested.emit("pause", None)

                self.arm_state = "dragging"
                self.update()
            elif hit == "bar":
                self.pressed_btn = "bar"
                self.is_dragging_bar = False
                self.press_bar_x = pos.x()
                self.last_scrub_x = pos.x()
                self.last_scrub_t = time.perf_counter()
                self._seek_to_x(pos.x())
                self.update()
            elif hit in ("prev", "main", "next"):
                self.pressed_btn = hit
                self.update()
            else:
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self.handle_resize_move(event):
            return

        pos = self.card_pos(event)   # coordenadas do cartão (sem a margem da janela)

        # Arraste físico do Braço do Toca-Discos
        if (event.buttons() & Qt.MouseButton.LeftButton) and self.pressed_btn == "arm":
            cx, cy = self._to_disc_space(pos)
            dx = cx - 857.54
            dy = cy - 127.04

            dist = (pos - self._arm_press_pos).manhattanLength()
            if dist > 3.0:
                self._arm_drag_started = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)

            if self._arm_drag_started:
                current_mouse_angle = math.degrees(math.atan2(dy, dx))
                delta = current_mouse_angle - self._arm_mouse_initial_angle
                target_angle = self._arm_drag_initial_angle + delta
                # Limite mecânico do braço: descanso (-1.5°) a sulco interno máximo (24.0°)
                self.arm_current_angle = max(-1.5, min(24.0, target_angle))
                self.arm_state = "dragging"
                self.update()
            return

        # Arraste da barra de progresso (DJ Scrubbing)
        if (event.buttons() & Qt.MouseButton.LeftButton) and self.pressed_btn == "bar":
            now = time.perf_counter()
            dx = pos.x() - self.last_scrub_x
            dt = max(0.004, now - self.last_scrub_t)

            if not self.is_dragging_bar and abs(pos.x() - self.press_bar_x) > 2.0:
                self.is_dragging_bar = True

            if self.is_dragging_bar:
                angle_delta = dx * 3.4
                self.vinyl_angle = (self.vinyl_angle + angle_delta) % 360.0
                self.scrub_velocity = max(-1800.0, min(1800.0, (angle_delta / dt) * 0.35))

                self.last_scrub_x = pos.x()
                self.last_scrub_t = now
                self._seek_to_x(pos.x())
                self.update()
            return

        # Movimentação da janela na área de trabalho
        if (event.buttons() & Qt.MouseButton.LeftButton) and not self._drag_pos.isNull():
            self._drag_window_to(event.globalPosition().toPoint() - self._drag_pos)
            return

        # Atualização dinâmica de hover e cursores
        if self.handle_resize_hover(event.position()):
            return

        hit = self._hit_test(pos)
        if hit != self.hovered_btn:
            self.hovered_btn = hit
            if hit == "arm":
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            elif hit:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()

    def mouseReleaseEvent(self, event):
        if self.handle_resize_release(event):
            return

        if event.button() == Qt.MouseButton.LeftButton:
            was_dragging_window = not self._drag_pos.isNull()
            pos = self.card_pos(event)   # coordenadas do cartão (sem a margem da janela)
            hit = self._hit_test(pos)

            if self.pressed_btn == "arm":
                if not self._arm_drag_started:
                    # Usuário apenas clicou no braço sem arrastar
                    if self._arm_started_on_disc:
                        # Estava no disco: o som de scratch e o pause já ocorreram no press.
                        # O braço agora sai sozinho até a posição de descanso
                        self.arm_anim_start = time.perf_counter()
                        self.arm_anim_from = self.arm_current_angle
                        self.arm_state = "out"
                    else:
                        # Estava em descanso: anima sozinho até o disco e toca ao aterrissar
                        self._set_playing_state(True)
                        self._pending_play_on_land = True
                else:
                    # Usuário arrastou o braço
                    if self.arm_current_angle >= 11.5:
                        # Soltou sobre o disco de vinil:
                        # 1. Ajusta o seek correspondente ao ponto onde a agulha pousou
                        if self.duration > 0:
                            progress = max(0.0, min(1.0, (self.arm_current_angle - self.play_angle) / self.drift_max))
                            self.current_time = progress * self.duration
                            self._last_seek_sent = time.perf_counter()
                            self.command_requested.emit("seek", self.current_time)

                        # 2. Pouso suave (landing) com som característico e retomada do áudio
                        self.arm_anim_start = time.perf_counter()
                        self.arm_anim_from = self.arm_current_angle
                        self.arm_state = "landing"
                        self._pending_play_on_land = True
                        self.is_playing = True
                    else:
                        # Soltou fora do disco / próximo da base: recolhe sozinho para descanso
                        self.arm_anim_start = time.perf_counter()
                        self.arm_anim_from = self.arm_current_angle
                        self.arm_state = "out"
                        self.is_playing = False
                        self._pending_play_on_land = False

                self.pressed_btn = None
                self._arm_drag_started = False
                self.setCursor(Qt.CursorShape.OpenHandCursor if self._is_pos_on_arm(pos) else Qt.CursorShape.ArrowCursor)
                self.update()

            elif self.pressed_btn == "main" and hit == "main":
                self.toggle_play()
            elif self.pressed_btn == "prev" and hit == "prev":
                self._note_direction(-1)
                self.current_time = 0.0
                self._last_seek_sent = time.perf_counter()
                self.command_requested.emit("prev", None)
            elif self.pressed_btn == "next" and hit == "next":
                self._note_direction(1)
                self.current_time = 0.0
                self._last_seek_sent = time.perf_counter()
                self.command_requested.emit("next", None)
            elif self.pressed_btn == "bar":
                self._last_seek_sent = time.perf_counter()
                self.command_requested.emit("seek", self.current_time)

            self.pressed_btn = None
            self.is_dragging_bar = False
            self._drag_pos = QPoint()
            self.update()
            if was_dragging_window:
                self._on_window_drag_finished()

    def _seek_to_x(self, x_widget: float):
        bar_x, bar_w = getattr(self, "_bar_span", (52.0, 405.0))
        ratio = max(0.0, min(1.0, (x_widget / self.scale - bar_x) / bar_w))
        self.current_time = ratio * self.duration
        if self.arm_state == "on":
            self.arm_current_angle = self._compute_target_play_angle()
