"""A busca da pilha (Capa Empilhada) roda numa thread solta e nunca toca a skin, que pode ter sido apagada."""

import sys
import threading
import weakref

import shiboken6
from PySide6.QtCore import QObject
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.widgets.music.skins import capa_empilhada_skin as stack


class _Skin(QObject):
    def __init__(self):
        super().__init__()
        self.got = []

    def _on_extras_loaded(self, track_key, album_name, extras):
        self.got.append((track_key, album_name, extras))


def _emit_from_a_thread(skin_ref, album):
    relay = stack._extras_relay()
    t = threading.Thread(target=lambda: relay.ready.emit(skin_ref, "k", album, []))
    t.start()
    t.join()


def test_the_result_reaches_a_live_skin_on_the_ui_thread():
    QApplication.instance() or QApplication(sys.argv)
    skin = _Skin()
    _emit_from_a_thread(weakref.ref(skin), "Album")
    QTest.qWait(20)
    assert skin.got == [("k", "Album", [])]


def test_a_skin_deleted_during_the_search_is_skipped():
    QApplication.instance() or QApplication(sys.argv)
    skin = _Skin()
    ref = weakref.ref(skin)
    shiboken6.delete(skin)                     # o objeto C++ some; o wrapper Python continua vivo
    _emit_from_a_thread(ref, "Album")
    QTest.qWait(20)                            # sem access violation e sem entrega
    assert skin.got == []
