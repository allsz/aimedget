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
    MORPH, SETTLE, TrackMotionMixin, bump, clamp, ease_in_out, ease_out, smooth, span, spring,
)
from app.core.frame_clock import FrameTimer
from app.core.widget_animator import animations_enabled

# Dimensões nativas do canvas 16:9
CANVAS_W = 960
CANVAS_H = 540
SQUARE_PX = 640   # capa quadrada usada só durante a troca de faixa (os anéis giram/escalam um a um)


class RippleSkin(FreeCoverMixin, CrispIconsMixin, TrackMotionMixin, BaseMusicSkin):
    """
    Skin Wide Ripple (inspirada em wide_ripple.html - Circle Cover Widget):
    - 4 círculos concêntricos da capa do álbum expandindo do centro (600px, 810px, 1020px, 1230px no canvas 960x540)
      com escurecimento progressivo (0%, 50%, 72%, 88%) e anéis translúcidos sutis.
    - Pré-renderização bicúbica em alta definição (SmoothTransformation) para nitidez máxima sem custo por frame.
    - Badge superior esquerdo com logo monocromático branco do provedor ou equalizador animado.
    - Tipografia limpa à esquerda (Título + Artista em caixa alta).
    - Botão circular branco flutuante de Play/Pause à direita.
    - Barra inferior integrada: Anterior, Barra de Progresso com marcador vertical, Próximo, Shuffle e Repeat.
    """

    # Anéis concêntricos convertidos de 640x370 (400, 540, 680, 820) para 960x540 (escala 1.5x)
    # Formato: (diâmetro_px, opacidade_sombra_preta_0_255, opacidade_borda_branca_0_255, espessura_borda)
    RIPPLE_RINGS = (
        (1230, 224, 36, 1.5),  # 820 * 1.5 -> shade 0.88, border rgba(255,255,255,0.14)
        (1020, 184, 36, 1.5),  # 680 * 1.5 -> shade 0.72, border rgba(255,255,255,0.14)
        (810, 128, 36, 1.5),   # 540 * 1.5 -> shade 0.50, border rgba(255,255,255,0.14)
        (600, 0, 72, 3.0),     # 400 * 1.5 -> shade 0.00, border 2px rgba(255,255,255,0.28)
    )
    CARD_RADIUS: float = 42.0
    TRACK_MOTION_SKIN = "ripple"
    SHAPE_KEY = "card_shape_ripple"    # cada skin lembra o seu tamanho
    LEGACY_SHAPE_KEY = "card_shape"
    LAYOUT_SKIN = "ripple"     # formato livre (free_layout.py): anéis pelo tamanho do cartão, peças por faixa
    USES_APP_IDLE_BACKDROP = True
    _fallback_square_pm: QPixmap | None = None

    def __init__(self, scale: float | None = None):
        super().__init__(CANVAS_W, CANVAS_H, scale=scale)

        self.svg_prev = QSvgRenderer(get_vinyl_asset("icon-prev.svg"))
        self.svg_next = QSvgRenderer(get_vinyl_asset("icon-next.svg"))
        self.soundwave = SoundWaveVisualizer()
        self._ripple_pixmap: QPixmap | None = None
        self._ripple_src: QImage | None = None     # capa recortada no quadrado (fonte do fundo em qualquer formato)
        self._ripple_shape: tuple[int, int] | None = None
        self._ripple_square: QPixmap | None = None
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
    def _square_crop(img: QImage) -> QImage:
        """Miniatura 16:9 com barras (comum no YouTube) ou capa alta: fica só o quadrado central."""
        w, h = img.width(), img.height()
        if w > h * 1.18:
            return img.copy((w - h) // 2, 0, h, h)
        if h > w * 1.18:
            return img.copy(0, (h - w) // 2, w, w)
        return img

    @classmethod
    def _prepare_crisp_ripple(cls, img: QImage, shape: tuple[float, float] = (CANVAS_W, CANVAS_H)) -> QPixmap:
        """
        Gera o fundo de ondas concêntricas (Ripple) em alta definição no formato `shape` do cartão (960x540 por padrão),
        pré-escalando cada anel circular com SmoothTransformation da CPU. Os anéis crescem com a diagonal do cartão.
        """
        img = cls._square_crop(img)
        W, H = max(1, int(round(shape[0]))), max(1, int(round(shape[1])))
        k = math.hypot(W, H) / math.hypot(CANVAS_W, CANVAS_H)
        canvas = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
        canvas.fill(QColor("#0b0b0d"))

        p = QPainter(canvas)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        cx, cy = W / 2.0, H / 2.0

        for base_d, shade_alpha, border_alpha, border_w in cls.RIPPLE_RINGS:
            diameter = max(1, int(round(base_d * k)))
            scaled = img.scaled(
                diameter,
                diameter,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            sw, sh = scaled.width(), scaled.height()
            sx = max(0, (sw - diameter) // 2)
            sy = max(0, (sh - diameter) // 2)

            ring_rect = QRectF(cx - diameter / 2.0, cy - diameter / 2.0, diameter, diameter)

            p.save()
            clip = QPainterPath()
            clip.addEllipse(ring_rect)
            p.setClipPath(clip)

            p.drawImage(ring_rect, scaled, QRectF(sx, sy, diameter, diameter))

            if shade_alpha > 0:
                p.fillRect(QRectF(0, 0, W, H), QColor(0, 0, 0, shade_alpha))
            p.restore()

            # Borda circular translúcida de cada onda
            p.setPen(QPen(QColor(255, 255, 255, border_alpha), border_w))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(ring_rect)

        p.end()
        return QPixmap.fromImage(canvas)

    def _shape_key(self) -> tuple[int, int]:
        return int(round(self.canvas_w)), int(round(self.canvas_h))

    def _shape_live(self) -> bool:
        """O formato está mudando agora (canto arrastado ou mola): o fundo é desenhado ao vivo, sem refazer o cache."""
        return self._is_resizing or self.is_shape_animating()

    @staticmethod
    def _prepare_square(img: QImage) -> QPixmap:
        """A capa recortada no quadrado central e pré-escalada uma vez: fonte dos anéis durante a troca de faixa."""
        w, h = img.width(), img.height()
        side = min(w, h)
        img = img.copy((w - side) // 2, (h - side) // 2, side, side)
        return QPixmap.fromImage(img.scaled(SQUARE_PX, SQUARE_PX, Qt.AspectRatioMode.IgnoreAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation))

    @classmethod
    def _fallback_square(cls) -> QPixmap:
        """Sem capa: o fundo ocioso Dot-Matrix Dual Aura no lugar dela (em cache por tema/acento)."""
        hub = current_idle_hub()
        key = (hub.mode, hub.accent)
        if getattr(cls, "_fallback_square_key", None) != key or cls._fallback_square_pm is None:
            pm = QPixmap(SQUARE_PX, SQUARE_PX)
            pm.fill(QColor("#0b0b0d"))
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            render_idle_dot_dual_aura(p, QRectF(0, 0, SQUARE_PX, SQUARE_PX), hub=hub, animate=False)
            p.end()
            cls._fallback_square_pm = pm
            cls._fallback_square_key = key
        return cls._fallback_square_pm

    def _update_and_cache_cover(self, thumb_bytes: bytes) -> bool:
        if thumb_bytes and thumb_bytes != self._last_thumb_bytes:
            self._last_thumb_bytes = thumb_bytes
            img = QImage.fromData(thumb_bytes)
            if not img.isNull():
                had_cover = self.album_pixmap is not None and not self.album_pixmap.isNull()
                self.album_pixmap = QPixmap.fromImage(img)
                self._ripple_src = self._square_crop(img)
                self._ripple_pixmap = self._prepare_crisp_ripple(self._ripple_src, self.card_shape())
                self._ripple_shape = self._shape_key()
                self._ripple_square = self._prepare_square(img)
                self.target_palette = extract_palette_from_image(img)
                self._on_cover_transition(had_cover, True)
                self._note_cover_for_track()
                return True
        elif not thumb_bytes and self._default_cover_due():
            if self._last_thumb_bytes:
                had_cover = self.album_pixmap is not None and not self.album_pixmap.isNull()
                exit_covers = {"ripple": self._ripple_pixmap} if self._ripple_pixmap is not None else None
                self._idle_exit_provider = self.provider
                self._last_thumb_bytes = b""
                self.album_pixmap = None
                self._ripple_pixmap = None
                self._ripple_src = None
                self._ripple_shape = None
                self._ripple_square = None
                self.target_palette = get_default_palette()
                self._on_cover_transition(had_cover, False, exit_covers=exit_covers)
                return True
        return False

    def _motion_covers(self) -> dict:
        return {"square": self._ripple_square}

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

    # --- Troca de faixa animada (protótipo: mockups/music-track-change.html, aba Echos) ---

    def _draw_ring(self, painter: QPainter, square: QPixmap, i: int, sc: float = 1.0, rot: float = 0.0,
                   alpha: float = 1.0, grow: float | None = None, shrink: float | None = None, isc: float = 1.0,
                   border: bool = True):
        """
        Um anel (i=0 o de fora, 3 o do meio) desenhado da capa quadrada: `sc` escala o anel inteiro, `rot` (rad) gira
        a capa dentro dele, `grow`/`shrink` revelam só um disco/anel a partir do centro/da borda e `isc` escala a capa
        dentro do círculo.
        """
        diameter, shade_alpha, border_alpha, border_w = self.RIPPLE_RINGS[i]
        r_full = diameter / 2.0
        painter.save()
        painter.translate(self.canvas_w / 2.0, self.canvas_h / 2.0)   # anéis no centro, crescendo com a diagonal
        k = sc * self._ring_k()
        if k != 1.0:
            painter.scale(k, k)
        path = QPainterPath()
        if shrink is not None:
            path.addEllipse(QPointF(0.0, 0.0), r_full, r_full)
            hole = QPainterPath()
            r_in = max(0.0, r_full * (1.0 - shrink))
            hole.addEllipse(QPointF(0.0, 0.0), r_in, r_in)
            path = path.subtracted(hole)
        else:
            r = max(0.01, r_full * (1.0 if grow is None else grow))
            path.addEllipse(QPointF(0.0, 0.0), r, r)
        painter.save()
        painter.setClipPath(path, Qt.ClipOperation.IntersectClip)
        painter.setOpacity(painter.opacity() * alpha)
        if rot:
            painter.rotate(math.degrees(rot))
        if isc != 1.0:
            painter.scale(isc, isc)
        painter.drawPixmap(QRectF(-r_full, -r_full, diameter, diameter), square, QRectF(square.rect()))
        if shade_alpha > 0:
            painter.fillRect(QRectF(-2 * r_full, -2 * r_full, 4 * r_full, 4 * r_full), QColor(0, 0, 0, shade_alpha))
        painter.restore()
        if border:
            painter.setPen(QPen(QColor(255, 255, 255, int(border_alpha * alpha)), border_w))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(0.0, 0.0), r_full, r_full)
        painter.restore()

    def carry_cover(self):
        d = self.RIPPLE_RINGS[-1][0] * self._ring_k()
        return (QRectF((self.canvas_w - d) / 2.0, (self.canvas_h - d) / 2.0, d, d), d / 2.0, 0.0, 0.5)

    def _ring_k(self) -> float:
        """Os anéis crescem com a diagonal do cartão (1 no 16:9 de sempre)."""
        return math.hypot(self.canvas_w, self.canvas_h) / math.hypot(CANVAS_W, CANVAS_H)

    def _draw_wavefront(self, painter: QPainter, radius: float, sc: float, alpha: float):
        painter.save()
        painter.translate(self.canvas_w / 2.0, self.canvas_h / 2.0)
        painter.scale(sc * self._ring_k(), sc * self._ring_k())
        painter.setPen(QPen(QColor(255, 255, 255, int(255 * alpha)), 3.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(0.0, 0.0), max(0.1, radius), max(0.1, radius))
        painter.restore()

    def _draw_motion_rings(self, painter: QPainter, card_rect: QRectF):
        """Os anéis durante a troca: capa antiga embaixo, a nova entra pelo efeito escolhido."""
        m = self._motion
        p, d, effect = m.p, m.direction, m.effect
        old = m.frm.covers.get("square") or self._fallback_square()
        new = self._ripple_square or self._fallback_square()
        painter.fillRect(card_rect, QColor("#0b0b0d"))
        for i in range(4):
            depth = 3 - i                     # 0 = anel do meio, 3 = o de fora
            k = depth if d > 0 else i         # ordem da onda: próxima de dentro para fora, anterior de fora para dentro
            if effect == "ripple":
                sc = 1.0 + 0.03 * bump(span(p, 0.0, 0.5)) if i == 3 else 1.0
                self._draw_ring(painter, old, i, sc=sc)
                q = clamp(spring(span(p, k * 0.07, k * 0.07 + 0.68), MORPH))
                if q > 0.001:
                    if d > 0:
                        self._draw_ring(painter, new, i, sc=sc, grow=q, border=False)
                    else:
                        self._draw_ring(painter, new, i, sc=sc, shrink=q, border=False)
                    if q < 0.995:
                        r_full = self.RIPPLE_RINGS[i][0] / 2.0
                        self._draw_wavefront(painter, r_full * q if d > 0 else r_full * (1.0 - q), sc, 0.6 * (1.0 - q))
            elif effect == "shock":
                q = span(p, k * 0.07, 1.0)
                amp = 0.05 + 0.025 * depth
                sc = 1.0 - amp * math.exp(-4.2 * q) * math.sin(2.0 * math.pi * 1.3 * q)
                self._draw_ring(painter, old, i, sc=sc)
                self._draw_ring(painter, new, i, sc=sc, alpha=smooth(span(q, 0.06, 0.2)), border=False)
            elif effect == "depth":
                q = span(p, k * 0.08, k * 0.08 + 0.62)
                self._draw_ring(painter, old, i)
                self._draw_ring(painter, new, i, alpha=ease_out(span(q, 0.0, 0.5)),
                                isc=1.16 - 0.16 * spring(q, SETTLE), border=False)
            else:   # "spin": o do meio dá uma volta e troca no meio do giro; os de fora balançam ao contrário
                if i == 3:
                    rot = d * 2.0 * math.pi * ease_in_out(p)
                    sw = smooth(span(p, 0.34, 0.52))
                    sc = 1.0 - 0.05 * bump(p)
                else:
                    rot = -d * 0.12 * depth * bump(span(p, k * 0.05, 1.0))
                    sw = smooth(span(p, 0.34 + k * 0.04, 0.52 + k * 0.04))
                    sc = 1.0
                self._draw_ring(painter, old, i, sc=sc, rot=rot)
                self._draw_ring(painter, new, i, sc=sc, rot=rot, alpha=sw, border=False)

    def _paint_ripple_vignettes(self, painter: QPainter, card_rect: QRectF):
        """Vinhetas esquerda e inferior unificadas à camada da capa (nunca saltam separadas)."""
        left_grad = QLinearGradient(0.0, 0.0, self._cur_layout.vals["left_grad"], 0.0)
        left_grad.setColorAt(0.0, QColor(0, 0, 0, 115))
        left_grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.fillRect(card_rect, left_grad)

        bot_grad = QLinearGradient(0.0, card_rect.height(), 0.0, 0.0)
        bot_grad.setColorAt(0.00, QColor(0, 0, 0, 217))
        bot_grad.setColorAt(0.38, QColor(0, 0, 0, 89))
        bot_grad.setColorAt(0.60, QColor(0, 0, 0, 0))
        bot_grad.setColorAt(1.00, QColor(0, 0, 0, 0))
        painter.fillRect(card_rect, bot_grad)

    def _paint_ripple_cover_layer(self, painter: QPainter, card_rect: QRectF, cover_pm: QPixmap | None):
        if self._ripple_shape != self._shape_key() and not self._shape_live() and self._ripple_src is not None:
            self._ripple_pixmap = self._prepare_crisp_ripple(self._ripple_src, self.card_shape())
            self._ripple_shape = self._shape_key()
            cover_pm = self._ripple_pixmap
        if cover_pm is not None and not cover_pm.isNull() and (
            self._ripple_shape == self._shape_key() or self._ripple_src is None
        ):
            painter.drawPixmap(card_rect, cover_pm, QRectF(0, 0, cover_pm.width(), cover_pm.height()))
        else:
            painter.fillRect(card_rect, QColor("#0b0b0d"))
            square = self._ripple_square or self._fallback_square()
            for i in range(len(self.RIPPLE_RINGS)):
                self._draw_ring(painter, square, i)
        self._paint_ripple_vignettes(painter, card_rect)

    def _draw_ripple_background(self, painter: QPainter, card_rect: QRectF):
        """
        Renderiza os 4 círculos concêntricos (Ripple) e aplica o gradiente escuro inferior
        unificado à camada da capa. Em Idle ↔ Capa, expande/recolhe uma onda circular a partir
        do botão Play direto sobre o Dot-Matrix Dual Aura.
        """
        if self._carry_part is not None and self._carry_cover:
            if self._carry_part == "bg":
                painter.fillRect(card_rect, QColor("#0b0b0d"))
            elif self._carry_part == "back":
                for i in range(len(self.RIPPLE_RINGS) - 1):   # o do meio é a capa que voa
                    self._draw_ring(painter, self._ripple_square or self._fallback_square(), i)
            elif self._carry_part == "shade":
                self._paint_ripple_vignettes(painter, card_rect)
            return
        if not self._draws("bg"):
            return
        if self._motion.busy:
            old_sq = self._motion.frm.covers.get("square")
            new_sq = self._ripple_square
            if (old_sq is not None and not old_sq.isNull()) or (new_sq is not None and not new_sq.isNull()):
                self._draw_motion_rings(painter, card_rect)
                self._paint_ripple_vignettes(painter, card_rect)
                return

        p, _ta, _tdy, _sc, _dark = self._idle_wave_state()
        cover_pm = self._ripple_pixmap
        if (cover_pm is None or cover_pm.isNull()) and getattr(self, "_idle_trans_active", False):
            cover_pm = self._idle_exit_covers.get("ripple")
        has_any_cover = (self._ripple_src is not None) or (cover_pm is not None and not cover_pm.isNull())

        if p < 0.998 or not has_any_cover:
            idle_pal = render_idle_dot_dual_aura(painter, card_rect, self._idle_phase_sec, animate=animations_enabled(),
                                                 magnet=self._orb_magnet.state(), only=self._idle_only)
            cx, cy = card_rect.center().x(), card_rect.center().y()
            k = self._ring_k()

            # Sensação de camadas: 2º anel levemente mais escuro, 3º um pouco mais escuro, borda externa mais profunda
            band_alphas = (28, 18, 9) if not idle_pal.is_dark else (52, 34, 18)
            for idx, band_alpha in enumerate(band_alphas):
                outer_d = self.RIPPLE_RINGS[idx][0] * k
                inner_d = self.RIPPLE_RINGS[idx + 1][0] * k
                band = QPainterPath()
                band.setFillRule(Qt.FillRule.OddEvenFill)
                if idx == 0:
                    band.addRect(card_rect)
                else:
                    band.addEllipse(QRectF(cx - outer_d / 2.0, cy - outer_d / 2.0, outer_d, outer_d))
                band.addEllipse(QRectF(cx - inner_d / 2.0, cy - inner_d / 2.0, inner_d, inner_d))
                band_col = QColor(idle_pal.ring_shade)
                band_col.setAlpha(band_alpha)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(band_col)
                painter.drawPath(band)

            for base_d, _shade_alpha, border_alpha, border_w in self.RIPPLE_RINGS:
                diameter = base_d * k
                ring_rect = QRectF(cx - diameter / 2.0, cy - diameter / 2.0, diameter, diameter)
                ring_col = QColor(idle_pal.ring_border)
                ring_col.setAlpha(int(border_alpha * (0.55 if not idle_pal.is_dark else 0.75)))
                painter.setPen(QPen(ring_col, border_w))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(ring_rect)

            if p > 0.002 and has_any_cover:
                origin, _r = self._play_center()
                max_r = math.hypot(card_rect.width(), card_rect.height())
                painter.save()
                self._clip_origin_wave(painter, origin, max_r, p)
                self._paint_ripple_cover_layer(painter, card_rect, cover_pm)
                painter.restore()
            return

        self._paint_ripple_cover_layer(painter, card_rect, cover_pm)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        painter.translate(self.art_margin, self.art_margin)   # o cartão começa depois da margem da janela
        painter.scale(self.scale, self.scale)
        self._begin_layout_frame()   # peças no lugar da faixa do formato atual (free_layout.py)

        # --- 1. Card Arredondado (formato livre; 960x540 de sempre, radius 42 = 28px * 1.5) ---
        W, H = float(self.canvas_w), float(self.canvas_h)
        card_rect = QRectF(0, 0, W, H)
        clip_path = QPainterPath()
        radius = self._sheet_radius(42.0)
        clip_path.addRoundedRect(card_rect, radius, radius)
        painter.setClipPath(clip_path)

        if self._carry_part is not None or not self._idle_cache.paint(self, painter, card_rect, 42.0):
            self._paint_card(painter, card_rect)

    def _paint_card(self, painter: QPainter, card_rect: QRectF):
        """O cartão inteiro, já recortado; com `_idle_only`, só o que fica na frente dos orbes (idle_cache.py)."""
        W, H = float(self.canvas_w), float(self.canvas_h)
        self._draw_ripple_background(painter, card_rect)

        p, _ta, _tdy, _sc, _dark = self._idle_wave_state()
        idle_pal = idle_backdrop_palette(current_idle_hub()) if p < 0.998 else None

        # Borda interna sutil de acabamento
        if not self._draws("front"):
            pass
        elif p < 0.5:
            render_idle_card_border(painter, card_rect, 42.0)
        else:
            painter.setPen(QPen(QColor(255, 255, 255, 28), 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(1, 1, W - 2, H - 2), 41, 41)

        # --- 2. Badge Superior Esquerdo: Logo Monocromático ou Onda Sonora Animada (some no cartão baixo) ---
        self._paint_logo(painter, idle_pal)

        # --- 3. Título da Música e Artista (embaixo à esquerda, fiel ao wide_ripple.html) ---
        self._paint_track_text(painter)

        # --- 4. Botão Circular Flutuante Play/Pause à Direita ---
        center, radius = self._play_center()
        if self._draws("play"):
            self._draw_floating_play_button(painter, center, radius)

        # --- 5. Barra de Controles Inferior ---
        self._draw_bottom_controls(painter)

    def _draw_floating_play_button(self, painter: QPainter, center: QPointF, base_r: float = 54.0):
        is_hover = (self.hovered_btn == "main")
        is_press = (self.pressed_btn == "main")
        radius = base_r * (50.0 if is_press else (56.0 if is_hover else 54.0)) / 54.0
        btn_t = self._idle_play_button_t()
        hub = current_idle_hub()
        is_light_app = not hub.is_dark

        painter.setPen(Qt.PenStyle.NoPen)
        shadow_a = int(36 + (102 - 36) * btn_t) if is_light_app else 102
        painter.setBrush(QColor(0, 0, 0, shadow_a))
        painter.drawEllipse(QPointF(center.x(), center.y() + 8.0 * base_r / 54.0), radius, radius)

        if is_light_app and btn_t < 0.998:
            pal = idle_backdrop_palette(hub)
            c0 = pal.accent.lighter(108) if is_hover else QColor(pal.accent)
            c1 = QColor(255, 255, 255, 250) if is_hover else QColor(255, 255, 255, 235)
            circle_color = QColor(
                round(c0.red() + (c1.red() - c0.red()) * btn_t),
                round(c0.green() + (c1.green() - c0.green()) * btn_t),
                round(c0.blue() + (c1.blue() - c0.blue()) * btn_t),
                round(c0.alpha() + (c1.alpha() - c0.alpha()) * btn_t),
            )
            i0, i1 = QColor(pal.ink), QColor("#111111")
            icon_color = QColor(
                round(i0.red() + (i1.red() - i0.red()) * btn_t),
                round(i0.green() + (i1.green() - i0.green()) * btn_t),
                round(i0.blue() + (i1.blue() - i0.blue()) * btn_t),
            )
        else:
            circle_color = QColor(255, 255, 255, 250) if is_hover else QColor(255, 255, 255, 235)
            icon_color = QColor("#111111")

        painter.setBrush(circle_color)
        painter.drawEllipse(center, radius, radius)

        if self.is_playing:
            bar_w, bar_h, gap = 6.5, 26.0, 9.0
            painter.setBrush(icon_color)
            painter.drawRoundedRect(QRectF(center.x() - gap / 2.0 - bar_w, center.y() - bar_h / 2.0, bar_w, bar_h), 2.0, 2.0)
            painter.drawRoundedRect(QRectF(center.x() + gap / 2.0, center.y() - bar_h / 2.0, bar_w, bar_h), 2.0, 2.0)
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
