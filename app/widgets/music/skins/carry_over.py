"""
Troca de skin do Music no efeito "Mola": "Carry over" (estilo 01 de mockups/music-skin-transition.html).

Nada é substituído: a capa vira o selo do disco, o círculo ou a pilha, e título, artista, play e barra deslizam ao lugar
novo, enquanto o cartão muda de tamanho no mesmo movimento. O que é só de uma skin (disco, anéis, ícones) some ou entra
por dentro do cartão, que nunca fica transparente: o fundo antigo só é coberto pelo novo.

As peças são fotos tiradas uma vez (cada skin pinta só a peça pedida, ver `_draws` em base_skin.py); a capa é desenhada
ao vivo. O tamanho do cartão é o da skin nova de verdade, que anda invisível a cada quadro (`set_card_shape`): vizinhos
ancorados e o deslize para dentro do monitor acompanham sem código próprio.

420 ms; cartão na mola MORPH, peças na SLIDE (molas normalizadas de app/core/motion_curves.py).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath, QPixmap

from app.core.motion_curves import MORPH, SLIDE, clamp, lerp, smooth, span, spring
from app.core.skin_switch import Layer

DURATION_S = 0.42
PIECES_END = 0.85                       # as peças assentam antes do cartão
SHEETS = ("bg", "back", "shade", "front")
PIECES = ("title", "artist", "play", "bar")


def _opaque_box(img: QImage) -> QRect:
    """Menor retângulo com algum pixel pintado (vazio se não há nada)."""
    a = img.convertToFormat(QImage.Format.Format_Alpha8)
    w, h, stride = a.width(), a.height(), a.bytesPerLine()
    data = bytes(a.constBits())
    rows, acc = [], 0
    for y in range(h):
        row = data[y * stride:y * stride + w]
        if any(row):
            rows.append(y)
            acc |= int.from_bytes(row, "big")
    if not rows:
        return QRect()
    cols = [x for x, v in enumerate(acc.to_bytes(w, "big")) if v]
    return QRect(QPoint(cols[0], rows[0]), QPoint(cols[-1], rows[-1]))


@dataclass
class Look:
    """Uma skin fotografada: tudo em px de tela, com o canto do cartão em (0, 0)."""
    size: tuple[float, float]
    radius: float
    margin: float
    full: QPixmap                        # a janela inteira
    sheets: dict                         # nome -> foto do cartão inteiro
    pieces: dict                         # nome -> (foto recortada, QRectF)
    cover: Optional[tuple]               # (QRectF, raio, ângulo, âncora vertical)
    cover_pm: Optional[QPixmap]
    overhang: bool                       # tem figurinhas fora do cartão

    @classmethod
    def shoot(cls, skin, fly_cover: bool) -> "Look":
        card = skin.card_rect()
        area = card.toAlignedRect()
        full = skin.grab()
        dpr = full.devicePixelRatio() or 1.0
        sheets, pieces = {}, {}
        skin._carry_cover = fly_cover
        try:
            for part in SHEETS + PIECES:
                skin._carry_part = part
                pm = skin.grab(area)
                if part in SHEETS:
                    sheets[part] = pm
                    continue
                img = pm.toImage()
                box = _opaque_box(img)
                if box.isValid():
                    cut = QPixmap.fromImage(img.copy(box))
                    cut.setDevicePixelRatio(dpr)
                    pieces[part] = (cut, QRectF(box.x() / dpr, box.y() / dpr, box.width() / dpr, box.height() / dpr))
        finally:
            skin._carry_part, skin._carry_cover = None, False
        cover = None
        if fly_cover:
            s = float(skin.scale)
            r, rad, ang, anchor = skin.carry_cover()
            cover = (QRectF(r.x() * s, r.y() * s, r.width() * s, r.height() * s), rad * s, ang, anchor)
        return cls((card.width(), card.height()), float(skin.anchor_card_radius()), float(card.x()), full, sheets,
                   pieces, cover, skin.album_pixmap if fly_cover else None, bool(skin.anchor_sticker_info()))

    def layer(self) -> Layer:
        return Layer.from_pixmap(self.full, QRectF(self.margin, self.margin, *self.size), self.radius)


def _fills(r: QRectF, size: tuple) -> bool:
    return r.width() >= size[0] - 1.0 and r.height() >= size[1] - 1.0


def _lerp_rect(a: QRectF, b: QRectF, k: float) -> QRectF:
    return QRectF(lerp(a.x(), b.x(), k), lerp(a.y(), b.y(), k),
                  max(0.5, lerp(a.width(), b.width(), k)), max(0.5, lerp(a.height(), b.height(), k)))


def _photo(p: QPainter, pm: QPixmap, target: QRectF, alpha: float):
    if alpha <= 0.003:
        return
    p.save()
    p.setOpacity(p.opacity() * clamp(alpha))
    p.drawPixmap(target, pm, QRectF(pm.rect()))
    p.restore()


def paint_cover(p: QPainter, pm: QPixmap, rect: QRectF, radius: float, angle: float, anchor: float):
    """A capa cobrindo `rect` (cantos `radius`), girada dentro dele."""
    w, h = rect.width(), rect.height()
    r = clamp(radius, 0.0, min(w, h) / 2.0)
    p.save()
    p.translate(rect.center())
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(-w / 2.0, -h / 2.0, w, h), r, r)
    p.setClipPath(clip, Qt.ClipOperation.IntersectClip)
    u, v = abs(math.cos(math.radians(angle))), abs(math.sin(math.radians(angle)))
    x, y = w / 2.0 - r, h / 2.0 - r
    # A imagem girada ainda cobre os cantos: caixa do retângulo arredondado nos eixos dela
    tw, th = max(1.0, 2.0 * (r + x * u + y * v)), max(1.0, 2.0 * (r + x * v + y * u))
    p.rotate(angle)
    pw, ph = float(pm.width()), float(pm.height())
    sx0 = 0.0
    if pw > ph * 1.18:                  # miniatura 16:9: o quadrado central, como as skins
        sx0, pw = (pw - ph) / 2.0, ph
    k = max(tw / pw, th / ph)
    sw, sh = tw / k, th / k
    p.drawPixmap(QRectF(-tw / 2.0, -th / 2.0, tw, th), pm, QRectF(sx0 + (pw - sw) / 2.0, (ph - sh) * anchor, sw, sh))
    p.restore()


class CarryScene:
    """Cena do `SkinSwitchOverlay`. Pinta em coordenadas de tela, no lugar de agora da skin nova."""

    duration = DURATION_S

    def __init__(self, skin, old: Look, new: Look, old_shape: tuple, new_shape: tuple, origin: QPoint,
                 on_begin: Optional[Callable] = None, on_end: Optional[Callable] = None):
        self.skin, self.old, self.new = skin, old, new
        self._from, self._to = old_shape, new_shape
        self._origin = QPointF(origin)      # canto do cartão na tela antes de a troca começar
        self._live = False
        self._on_begin, self._on_end = on_begin, on_end
        self.old_layer, self.new_layer = old.layer(), new.layer()
        self.t = 0.0

    # --- Andamento ---

    def begin(self):
        """A skin antiga fechou: a nova, invisível, começa a ir ao tamanho dela (e para dentro do monitor)."""
        self._live = True
        self.skin.carry_freeze()
        if self._on_begin is not None:
            self._on_begin()

    def step(self, t: float):
        self.t = t
        if not self._live:
            return
        m = spring(t, MORPH)
        (a, b), (c, d) = self._from, self._to
        self.skin.set_card_shape(lerp(a, c, m), lerp(b, d, m))

    def end(self):
        try:
            self.skin.set_card_shape(*self._to)
            self.skin.carry_thaw()
        except RuntimeError:
            return
        self.t = 1.0
        if self._on_end is not None:
            self._on_end()

    # --- Onde está ---

    def _card(self) -> QRectF:
        if self._live:
            try:
                r = self.skin.card_rect()
                tl = QPointF(self.skin.card_origin())
                return QRectF(tl.x(), tl.y(), r.width(), r.height())
            except RuntimeError:
                pass
        return QRectF(self._origin.x(), self._origin.y(), *self.old.size)

    def bounds(self) -> QRect:
        card = self._card()
        w = max(card.width(), self.old.size[0] if not self._live else 0.0, self.new.size[0])
        h = max(card.height(), self.old.size[1] if not self._live else 0.0, self.new.size[1])
        m = max(self.old.margin, self.new.margin)
        return QRectF(card.x(), card.y(), w, h).adjusted(-m, -m, m, m).toAlignedRect()

    # --- Pintura ---

    def paint(self, p: QPainter):
        card = self._card()
        p.save()
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(card.topLeft())
        if self.t <= 0.0:
            self._full(p, self.old, card.width(), card.height(), 1.0)
        else:
            self._paint(p, card.width(), card.height())
        p.restore()

    @staticmethod
    def _full(p: QPainter, look: Look, w: float, h: float, alpha: float):
        """A foto da janela inteira com o cartão levado a w x h."""
        kx, ky = w / look.size[0], h / look.size[1]
        m, dpr = look.margin, look.full.devicePixelRatio() or 1.0
        _photo(p, look.full, QRectF(-m * kx, -m * ky, look.full.width() / dpr * kx, look.full.height() / dpr * ky), alpha)

    def _paint(self, p: QPainter, w: float, h: float):
        t, old, new = self.t, self.old, self.new
        m = clamp(spring(t, MORPH))
        s = spring(span(t, 0.0, PIECES_END), SLIDE)
        out, inn = 1.0 - smooth(span(t, 0.0, 0.3)), smooth(span(t, 0.3, 0.75))
        radius = min(lerp(old.radius, new.radius, m), w / 2.0, h / 2.0)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(0.0, 0.0, w, h), radius, radius)

        # Figurinhas que passam da borda: só o lado de fora da foto
        for look, alpha in ((old, 1.0 - smooth(span(t, 0.0, 0.45))), (new, smooth(span(t, 0.5, 0.95)))):
            if look.overhang and alpha > 0.003:
                p.save()
                outside = QPainterPath()
                outside.addRect(QRectF(-w, -h, 3.0 * w, 3.0 * h))
                p.setClipPath(outside.subtracted(shape))
                self._full(p, look, w, h, alpha)
                p.restore()

        p.save()
        p.setClipPath(shape, Qt.ClipOperation.IntersectClip)
        box = QRectF(0.0, 0.0, w, h)
        over = smooth(span(t, 0.08, 0.55))
        if over < 1.0:
            _photo(p, old.sheets["bg"], box, 1.0)
        _photo(p, new.sheets["bg"], box, over)
        _photo(p, old.sheets["back"], QRectF(0.0, 0.0, *old.size), out)
        _photo(p, new.sheets["back"], QRectF(0.0, 0.0, *new.size), smooth(span(t, 0.14, 0.5)))
        if old.cover is not None and new.cover is not None:
            (ra, rada, anga, va), (rb, radb, angb, vb) = old.cover, new.cover
            # Capa que cobre o cartão inteiro segue o cartão de agora (a mola passa do ponto: sem faixa na borda)
            ra = box if _fills(ra, old.size) else ra
            rb = box if _fills(rb, new.size) else rb
            turn = (angb - anga + 180.0) % 360.0 - 180.0       # pelo lado mais curto
            k = clamp(s)
            pm = new.cover_pm if new.cover_pm is not None else old.cover_pm
            paint_cover(p, pm, _lerp_rect(ra, rb, s), lerp(rada, radb, k), anga + turn * k, lerp(va, vb, k))
        _photo(p, old.sheets["shade"], box, out)
        _photo(p, new.sheets["shade"], box, inn)
        _photo(p, old.sheets["front"], QRectF(0.0, 0.0, *old.size), out)
        _photo(p, new.sheets["front"], QRectF(0.0, 0.0, *new.size), inn)
        for name in PIECES:
            self._piece(p, name, s)
        # Primeiro e último quadros são as fotos exatas: a passagem para a skin de verdade não tem degrau
        self._full(p, old, w, h, 1.0 - smooth(span(t, 0.0, 0.03)))
        self._full(p, new, w, h, smooth(span(t, 0.86, 1.0)))
        p.restore()

    def _piece(self, p: QPainter, name: str, s: float):
        t, a, b = self.t, self.old.pieces.get(name), self.new.pieces.get(name)
        if a is None and b is None:
            return
        if a is None or b is None:          # só uma das skins tem a peça: entra ou sai no lugar
            pm, r = a or b
            _photo(p, pm, r, 1.0 - smooth(span(t, 0.0, 0.3)) if b is None else smooth(span(t, 0.4, 0.85)))
            return
        (pa, ra), (pb, rb) = a, b
        # A nova cobre antes de a antiga sair: a peça não fica fraca no meio do voo
        for pm, r, alpha in ((pa, ra, 1.0 - smooth(span(t, 0.28, 0.6))), (pb, rb, smooth(span(t, 0.1, 0.42)))):
            _photo(p, pm, self._place(name, r, ra, rb, s), alpha)

    @staticmethod
    def _place(name: str, own: QRectF, ra: QRectF, rb: QRectF, s: float) -> QRectF:
        """Onde a foto `own` fica no caminho de `ra` a `rb`."""
        to = _lerp_rect(ra, rb, s)
        if name == "bar":
            return to                       # a barra muda de comprimento
        k = to.height() / max(0.5, own.height())
        w, h = own.width() * k, own.height() * k
        if name == "play":                  # pílula, círculo ou squircle: mesma proporção, pelo centro
            return QRectF(to.center().x() - w / 2.0, to.center().y() - h / 2.0, w, h)
        return QRectF(to.x(), to.center().y() - h / 2.0, w, h)


def build(old_skin, new_skin, final_shape: tuple, on_begin: Optional[Callable] = None,
          on_end: Optional[Callable] = None) -> Optional[CarryScene]:
    """
    Fotografa as duas skins (a nova no tamanho final, ainda fora da tela) e devolve a cena; None se alguma está no meio
    de um movimento próprio (o efeito comum entra no lugar).
    """
    if not (getattr(old_skin, "FREE_SHAPE", False) and getattr(new_skin, "FREE_SHAPE", False)):
        return None
    if not (old_skin.carry_ready() and new_skin.carry_ready()):
        return None
    fly = all(s.album_pixmap is not None and not s.album_pixmap.isNull() for s in (old_skin, new_skin))
    origin = old_skin.card_origin()
    start = new_skin.card_shape()
    old = Look.shoot(old_skin, fly)
    new_skin.set_card_shape(*final_shape)
    try:
        new = Look.shoot(new_skin, fly)
    finally:
        new_skin.set_card_shape(*start)
        new_skin.move_card_to(origin.x(), origin.y())
    return CarryScene(new_skin, old, new, start, final_shape, origin, on_begin, on_end)
