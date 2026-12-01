r"""
Sonda de piscada na troca de skin do Timer (o "pisca uma vez, às vezes").

A gravação de tela do Windows não pega: a piscada dura um quadro do compositor (~16 ms). Aqui a sonda VÊ a tela
como o DWM compôs: põe uma janela MAGENTA atrás do widget, troca de skin várias vezes e, numa thread à parte, lê os
pixels do centro do cartão direto da tela a cada ~1 ms (BitBlt com CAPTUREBLT, que inclui janelas translúcidas).
Uma leitura magenta = um quadro em que nem a skin velha, nem a nova, nem a janela do efeito cobriam o cartão.

Também anota a linha do tempo de cada troca (fechar a antiga, mostrar a janela do efeito, primeiro desenho dela,
nova opaca, fim), para dizer EM QUE PONTO da troca o buraco aconteceu.

    .venv\Scripts\python tools\blink_probe.py theme timer music   # troca de TEMA (Padrão <-> com figurinhas)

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
    """
    Lê uma região do cartão da tela composta, sem parar, até `stop`. Um ponto é "ruim" quando é magenta (o fundo
    de teste aparecendo) ou, com `black=True`, quase preto (a janela translúcida recém-redimensionada que o DWM
    mostra preta por um quadro). Guarda (tempo, fração de pontos ruins) de cada leitura.
    """

    def __init__(self, cx: int, cy: int, w: int = REGION, h: int = REGION, black: bool = False, step: int = 1):
        super().__init__(daemon=True)
        self.w, self.h, self.black, self.step = w, h, black, max(1, step)
        self.x, self.y = cx - w // 2, cy - h // 2
        self.samples: list[tuple[float, float]] = []
        self.stop_flag = threading.Event()

    def run(self):
        w, h, step = self.w, self.h, self.step
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        bmp = gdi32.CreateCompatibleBitmap(screen, w, h)
        gdi32.SelectObject(mem, bmp)
        info = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = (ctypes.c_ubyte * (w * h * 4))()
        points = [(yy * w + xx) * 4 for yy in range(0, h, step) for xx in range(0, w, step)]
        black = self.black
        while not self.stop_flag.is_set():
            gdi32.BitBlt(mem, 0, 0, w, h, screen, self.x, self.y, SRCCOPY | CAPTUREBLT)
            gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(info), 0)
            hits = 0
            for i in points:   # BGRA
                b_, g_, r_ = buf[i], buf[i + 1], buf[i + 2]
                if (b_ > 200 and g_ < 60 and r_ > 200) or (black and b_ < 14 and g_ < 14 and r_ < 14):
                    hits += 1
            self.samples.append((time.perf_counter(), hits / len(points)))
            time.sleep(0.0005)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(None, screen)


class EdgeSampler(threading.Thread):
    """
    Lê uma LINHA através do cartão (no meio da altura, sobre o fundo magenta) e guarda onde o cartão começa e termina
    na tela. Um redimensionamento da janela mostra o cartão deslocado por um quadro: a borda salta de uma leitura
    para a seguinte (o "Card Bloom" do tema anda de pouquinho em pouquinho, então só um salto grande conta).
    """

    def __init__(self, cx: int, cy: int, half_w: int):
        super().__init__(daemon=True)
        self.w, self.x, self.y = half_w * 2, cx - half_w, cy
        self.samples: list[tuple[float, int | None, int | None]] = []   # (tempo, borda esquerda, borda direita)
        self.stop_flag = threading.Event()

    def run(self):
        w = self.w
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        bmp = gdi32.CreateCompatibleBitmap(screen, w, 1)
        gdi32.SelectObject(mem, bmp)
        info = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -1, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = (ctypes.c_ubyte * (w * 4))()
        while not self.stop_flag.is_set():
            gdi32.BitBlt(mem, 0, 0, w, 1, screen, self.x, self.y, SRCCOPY | CAPTUREBLT)
            gdi32.GetDIBits(mem, bmp, 0, 1, buf, ctypes.byref(info), 0)
            left = right = None
            for i in range(w):
                b_, g_, r_ = buf[i * 4], buf[i * 4 + 1], buf[i * 4 + 2]
                if not (b_ > 200 and g_ < 60 and r_ > 200):
                    if left is None:
                        left = i
                    right = i
            self.samples.append((time.perf_counter(), left, right))
            time.sleep(0.0005)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(None, screen)


JUMP_PX = 4   # um salto maior que isso entre duas leituras seguidas é o cartão pulando (o bloom anda menos por quadro)


def edge_jumps(samples, t_from: float):
    """[(tempo, tamanho do salto)] entre leituras seguidas depois de `t_from`; sumir (tudo magenta) conta como salto."""
    jumps = []
    prev = None
    for t, left, right in samples:
        if t < t_from:
            prev = (left, right)
            continue
        if left is None:
            jumps.append((t, 999))
        elif prev is not None and prev[0] is not None:
            d = max(abs(left - prev[0]), abs(right - prev[1]))
            if d > JUMP_PX:
                jumps.append((t, d))
        prev = (left, right)
    return jumps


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
    from app.core.anchor_manager import anchor_manager
    from app.core.config_manager import config_manager
    from app.widgets.timer.skins.nothing_dot_skin import NothingDotTimerSkin
    from app.widgets.timer.skins.windows_skin import WindowsTimerSkin

    timeline = Timeline()
    instrument(timeline)
    patches = [
        mock.patch.object(config_manager, "get_widget_desktop_mode", return_value=False),   # sempre no topo
        mock.patch.object(widget_animator, "animations_enabled", return_value=True),
        mock.patch.object(config_manager, "save_timer_position", return_value=None),
        mock.patch.object(anchor_manager(), "register", return_value=None),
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


# ---------------------------------------------------------------------------------------------------------------
# Troca de TEMA (Padrão <-> um tema com figurinhas que passam da borda): a janela do widget pode ganhar margem e
# ser redimensionada, e o DWM mostra um quadro errado nesse redimensionamento (o "pisca" do tema Exclusivo).
# ---------------------------------------------------------------------------------------------------------------

THEME_PEEK = {"stickers": [{"image": "s.png", "anchor": "top-right", "x": -4, "y": -10, "width": 30}]}


def run_theme(kind: str, rounds: int = 8, verbose: bool = True):
    """
    `kind`: "timer" ou "music". Alterna Padrão <-> tema com figurinhas `rounds` vezes, pelo mesmo caminho do Hub
    (`theme_crossfade` + `reload_skin_theme`), numa pasta de configuração temporária (não mexe no config salvo).
    Devolve (autoteste ok, trocas em que o cartão piscou/pulou, trocas em que a janela foi REDIMENSIONADA).
    Redimensionar é a causa e é determinístico (o pulo só acontece às vezes, ~1 em 4); a regra do app é nunca
    redimensionar.
    """
    import json
    import tempfile
    from PySide6.QtGui import QImage

    app = QApplication.instance() or QApplication(sys.argv)
    from app.core import desktop_layer, widget_animator
    from app.core.anchor_manager import anchor_manager
    from app.core.config_manager import config_manager
    from app.core.theme_crossfade import theme_crossfade

    tmp = tempfile.TemporaryDirectory()
    saved = (config_manager.config_dir, config_manager.config_path, config_manager._data)
    config_manager.config_dir = tmp.name
    config_manager.config_path = os.path.join(tmp.name, "settings.json")
    config_manager._data = config_manager._default_config()
    patches = [
        mock.patch.object(config_manager, "get_widget_desktop_mode", return_value=False),
        mock.patch.object(widget_animator, "animations_enabled", return_value=True),
        mock.patch.object(anchor_manager(), "register", return_value=None),
    ]
    for p in patches:
        p.start()

    if kind == "timer":
        from app.widgets.timer import theme as theme_mod
        from app.widgets.timer.skins.windows_skin import WindowsTimerSkin
        loader = theme_mod.loader
        make = lambda: WindowsTimerSkin()
    else:
        from app.widgets.music.skins import stack_theme as theme_mod
        from app.widgets.music.skins.capa_empilhada_skin import CapaEmpilhadaSkin
        loader = theme_mod.loader
        make = lambda: CapaEmpilhadaSkin(scale=0.5)
    loader.reset()
    folder = os.path.join(loader.themes_dir(), "peek")
    os.makedirs(folder, exist_ok=True)
    img = QImage(16, 16, QImage.Format.Format_ARGB32)
    img.fill(QColor("#ff8800"))
    img.save(os.path.join(folder, "s.png"))
    with open(os.path.join(folder, "theme.json"), "w", encoding="utf-8") as f:
        json.dump(THEME_PEEK, f)
    loader.set_active("default")

    backdrop = QWidget(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                       | Qt.WindowType.WindowStaysOnTopHint)
    pal = backdrop.palette()
    pal.setColor(QPalette.ColorRole.Window, QColor(*MAGENTA))
    backdrop.setPalette(pal)
    backdrop.setAutoFillBackground(True)
    skin = make()
    if hasattr(skin, "timer"):
        skin.timer.stop()
    skin.move(500, 300)
    skin.show()
    wait(300)
    backdrop.setGeometry(skin.frameGeometry().adjusted(-120, -120, 120, 120))
    backdrop.show()
    wait(50)
    desktop_layer.set_topmost(int(skin.winId()), True)
    skin.raise_()
    wait(300)

    def card_center_and_size():
        box = desktop_layer.native_window_box(int(skin.winId()))
        m = getattr(skin, "art_margin", 0)
        return (box[0] + box[2] // 2, box[1] + box[3] // 2), (box[2] - 2 * m, box[3] - 2 * m)

    (cx, cy), (cw, ch) = card_center_and_size()
    region_w, region_h = max(30, int(cw * 0.5)), max(30, int(ch * 0.4))

    def sampler_for():
        return Sampler(cx, cy, region_w, region_h, black=True, step=7)

    half_w = int(max(cw, ch) / 2 + 90)

    sampler = sampler_for()
    sampler.start()
    wait(120)
    skin.setWindowOpacity(0.0)
    wait(120)
    skin.setWindowOpacity(1.0)
    wait(120)
    sampler.stop_flag.set()
    sampler.join()
    seen = sum(1 for _t, f in sampler.samples if f > 0.3)
    selftest_ok = 0 < seen < len(sampler.samples)
    if verbose:
        print(f"[{kind}] autoteste: {len(sampler.samples)} leituras, {seen} ruins com o widget escondido "
              f"({'OK' if selftest_ok else 'FALHOU: a sonda não enxerga a tela'})")

    blinks = resizes = 0
    for r in range(rounds):
        target = "peek" if r % 2 == 0 else "default"
        sampler = sampler_for()
        edges = EdgeSampler(cx, cy, half_w)
        sampler.start()
        edges.start()
        wait(60)
        t_start = time.perf_counter()
        margin_before = getattr(skin, "art_margin", 0)
        size_before = skin.size()
        loader.set_active(target)
        with theme_crossfade(skin):
            skin.reload_skin_theme()
        t_applied = time.perf_counter()
        wait(520)
        sampler.stop_flag.set()
        edges.stop_flag.set()
        sampler.join()
        edges.join()
        bad = [(t, f) for t, f in sampler.samples if f > 0.3 and t >= t_start]
        jumps = edge_jumps(edges.samples, t_start)
        resized = skin.size() != size_before
        resizes += bool(resized)
        if bad or jumps:
            blinks += 1
        if verbose:
            what = []
            if bad:
                what.append(f"cartão vazio/preto em {(bad[0][0] - t_start) * 1000:.0f} ms")
            if jumps:
                what.append("cartão PULOU " + ", ".join(f"{d}px em {(t - t_start) * 1000:.0f} ms" for t, d in jumps[:3]))
            print(f"  [{kind}] ->{target:7} janela {'REDIMENSIONOU' if resized else 'manteve o tamanho'} "
                  f"(margem {margin_before}->{getattr(skin, 'art_margin', 0)}): "
                  f"{'PISCOU: ' + '; '.join(what) if what else 'ok'}")
    skin.close()
    backdrop.close()
    for p in patches:
        p.stop()
    config_manager.config_dir, config_manager.config_path, config_manager._data = saved
    loader.reset()
    tmp.cleanup()
    app.processEvents()
    return selftest_ok, blinks, resizes


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "theme":
        kinds = sys.argv[2:] or ["timer", "music"]
        bad = 0
        for kind in kinds:
            ok, blinks, resizes = run_theme(kind)
            bad += blinks + resizes + (0 if ok else 1)
            print(f"{kind}: {blinks} trocas de tema piscaram, {resizes} redimensionaram a janela")
        sys.exit(1 if bad else 0)
    from app.core import skin_switch as _ss
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("effects", nargs="*", default=list(_ss.EFFECTS))
    parser.add_argument("-n", "--rounds", type=int, default=12)
    args = parser.parse_args()
    ok, res = run(args.effects, args.rounds)
    sys.exit(0 if ok and not any(b for b, _m in res.values()) else 1)


if __name__ == "__main__":
    main()
