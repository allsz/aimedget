"""
Encerrar o app (Encerrar da bandeja, ou o X do Hub sem "Manter na bandeja"): os widgets visíveis voltam para a barra
de tarefas ("Sweep da bandeja", estilo 01 de `mockups/app-start-quit-motion.html`) e só então o app sai.

A saída é só visual (`SlideFadeAnimator.exit_to`): não esconde janelas nem passa pelo `hide()` dos controllers, que
gravaria "widget desligado" na configuração e fecharia as fileiras dos grupos de ancoragem; na próxima abertura tudo
volta como estava. Sem animações do Windows, ou sem widget na tela, sai na hora. Pedir de novo no meio sai na hora.
O fim da sessão do Windows (desligar, sair da conta) não passa por aqui.
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from app.core import widget_animator as wa
from app.core.taskbar_edge import widget_side

EXIT_SLACK_MS = 40   # depois de EXIT_MS: o último quadro (opacidade 0) chega à tela antes de as janelas sumirem

_pending: Callable[[], None] | None = None


def _leaving_windows():
    for w in QApplication.topLevelWidgets():
        animator = getattr(w, "animator", None)
        if isinstance(animator, wa.SlideFadeAnimator) and w.isVisible() and not animator.is_hiding():
            yield w, animator


def leave_then(done: Callable[[], None]) -> None:
    """Leva os widgets para a barra de tarefas e chama `done` (o encerrar de verdade) quando eles somem."""
    global _pending
    if _pending is not None:
        _pending()   # segundo pedido no meio da saída: encerra já
        return
    windows = list(_leaving_windows()) if wa.animations_enabled() else []
    if not windows:
        done()
        return

    def finish():
        global _pending
        if _pending is not finish:
            return
        _pending = None
        done()

    _pending = finish
    for w, animator in windows:
        animator.exit_to(*widget_side(w))
    QTimer.singleShot(wa.EXIT_MS + EXIT_SLACK_MS, finish)
