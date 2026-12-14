"""
Fase do vblank do monitor, para o relógio de quadros (`app/core/frame_clock.py`).

Um timer de 17 ms não anda junto com um monitor de 16,67 ms: a fase escorrega e, quando passa perto do vblank, a
variação do timer (15–19 ms medidos) faz os quadros caírem "dois num vblank, nenhum no seguinte" por vários quadros
seguidos, o que parece 30 Hz num monitor de 60. Medido no Hub: 95% dos vblanks com quadro novo pelo timer, 100%
com a batida presa ao vblank.

Como prende: a cada quadro o relógio pergunta ao Windows quando foi o último vblank e qual o período
(`DwmGetCompositionTimingInfo`) e marca a próxima batida para logo depois do próximo vblank. Nada de thread: uma
thread esperando o vblank precisava do GIL do Python para avisar a interface e, disputando-o com a pintura, deixava
cada quadro da rolagem ~4 ms mais caro (medido: 11 → 15,6 ms na página Geral).

Limite: o Windows dá um só relógio de composição (o do monitor principal). Quem anima num monitor mais rápido que
ele segue no timer, como antes.
"""

from __future__ import annotations

import ctypes
import math
from ctypes import wintypes
from typing import Optional

MIN_PERIOD_S = 0.002    # 500 Hz
MAX_PERIOD_S = 0.05     # 20 Hz: fora disso a leitura não é um período de monitor

_U64 = ctypes.c_uint64


class _Ratio(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("uiNumerator", ctypes.c_uint32), ("uiDenominator", ctypes.c_uint32)]


class _TimingInfo(ctypes.Structure):
    """DWM_TIMING_INFO (dwmapi.h, empacotada em 1 byte)."""
    _pack_ = 1
    _fields_ = [("cbSize", ctypes.c_uint32), ("rateRefresh", _Ratio), ("qpcRefreshPeriod", _U64),
                ("rateCompose", _Ratio), ("qpcVBlank", _U64), ("cRefresh", _U64), ("cDXRefresh", ctypes.c_uint32),
                ("qpcCompose", _U64), ("cFrame", _U64), ("cDXPresent", ctypes.c_uint32), ("cRefreshFrame", _U64),
                ("cFrameSubmitted", _U64), ("cDXPresentSubmitted", ctypes.c_uint32), ("cFrameConfirmed", _U64),
                ("cDXPresentConfirmed", ctypes.c_uint32), ("cRefreshConfirmed", _U64),
                ("cDXRefreshConfirmed", ctypes.c_uint32), ("cFramesLate", _U64),
                ("cFramesOutstanding", ctypes.c_uint32), ("cFrameDisplayed", _U64), ("qpcFrameDisplayed", _U64),
                ("cRefreshFrameDisplayed", _U64), ("cFrameComplete", _U64), ("qpcFrameComplete", _U64),
                ("cFramePending", _U64), ("qpcFramePending", _U64), ("cFramesDisplayed", _U64),
                ("cFramesComplete", _U64), ("cFramesPending", _U64), ("cFramesAvailable", _U64),
                ("cFramesDropped", _U64), ("cFramesMissed", _U64), ("cRefreshNextDisplayed", _U64),
                ("cRefreshNextPresented", _U64), ("cRefreshesDisplayed", _U64), ("cRefreshesPresented", _U64),
                ("cRefreshStarted", _U64), ("cPixelsReceived", _U64), ("cPixelsDrawn", _U64),
                ("cBuffersEmpty", _U64)]


def next_after(now_s: float, vblank_s: float, period_s: float, offset_s: float, min_ahead_s: float) -> float:
    """Espera (s) até o primeiro `vblank + k·período + offset` que fica pelo menos `min_ahead_s` à frente de agora."""
    target_after = now_s + min_ahead_s - offset_s
    k = math.ceil((target_after - vblank_s) / period_s)
    return vblank_s + k * period_s + offset_s - now_s


class VBlankPhase:
    """Lê do DWM o último vblank e o período. `sample()` → (vblank, período, agora) em segundos do mesmo relógio."""

    def __init__(self):
        try:
            self._dwm = ctypes.WinDLL("dwmapi")
            self._k32 = ctypes.WinDLL("kernel32")
        except (AttributeError, OSError):   # fora do Windows
            self._dwm = None
            return
        self._dwm.DwmGetCompositionTimingInfo.argtypes = (wintypes.HWND, ctypes.POINTER(_TimingInfo))
        self._dwm.DwmGetCompositionTimingInfo.restype = ctypes.c_long
        freq = ctypes.c_longlong()
        self._k32.QueryPerformanceFrequency(ctypes.byref(freq))
        self._freq = float(freq.value or 1)
        self._info = _TimingInfo()
        self._info.cbSize = ctypes.sizeof(self._info)
        self._now = ctypes.c_longlong()

    @property
    def available(self) -> bool:
        return self._dwm is not None and self.sample() is not None

    def sample(self) -> Optional[tuple[float, float, float]]:
        if self._dwm is None:
            return None
        if self._dwm.DwmGetCompositionTimingInfo(None, ctypes.byref(self._info)) != 0:
            return None
        self._k32.QueryPerformanceCounter(ctypes.byref(self._now))
        period = self._info.qpcRefreshPeriod / self._freq
        if not (MIN_PERIOD_S <= period <= MAX_PERIOD_S) or not self._info.qpcVBlank:
            return None
        return self._info.qpcVBlank / self._freq, period, self._now.value / self._freq
