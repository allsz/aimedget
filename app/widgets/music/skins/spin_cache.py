"""
Vinil tocando, barato: entre um quadro e outro só giram o disco e o braço e andam a barra e o tempo, então o resto do
cartão (fundo, borda, logo, título, artista e botões) vira uma foto, e cada quadro é foto + o que anda, ao vivo.

Regra de validade (a mesma do fundo ocioso, idle_cache.py): qualquer `update()` da skin (hover, tema, faixa, cores...)
descarta a foto; só o quadro pedido pelo giro (`_update_spin`) a mantém. Como rede de segurança, a chave leva todos os
valores simples da skin, menos os que o giro muda a cada quadro. A foto só é tirada no segundo quadro igual: animações
seguem no desenho direto, sem tirar foto à toa.

Única diferença de ordem: no desenho direto a barra e o tempo vêm antes dos botões; aqui, depois (a foto já tem os
botões). Eles nunca se cobrem em nenhuma faixa do formato livre (`tests/test_music_spin_cache.py` compara os pixels).
"""

from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter, QPixmap

from app.core.i18n import i18n
from app.core.widget_animator import animations_enabled
from app.widgets.music.skins import idle_backdrop
from app.widgets.music.skins.idle_cache import blit, matches_screen, shoot_card

_SCALARS = (str, int, float, bool, type(None))
# Mudam a cada quadro do giro e só aparecem no que se desenha ao vivo
_IGNORED = {"last_tick", "vinyl_angle", "current_time", "arm_current_angle", "scrub_velocity", "_spin_dirty",
            "_idle_dirty", "_frame_req_at", "_dozing", "_doze_hooked", "_svg_extra", "_playhead_key", "_spin_layer",
            "_grip_held", "_idle_only", "_last_idle_drift_at", "_idle_phase_sec", "_orb_wait"}


class SpinCache:
    def __init__(self):
        self._seen = None
        self._key = None
        self._photo: QPixmap | None = None

    def clear(self):
        self._seen = self._key = self._photo = None

    def has_photo(self) -> bool:
        return self._photo is not None and self._key is not None and self._key == self._seen

    def paint(self, skin, painter: QPainter, card: QRectF, radius: float) -> bool:
        """Desenha o cartão pela foto + o que gira. False = a skin desenha por inteiro."""
        if not self._usable(skin):
            self.clear()
            return False
        if not matches_screen(skin, painter):
            return False
        dpr = painter.device().devicePixelRatioF()
        key = (dpr, skin.width(), skin.height(), i18n.current_language, animations_enabled(),
               tuple((k, v) for k, v in skin.__dict__.items() if type(v) in _SCALARS and k not in _IGNORED))
        dirty, skin._spin_dirty = skin._spin_dirty, False
        if dirty or key != self._seen:
            self._seen, self._key, self._photo = key, None, None
            return False
        if self._key != key:
            skin._spin_layer, skin._grip_held = "still", True
            try:
                self._photo = shoot_card(skin, dpr, radius, card, lambda p: skin._paint_card(p, card))
            finally:
                skin._spin_layer, skin._grip_held = None, False
            self._key = key
        blit(painter, self._photo)
        skin._spin_layer = "live"
        try:
            skin._paint_card(painter, card)
        finally:
            skin._spin_layer = None
        return True

    @staticmethod
    def _usable(skin) -> bool:
        return (idle_backdrop._preview_hub is None and not skin._uses_idle_backdrop()
                and not getattr(skin, "_idle_trans_active", False) and skin._carry_part is None
                and not skin._grip_ink.sampling and not skin._motion.busy and not skin._layout_motion.busy())
