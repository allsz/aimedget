"""
Sonda de piscada na troca de skin do Timer (o "pisca uma vez, às vezes").

A gravação de tela do Windows não pega: a piscada dura um quadro do compositor (~16 ms). Aqui a sonda VÊ a tela
como o DWM compôs: põe uma janela MAGENTA atrás do widget, troca de skin várias vezes e, numa thread à parte, lê os
pixels do centro do cartão direto da tela a cada ~1 ms (BitBlt com CAPTUREBLT, que inclui janelas translúcidas).
Uma leitura magenta = um quadro em que nem a skin velha, nem a nova, nem a janela do efeito cobriam o cartão.

Também anota a linha do tempo de cada troca (fechar a antiga, mostrar a janela do efeito, primeiro desenho dela,
nova opaca, fim), para dizer EM QUE PONTO da troca o buraco aconteceu.

Uso (abre janelas na tela por alguns segundos; não mexe no config salvo):
    .venv\\Scripts\\python tools\\blink_probe.py                 # todos os efeitos, 12 trocas cada
    .venv\\Scripts\\python tools\\blink_probe.py morph fade -n 30
"""

import argparse
import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QEventLoop, Qt, QTimer   # noqa: E402
from PySide6.QtGui import QColor, QPalette   # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget   # noqa: E402

MAGENTA = (255, 0, 255)
SRCCOPY, CAPTUREBLT = 0x00CC0020, 0x40000000
REGION = 10   # lado do quadrado lido no centro do cartão (px físicos)

gdi32 = ctypes.WinDLL("gdi32")
user32 = ctypes.WinDLL("user32")
gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HDC,
                         ctypes.c_int, ctypes.c_int, wintypes.DWORD]
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                            ctypes.c_void_p, wintypes.UINT]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class Sampler(threading.Thread):
    """Lê o quadrado do centro do cartão da tela composta, sem parar, até `stop`."""

    def __init__(self, cx: int, cy: int):
        super().__init__(daemon=True)
        self.x, self.y = cx - REGION // 2, cy - REGION // 2
        self.samples: list[tuple[float, float]] = []   # (tempo, fração magenta)
        self.stop_flag = threading.Event()

    def run(self):
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        bmp = gdi32.CreateCompatibleBitmap(screen, REGION, REGION)
        gdi32.SelectObject(mem, bmp)
        info = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), REGION, -REGION, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = (ctypes.c_ubyte * (REGION * REGION * 4))()
        n = REGION * REGION
        while not self.stop_flag.is_set():
            gdi32.BitBlt(mem, 0, 0, REGION, REGION, screen, self.x, self.y, SRCCOPY | CAPTUREBLT)
            gdi32.GetDIBits(mem, bmp, 0, REGION, buf, ctypes.byref(info), 0)
            hits = 0
            for i in range(0, n * 4, 4):   # BGRA
                if buf[i] > 200 and buf[i + 1] < 60 and buf[i + 2] > 200:
                    hits += 1
            self.samples.append((time.perf_counter(), hits / n))
            time.sleep(0.0005)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(None, screen)


def wait(ms: int):
    """Espera rodando o Qt, SOLTANDO o GIL (QTest.qWait segura e a thread da sonda não roda)."""
    loop = QEventLoop()
    QTimer.singleShot(int(ms), loop.quit)
    loop.exec()


class Timeline:
    def __init__(self):
        self.events: list[tuple[float, str]] = []

    def mark(self, what: str):
        self.events.append((time.perf_counter(), what))


def instrument(timeline: Timeline):
    """Anota os pontos da troca sem mudar o comportamento (envolve os métodos originais)."""
    from app.core import skin_switch

    ov = skin_switch.SkinSwitchOverlay
    orig_show, orig_paint, orig_finish = ov.show, ov.paintEvent, ov.finish

    def show(self):
        timeline.mark("efeito: show()")
        return orig_show(self)

    def paint(self, event):
        if not getattr(self, "_probe_painted", False):
            self._probe_painted = True
            timeline.mark("efeito: 1º desenho")
        return orig_paint(self, event)

    def finish(self):
        timeline.mark("efeito: fim (nova opaca + fecha efeito)")
        return orig_finish(self)

    ov.show, ov.paintEvent, ov.finish = show, paint, finish


def run(effects: list[str], rounds: int, verbose: bool = True):
    """Devolve (autoteste ok, {efeito: (trocas que piscaram, trocas com o centro descoberto no meio)})."""
    app = QApplication.instance() or QApplication(sys.argv)
    from app.core import desktop_layer, skin_switch, widget_animator
    from app.core.config_manager import config_manager
    from app.widgets.timer.skins.nothing_dot_skin import NothingDotTimerSkin
    from app.widgets.timer.skins.windows_skin import WindowsTimerSkin

    timeline = Timeline()
    instrument(timeline)
    patches = [
        mock.patch.object(config_manager, "get_widget_desktop_mode", return_value=False),   # sempre no topo
        mock.patch.object(widget_animator, "animations_enabled", return_value=True),
        mock.patch.object(config_manager, "save_timer_position", return_value=None),
    ]
    for p in patches:
        p.start()

    backdrop = QWidget(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                       | Qt.WindowType.WindowStaysOnTopHint)   # acima do Hub e dos apps; o widget sobe por cima dela
    pal = backdrop.palette()
    pal.setColor(QPalette.ColorRole.Window, QColor(*MAGENTA))
    backdrop.setPalette(pal)
    backdrop.setAutoFillBackground(True)
    classes = [WindowsTimerSkin, NothingDotTimerSkin]
    skin = classes[0]()
    skin.move_square_to(400, 300)
    skin.show()
    wait(300)
    backdrop.setGeometry(skin.frameGeometry().adjusted(-60, -60, 60, 60))   # magenta logo atrás do widget
    backdrop.show()
    wait(50)
    desktop_layer.set_topmost(int(skin.winId()), True)   # o widget volta para cima do magenta
    skin.raise_()
    wait(300)
    box = desktop_layer.native_window_box(int(skin.winId()))
    cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2

    # Autoteste: a sonda tem de ver o magenta quando o widget some por um instante, e não ver com ele na tela
    sampler = Sampler(cx, cy)
    sampler.start()
    wait(120)
    skin.setWindowOpacity(0.0)
    wait(120)
    skin.setWindowOpacity(1.0)
    wait(120)
    sampler.stop_flag.set()
    sampler.join()
    seen = sum(1 for _t, f in sampler.samples if f > 0.5)
    selftest_ok = 0 < seen < len(sampler.samples)
    if verbose:
        print(f"autoteste: {len(sampler.samples)} leituras, {seen} magenta com o widget escondido 120 ms "
              f"({'OK' if selftest_ok else 'FALHOU: a sonda não enxerga a tela'})")
        print(f"centro do cartão (px físicos): {cx}, {cy}")

    results: dict[str, tuple[int, int]] = {}
    for effect in effects:
        blinks = mid_rounds = 0
        with mock.patch.object(skin_switch, "current_effect", return_value=effect):
            for r in range(rounds):
                timeline.events.clear()
                sampler = Sampler(cx, cy)
                sampler.start()
                wait(40)
                new = classes[(r + 1) % 2]()
                origin = skin.square_origin()
                new.move_square_to(origin.x(), origin.y())
                old_close = skin.close

                def close(old_close=old_close):
                    timeline.mark("antiga: close()")
                    return old_close()
                skin.close = close
                timeline.mark("troca começa")
                widget_animator.swap_skin_windows(skin, new, True)
                skin = new
                wait(int(skin_switch.duration_s(effect) * 1000) + 250)
                sampler.stop_flag.set()
                sampler.join()
                bad, mid = split_hits(sampler.samples, timeline.events)
                mid_rounds += bool(mid)
                if bad:
                    blinks += 1
                    if verbose:
                        t0 = timeline.events[0][0]
                        first, last = bad[0][0] - t0, bad[-1][0] - t0
                        print(f"  [{effect}] troca {r + 1}: PISCOU de {first * 1000:.1f} a {last * 1000:.1f} ms "
                              f"({len(bad)} de {len(sampler.samples)} leituras)")
                        for t, what in timeline.events:
                            print(f"      {(t - t0) * 1000:7.1f} ms  {what}")
        results[effect] = (blinks, mid_rounds)
        if verbose:
            extra = f"  (centro descoberto no meio do efeito em {mid_rounds}: é o desenho do efeito)" if mid_rounds else ""
            print(f"{effect:>6}: {blinks} de {rounds} trocas piscaram{extra}")

    skin.close()
    backdrop.close()
    for p in patches:
        p.stop()
    app.processEvents()
    return selftest_ok, results


HAND_OFF_MS = 40   # folga depois de fechar a antiga / antes e depois do fim do efeito


def split_hits(samples, events):
    """
    Separa as leituras magenta em (piscadas nas passagens de bastão, descobertas no meio do efeito). Passagens:
    do começo até fechar a antiga (+ folga) e em volta do fim do efeito. No meio, o próprio desenho pode descobrir
    o centro (o "flip" fica de lado, com ~2 px de largura): isso é o efeito, não piscada. Sem janela de efeito
    (dissolver), tudo conta.
    """
    hits = [(t, f) for t, f in samples if f > 0.5]
    marks = {what: t for t, what in events}
    close = marks.get("antiga: close()")
    end = next((t for t, what in events if what.startswith("efeito: fim")), None)
    if close is None or end is None:
        return hits, []
    slack = HAND_OFF_MS / 1000.0
    bad, mid = [], []
    for t, f in hits:
        (bad if t <= close + slack or end - slack <= t <= end + 2 * slack else mid).append((t, f))
    return bad, mid


if __name__ == "__main__":
    from app.core import skin_switch as _ss
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("effects", nargs="*", default=list(_ss.EFFECTS))
    parser.add_argument("-n", "--rounds", type=int, default=12)
    args = parser.parse_args()
    ok, res = run(args.effects, args.rounds)
    sys.exit(0 if ok and not any(b for b, _m in res.values()) else 1)
