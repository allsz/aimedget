"""
Intervalo de um timer de animação na taxa de atualização do monitor.

Um só lugar para a regra, usado por tudo que anima quadro a quadro (mixer, Caps/Num Lock, seletor de cor, deslize de
posição): 144 Hz -> 7 ms, 60 Hz -> 17 ms. O movimento deve usar o TEMPO REAL entre quadros (não contar quadros), então
a duração é a mesma em qualquer monitor; isto só decide com que frequência redesenhar.
"""

import ctypes
import os
import time

from PySide6.QtWidgets import QApplication, QWidget

DEFAULT_HZ = 60.0   # quando o Qt não informa a taxa (ou informa algo implausível)
MAX_HZ = 240.0      # acima disso o ganho é imperceptível e o timer só gasta CPU
MIN_MS = 4
FRAME_MS = 16    # quadro de partida (~60 Hz) de cada animação; ao rodar, vale `refresh_interval_ms()`

_POWER_CACHE_TTL_S = 2.0
_power_cached: tuple[float, bool] = (-1e9, False)


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),   # bit 0 = Economia de Energia do Windows ativa
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


def is_battery_saver_enabled() -> bool:
    """True quando a Economia de Energia do Windows está ligada (cache de 2 s para custo zero por quadro)."""
    global _power_cached
    now = time.perf_counter()
    if now - _power_cached[0] < _POWER_CACHE_TTL_S:
        return _power_cached[1]
    enabled = False
    if os.name == "nt":
        try:
            st = _SYSTEM_POWER_STATUS()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
                enabled = bool(st.SystemStatusFlag & 1)
        except Exception:
            enabled = False
    _power_cached = (now, enabled)
    return enabled


def refresh_hz(widget: QWidget | None = None) -> float:
    """Taxa (Hz) do monitor onde `widget` está; sem widget, a do monitor primário."""
    screen = widget.screen() if widget is not None else None
    if screen is None:
        app = QApplication.instance()
        screen = app.primaryScreen() if app else None
    return float(screen.refreshRate()) if screen is not None and screen.refreshRate() > 10.0 else DEFAULT_HZ


def refresh_interval_ms(widget: QWidget | None = None) -> int:
    """Intervalo (ms) na taxa do monitor onde `widget` está; sem widget, o do monitor primário."""
    return max(MIN_MS, int(round(1000.0 / min(refresh_hz(widget), MAX_HZ))))
