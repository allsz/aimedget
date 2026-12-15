"""
Página do Battery Widget no Hub: posição, aparência (bento 2×2: centro do anel, nome, textos visíveis, última linha),
tamanho, comportamento (lembrar posição, fixar no desktop, exibir ao iniciar, abrir agora), atalho e dispositivos.
"""

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from app.core.config_manager import config_manager
from app.core.screen_metrics import SCALE_PCT_MAX, SCALE_PCT_MIN
from app.core.i18n import t
from app.hub.components.direction_pad import DirectionPad
from app.hub.components.fold import Fold
from app.hub.components.help_badge import HelpBadge
from app.hub.components.phone_battery_card import PhoneBatteryCard
from app.hub.components.pill_switch import PillSwitch
from app.hub.components.position_picker import PositionPicker
from app.hub.components.scale_card import ScaleCard
from app.hub.components.shortcut_picker import ShortcutPicker
from app.hub.components.tab_pill import Blend, ChipGroup, _mix
from app.hub.components.theme_import_dialog import warning_color
from app.hub.pages import BaseHubPage
from app.hub.service_bridge import get_service_bridge
from app.hub.theme import HubTheme, THEME_LIGHT
from app.hub.ui_tokens import ROWS_GAP
from app.widgets.battery import layout as lay
from app.widgets.battery.card_state import (
    FACE_BOTH,
    FACE_HOVER,
    FACE_ICON,
    FACE_PERCENT,
    LABEL_NAME,
    LABEL_TYPE,
    SHOW_ALL,
    SHOW_HEADER,
    SHOW_NAMES,
    SHOW_NONE,
)

# Células segmentadas do bento 2×2: (chave da opção, título, [(valor, rótulo)])
SEGMENTED_CHOICES = (
    ("face", "battery_opt_face_title",
     ((FACE_HOVER, "battery_face_hover_short"), (FACE_ICON, "battery_face_icon"),
      (FACE_PERCENT, "battery_face_percent_short"), (FACE_BOTH, "battery_face_both_short"))),
    ("label", "battery_opt_label_title",
     ((LABEL_NAME, "battery_label_name_short"), (LABEL_TYPE, "battery_label_type"))),
    ("odd", "battery_opt_odd_title",
     ((lay.ODD_CENTER, "battery_odd_center"), (lay.ODD_LEFT, "battery_odd_left"))),
)


def _show_flags(show: str) -> tuple[bool, bool]:
    """(mostrar_titulo, mostrar_nomes) a partir da opção `show`."""
    return show in (SHOW_ALL, SHOW_HEADER), show in (SHOW_ALL, SHOW_NAMES)


def _flags_to_show(show_title: bool, show_names: bool) -> str:
    if show_title and show_names:
        return SHOW_ALL
    if show_title:
        return SHOW_HEADER
    if show_names:
        return SHOW_NAMES
    return SHOW_NONE


class _DashedTogglePill(QPushButton):
    """Botão-pílula de alternância (Opção 07): sólido preenchido no ON, contorno tracejado transparente no OFF."""

    def __init__(self, label: str, checked: bool, theme: HubTheme, parent=None):
        super().__init__(label, parent)
        self._theme = theme
        self._hovered = False
        self.setCheckable(True)
        self.setChecked(bool(checked))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(56, 36)
        self.setStyleSheet("QPushButton { background: transparent; border: 0; }")
        self._blend = Blend(1.0 if checked else 0.0, self.update, self)
        self.toggled.connect(lambda on: self._blend.set(1.0 if on else 0.0, animated=self.isVisible()))

    def set_checked(self, checked: bool, animated: bool = True):
        checked = bool(checked)
        if self.isChecked() != checked:
            self.blockSignals(True)
            self.setChecked(checked)
            self.blockSignals(False)
        self._blend.set(1.0 if checked else 0.0, animated=animated and self.isVisible())

    def set_theme(self, theme: HubTheme):
        self._theme = theme
        self.update()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        u = max(0.0, min(1.0, self._blend.value))
        r = QRectF(0.75, 0.75, self.width() - 1.5, self.height() - 1.5)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # OFF: contorno tracejado (slot vazio/oculto); desvanece conforme o preenchimento sólido entra
        if u < 0.99:
            dash_col = QColor(self._theme.mute if self._hovered else self._theme.line)
            dash_col.setAlphaF(dash_col.alphaF() * (1.0 - u))
            pen = QPen(dash_col, 1.25, Qt.PenStyle.CustomDashLine, Qt.PenCapStyle.RoundCap)
            pen.setDashPattern([4.0, 3.0])
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, 10.0, 10.0)

        # ON: pílula sólida com a mesma cor do chip selecionado no ChipGroup ao lado
        if u > 0.01:
            fill = QColor(self._theme.chip_on)
            fill.setAlphaF(u)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0), 10.0, 10.0)

        # Texto "%" centralizado, migrando de `mute` (ou `text` no hover) para `chip_ink`
        off_ink = QColor(self._theme.text if self._hovered else self._theme.mute)
        on_ink = QColor(self._theme.chip_ink)
        f = QFont(self.font())
        f.setPixelSize(13)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        p.setPen(_mix(off_ink, on_ink, u))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())
        p.end()


class BatteryPage(BaseHubPage):
    def __init__(self, theme: HubTheme = THEME_LIGHT, parent=None):
        super().__init__(title=t("battery_title"), subtitle=t("battery_subtitle"), theme=theme, parent=parent)
        self.bridge = get_service_bridge()
        self.controller = self.bridge.battery_controller
        self._groups: dict[str, ChipGroup] = {}
        self._bento_cells: list[QFrame] = []
        self._bento_titles: list[tuple[QLabel, str]] = []
        self._build_ui()
        self.controller.options_changed.connect(lambda _o: self._sync_options())
        self.controller.ring_color_changed.connect(self._sync_follow_accent)

    def _bento_cell(self, title_key: str) -> tuple[QFrame, QVBoxLayout]:
        cell = QFrame()
        cell.setObjectName("BentoCell")
        lay_c = QVBoxLayout(cell)
        lay_c.setContentsMargins(14, 12, 14, 12)
        lay_c.setSpacing(10)
        lbl = QLabel(t(title_key))
        lbl.setStyleSheet(f"font-size: 12.5px; font-weight: 600; color: {self._theme.body}; background: transparent;")
        lay_c.addWidget(lbl)
        self._bento_cells.append(cell)
        self._bento_titles.append((lbl, title_key))
        return cell, lay_c

    def _build_appearance_bento(self) -> QFrame:
        card = QFrame()
        card.setProperty("class", "HubCard")
        grid = QGridLayout(card)
        grid.setContentsMargins(14, 14, 14, 14)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(0, 11)
        grid.setColumnStretch(1, 10)

        # Linha 0 (largura total): Centro do anel + botão-pílula "%" tracejado/sólido ao lado do segmentado
        c_face, l_face = self._bento_cell("battery_opt_face_title")
        face_row = QHBoxLayout()
        face_row.setContentsMargins(0, 0, 0, 0)
        face_row.setSpacing(8)
        g_face = ChipGroup(
            [(v, t(k)) for v, k in SEGMENTED_CHOICES[0][2]],
            lambda v: self.controller.set_option("face", v),
            self._theme,
            selected=self.controller.options.face,
            segmented=True,
        )
        self.btn_pct_sign = _DashedTogglePill("%", self.controller.options.percent_sign, self._theme, c_face)
        self.btn_pct_sign.setToolTip(t("battery_show_pct_sign_lbl"))
        self.btn_pct_sign.toggled.connect(self.controller.set_percent_sign)
        self._pct_sign_fx = QGraphicsOpacityEffect(self.btn_pct_sign)
        self.btn_pct_sign.setGraphicsEffect(self._pct_sign_fx)
        self._pct_sign_dim = Blend(1.0 if self.controller.options.face != FACE_ICON else 0.42,
                                   self._apply_pct_sign_dim, self)
        self._apply_pct_sign_dim()
        face_row.addWidget(g_face, stretch=1)
        face_row.addWidget(self.btn_pct_sign)
        l_face.addStretch()
        l_face.addLayout(face_row)
        self._groups["face"] = g_face
        grid.addWidget(c_face, 0, 0, 1, 2)

        # Linhas 1–2, Coluna 1 (topo): Nome abaixo do anel (esmaece suavemente quando "Nomes" está desligado)
        self._label_cell, l_label = self._bento_cell("battery_opt_label_title")
        g_label = ChipGroup(
            [(v, t(k)) for v, k in SEGMENTED_CHOICES[1][2]],
            lambda v: self.controller.set_option("label", v),
            self._theme,
            selected=self.controller.options.label,
            segmented=True,
        )
        l_label.addStretch()
        l_label.addWidget(g_label)
        self._groups["label"] = g_label
        self._label_fx = QGraphicsOpacityEffect(self._label_cell)
        self._label_cell.setGraphicsEffect(self._label_fx)
        show_t, show_n = _show_flags(self.controller.options.show)
        self._label_dim = Blend(1.0 if show_n else 0.42, self._apply_label_dim, self)
        self._apply_label_dim()
        grid.addWidget(self._label_cell, 1, 1)

        # Linhas 1–2, Coluna 0 (ocupa 2 linhas): Textos visíveis — bandeja interna com 3 linhas + PillSwitch animado
        c_show, l_show = self._bento_cell("battery_opt_show_title")
        self._show_tray = QFrame()
        self._show_tray.setObjectName("ShowTray")
        tray_l = QVBoxLayout(self._show_tray)
        tray_l.setContentsMargins(0, 0, 0, 0)
        tray_l.setSpacing(0)

        row_t = QHBoxLayout()
        row_t.setContentsMargins(12, 8, 10, 8)
        self._lbl_show_title = QLabel(t("battery_show_title_lbl"))
        self._lbl_show_title.setStyleSheet("font-size: 12.5px; font-weight: 500; background: transparent;")
        self.sw_show_title = PillSwitch(checked=show_t, theme=self._theme)
        self.sw_show_title.toggled.connect(self._on_show_toggle)
        row_t.addWidget(self._lbl_show_title, stretch=1)
        row_t.addWidget(self.sw_show_title)
        tray_l.addLayout(row_t, stretch=1)

        self._show_sep = QFrame()
        self._show_sep.setFixedHeight(1)
        tray_l.addWidget(self._show_sep)

        row_n = QHBoxLayout()
        row_n.setContentsMargins(12, 8, 10, 8)
        self._lbl_show_names = QLabel(t("battery_show_names_lbl"))
        self._lbl_show_names.setStyleSheet("font-size: 12.5px; font-weight: 500; background: transparent;")
        self.sw_show_names = PillSwitch(checked=show_n, theme=self._theme)
        self.sw_show_names.toggled.connect(self._on_show_toggle)
        row_n.addWidget(self._lbl_show_names, stretch=1)
        row_n.addWidget(self.sw_show_names)
        tray_l.addLayout(row_n, stretch=1)

        # Terceira linha: "X dispositivos" (vive na linha do título; esmaece quando o título está desligado)
        self._count_sep = QFrame()
        self._count_sep.setFixedHeight(1)
        tray_l.addWidget(self._count_sep)
        self._count_row = QFrame()
        row_c = QHBoxLayout(self._count_row)
        row_c.setContentsMargins(12, 8, 10, 8)
        self._lbl_show_count = QLabel(t("battery_show_count_lbl"))
        self._lbl_show_count.setStyleSheet("font-size: 12.5px; font-weight: 500; background: transparent;")
        self.sw_show_count = PillSwitch(checked=self.controller.options.count, theme=self._theme)
        self.sw_show_count.toggled.connect(self.controller.set_show_count)
        row_c.addWidget(self._lbl_show_count, stretch=1)
        row_c.addWidget(self.sw_show_count)
        tray_l.addWidget(self._count_row, stretch=1)
        self._count_fx = QGraphicsOpacityEffect(self._count_row)
        self._count_row.setGraphicsEffect(self._count_fx)
        self._count_dim = Blend(1.0 if show_t else 0.42, self._apply_count_dim, self)
        self._apply_count_dim()

        l_show.addWidget(self._show_tray, stretch=1)
        grid.addWidget(c_show, 1, 0, 2, 1)

        # Linha 2, Coluna 1 (embaixo): Última linha (texto puro, sem ícone à esquerda)
        c_odd, l_odd = self._bento_cell("battery_opt_odd_title")
        g_odd = ChipGroup(
            [(v, t(k)) for v, k in SEGMENTED_CHOICES[2][2]],
            lambda v: self.controller.set_option("odd", v),
            self._theme,
            selected=self.controller.options.odd,
            segmented=True,
        )
        l_odd.addStretch()
        l_odd.addWidget(g_odd)
        self._groups["odd"] = g_odd
        grid.addWidget(c_odd, 2, 1)

        self._style_bento(self._theme)
        return card

    def _style_bento(self, theme: HubTheme):
        cell_css = (
            f"QFrame#BentoCell {{ background-color: {theme.panel2}; "
            f"border: 1px solid {theme.line}; border-radius: 12px; }}"
        )
        for c in self._bento_cells:
            c.setStyleSheet(cell_css)
        for lbl, _k in self._bento_titles:
            lbl.setStyleSheet(f"font-size: 12.5px; font-weight: 600; color: {theme.body}; background: transparent;")
        self._show_tray.setStyleSheet(
            f"QFrame#ShowTray {{ background-color: {theme.bg}; "
            f"border: 1px solid {theme.line}; border-radius: 10px; }}"
        )
        self._show_sep.setStyleSheet(f"background-color: {theme.line}; border: 0;")
        self._count_sep.setStyleSheet(f"background-color: {theme.line}; border: 0;")
        self._count_row.setStyleSheet("background: transparent;")
        for lbl in (self._lbl_show_title, self._lbl_show_names, self._lbl_show_count):
            lbl.setStyleSheet(f"font-size: 12.5px; font-weight: 500; color: {theme.text}; background: transparent;")

    def _apply_label_dim(self):
        self._label_fx.setOpacity(max(0.2, min(1.0, self._label_dim.value)))

    def _apply_count_dim(self):
        self._count_fx.setOpacity(max(0.2, min(1.0, self._count_dim.value)))

    def _apply_pct_sign_dim(self):
        self._pct_sign_fx.setOpacity(max(0.2, min(1.0, self._pct_sign_dim.value)))

    def _on_show_toggle(self, _checked: bool):
        val = _flags_to_show(self.sw_show_title.isChecked(), self.sw_show_names.isChecked())
        self.controller.set_option("show", val)
        self._label_dim.set(1.0 if self.sw_show_names.isChecked() else 0.42, animated=self.isVisible())
        self._count_dim.set(1.0 if self.sw_show_title.isChecked() else 0.42, animated=self.isVisible())

    def _build_ui(self):
        # 1. Posição
        card, row = self._card()
        pos_info = self._info("weather_pos_title", "weather_pos_sub", 14)
        row.addLayout(pos_info, stretch=1)
        row.setAlignment(pos_info, Qt.AlignmentFlag.AlignVCenter)
        self.pos_picker = PositionPicker(current_pos="tr", theme=self._theme, parent=card)
        self.pos_picker.position_changed.connect(self.bridge.move_battery_to_screen_position)
        row.addWidget(self.pos_picker)
        self.content_layout.addWidget(card)

        # 2. Aparência (Bento 2×2)
        self.content_layout.addWidget(self._build_appearance_bento())

        # 3. Tamanho (escala do cartão inteiro, como nos outros widgets)
        self.scale_card = ScaleCard(
            "weather_size_title", "weather_size_sub", self._theme, SCALE_PCT_MIN, SCALE_PCT_MAX, self
        )
        self.scale_card.auto_clicked.connect(lambda: self.controller.set_scale(None))
        self.scale_card.live_changed.connect(lambda pct: self.controller.apply_scale_live(pct / 100.0))
        self.scale_card.committed.connect(lambda pct: self.controller.set_scale(pct / 100.0))
        self.content_layout.addWidget(self.scale_card)
        self.controller.skin.scale_applied.connect(lambda _s: self._sync_size())   # acompanha a animação quadro a quadro
        self.controller.scale_changed.connect(lambda _s: self._sync_size())
        self._sync_size()

        # 3b. Formato, Direção de expansão (D-Pad) e Overflow entre monitores
        card, col = self._card(vertical=True)
        col.setSpacing(ROWS_GAP)

        # Linha 1: Formato livre + Padrão
        row_shape = QHBoxLayout()
        size_info = self._info("battery_size_title", "battery_size_sub", 14)
        row_shape.addLayout(size_info, stretch=1)
        row_shape.setAlignment(size_info, Qt.AlignmentFlag.AlignVCenter)
        self.btn_reset = self._chip(t("battery_shape_reset"), self.controller.reset_size)
        row_shape.addWidget(self.btn_reset, alignment=Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(row_shape)

        col.addWidget(self._divider())

        # Linha 2: Direção de expansão + Console Cross D-Pad
        row_expand = QHBoxLayout()
        expand_info = QVBoxLayout()
        expand_info.setSpacing(2)
        self._lbl_expand_title = QLabel(t("battery_expand_title"))
        self._lbl_expand_title.setStyleSheet("font-size: 13.5px; font-weight: 600;")
        self._lbl_expand_sub = QLabel(self._format_expand_sub(self.controller.options.expand))
        self._lbl_expand_sub.setWordWrap(True)
        self._lbl_expand_sub.setStyleSheet(f"color: {self._theme.mute}; font-size: 12.5px;")
        self._texts.append((self._lbl_expand_title, "battery_expand_title"))
        self._subs.append(self._lbl_expand_sub)
        expand_info.addWidget(self._lbl_expand_title)
        expand_info.addWidget(self._lbl_expand_sub)
        row_expand.addLayout(expand_info, stretch=1)
        row_expand.setAlignment(expand_info, Qt.AlignmentFlag.AlignVCenter)
        self.direction_pad = DirectionPad(
            directions=self.controller.options.expand,
            theme=self._theme,
            parent=card,
        )
        self.direction_pad.directions_changed.connect(self._on_expand_changed)
        row_expand.addWidget(self.direction_pad, alignment=Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(row_expand)

        col.addWidget(self._divider())

        # Linha 3: Overflow entre monitores + HelpBadge (?) + PillSwitch (com guarda de monitor único)
        row_ov = QHBoxLayout()
        ov_info = QVBoxLayout()
        ov_info.setSpacing(2)
        ov_title_row = QHBoxLayout()
        ov_title_row.setSpacing(6)
        self._lbl_overflow_title = QLabel(t("battery_overflow_title"))
        self._lbl_overflow_title.setStyleSheet("font-size: 13.5px; font-weight: 600;")
        self._texts.append((self._lbl_overflow_title, "battery_overflow_title"))
        self.overflow_help = HelpBadge(t("battery_overflow_help"), self._theme, card, key="battery_overflow_help")
        ov_title_row.addWidget(self._lbl_overflow_title)
        ov_title_row.addWidget(self.overflow_help, alignment=Qt.AlignmentFlag.AlignVCenter)
        ov_title_row.addStretch()
        self._lbl_overflow_sub = QLabel(t("battery_overflow_sub"))
        self._lbl_overflow_sub.setWordWrap(True)
        self._lbl_overflow_sub.setStyleSheet(f"color: {self._theme.mute}; font-size: 12.5px;")
        self._texts.append((self._lbl_overflow_sub, "battery_overflow_sub"))
        self._subs.append(self._lbl_overflow_sub)
        ov_info.addLayout(ov_title_row)
        ov_info.addWidget(self._lbl_overflow_sub)
        row_ov.addLayout(ov_info, stretch=1)
        row_ov.setAlignment(ov_info, Qt.AlignmentFlag.AlignVCenter)

        self.sw_overflow = PillSwitch(
            checked=self.controller.options.overflow and self._screen_count() > 1,
            theme=self._theme,
            before_toggle=self._can_toggle_overflow,
            parent=card,
        )
        self.sw_overflow.toggled.connect(self.controller.set_overflow)
        row_ov.addWidget(self.sw_overflow, alignment=Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(row_ov)

        # Aviso discreto em Fold quando o usuário tenta ativar overflow com apenas 1 monitor
        self._lbl_overflow_warn = QLabel(t("battery_overflow_single_screen"))
        self._lbl_overflow_warn.setWordWrap(True)
        self._lbl_overflow_warn.setStyleSheet(
            f"color: {warning_color(self._theme)}; font-size: 12px; font-weight: 500;"
        )
        self.fold_overflow_warn = Fold(self._lbl_overflow_warn, gap=0)
        self.fold_overflow_warn.set_open(False)
        col.addWidget(self.fold_overflow_warn)
        self._overflow_warn_timer = QTimer(self)
        self._overflow_warn_timer.setSingleShot(True)
        self._overflow_warn_timer.setInterval(3500)
        self._overflow_warn_timer.timeout.connect(lambda: self.fold_overflow_warn.set_open(False))

        self.content_layout.addWidget(card)

        # 4. Comportamento
        card, col = self._card(vertical=True)
        col.setSpacing(ROWS_GAP)
        self.sw_remember = self._switch_row(
            col, "weather_opt_remember_title", "weather_opt_remember_sub",
            bool(config_manager.get_battery("remember_position", False)), self.controller.set_remember_position)
        self.controller.remember_position_changed.connect(lambda on: self._sync_switch(self.sw_remember, on))
        col.addWidget(self._divider())
        self.sw_desktop = self._switch_row(
            col, "weather_opt_desktop_title", "weather_opt_desktop_sub",
            self.controller.skin.is_desktop_mode(), self.controller.set_desktop_mode)
        self.controller.desktop_mode_changed.connect(lambda on: self._sync_switch(self.sw_desktop, on))
        col.addWidget(self._divider())
        self.sw_startup = self._switch_row(
            col, "weather_opt_startup_title", "weather_opt_startup_sub",
            bool(config_manager.get_battery("show_on_startup", False)),
            lambda on: config_manager.set_battery("show_on_startup", bool(on)))
        col.addWidget(self._divider())
        self.sw_accent = self._switch_row(
            col, "battery_follow_accent_title", "battery_follow_accent_sub",
            bool(config_manager.get_battery("follow_accent", False)), self._on_follow_accent)
        col.addWidget(self._divider())
        show_row = QHBoxLayout()
        show_info = self._info("weather_opt_show_title", "weather_opt_show_sub")
        show_row.addLayout(show_info, stretch=1)
        show_row.setAlignment(show_info, Qt.AlignmentFlag.AlignVCenter)
        self.btn_show = self._chip(t("weather_opt_show_btn"), self._on_show_clicked)
        show_row.addWidget(self.btn_show, alignment=Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(show_row)
        self.content_layout.addWidget(card)

        # 5. Bateria do celular (rede local via KDE Connect — desligado por padrão)
        self.phone_card = PhoneBatteryCard(self.controller, self._theme, self)
        self.content_layout.addWidget(self.phone_card)

        # 6. Dispositivos suportados
        card, row = self._card()
        row.addLayout(self._info("battery_sources_title", "battery_sources_sub", 14), stretch=1)
        self.sources_help = HelpBadge(t("battery_sources_help"), self._theme, card, key="battery_sources_help")
        row.addWidget(self.sources_help, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.content_layout.addWidget(card)

        # 7. Atalho de teclado (sempre o último card em todas as abas do Hub)
        card, row = self._card()
        hk_info = self._info("perf_hotkey_title", "perf_hotkey_sub", 14)
        row.addLayout(hk_info, stretch=1)
        row.setAlignment(hk_info, Qt.AlignmentFlag.AlignVCenter)
        self.hk_picker = ShortcutPicker(
            current_shortcut=config_manager.get_battery("hotkey", "Win+Alt+E"),
            default_shortcut="Win+Alt+E",
            theme=self._theme,
            parent=card,
        )
        self.hk_picker.shortcut_changed.connect(self.bridge.set_battery_hotkey)
        row.addWidget(self.hk_picker)
        self.content_layout.addWidget(card)

        self.content_layout.addStretch()

    @staticmethod
    def _screen_count() -> int:
        return len(QGuiApplication.screens())

    @staticmethod
    def _format_expand_sub(expand: str) -> str:
        e = lay.normalize_expand(expand)
        if e == "lrud":
            return t("battery_expand_auto")
        names = [t(f"battery_dir_{d}") for d in lay.EXPAND_DIRS if d in e]
        axis = lay.expand_axis(e)
        axis_key = (
            "battery_expand_axis_x" if axis == "x"
            else "battery_expand_axis_y" if axis == "y"
            else "battery_expand_axis_both"
        )
        return f"{' + '.join(names)} — {t(axis_key)}"

    def _on_expand_changed(self, value: str):
        self._lbl_expand_sub.setText(self._format_expand_sub(value))
        self.controller.set_expand(value)

    def _can_toggle_overflow(self, target_checked: bool) -> bool:
        if target_checked and self._screen_count() <= 1:
            self.sw_overflow.shake()
            self._lbl_overflow_warn.setText(t("battery_overflow_single_screen"))
            self.fold_overflow_warn.set_open(True)
            self._overflow_warn_timer.start()
            return False
        self._overflow_warn_timer.stop()
        self.fold_overflow_warn.set_open(False)
        return True

    def _on_follow_accent(self, enabled: bool):
        self.controller.set_follow_accent(enabled)

    def _on_show_clicked(self):
        self.bridge.set_battery_enabled(True)
        self.controller.skin.raise_()
        self.controller.skin.activateWindow()

    # --- Sincronização ---

    @staticmethod
    def _sync_switch(sw: PillSwitch, enabled: bool, animated: bool = False):
        if sw.isChecked() != enabled:
            sw.blockSignals(True)
            sw.set_checked(enabled, animated=animated)
            sw.blockSignals(False)

    def _sync_options(self):
        vis = self.isVisible()
        for key, group in self._groups.items():
            value = getattr(self.controller.options, key)
            if group.selected() != value:
                group.set_selected(value, animated=vis)
        show_t, show_n = _show_flags(self.controller.options.show)
        self._sync_switch(self.sw_show_title, show_t, animated=vis)
        self._sync_switch(self.sw_show_names, show_n, animated=vis)
        self._label_dim.set(1.0 if show_n else 0.42, animated=vis)
        self._sync_switch(self.sw_show_count, self.controller.options.count, animated=vis)
        self._count_dim.set(1.0 if show_t else 0.42, animated=vis)
        self.btn_pct_sign.set_checked(self.controller.options.percent_sign, animated=vis)
        self._pct_sign_dim.set(1.0 if self.controller.options.face != FACE_ICON else 0.42, animated=vis)
        self.direction_pad.set_directions(self.controller.options.expand, emit=False)
        self._lbl_expand_sub.setText(self._format_expand_sub(self.controller.options.expand))
        self._sync_switch(self.sw_overflow, self.controller.options.overflow and self._screen_count() > 1, animated=vis)

    def _sync_size(self):
        """Chip Automático e polegar seguem o widget (inclusive enquanto ele anima até o tamanho novo)."""
        pct = max(SCALE_PCT_MIN, min(SCALE_PCT_MAX, int(round(self.controller.skin.scale() * 100))))
        self.scale_card.set_state(self.controller.is_scale_auto(), pct)

    def _sync_follow_accent(self):
        self._sync_switch(
            self.sw_accent,
            bool(config_manager.get_battery("follow_accent", False)),
            animated=self.isVisible(),
        )

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_options()
        self._sync_size()
        self._sync_follow_accent()
        self._sync_switch(self.sw_desktop, self.controller.skin.is_desktop_mode())
        self._sync_switch(self.sw_remember, bool(config_manager.get_battery("remember_position", False)))

    # --- Tema & idioma ---

    def set_theme(self, theme: HubTheme):
        super().set_theme(theme)
        self._style_bento(theme)
        for sub in self._subs:
            sub.setStyleSheet(f"color: {theme.mute}; font-size: 12.5px;")
        self._lbl_overflow_warn.setStyleSheet(
            f"color: {warning_color(theme)}; font-size: 12px; font-weight: 500;"
        )
        for w in (
            self.pos_picker,
            self.scale_card,
            self.direction_pad,
            self.sw_overflow,
            self.hk_picker,
            self.sw_show_title,
            self.sw_show_names,
            self.sw_show_count,
            self.btn_pct_sign,
            self.sw_remember,
            self.sw_desktop,
            self.sw_startup,
            self.sw_accent,
            self.phone_card,
            *self._groups.values(),
        ):
            if hasattr(w, "set_theme"):
                w.set_theme(theme)

    def retranslate_ui(self):
        self.set_header(t("battery_title"), t("battery_subtitle"))
        for lbl, key in self._texts:
            txt = t(key)
            lbl.setText(txt)
            if lbl in self._subs:
                lbl.setVisible(bool(txt))
        for lbl, key in self._bento_titles:
            lbl.setText(t(key))
        for key, _title, chips in SEGMENTED_CHOICES:
            group = self._groups[key]
            for value, label_key in chips:
                group.button(value).setText(t(label_key))
        self._lbl_show_title.setText(t("battery_show_title_lbl"))
        self._lbl_show_names.setText(t("battery_show_names_lbl"))
        self._lbl_show_count.setText(t("battery_show_count_lbl"))
        self.btn_pct_sign.setToolTip(t("battery_show_pct_sign_lbl"))
        self._lbl_expand_sub.setText(self._format_expand_sub(self.controller.options.expand))
        self.overflow_help.set_text(t("battery_overflow_help"))
        self._lbl_overflow_warn.setText(t("battery_overflow_single_screen"))
        self.btn_reset.setText(t("battery_shape_reset"))
        self.scale_card.retranslate()
        self.btn_show.setText(t("weather_opt_show_btn"))
        self.phone_card.retranslate_ui()
