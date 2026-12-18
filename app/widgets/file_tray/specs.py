"""
Miniatura do File Tray Widget para o Hub (cartão da Visão Geral / Personalização).
Usa o mesmo `paint_file_tray_card` do widget vivo com estado estático de exemplo.
"""

from PySide6.QtCore import QRectF, QSizeF
from PySide6.QtGui import QPainter

from app.core.i18n import t
from app.core.preview_registry import WidgetSpec, get_widget_spec, register_widget
from app.widgets.file_tray.card_painter import paint_file_tray_card
from app.widgets.file_tray.tray_state import DEFAULT_SHAPE, VIEW_FAN, FileTrayState, TrayItem

CARD_W, CARD_H = DEFAULT_SHAPE


def mock_state() -> FileTrayState:
    mb = 1024 * 1024
    st = FileTrayState(animated=False, view_mode=VIEW_FAN)
    st.add_items(
        [
            TrayItem("C:\\demo\\Catalogo.fig", "Catalogo.fig", "FIG", int(3.2 * mb)),
            TrayItem("C:\\demo\\Logo.png", "Logo.png", "PNG", int(2.4 * mb)),
            TrayItem("C:\\demo\\Foto.png", "Foto.png", "PNG", int(1.7 * mb)),
            TrayItem("C:\\demo\\Orcamento.pdf", "Orcamento.pdf", "PDF", int(1.2 * mb)),
            TrayItem("C:\\demo\\Contrato.pdf", "Contrato.pdf", "PDF", int(1.4 * mb)),
            TrayItem("C:\\demo\\Demo.mp4", "Demo.mp4", "MP4", int(2.5 * mb)),
        ],
        animate=False,
    )
    return st


def paint_file_tray(p: QPainter, rect: QRectF, state=None, theme=None):
    st = state or mock_state()
    scale = min(rect.width() / CARD_W, rect.height() / CARD_H)
    w, h = CARD_W * scale, CARD_H * scale
    target = QRectF(rect.x() + (rect.width() - w) / 2.0, rect.y() + (rect.height() - h) / 2.0, w, h)
    p.save()
    p.translate(target.topLeft())
    p.scale(scale, scale)
    paint_file_tray_card(p, QRectF(0.0, 0.0, CARD_W, CARD_H), st, theme=theme)
    p.restore()


def init_file_tray_spec() -> WidgetSpec:
    spec = get_widget_spec("file_tray")
    if spec:
        return spec
    spec = WidgetSpec(
        id="file_tray",
        title=t("overview_card_file_tray"),
        subtitle="Aimedget",
        natural_size=QSizeF(CARD_W, CARD_H),
        paint=paint_file_tray,
        mock_state=mock_state,
        category="widget",
    )
    register_widget(spec)
    return spec
