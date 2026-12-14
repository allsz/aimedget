"""
WindowOcclusionWatcher - detecta quando um widget de desktop está 100% coberto por outras janelas opacas.

No Qt, `QWidget.isVisible()` continua `True` mesmo quando o widget está completamente tampado atrás do Hub, de um
navegador maximizado ou de um jogo em tela cheia. Sem esta guarda, os widgets animados continuam rasterizando na CPU
(23-62% de um núcleo com 4 widgets ativos) e competindo na mesma thread principal com o Hub.

Estratégia (100% polimórfica, zero ramificação por tipo de widget):
- Cada janela de widget (`FloatingCard`, `BaseMusicSkin`, `BaseTimerSkin`) implementa `set_occluded(bool)` e se
  registra ao aparecer (`showEvent`) / sai ao ocultar (`hideEvent`).
- Um único `EnumWindows` (do topo para o fundo da pilha Z) avalia TODOS os widgets registrados de uma vez.
- Só janelas visíveis, não minimizadas, não encobertas (`DWMWA_CLOAKED`), não `WS_EX_TOOLWINDOW`, não click-through e
  efetivamente opacas contam como cobertura. Janelas não maximizadas sofrem recuo conservador de 8 px para cantos
  arredondados do Windows 11 nunca causarem falso positivo.
- Gatilhos: gancho de troca de primeiro plano (`ForegroundHook`, com rechecagem em 0 ms e 120 ms para animações de
  maximizar/minimizar/Win+D) + rede de segurança barata a cada 500 ms (`CoarseTimer`) para arrastos sem troca de foco.
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from typing import Callable, Iterable, Optional

import shiboken6
from PySide6.QtCore import QCoreApplication, QObject, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget

from app.core import desktop_layer

Rect = tuple[int, int, int, int]   # (left, top, right, bottom) em pixels físicos da tela

POLL_MS = 500
RECHECK_MS = (0, 120, 260)   # cobre animações de maximizar/Win+D e o fade-in de 186 ms do próprio Hub
CORNER_INSET_PX = 8
MAX_REMAINING_PIECES = 64

DWMWA_EXTENDED_FRAME_BOUNDS = 9
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
LWA_COLORKEY = 0x00000001
LWA_ALPHA = 0x00000002
MONITOR_DEFAULTTONEAREST = 2
_DESKTOP_CLASSES = frozenset({"Progman", "WorkerW"})


# --------------------------------------------------------------------------------------------- geometria pura (testável)


def clip_rect(r: Rect, bounds: Rect) -> Optional[Rect]:
    """Interseção de `r` com `bounds`, ou `None` se vazia."""
    l = max(r[0], bounds[0])
    t = max(r[1], bounds[1])
    ri = min(r[2], bounds[2])
    b = min(r[3], bounds[3])
    return (l, t, ri, b) if ri > l and b > t else None


def _subtract_rect(r: Rect, c: Rect) -> list[Rect]:
    """Retorna os pedaços de `r` que NÃO são cobertos por `c` (0 a 4 retângulos)."""
    if c[2] <= r[0] or c[0] >= r[2] or c[3] <= r[1] or c[1] >= r[3]:
        return [r]
    ix0 = max(r[0], c[0])
    iy0 = max(r[1], c[1])
    ix1 = min(r[2], c[2])
    iy1 = min(r[3], c[3])
    out: list[Rect] = []
    if r[1] < iy0:
        out.append((r[0], r[1], r[2], iy0))
    if iy1 < r[3]:
        out.append((r[0], iy1, r[2], r[3]))
    if r[0] < ix0:
        out.append((r[0], iy0, ix0, iy1))
    if ix1 < r[2]:
        out.append((ix1, iy0, r[2], iy1))
    return out


def is_rect_covered(target: Rect, covers: Iterable[Rect], max_pieces: int = MAX_REMAINING_PIECES) -> bool:
    """True somente se 100% da área de `target` estiver coberta pela união de `covers`."""
    if target[2] <= target[0] or target[3] <= target[1]:
        return False
    remaining: list[Rect] = [target]
    for c in covers:
        if c[2] <= c[0] or c[3] <= c[1]:
            continue
        nxt: list[Rect] = []
        for piece in remaining:
            nxt.extend(_subtract_rect(piece, c))
        remaining = nxt
        if not remaining:
            return True
        if len(remaining) > max_pieces:
            return False   # conservador: assume visível se fragmentou demais
    return False


# ---------------------------------------------------------------------------------------------------- camada Win32


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


if desktop_layer.IS_WINDOWS:
    _u32 = ctypes.WinDLL("user32", use_last_error=True)
    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _u32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    _u32.EnumWindows.restype = wintypes.BOOL
    _u32.IsWindow.argtypes = [wintypes.HWND]
    _u32.IsWindow.restype = wintypes.BOOL
    _u32.IsWindowVisible.argtypes = [wintypes.HWND]
    _u32.IsWindowVisible.restype = wintypes.BOOL
    _u32.IsIconic.argtypes = [wintypes.HWND]
    _u32.IsIconic.restype = wintypes.BOOL
    _u32.IsZoomed.argtypes = [wintypes.HWND]
    _u32.IsZoomed.restype = wintypes.BOOL
    _u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _u32.GetWindowLongW.restype = ctypes.c_long
    _u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _u32.GetWindowRect.restype = wintypes.BOOL
    _u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _u32.GetClassNameW.restype = ctypes.c_int
    _u32.GetLayeredWindowAttributes.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(ctypes.c_ubyte),
        ctypes.POINTER(wintypes.DWORD),
    ]
    _u32.GetLayeredWindowAttributes.restype = wintypes.BOOL
    _u32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    _u32.MonitorFromWindow.restype = wintypes.HMONITOR
    _u32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
    _u32.GetMonitorInfoW.restype = wintypes.BOOL
    try:
        _dwm = ctypes.WinDLL("dwmapi")
        _dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        _dwm.DwmGetWindowAttribute.restype = ctypes.c_long
    except OSError:
        _dwm = None


def occlusion_supported() -> bool:
    """Ativo apenas no Windows real (desligado em offscreen/CI ou com AIMEDGET_OCCLUSION=0)."""
    if not desktop_layer.IS_WINDOWS or os.environ.get("AIMEDGET_OCCLUSION", "1") == "0":
        return False
    app = QCoreApplication.instance()
    return isinstance(app, QGuiApplication) and QGuiApplication.platformName() == "windows"


def _class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(64)
    n = _u32.GetClassNameW(hwnd, buf, 64)
    return buf.value if n > 0 else ""


def _window_rect(hwnd: int) -> Optional[Rect]:
    rc = wintypes.RECT()
    if _dwm is not None:
        try:
            if _dwm.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rc), ctypes.sizeof(rc)) == 0:
                if rc.right > rc.left and rc.bottom > rc.top:
                    return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
        except OSError:
            pass
    if _u32.GetWindowRect(hwnd, ctypes.byref(rc)) and rc.right > rc.left and rc.bottom > rc.top:
        return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
    return None


def _monitor_rect(hwnd: int) -> Optional[Rect]:
    hmon = _u32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    if not hmon:
        return None
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(mi)
    if not _u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return None
    r = mi.rcMonitor
    return (int(r.left), int(r.top), int(r.right), int(r.bottom))


def _is_opaque_cover(hwnd: int, desktop_hwnd: int) -> bool:
    if hwnd == desktop_hwnd or not _u32.IsWindowVisible(hwnd) or _u32.IsIconic(hwnd):
        return False
    if desktop_layer._is_cloaked(hwnd):
        return False
    ex = _u32.GetWindowLongW(hwnd, desktop_layer.GWL_EXSTYLE)
    if ex & (WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT):
        return False
    if ex & WS_EX_LAYERED:
        alpha = ctypes.c_ubyte(0)
        flags = wintypes.DWORD(0)
        if not _u32.GetLayeredWindowAttributes(hwnd, None, ctypes.byref(alpha), ctypes.byref(flags)):
            return False   # alfa por pixel (UpdateLayeredWindow): não garante opacidade
        if flags.value & LWA_COLORKEY:
            return False
        if (flags.value & LWA_ALPHA) and alpha.value < 255:
            return False
    if _class_name(hwnd) in _DESKTOP_CLASSES:
        return False
    return True


def _cover_rect_for(hwnd: int) -> Optional[Rect]:
    r = _window_rect(hwnd)
    if r is None:
        return None
    if _u32.IsZoomed(hwnd):
        return r
    mon = _monitor_rect(hwnd)
    if mon is not None and r[0] <= mon[0] and r[1] <= mon[1] and r[2] >= mon[2] and r[3] >= mon[3]:
        return r   # tela cheia / borderless fullscreen: sem cantos arredondados
    l, t, ri, b = r[0] + CORNER_INSET_PX, r[1] + CORNER_INSET_PX, r[2] - CORNER_INSET_PX, r[3] - CORNER_INSET_PX
    return (l, t, ri, b) if ri > l and b > t else None


def _target_rect_for(widget: QWidget, hwnd: int) -> Optional[Rect]:
    """Retângulo físico (pixels de tela) da superfície visível do cartão, recortado ao monitor onde ele está."""
    rc = wintypes.RECT()
    if not _u32.GetWindowRect(hwnd, ctypes.byref(rc)) or rc.right <= rc.left or rc.bottom <= rc.top:
        return None
    card_rect_fn = getattr(widget, "card_rect", None)
    if callable(card_rect_fn):
        cr = card_rect_fn()
        if cr is not None and cr.width() > 1.0 and cr.height() > 1.0:
            dpr = float(widget.devicePixelRatioF() or 1.0)
            target: Rect = (
                int(rc.left + round(cr.x() * dpr)),
                int(rc.top + round(cr.y() * dpr)),
                int(rc.left + round((cr.x() + cr.width()) * dpr)),
                int(rc.top + round((cr.y() + cr.height()) * dpr)),
            )
        else:
            target = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
    else:
        target = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
    mon = _monitor_rect(hwnd)
    return clip_rect(target, mon) if mon is not None else target


def evaluate_win32_occlusion(targets: dict[int, Rect]) -> dict[int, bool]:
    """Uma única varredura top-to-bottom na pilha Z (`EnumWindows`) resolve todos os widgets de uma vez."""
    result = {hwnd: False for hwnd in targets}
    if not desktop_layer.IS_WINDOWS or not targets:
        return result
    remaining = set(targets)
    covers: list[Rect] = []
    desktop_hwnd = desktop_layer.desktop_host()

    def _visit(hwnd, _lparam):
        w = int(hwnd or 0)
        if not w:
            return True
        if w in remaining:
            result[w] = is_rect_covered(targets[w], covers)
            remaining.discard(w)
            return bool(remaining)
        if _is_opaque_cover(w, desktop_hwnd):
            cr = _cover_rect_for(w)
            if cr is not None:
                covers.append(cr)
        return True

    _u32.EnumWindows(_WNDENUMPROC(_visit), 0)
    return result


# ---------------------------------------------------------------------------------------------------- vigia único


class WindowOcclusionWatcher(QObject):
    """Vigia único do app que pausa/retoma animações de widgets 100% cobertos por janelas opacas."""

    def __init__(
        self,
        parent: Optional[QObject] = None,
        evaluator: Optional[Callable[[dict[int, Rect]], dict[int, bool]]] = None,
        rect_provider: Optional[Callable[[QWidget, int], Optional[Rect]]] = None,
        force_enable: bool = False,
    ):
        super().__init__(parent)
        self._widgets: dict[int, QWidget] = {}
        self._state: dict[int, bool] = {}
        self._evaluator = evaluator
        self._rect_provider = rect_provider
        self._force_enable = force_enable
        self._hook: Optional[desktop_layer.ForegroundHook] = None
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._timer.timeout.connect(self.check_now)

    def is_running(self) -> bool:
        return self._timer.isActive()

    def registered_count(self) -> int:
        return len(self._widgets)

    def _enabled(self) -> bool:
        return self._force_enable or occlusion_supported()

    def register(self, widget: QWidget) -> None:
        if not self._enabled() or not shiboken6.isValid(widget):
            return
        key = id(widget)
        if key in self._widgets:
            return
        self._widgets[key] = widget
        self._state[key] = False
        widget.destroyed.connect(lambda _obj=None, k=key: self._drop_key(k))
        if len(self._widgets) == 1:
            self._start()
        QTimer.singleShot(0, self, self.check_now)

    def unregister(self, widget: QWidget) -> None:
        self._drop_key(id(widget))

    def mark_visible(self, widget: QWidget) -> None:
        """O usuário interagiu direto com o widget: acorda na hora sem esperar o próximo tick."""
        key = id(widget)
        if self._state.get(key):
            self._state[key] = False
            if shiboken6.isValid(widget):
                widget.set_occluded(False)

    def _drop_key(self, key: int) -> None:
        self._widgets.pop(key, None)
        self._state.pop(key, None)
        if not self._widgets:
            self._stop()

    def _start(self) -> None:
        if self._evaluator is None and desktop_layer.IS_WINDOWS and self._hook is None:
            self._hook = desktop_layer.ForegroundHook(self._on_foreground_changed)
        if shiboken6.isValid(self._timer):
            self._timer.start()

    def _stop(self) -> None:
        try:
            if shiboken6.isValid(self._timer):
                self._timer.stop()
        except RuntimeError:
            pass
        if self._hook is not None:
            self._hook.close()
            self._hook = None

    def _on_foreground_changed(self) -> None:
        if not self._widgets:
            return
        for ms in RECHECK_MS:
            QTimer.singleShot(ms, self, self.check_now)

    def check_now(self) -> None:
        if not self._widgets or not self._enabled():
            return
        rect_fn = self._rect_provider or _target_rect_for
        eval_fn = self._evaluator or evaluate_win32_occlusion
        targets: dict[int, Rect] = {}
        hwnd_to_key: dict[int, int] = {}
        dead: list[int] = []
        for key, widget in list(self._widgets.items()):
            if not shiboken6.isValid(widget) or not widget.isVisible():
                dead.append(key)
                continue
            hwnd = int(widget.winId())
            if not hwnd:
                continue
            rect = rect_fn(widget, hwnd)
            if rect is None:
                continue
            targets[hwnd] = rect
            hwnd_to_key[hwnd] = key
        for key in dead:
            self._drop_key(key)
        if not targets:
            return
        occluded_map = eval_fn(targets)
        for hwnd, occ in occluded_map.items():
            key = hwnd_to_key.get(hwnd)
            if key is None or key not in self._widgets:
                continue
            widget = self._widgets[key]
            if not shiboken6.isValid(widget):
                continue
            occ = bool(occ)
            if self._state.get(key) != occ:
                self._state[key] = occ
                widget.set_occluded(occ)


_watcher: Optional[WindowOcclusionWatcher] = None


def window_occlusion_watcher() -> WindowOcclusionWatcher:
    """Instância única compartilhada por todos os widgets de desktop do app."""
    global _watcher
    if _watcher is None or not shiboken6.isValid(_watcher):
        _watcher = WindowOcclusionWatcher(QCoreApplication.instance())
    return _watcher
