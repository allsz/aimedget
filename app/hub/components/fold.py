"""
Fold - embrulha um widget para ele abrir/fechar a altura em vez de aparecer/sumir "no corte".

Não tem relógio próprio: segue o progresso (0..1) de outra animação, a cada quadro dela. Assim um vizinho (ex.: o
botão "Adicionar minha localização") fecha exatamente enquanto a linha nova da lista abre, e a altura do cartão
varia sem dente. O espaço acima do conteúdo (`gap`) fica DENTRO do Fold, para fechar junto com ele.

    fold.set_open(False)                                    # na hora
    fold.set_open(False, (lista.frame, anim.progress))      # acompanhando a animação da lista
"""

import time

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QRegion
from PySide6.QtWidgets import QGraphicsOpacityEffect, QVBoxLayout, QWidget

from app.core.frame_clock import FrameTimer
from app.core.refresh_rate import FRAME_MS, refresh_interval_ms
from app.core.widget_animator import animations_enabled
from app.widgets.weather.motion import cubic_bezier

QWIDGETSIZE_MAX = (1 << 24) - 1
EASE_CURTAIN = cubic_bezier(0.22, 1.0, 0.36, 1.0)


class Fold(QWidget):
    def __init__(self, child: QWidget, gap: int = 0, align=None, parent=None, curtain: bool = False, bottom_gap: int = 0):
        super().__init__(parent)
        self.child = child
        self._gap = gap
        self._bottom_gap = bottom_gap
        self._curtain = curtain
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, gap, 0, bottom_gap)
        layout.setSpacing(0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        if align is None:
            layout.addWidget(child)
        else:
            layout.addWidget(child, alignment=align)
        self._open = True
        self._anim = None   # (sinal, progresso, altura inicial, altura final, ao_terminar)
        self._effect: QGraphicsOpacityEffect | None = None
        self._timer: FrameTimer | None = None
        self._self_t0 = 0.0
        self._self_dur = 0.0
        self._self_progress = 0.0

    def is_open(self) -> bool:
        return self._open

    def is_animating(self) -> bool:
        return self._anim is not None

    def natural_height(self) -> int:
        return self._gap + self._bottom_gap + max(0, self.child.sizeHint().height())

    def set_open(self, open_: bool, follow=None, on_done=None, duration_ms: int = 0):
        """
        follow = (sinal emitido a cada quadro, função que devolve o progresso 0..1);
        duration_ms > 0 = anima com relógio próprio (500 ms Velvet Curtain); ambos None/0 = na hora.
        """
        open_ = bool(open_)
        if (follow is not None or duration_ms > 0) and open_ == self._open and (self._anim is not None or self.isHidden() != open_):
            if self._anim is None and on_done is not None:
                on_done()
            return   # já está lá, ou já está indo para lá
        self._stop()
        self._open = open_
        if follow is None and (duration_ms <= 0 or not animations_enabled()):
            self.setVisible(open_)
            if on_done is not None:
                on_done()
            return
        start = 0 if self.isHidden() else self.height()
        target = self.natural_height() if open_ else 0
        if not self._curtain:
            self._effect = QGraphicsOpacityEffect(self)
            self.setGraphicsEffect(self._effect)
        self.setFixedHeight(start)
        self.setVisible(True)
        if follow is not None:
            signal, progress = follow
            self._anim = (signal, progress, start, target, on_done)
            signal.connect(self._on_frame)
            self._on_frame()
            return
        self._self_t0 = time.perf_counter()
        self._self_dur = max(0.05, duration_ms / 1000.0)
        self._self_progress = 0.0
        self._anim = (None, lambda: self._self_progress, start, target, on_done)
        if self._timer is None:
            self._timer = FrameTimer(self)
            self._timer.setTimerType(Qt.TimerType.PreciseTimer)
            self._timer.timeout.connect(self._on_self_tick)
        self._timer.setInterval(refresh_interval_ms(self) or FRAME_MS)
        self._timer.start()
        self._on_frame()

    def _on_self_tick(self):
        if self._anim is None:
            return
        elapsed = time.perf_counter() - self._self_t0
        self._self_progress = EASE_CURTAIN(min(1.0, elapsed / self._self_dur))
        self._on_frame()
        self._flush_parent_layouts()

    def _flush_parent_layouts(self):
        w = self.parentWidget()
        while w is not None and not w.isWindow():
            QCoreApplication.sendPostedEvents(w, QEvent.Type.LayoutRequest)
            w = w.parentWidget()

    def _on_frame(self):
        if self._anim is None:
            return
        _signal, progress, start, target, on_done = self._anim
        f = max(0.0, min(1.0, float(progress())))
        h = start + (target - start) * f
        self.setFixedHeight(int(round(h)))
        nat = max(1, self.natural_height())
        if self._effect is not None:
            self._effect.setOpacity(max(0.0, min(1.0, h / nat)))
        if self._curtain and self.width() > 0:
            curtain_f = (h / nat) if self._open else max(0.0, 1.0 - f)
            clip_w = max(1, int(round(self.width() * curtain_f)))
            self.setMask(QRegion(0, 0, clip_w, max(1, int(round(h)))))
        if f >= 1.0:
            self._stop()
            self.setVisible(self._open)
            if on_done is not None:
                on_done()

    def _stop(self):
        if self._timer is not None and self._timer.isActive():
            self._timer.stop()
        if self._anim is not None:
            if self._anim[0] is not None:
                try:
                    self._anim[0].disconnect(self._on_frame)
                except (RuntimeError, TypeError):
                    pass
            self._anim = None
        if self._effect is not None:
            self.setGraphicsEffect(None)
            self._effect = None
        self.clearMask()
        self.setMinimumHeight(0)
        self.setMaximumHeight(QWIDGETSIZE_MAX)
