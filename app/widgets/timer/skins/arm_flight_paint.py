"""
Pintura do voo do horário ao armar/desarmar o Alarme (`mode_motion.ArmFlight`), igual em todas as skins que mostram o
nome do modo. Cada skin entrega as próprias peças: como desenha o nome e os números, e onde fica a caixa da maiúscula
de cada um. O horário que voa é desenhado duas vezes, com o desenho dos números e com o do nome, levadas da caixa de
origem até a caixa do quadro e cruzando a opacidade no meio do caminho.
"""

from dataclasses import replace
from typing import Callable

from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter, QTransform

from app.widgets.timer.mode_motion import FLIGHT_KEYS, REST_KEYS, ArmFx

VISIBLE = 0.003

# paint_label(p, texto, deslocamento y em px do tamanho padrão, opacidade)
LabelPainter = Callable[[QPainter, str, float, float], None]
# paint_digits(p, estado, slot_fx): slot_fx(campo) -> (deslocamento y em px do tamanho padrão, opacidade)
DigitsPainter = Callable[[QPainter, object, Callable[[str], tuple[float, float]]], None]


def lerp_box(a: QRectF, b: QRectF, k: float) -> QRectF:
    """Caixa a caminho de `a` para `b` (centro, largura e altura interpolados)."""
    cx = a.center().x() + (b.center().x() - a.center().x()) * k
    cy = a.center().y() + (b.center().y() - a.center().y()) * k
    w = a.width() + (b.width() - a.width()) * k
    h = a.height() + (b.height() - a.height()) * k
    return QRectF(cx - w / 2.0, cy - h / 2.0, w, h)


def box_transform(src: QRectF, dst: QRectF) -> QTransform:
    """Leva `src` até `dst` com escala uniforme (pela altura da maiúscula) e centros alinhados."""
    s = dst.height() / src.height() if src.height() > 0 else 1.0
    t = QTransform()
    t.translate(dst.center().x(), dst.center().y())
    t.scale(s, s)
    t.translate(-src.center().x(), -src.center().y())
    return t


def paint_arm_flight(p: QPainter, state, fx: ArmFx, *, paint_label: LabelPainter, paint_digits: DigitsPainter,
                     label_box: Callable[[str], QRectF], digits_box: Callable[[object], QRectF]):
    plain = dict(digit_fx=None, label_fx=None, arm_fx=None, hovered_time_segment=None, select_segment=None,
                 time_morph=None)
    idle = replace(state, current_seconds=fx.idle_seconds, is_running=False, **plain)
    count = replace(state, **plain) if fx.count_seconds is None else replace(
        state, current_seconds=fx.count_seconds, is_running=True, **plain)

    if fx.word_op > VISIBLE:                       # "Alarme" saindo ou voltando
        paint_label(p, fx.word, fx.word_dy, fx.word_op)
    if fx.rest_op > VISIBLE:                       # os segundos do horário (":00"), que não voam
        paint_digits(p, idle, lambda key: (0.0, fx.rest_op if key in REST_KEYS else 0.0))
    if fx.count_op > VISIBLE:                      # a contagem regressiva
        paint_digits(p, count, lambda key: (fx.count_dy, fx.count_op))

    src, dst = digits_box(idle), label_box(fx.time_text)
    if src.isEmpty() or dst.isEmpty():
        return
    cur = lerp_box(src, dst, fx.k)
    if fx.src_op > VISIBLE:                        # o horário com o desenho dos números grandes
        p.save()
        p.setTransform(box_transform(src, cur), True)
        paint_digits(p, idle, lambda key: (0.0, fx.src_op if key in FLIGHT_KEYS else 0.0))
        p.restore()
    if fx.dst_op > VISIBLE:                        # e com o desenho do nome
        p.save()
        p.setTransform(box_transform(dst, cur), True)
        paint_label(p, fx.time_text, 0.0, fx.dst_op)
        p.restore()
