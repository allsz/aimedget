"""
Fundo ocioso barato: entre um quadro e outro só os orbes andam, então o resto vira duas fotos (a base do cartão, atrás
dos orbes; pontos, texto, botões, disco e anéis, na frente) e cada quadro é foto + orbes + foto.

Regra de validade: qualquer `update()` da skin (hover, tema, texto...) descarta as fotos; só o quadro pedido pelos
próprios orbes as mantém. Como rede de segurança, a chave leva todos os valores simples da skin. As fotos só são tiradas
no segundo quadro igual: animações seguem no desenho direto, sem tirar foto à toa.
"""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QPainter, QPainterPath, QPixmap

from app.core.i18n import i18n
from app.core.widget_animator import animations_enabled
from app.widgets.music.skins import idle_backdrop

_SCALARS = (str, int, float, bool, type(None))
# Mudam a cada quadro dos orbes e não aparecem no que é fotografado
_IGNORED = {"last_tick", "_last_idle_drift_at", "_idle_phase_sec", "_orb_wait", "_idle_dirty", "_grip_held", "_idle_only",
            "_frame_req_at", "_non_orb_req_at", "_dozing", "_idle_paced", "_doze_hooked", "_occluded", "_occluded_at"}   # o cochilo/oclusão não mudam o desenho


class IdleCache:
    def __init__(self):
        self._seen = self._key = None
        self._back: QPixmap | None = None
        self._front: QPixmap | None = None

    def clear(self):
        self._seen = self._key = self._back = self._front = None

    def paint(self, skin, painter: QPainter, card: QRectF, radius: float) -> bool:
        """Desenha o cartão pelas fotos. False = a skin desenha por inteiro."""
        if not self._usable(skin):
            self.clear()
            return False
        if not matches_screen(skin, painter):
            return False
        dpr = painter.device().devicePixelRatioF()
        hub = idle_backdrop.current_idle_hub()
        key = (hub, dpr, skin.width(), skin.height(), i18n.current_language, animations_enabled(),
               tuple((k, v) for k, v in skin.__dict__.items() if type(v) in _SCALARS and k not in _IGNORED))
        dirty, skin._idle_dirty = skin._idle_dirty, False
        if dirty or key != self._seen:
            self._seen, self._key = key, None
            self._back = self._front = None
            return False
        if self._key != key:
            self._back = shoot_card(skin, dpr, radius, card, lambda p: idle_backdrop.render_idle_dot_dual_aura(
                p, card, hub=hub, only="back"))
            skin._idle_only, skin._grip_held = "front", True
            try:
                self._front = shoot_card(skin, dpr, radius, card, lambda p: skin._paint_card(p, card))
            finally:
                skin._idle_only, skin._grip_held = None, False
            self._key = key

        blit(painter, self._back)
        idle_backdrop.render_idle_dot_dual_aura(
            painter, card, skin._idle_phase_sec, hub=hub, animate=animations_enabled(),
            magnet=skin._orb_magnet.state(), only="orbs")
        blit(painter, self._front)
        skin.paint_resize_grip(painter)   # a alça se pinta ao vivo: ela remede o fundo de tempos em tempos
        return True

    @staticmethod
    def _usable(skin) -> bool:
        return (idle_backdrop._preview_hub is None and skin._uses_idle_backdrop() and not skin._idle_trans_active
                and not skin._grip_ink.sampling and not skin._motion.busy and not skin._layout_motion.busy())


# --- Peças das fotos (também usadas pelo Vinil tocando, spin_cache.py) ---

def matches_screen(skin, painter: QPainter) -> bool:
    """False no desenho escalado ou deslocado (miniatura, captura de um pedaço): a foto não serviria pixel a pixel."""
    dpr = painter.device().devicePixelRatioF()
    tr = painter.deviceTransform()
    m, s = skin.art_margin, skin.scale
    return not (abs(tr.m11() - s * dpr) > 1e-6 or abs(tr.m22() - s * dpr) > 1e-6
                or abs(tr.dx() - m * dpr) > 1e-6 or abs(tr.dy() - m * dpr) > 1e-6)


def shoot_card(skin, dpr, radius, card, draw) -> QPixmap:
    """Foto da janela inteira, no mesmo enquadramento do paintEvent, com o recorte de cantos redondos do cartão."""
    pm = QPixmap(round(skin.width() * dpr), round(skin.height() * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
                     | QPainter.RenderHint.TextAntialiasing)
    p.translate(skin.art_margin, skin.art_margin)
    p.scale(skin.scale, skin.scale)
    clip = QPainterPath()
    clip.addRoundedRect(card, radius, radius)
    p.setClipPath(clip)
    draw(p)
    p.end()
    return pm


def blit(painter: QPainter, pm: QPixmap):
    painter.save()
    painter.setClipping(False)   # a foto já tem os cantos redondos; recortar de novo afinaria a borda
    painter.resetTransform()
    painter.drawPixmap(QPointF(0.0, 0.0), pm)
    painter.restore()
