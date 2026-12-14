"""
PreviewCard - Componente de cartão visual para exibição de widgets e skins no Hub.
- Renderiza a pintura vetorial real do widget/skin em escala calculada automaticamente.
- Cache de QPixmap em alta resolução (DPI-aware) renderizado sob demanda.
- Suporta estados de seleção, hover e rótulos tipográficos refinados.
"""

from typing import Any
from PySide6.QtCore import Qt, Signal, QRectF, QSize, QPointF
from PySide6.QtGui import (
    QPainter,
    QColor,
    QPixmap,
    QFont,
    QPainterPath,
    QMouseEvent,
    QPen,
)
from PySide6.QtWidgets import QWidget, QSizePolicy

from app.core.i18n import i18n
from app.core.preview_registry import WidgetSpec, SkinSpec
from app.core.typography import get_ui_font
from app.hub.theme import HubTheme, THEME_DARK

STATE_FADE_MS = 160   # troca de conteúdo da miniatura (ex.: outra cidade no Clima), mesma do PreviewStage


class PreviewCard(QWidget):
    """
    Cartão interativo contendo a pré-visualização vetorial escalada de um Widget ou Skin.
    """

    BADGE_H = 16.0
    BADGE_INSET_Y = 6.0
    BADGE_BAND = 28.0  # = inset + altura do selo + respiro até a prévia

    clicked = Signal(str)  # Emite o id da skin ou widget ao ser clicado
    active_toggled = Signal(str, bool)  # Emite (skin_id, is_active) ao alternar o controle de seleção

    def __init__(
        self,
        spec: WidgetSpec | SkinSpec,
        state: Any = None,
        theme: HubTheme = THEME_DARK,
        is_selected: bool = False,
        show_active_toggle: bool = False,
        is_active_in_menu: bool = True,
        before_toggle_callback=None,
        show_badge: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._show_badge = show_badge   # selo "EM USO" mesmo sem o toggle de menu (ex.: galeria de temas)
        self._spec = spec
        self._state = state if state is not None else spec.mock_state()
        self._theme = theme
        self._is_selected = is_selected
        # 0..1 que persegue o estado "selecionado": borda, texto, selo e ponto entram/saem com movimento
        from app.hub.components.tab_pill import Blend
        self._sel = Blend(1.0 if is_selected else 0.0, self.update, self)
        self._is_hovered = False
        self._show_active_toggle = show_active_toggle
        self._is_active_in_menu = is_active_in_menu
        self._before_toggle_callback = before_toggle_callback

        self._cached_pixmap: QPixmap | None = None
        self._cache_key: tuple | None = None
        self._card_pixmap: QPixmap | None = None
        self._card_cache_key: tuple | None = None
        self._fade_from: QPixmap | None = None   # miniatura antiga durante `fade_to_state`
        self._fade_t = 1.0
        self._fade_anim = None
        i18n.language_changed.connect(self._on_language_changed)

        self._available = getattr(spec, "available", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor if self._available else Qt.CursorShape.ArrowCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumSize(130, 155)

        self.toggle_switch = None
        if self._show_active_toggle:
            from app.core.i18n import t
            from app.hub.components.pill_switch import PillSwitch

            self.toggle_switch = PillSwitch(
                checked=self._is_active_in_menu,
                theme=self._theme,
                compact=True,
                before_toggle=self._handle_before_toggle,
                parent=self,
            )
            self.toggle_switch.setToolTip(t("music_skin_toggle_tooltip"))
            self.toggle_switch.toggled_value.connect(self._on_switch_toggled)

    def sizeHint(self) -> QSize:
        return QSize(185, 170)

    def _handle_before_toggle(self, target_state: bool) -> bool:
        if self._before_toggle_callback is not None:
            can_toggle = self._before_toggle_callback(self._spec.id, target_state)
            if not can_toggle:
                from PySide6.QtGui import QCursor
                from PySide6.QtWidgets import QToolTip
                from app.core.i18n import t

                QToolTip.showText(QCursor.pos(), t("music_skin_min_one"))
                return False
        return True

    def _on_switch_toggled(self, checked: bool):
        self._is_active_in_menu = checked
        self.update()
        self.active_toggled.emit(self._spec.id, checked)

    def set_active_in_menu(self, active: bool):
        self._is_active_in_menu = active
        if self.toggle_switch:
            self.toggle_switch.blockSignals(True)
            self.toggle_switch.set_checked(active, animated=True)
            self.toggle_switch.blockSignals(False)
        self.update()

    def is_active_in_menu(self) -> bool:
        return self._is_active_in_menu

    def set_active(self, active: bool):
        self.set_active_in_menu(active)

    def is_active(self) -> bool:
        return self.is_active_in_menu()

    def set_toggleable(self, toggleable: bool, tooltip: str = ""):
        self._show_active_toggle = toggleable
        self._invalidate_cache()
        if toggleable and self.toggle_switch is None:
            from app.core.i18n import t
            from app.hub.components.pill_switch import PillSwitch

            self.toggle_switch = PillSwitch(
                checked=self._is_active_in_menu,
                theme=self._theme,
                compact=True,
                before_toggle=self._handle_before_toggle,
                parent=self,
            )
            self.toggle_switch.setToolTip(tooltip or t("music_skin_toggle_tooltip"))
            self.toggle_switch.toggled_value.connect(self._on_switch_toggled)
            self.toggle_switch.show()

            w = float(self.width())
            h = float(self.height())
            label_area_h = 38.0
            foot_y = h - label_area_h
            sw_w = float(self.toggle_switch.width())
            sw_h = float(self.toggle_switch.height())
            sw_x = int(w - 12.0 - sw_w)
            sw_y = int(foot_y + (label_area_h - sw_h) / 2.0)
            self.toggle_switch.move(sw_x, sw_y)
        elif not toggleable and self.toggle_switch is not None:
            self.toggle_switch.hide()
        self.update()

    def set_selected(self, selected: bool):
        if self._is_selected != selected:
            self._is_selected = selected
            self._sel.set(1.0 if selected else 0.0, animated=self.isVisible())
            self.update()

    def is_selected(self) -> bool:
        return self._is_selected

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        if self.toggle_switch:
            self.toggle_switch.set_theme(theme)
        self._invalidate_cache()
        self.update()

    def spec(self):
        return self._spec

    def set_state(self, state: Any):
        self._state = state
        self._invalidate_cache()
        self.update()

    def fade_to_state(self, state: Any) -> bool:
        """Troca o conteúdo da miniatura dissolvendo a antiga na nova (160 ms). Só dissolve se o desenho MUDOU
        (quem chama pode mandar o estado novo para todas as skins: as que não mostram aquilo ficam paradas); sem
        animações (ou fora da tela), na hora. Devolve True se dissolveu."""
        from app.core.widget_animator import animations_enabled

        old = self._cached_pixmap
        if old is None or old.isNull() or not self.isVisible() or not animations_enabled():
            self._stop_fade()
            self.set_state(state)
            return False
        self.set_state(state)
        dpr = self.devicePixelRatioF() or 1.0
        new = self._ensure_preview_pixmap(self._stage_rect(float(self.width()), float(self.height())), dpr)
        if new is not None and new.toImage() == old.toImage():
            return False   # nada visível mudou: sem dissolver (dois iguais meio transparentes "piscariam")
        if self._fade_anim is None:
            from PySide6.QtCore import QEasingCurve
            from app.core.clock_animation import ClockAnimation

            self._fade_anim = ClockAnimation(self)
            self._fade_anim.setStartValue(0.0)
            self._fade_anim.setEndValue(1.0)
            self._fade_anim.setDuration(STATE_FADE_MS)
            self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._fade_anim.valueChanged.connect(self._on_fade_step)
            self._fade_anim.finished.connect(self._stop_fade)
        self._fade_anim.stop()
        self._fade_from = old
        self._fade_t = 0.0
        self._card_pixmap = None   # o cartão inteiro em cache tem a miniatura antiga
        self._fade_anim.start()
        self.update()
        return True

    def is_fading(self) -> bool:
        return self._fade_from is not None

    def _on_fade_step(self, value):
        self._fade_t = max(0.0, min(1.0, float(value)))
        self.update()

    def _stop_fade(self):
        if self._fade_anim is not None:
            self._fade_anim.stop()
        self._fade_from = None
        self._fade_t = 1.0
        self.update()

    def _on_language_changed(self, _lang: str):
        self.update()   # a chave do cache leva o idioma: redesenha com o texto novo

    def _invalidate_cache(self):
        self._cached_pixmap = None
        self._cache_key = None
        self._card_pixmap = None
        self._card_cache_key = None

    def enterEvent(self, event):
        self._is_hovered = self._available
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._is_hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent):
        if self._available and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._spec.id)
        super().mousePressEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._invalidate_cache()
        if self.toggle_switch:
            w = float(self.width())
            h = float(self.height())
            label_area_h = 38.0
            foot_y = h - label_area_h
            sw_w = float(self.toggle_switch.width())
            sw_h = float(self.toggle_switch.height())
            sw_x = int(w - 12.0 - sw_w)
            sw_y = int(foot_y + (label_area_h - sw_h) / 2.0)
            self.toggle_switch.move(sw_x, sw_y)

    @staticmethod
    def _stage_rect(w: float, h: float) -> QRectF:
        """Palco da miniatura dentro do cartão (acima do rodapé com o título)."""
        label_area_h = 38.0
        stage_margin = 6.0
        return QRectF(stage_margin, stage_margin, w - stage_margin * 2.0, h - label_area_h - stage_margin)

    def _ensure_preview_pixmap(self, stage_rect: QRectF, dpr: float) -> QPixmap | None:
        """A miniatura do estado atual, do cache ou desenhada agora."""
        cache_key = (
            int(round(stage_rect.width())),
            int(round(stage_rect.height())),
            dpr,
            self._theme.mode,
            i18n.current_language,   # o texto dentro da miniatura é traduzido
            id(self._state),
        )
        if self._cached_pixmap is None or self._cache_key != cache_key:
            self._cached_pixmap = self._render_preview_pixmap(stage_rect.width(), stage_rect.height(), dpr)
            self._cache_key = cache_key
        return self._cached_pixmap

    def _render_preview_pixmap(self, stage_w: float, stage_h: float, dpr: float) -> QPixmap:
        """Gera o Pixmap da pré-visualização com anti-aliasing e escala perfeita."""
        px_w = max(1, int(round(stage_w * dpr)))
        px_h = max(1, int(round(stage_h * dpr)))

        pixmap = QPixmap(px_w, px_h)
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)

        p = QPainter(pixmap)
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )

        # Determina o tamanho natural do widget
        natural = (
            self._spec.natural_size(self._state)
            if callable(self._spec.natural_size)
            else self._spec.natural_size
        )
        nat_w = max(1.0, float(natural.width()))
        nat_h = max(1.0, float(natural.height()))

        # Margens internas do palco para a miniatura respirar. Em cards com seletor de
        # ativação, o topo reserva uma faixa para o selo "EM USO" (sem sobrepor a prévia).
        padding = 12.0
        top_reserve = self.BADGE_BAND if (self._show_active_toggle or self._show_badge) else 0.0
        top_pad = top_reserve if top_reserve else padding
        avail_w = max(10.0, stage_w - padding * 2.0)
        avail_h = max(10.0, stage_h - top_pad - padding)

        # Auto-fit dinâmico: escala proporcional matemática sem números mágicos
        scale = min(avail_w / nat_w, avail_h / nat_h, 1.0)

        draw_w = nat_w * scale
        draw_h = nat_h * scale
        draw_x = (stage_w - draw_w) * 0.5
        draw_y = top_pad + (avail_h - draw_h) * 0.5

        # Renderiza a função pura de pintura da skin / widget
        p.save()
        p.translate(draw_x, draw_y)
        p.scale(scale, scale)
        self._spec.paint(p, QRectF(0.0, 0.0, nat_w, nat_h), self._state, self._theme)
        p.restore()
        p.end()

        return pixmap

    def _full_cache_key(self, dpr: float) -> tuple:
        t_obj = self._theme
        return (
            self.width(),
            self.height(),
            dpr,
            t_obj.mode,
            t_obj.panel2,
            t_obj.line,
            t_obj.accent,
            t_obj.text,
            t_obj.mute,
            t_obj.widget_inset,
            t_obj.ink,
            self._is_selected,
            self._is_hovered,
            self._show_active_toggle,
            self._show_badge,
            self._is_active_in_menu,
            self._available,
            i18n.current_language,
            id(self._state),
            self._spec.id,
            self._spec.title,
        )

    def warm_cache(self) -> bool:
        """Pré-rasteriza o cartão em repouso fora da rolagem (evita stutter frio na 1ª rolagem da página)."""
        w, h = float(self.width()), float(self.height())
        if w < 1.0 or h < 1.0 or self._sel.is_animating() or self._fade_from is not None:
            return False
        dpr = self.devicePixelRatioF() or 1.0
        full_key = self._full_cache_key(dpr)
        if self._card_pixmap is not None and self._card_cache_key == full_key:
            return False
        pm = QPixmap(max(1, round(w * dpr)), max(1, round(h * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        cp = QPainter(pm)
        self._draw_card(cp, w, h, dpr)
        cp.end()
        self._card_pixmap = pm
        self._card_cache_key = full_key
        return True

    def paintEvent(self, event):
        w = float(self.width())
        h = float(self.height())
        if w < 1.0 or h < 1.0:
            return
        dpr = self.devicePixelRatioF() or 1.0
        if not self._sel.is_animating() and self._fade_from is None:
            self.warm_cache()
            if self._card_pixmap is not None:
                p = QPainter(self)
                p.drawPixmap(0, 0, self._card_pixmap)
                p.end()
                return

        p = QPainter(self)
        self._draw_card(p, w, h, dpr)
        p.end()

    def _draw_card(self, p: QPainter, w: float, h: float, dpr: float):
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )

        rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        card_radius = 10.0

        # Cores de container e borda baseadas no estado
        bg_color = QColor(self._theme.panel2)
        sel = max(0.0, min(1.0, self._sel.value))
        if self._is_hovered:
            base_color = QColor(self._theme.mute)
        else:
            base_color = QColor(self._theme.line)
        accent = QColor(self._theme.accent)
        border_color = QColor(
            round(base_color.red() + (accent.red() - base_color.red()) * sel),
            round(base_color.green() + (accent.green() - base_color.green()) * sel),
            round(base_color.blue() + (accent.blue() - base_color.blue()) * sel),
        )
        border_width = 1.0 + 0.6 * sel

        # Fundo do cartão
        path = QPainterPath()
        path.addRoundedRect(rect, card_radius, card_radius)
        p.fillPath(path, bg_color)
        p.setPen(QPen(border_color, border_width))
        p.drawPath(path)

        # Região do Palco / Estágio visual (área onde o widget aparece)
        label_area_h = 38.0   # rodapé com o título (o mesmo de `_stage_rect`)
        stage_rect = self._stage_rect(w, h)

        # Fundo sutil do palco para destacar o widget
        stage_path = QPainterPath()
        stage_path.addRoundedRect(stage_rect, card_radius - 2.0, card_radius - 2.0)
        p.fillPath(stage_path, QColor(self._theme.widget_inset))

        self._ensure_preview_pixmap(stage_rect, dpr)

        if self._cached_pixmap:
            base = 0.38 if (self._show_active_toggle and not self._is_active_in_menu) else 1.0
            at = QPointF(stage_rect.x(), stage_rect.y())
            p.save()
            if self._fade_from is not None and self._fade_t < 1.0:
                p.setOpacity(base * (1.0 - self._fade_t))
                p.drawPixmap(at, self._fade_from)
                p.setOpacity(base * self._fade_t)
            else:
                p.setOpacity(base)
            p.drawPixmap(at, self._cached_pixmap)
            p.restore()

        # Rodapé: Título e Indicador de Seleção
        foot_y = h - label_area_h
        text_x = 12.0
        right_reserved = 48.0 if self._show_active_toggle else 24.0
        text_rect = QRectF(text_x, foot_y, w - text_x - right_reserved, label_area_h)

        is_disabled = (self._show_active_toggle and not self._is_active_in_menu) or not self._available
        if is_disabled:
            text_color = QColor(self._theme.mute)
        else:
            plain = QColor(self._theme.text)
            text_color = QColor(
                round(plain.red() + (accent.red() - plain.red()) * sel),
                round(plain.green() + (accent.green() - plain.green()) * sel),
                round(plain.blue() + (accent.blue() - plain.blue()) * sel),
            )
        p.setFont(get_ui_font(12, QFont.Weight.DemiBold if sel > 0.5 else QFont.Weight.Medium))
        p.setPen(text_color)
        p.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._spec.title,
        )

        # Badge elegante "EM USO" no palco se for a skin selecionada
        if (self._show_active_toggle or self._show_badge) and sel > 0.01:
            from app.core.i18n import t

            badge_w = 52.0
            badge_h = self.BADGE_H
            badge_x = stage_rect.x() + 8.0
            badge_y = stage_rect.y() + self.BADGE_INSET_Y
            b_rect = QRectF(badge_x, badge_y, badge_w, badge_h)
            b_path = QPainterPath()
            b_path.addRoundedRect(b_rect, 4.0, 4.0)
            p.save()
            p.setOpacity(p.opacity() * sel)
            p.translate(0.0, (1.0 - sel) * 4.0)   # o selo sobe ao entrar
            p.fillPath(b_path, QColor(self._theme.accent))
            p.setFont(get_ui_font(9.0, QFont.Weight.Bold))
            p.setPen(QColor(self._theme.ink))
            p.drawText(b_rect, Qt.AlignmentFlag.AlignCenter, t("music_skin_active_badge"))
            p.restore()

        # Ponto indicador tradicional quando selecionado (somente para escolha única sem toggle)
        if not self._show_active_toggle and not self._show_badge and sel > 0.01:
            dot_r = 3.5 * sel
            dot_cx = w - 16.0
            dot_cy = foot_y + label_area_h * 0.5
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self._theme.accent))
            p.drawEllipse(QPointF(dot_cx, dot_cy), dot_r, dot_r)
