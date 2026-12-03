import math
import math
import os
import time
from PySide6.QtCore import Qt, QPoint, QPointF, QRectF, QTimer
from PySide6.QtGui import (
    QPainter,
    QPainterPath,
    QColor,
    QPen,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QImage,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer

from app.core.paths import get_vinyl_asset, get_provider_icon_path
from app.core.typography import get_ui_font
from app.core.colorimetry import (
    render_adaptive_card_background,
    extract_palette_from_image,
    get_default_palette,
)
from app.ui_components.soundwave_visualizer import SoundWaveVisualizer
from app.ui_components.crisp_icons import CrispIconsMixin
from app.widgets.music.skins.base_skin import BaseMusicSkin
from app.widgets.music.skins.free_cover_mixin import FreeCoverMixin
from app.widgets.music.skins.idle_backdrop import (
    current_idle_hub,
    idle_backdrop_palette,
    render_idle_card_border,
    render_idle_dot_dual_aura,
)
from app.widgets.music.skins.track_motion import (
    MORPH, SETTLE, SLIDE, TrackMotionMixin, clamp, ease_in, ease_in_out, ease_out, smooth, span, spring,
)
from app.core.frame_clock import FrameTimer
from app.core.widget_animator import animations_enabled

# Dimensões nativas do canvas 16:9
CANVAS_W = 960
CANVAS_H = 540
BLUR_SMALL = (96, 54)   # "Foco": a capa reduzida a 1/10 e ampliada de volta (um desfoque feito uma vez, não por quadro)


class FullCoverSkin(FreeCoverMixin, CrispIconsMixin, TrackMotionMixin, BaseMusicSkin):
    """
    Skin Wide FullCover (inspirada em wide_fullcover.png):
    - Fundo imersivo (Full Bleed) em alta definição (pré-filtrado via SmoothTransformation sem fantasma duplo).
    - Badge superior esquerdo com logo monocromático branco do provedor ou equalizador animado.
    - Tipografia limpa à esquerda (Título + Artista em caixa alta/média).
    - Botão circular branco flutuante de Play/Pause à direita com ícone contrastante escuro.
    - Barra inferior integrada: Anterior, Barra de Progresso com marcador vertical, Próximo, Fila e Favorito.
    """
    CARD_RADIUS: float = 48.0
    TRACK_MOTION_SKIN = "fullcover"
    # Formato livre (free_layout.py): a capa cobre o cartão em qualquer formato, as peças vão por faixa
    LAYOUT_SKIN = "fullcover"
    SHAPE_KEY = "card_shape_fullcover"    # cada skin lembra o seu tamanho
    LEGACY_SHAPE_KEY = "card_shape"
    TITLE_WEIGHT = QFont.Weight.DemiBold
    TITLE_SPACING = 99.0
    TITLE_BOX_H = 48.0
    ARTIST_WEIGHT = QFont.Weight.Medium
    ARTIST_SPACING = 102.0
    ARTIST_BOX_H = 34.0
    ARTIST_ALPHA = 185
    BAR_TRACK_ALPHA = 75
    BAR_FILL = QColor(255, 255, 255, 235)
    BAR_FILL_LIGHT = QColor(31, 30, 29, 220)
    BAR_RADIUS = 1.8
    TICK = (3.6, 16.0, 5.0, 22.0)
    USES_APP_IDLE_BACKDROP = True

    def __init__(self, scale: float | None = None):
        super().__init__(CANVAS_W, CANVAS_H, scale=scale)

        self.svg_prev = QSvgRenderer(get_vinyl_asset("icon-prev.svg"))
        self.svg_next = QSvgRenderer(get_vinyl_asset("icon-next.svg"))
        self.soundwave = SoundWaveVisualizer()
        self._fullbleed_pixmap: QPixmap | None = None
        self._full_src: QImage | None = None              # a capa original (fonte do recorte em qualquer formato)
        self._fullbleed_shape: tuple[int, int] | None = None
        self._blur_cache: dict[int, QPixmap] = {}
        self._init_track_motion()

        # Renderizadores SVG monocromáticos brancos dos provedores
        self.provider_renderers = {}
        for p_name in ("spotify", "youtube_music", "apple_music", "deezer", "tidal", "amazon_music", "soundcloud"):
            p_path = get_provider_icon_path(p_name)
            if os.path.exists(p_path):
                self.provider_renderers[p_name] = QSvgRenderer(p_path)

        # Estado de interação
        self.hovered_btn = None
        self.pressed_btn = None
        self.is_dragging_bar = False
        self.is_shuffle = False
        self.repeat_mode = 0  # 0: off, 1: repeat playlist, 2: repeat track (1)
        self._last_seek_sent = 0.0
        self._ignore_external_state_until = 0.0

        # Áreas de clique proporcionais à escala atual
        self._update_hitboxes()

        # Loop a ~60 FPS
        self.last_tick = time.perf_counter()
        self.timer = FrameTimer(self)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self._on_tick)  # iniciado/pausado pela base (show/hide)

    @staticmethod
    def _prepare_crisp_fullbleed(img: QImage, shape: tuple[float, float] = (CANVAS_W, CANVAS_H)) -> QPixmap:
        """
        Prepara um QPixmap em alta definição no formato `shape` do cartão (960x540 por padrão) usando interpolação
        bicúbica/área (SmoothTransformation) da CPU, eliminando serrilhado e baixa nitidez do escalonamento em tempo real.
        """
        w, h = img.width(), img.height()
        # Se vier miniatura 16:9 com barras laterais/superiores (comum no YouTube), recorta o quadrado central
        if w > h * 1.18:
            side = h
            x0 = (w - side) // 2
            img = img.copy(x0, 0, side, side)

        W, H = max(1, int(round(shape[0]))), max(1, int(round(shape[1])))
        # Escala proporcionalmente para cobrir o cartão com nitidez máxima
        scaled = img.scaled(W, H, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
        # Recorta priorizando o terço superior/central (onde ficam rostos e arte principal)
        sw, sh = scaled.width(), scaled.height()
        crop_x = max(0, (sw - W) // 2)
        crop_y = max(0, int((sh - H) * 0.36))
        cropped = scaled.copy(crop_x, crop_y, min(W, sw), min(H, sh))
        return QPixmap.fromImage(cropped)

    def _shape_key(self) -> tuple[int, int]:
        return int(round(self.canvas_w)), int(round(self.canvas_h))

    def _shape_live(self) -> bool:
        """O formato está mudando agora (canto arrastado ou mola): a capa vai ao vivo, o recorte nítido volta ao fim."""
        return self._is_resizing or self.is_shape_animating()

    def _draw_cover_fit(self, painter: QPainter, card_rect: QRectF):
        """A capa original cobrindo o cartão (mesmo recorte do nítido), escalada na hora."""
        pm = self.album_pixmap
        pw, ph = float(pm.width()), float(pm.height())
        sx0 = 0.0
        if pw > ph * 1.18:
            sx0, pw = (pw - ph) / 2.0, ph
        W, H = card_rect.width(), card_rect.height()
        k = max(W / pw, H / ph)
        sw, sh = W / k, H / k
        painter.drawPixmap(card_rect, pm, QRectF(sx0 + (pw - sw) / 2.0, (ph - sh) * 0.36, sw, sh))

    def _update_and_cache_cover(self, thumb_bytes: bytes) -> bool:
        if thumb_bytes and thumb_bytes != self._last_thumb_bytes:
            self._last_thumb_bytes = thumb_bytes
            img = QImage.fromData(thumb_bytes)
            if not img.isNull():
                had_cover = self.album_pixmap is not None and not self.album_pixmap.isNull()
                self.album_pixmap = QPixmap.fromImage(img)
                self._full_src = img
                self._fullbleed_pixmap = self._prepare_crisp_fullbleed(img, self.card_shape())
                self._fullbleed_shape = self._shape_key()
                self.target_palette = extract_palette_from_image(img)
                self._on_cover_transition(had_cover, True)
                self._note_cover_for_track()
                return True
        elif not thumb_bytes and self._default_cover_due():
            if self._last_thumb_bytes:
                had_cover = self.album_pixmap is not None and not self.album_pixmap.isNull()
                exit_covers = {"full": self._fullbleed_pixmap} if self._fullbleed_pixmap is not None else None
                self._idle_exit_provider = self.provider
                self._last_thumb_bytes = b""
                self.album_pixmap = None
                self._full_src = None
                self._fullbleed_shape = None
                self._fullbleed_pixmap = None
                self.target_palette = get_default_palette()
                self._on_cover_transition(had_cover, False, exit_covers=exit_covers)
                return True
        return False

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
        if now >= self._ignore_external_state_until:
            if is_playing != self.is_playing:
                self.is_playing = is_playing
                changed = True

        # Faixa nova sem duração (o player ainda não mandou a dela): zera em vez de herdar a da faixa anterior
        if dur > 0 or track_changed:
            self.duration = dur

        if self._sync_playback_position(pos, dur, track_changed, now):
            changed = True

        self._motion_after_update(pre, track_changed, cover_changed)
        if changed:
            self.update()

    # --- Troca de faixa animada (protótipo: mockups/music-track-change.html, aba Full cover) ---

    def _motion_covers(self) -> dict:
        return {"full": self._fullbleed_pixmap}

    def carry_cover(self):
        return QRectF(0.0, 0.0, float(self.canvas_w), float(self.canvas_h)), float(self.CARD_RADIUS), 0.0, 0.36

    def _blurred(self, pm: QPixmap | None) -> QPixmap | None:
        """A capa desfocada (reduzida e ampliada com suavização), uma vez por capa."""
        if pm is None or pm.isNull():
            return None
        key = pm.cacheKey()
        blurred = self._blur_cache.get(key)
        if blurred is None:
            if len(self._blur_cache) > 4:
                self._blur_cache.clear()
            small = pm.scaled(*BLUR_SMALL, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            blurred = small.scaled(pm.width(), pm.height(), Qt.AspectRatioMode.IgnoreAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation)
            self._blur_cache[key] = blurred
        return blurred

    def _draw_cover_layer(self, painter: QPainter, card_rect: QRectF, pm: QPixmap | None, palette,
                          sc: float = 1.0, dx: float = 0.0, alpha: float = 1.0):
        """Uma camada de capa (ou do fundo adaptativo, sem capa), escalada em volta do centro e deslocada em x."""
        if alpha <= 0.002:
            return
        painter.save()
        painter.setOpacity(painter.opacity() * alpha)
        cx, cy = card_rect.width() / 2.0, card_rect.height() / 2.0
        painter.translate(cx + dx, cy)
        painter.scale(sc, sc)
        painter.translate(-cx, -cy)
        if pm is not None and not pm.isNull():
            painter.drawPixmap(card_rect, pm, QRectF(pm.rect()))
        else:
            render_idle_dot_dual_aura(painter, card_rect, self._idle_phase_sec, animate=False)
        painter.restore()

    def _draw_motion_cover(self, painter: QPainter, card_rect: QRectF):
        m = self._motion
        p, d, effect = m.p, m.direction, m.effect
        old, new = m.frm.covers.get("full"), self._fullbleed_pixmap
        old_pal = m.frm.palette or self.current_palette
        new_pal = self.current_palette
        layer = self._draw_cover_layer
        painter.fillRect(card_rect, QColor("#0b0b0d"))
        W = card_rect.width()
        if effect == "push":
            sp = clamp(spring(p, SLIDE))
            layer(painter, card_rect, old, old_pal, dx=-d * W * 0.25 * sp)
            painter.fillRect(card_rect, QColor(0, 0, 0, int(115 * sp)))
            nx = d * W * (1.0 - sp)
            layer(painter, card_rect, new, new_pal, dx=nx)
            edge = nx if d > 0 else nx + W
            shade = QLinearGradient(edge, 0.0, edge - d * 90.0, 0.0)
            shade.setColorAt(0.0, QColor(0, 0, 0, int(115 * (1.0 - sp))))
            shade.setColorAt(1.0, QColor(0, 0, 0, 0))
            painter.fillRect(card_rect, shade)
        elif effect == "iris":
            btn = self._pl("next" if d > 0 else "prev")   # abre do botão que trocou a faixa (próxima / anterior)
            cx, cy = btn.x, btn.y
            q = clamp(spring(span(p, 0.0, 0.9), MORPH))
            layer(painter, card_rect, old, old_pal)
            if q > 0.001:
                r = 1100.0 * q * math.hypot(W, card_rect.height()) / math.hypot(CANVAS_W, CANVAS_H)
                painter.save()
                clip = QPainterPath()
                clip.addEllipse(QPointF(cx, cy), r, r)
                painter.setClipPath(clip, Qt.ClipOperation.IntersectClip)
                layer(painter, card_rect, new, new_pal)
                painter.restore()
                if q < 0.995:
                    painter.setPen(QPen(QColor(255, 255, 255, int(115 * (1.0 - q))), 3.0))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawEllipse(QPointF(cx, cy), r, r)
        elif effect == "blur":
            u_old = span(p, 0.0, 0.6)
            sc_old = 1.0 + 0.1 * ease_in_out(u_old)
            layer(painter, card_rect, old, old_pal, sc=sc_old)
            layer(painter, card_rect, self._blurred(old), old_pal, sc=sc_old, alpha=ease_in(u_old) if old else 0.0)
            u = span(p, 0.15, 1.0)
            a_new = smooth(span(p, 0.15, 0.7))
            blur_left = 1.0 - ease_out(u)
            sc_new = 1.1 - 0.1 * ease_out(u)
            if new is not None:
                layer(painter, card_rect, self._blurred(new), new_pal, sc=sc_new, alpha=a_new)
                layer(painter, card_rect, new, new_pal, sc=sc_new, alpha=a_new * (1.0 - blur_left))
            else:
                layer(painter, card_rect, None, new_pal, sc=sc_new, alpha=a_new)
        else:   # "zoom": a antiga avança devagar, a nova recua de 109% e aparece
            q = ease_out(p)
            layer(painter, card_rect, old, old_pal, sc=1.0 + 0.07 * q, dx=-d * 30.0 * q)
            layer(painter, card_rect, new, new_pal, sc=1.09 - 0.09 * spring(p, SETTLE), dx=d * 40.0 * (1.0 - q),
                  alpha=ease_out(span(p, 0.0, 0.65)))

    def _paint_fullcover_vignettes(self, painter: QPainter, card_rect: QRectF, palette):
        c_dark = QColor(palette.stop0)
        c_dark.setAlpha(185)
        c_mid = QColor(palette.stop0)
        c_mid.setAlpha(85)
        c_trans = QColor(palette.stop0)
        c_trans.setAlpha(0)

        left_grad = QLinearGradient(0, 0, self._cur_layout.vals["left_grad"], 0)
        left_grad.setColorAt(0.0, c_dark)
        left_grad.setColorAt(0.55, c_mid)
        left_grad.setColorAt(1.0, c_trans)
        painter.fillRect(card_rect, left_grad)

        bot_grad = QLinearGradient(0, card_rect.height() - 180, 0, card_rect.height())
        bot_grad.setColorAt(0.0, QColor(0, 0, 0, 0))
        bot_grad.setColorAt(1.0, QColor(6, 5, 8, 175))
        painter.fillRect(card_rect, bot_grad)

    def _paint_fullcover_layer(self, painter: QPainter, card_rect: QRectF, cover_pm: QPixmap | None, palette):
        if self._fullbleed_shape != self._shape_key() and not self._shape_live() and self._full_src is not None:
            self._fullbleed_pixmap = self._prepare_crisp_fullbleed(self._full_src, self.card_shape())
            self._fullbleed_shape = self._shape_key()
            cover_pm = self._fullbleed_pixmap
        if cover_pm is not None and not cover_pm.isNull() and (
            self._fullbleed_shape == self._shape_key() or self.album_pixmap is None or self.album_pixmap.isNull()
        ):
            painter.drawPixmap(card_rect, cover_pm, QRectF(0, 0, cover_pm.width(), cover_pm.height()))
        else:
            self._draw_cover_fit(painter, card_rect)
        self._paint_fullcover_vignettes(painter, card_rect, palette)

    def _draw_fullbleed_cover(self, painter: QPainter, card_rect: QRectF):
        """
        Renderiza a capa do álbum em alta nitidez com vinhetas unificadas à camada da capa.
        Em Idle ↔ Capa, expande/recolhe uma onda circular a partir do botão Play sobre o Dot-Matrix Dual Aura.
        """
        if self._carry_part is not None and self._carry_cover:
            if self._carry_part == "bg":      # sob a capa que voa, as cores dela bem desfocadas: nunca uma faixa preta
                tiny = self.album_pixmap.scaled(5, 5, Qt.AspectRatioMode.IgnoreAspectRatio,
                                                Qt.TransformationMode.SmoothTransformation)
                soft = tiny.scaled(160, 160, Qt.AspectRatioMode.IgnoreAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation)
                painter.drawPixmap(card_rect, soft, QRectF(soft.rect()))
            elif self._carry_part == "shade":
                self._paint_fullcover_vignettes(painter, card_rect, self.current_palette)
            return
        if not self._draws("bg"):
            return
        if self._motion.busy:
            old_full = self._motion.frm.covers.get("full")
            new_full = self._fullbleed_pixmap
            if (old_full is not None and not old_full.isNull()) or (new_full is not None and not new_full.isNull()):
                self._draw_motion_cover(painter, card_rect)
                self._paint_fullcover_vignettes(painter, card_rect, self.current_palette)
                return

        p, _ta, _tdy, _sc, _dark = self._idle_wave_state()
        exiting = getattr(self, "_idle_trans_active", False) and getattr(self, "_idle_trans_target", 1.0) == 0.0
        cover_pm = self._fullbleed_pixmap
        if (cover_pm is None or cover_pm.isNull()) and exiting:
            cover_pm = self._idle_exit_covers.get("full")
        pal = self._idle_exit_palette if (exiting and self._idle_exit_palette is not None) else self.current_palette
        has_any_cover = cover_pm is not None and not cover_pm.isNull()

        if p < 0.998 or not has_any_cover:
            render_idle_dot_dual_aura(painter, card_rect, self._idle_phase_sec, animate=animations_enabled(),
                                      magnet=self._orb_magnet.state(), only=self._idle_only)
            if p > 0.002 and has_any_cover:
                origin, _r = self._play_center()
                max_r = math.hypot(card_rect.width(), card_rect.height())
                painter.save()
                self._clip_origin_wave(painter, origin, max_r, p)
                self._paint_fullcover_layer(painter, card_rect, cover_pm, pal)
                painter.restore()
            return

        self._paint_fullcover_layer(painter, card_rect, cover_pm, pal)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        painter.translate(self.art_margin, self.art_margin)   # o cartão começa depois da margem da janela
        painter.scale(self.scale, self.scale)
        self._begin_layout_frame()   # peças no lugar da faixa do formato atual (free_layout.py)

        # --- 1. Card Arredondado (formato livre; 960x540 de sempre, radius 48) ---
        W, H = float(self.canvas_w), float(self.canvas_h)
        card_rect = QRectF(0, 0, W, H)
        clip_path = QPainterPath()
        radius = self._sheet_radius(48.0)
        clip_path.addRoundedRect(card_rect, radius, radius)
        painter.setClipPath(clip_path)

        if self._carry_part is not None or not self._idle_cache.paint(self, painter, card_rect, 48.0):
            self._paint_card(painter, card_rect)

    def _paint_card(self, painter: QPainter, card_rect: QRectF):
        """O cartão inteiro, já recortado; com `_idle_only`, só o que fica na frente dos orbes (idle_cache.py)."""
        W, H = float(self.canvas_w), float(self.canvas_h)
        self._draw_fullbleed_cover(painter, card_rect)

        p, _ta, _tdy, _sc, _dark = self._idle_wave_state()
        idle_pal = idle_backdrop_palette(current_idle_hub()) if p < 0.998 else None

        # Borda interna sutil de acabamento
        if not self._draws("front"):
            pass
        elif p < 0.5:
            render_idle_card_border(painter, card_rect, 48.0)
        else:
            painter.setPen(QPen(QColor(255, 255, 255, 28), 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(1, 1, W - 2, H - 2), 47, 47)

        # --- 2. Badge Superior Esquerdo: Logo Monocromático ou Onda Sonora Animada (some no cartão baixo) ---
        self._paint_logo(painter, idle_pal)

        # --- 3. Título da Música e Artista ---
        self._paint_track_text(painter)

        # --- 4. Botão Circular Flutuante Play/Pause à Direita ---
        center, radius = self._play_center()
        if self._draws("play"):
            self._draw_floating_play_button(painter, center, radius)

        # --- 5. Barra de Controles Inferior ---
        self._draw_bottom_controls(painter)

    def _draw_floating_play_button(self, painter: QPainter, center: QPointF, base_r: float = 49.0):
        is_hover = (self.hovered_btn == "main")
        is_press = (self.pressed_btn == "main")
        radius = base_r * (46.0 if is_press else (51.0 if is_hover else 49.0)) / 49.0
        btn_t = self._idle_play_button_t()
        hub = current_idle_hub()
        is_light_app = not hub.is_dark

        painter.setPen(Qt.PenStyle.NoPen)
        shadow_a = int(34 + (85 - 34) * btn_t) if is_light_app else 85
        painter.setBrush(QColor(0, 0, 0, shadow_a))
        painter.drawEllipse(QPointF(center.x(), center.y() + 4.0 * base_r / 49.0), radius, radius)

        if is_light_app and btn_t < 0.998:
            pal = idle_backdrop_palette(hub)
            c0 = pal.accent.lighter(108) if is_hover else QColor(pal.accent)
            c1 = QColor(255, 255, 255, 250) if is_hover else QColor(246, 241, 240, 242)
            circle_color = QColor(
                round(c0.red() + (c1.red() - c0.red()) * btn_t),
                round(c0.green() + (c1.green() - c0.green()) * btn_t),
                round(c0.blue() + (c1.blue() - c0.blue()) * btn_t),
                round(c0.alpha() + (c1.alpha() - c0.alpha()) * btn_t),
            )
            i0, i1 = QColor(pal.ink), QColor("#17151C")
            icon_color = QColor(
                round(i0.red() + (i1.red() - i0.red()) * btn_t),
                round(i0.green() + (i1.green() - i0.green()) * btn_t),
                round(i0.blue() + (i1.blue() - i0.blue()) * btn_t),
            )
        else:
            circle_color = QColor(255, 255, 255, 250) if is_hover else QColor(246, 241, 240, 242)
            icon_color = QColor("#17151C") if self._uses_idle_backdrop() else QColor(self.current_palette.stop0).darker(120)
            icon_color.setAlpha(245)

        painter.setBrush(circle_color)
        painter.drawEllipse(center, radius, radius)

        if self.is_playing:
            bar_w, bar_h, gap = 6.5, 28.0, 10.0
            painter.setBrush(icon_color)
            painter.drawRoundedRect(QRectF(center.x() - gap / 2.0 - bar_w, center.y() - bar_h / 2.0, bar_w, bar_h), 2.5, 2.5)
            painter.drawRoundedRect(QRectF(center.x() + gap / 2.0, center.y() - bar_h / 2.0, bar_w, bar_h), 2.5, 2.5)
        else:
            play_path = QPainterPath()
            ox = center.x() + 2.5
            oy = center.y()
            play_path.moveTo(ox - 10.0, oy - 14.0)
            play_path.lineTo(ox + 14.0, oy)
            play_path.lineTo(ox - 10.0, oy + 14.0)
            play_path.closeSubpath()
            painter.setBrush(icon_color)
            painter.drawPath(play_path)

    def _hit_test(self, pos):
        if self.rect_main.contains(pos):
            return "main"
        if self.rect_prev.contains(pos):
            return "prev"
        if self.rect_next.contains(pos):
            return "next"
        if self.rect_bar_hit.contains(pos):
            return "bar"
        if self.rect_shuffle.contains(pos):
            return "shuffle"
        if self.rect_repeat.contains(pos):
            return "repeat"
        return None

    def mousePressEvent(self, event):
        if self.handle_resize_press(event):
            return

        if event.button() == Qt.MouseButton.LeftButton:
            pos = self.card_pos(event)   # coordenadas do cartão (sem a margem da janela)
            hit = self._hit_test(pos)
            if hit == "bar":
                self.pressed_btn = "bar"
                self.is_dragging_bar = True
                self._seek_to_x(pos.x())
                self.update()
            elif hit is not None:
                self.pressed_btn = hit
                self.update()
            else:
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self.handle_resize_move(event):
            return

        pos = self.card_pos(event)   # coordenadas do cartão (sem a margem da janela)
        if (event.buttons() & Qt.MouseButton.LeftButton) and self.pressed_btn == "bar":
            self._seek_to_x(pos.x())
            self.update()
            return

        if (event.buttons() & Qt.MouseButton.LeftButton) and not self._drag_pos.isNull():
            self._drag_window_to(event.globalPosition().toPoint() - self._drag_pos)
            return

        if self.handle_resize_hover(event.position()):
            return

        hit = self._hit_test(pos)
        if hit != self.hovered_btn:
            self.hovered_btn = hit
            self.setCursor(Qt.CursorShape.PointingHandCursor if hit else Qt.CursorShape.ArrowCursor)
            self.update()

    def mouseReleaseEvent(self, event):
        if self.handle_resize_release(event):
            return

        if event.button() == Qt.MouseButton.LeftButton:
            was_dragging_window = not self._drag_pos.isNull()
            pos = self.card_pos(event)   # coordenadas do cartão (sem a margem da janela)
            hit = self._hit_test(pos)

            if self.pressed_btn == "main" and hit == "main":
                self.is_playing = not self.is_playing
                self._ignore_external_state_until = time.perf_counter() + 1.0
                self.command_requested.emit("play" if self.is_playing else "pause", None)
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
            elif self.pressed_btn == "shuffle" and hit == "shuffle":
                self.is_shuffle = not self.is_shuffle
                self.command_requested.emit("shuffle", self.is_shuffle)
            elif self.pressed_btn == "repeat" and hit == "repeat":
                self.repeat_mode = self.next_repeat_mode()
                self.command_requested.emit("repeat", self.repeat_mode)

            self.pressed_btn = None
            self.is_dragging_bar = False
            self._drag_pos = QPoint()
            self.update()
            if was_dragging_window:
                self._on_window_drag_finished()
