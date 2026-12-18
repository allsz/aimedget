"""Testes da arquitetura 2-processos do Hub (IPC QLocalSocket, RemoteServiceBridge, 10 páginas e subprocesso real)."""

import copy
import os
import sys
import time
import unittest
from unittest import mock

from PySide6.QtCore import QEventLoop, QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from app.core.config_manager import config_manager
from app.hub.ipc.protocol import (
    apply_config_patch,
    deserialize_value,
    diff_config,
    serialize_value,
)
from app.hub.ipc.remote_bridge import RemoteServiceBridge
from app.hub.ipc.server import HubIpcServer
from app.hub.ipc.supervisor import HubProcessSupervisor
from app.hub.service_bridge import get_service_bridge, set_service_bridge
from app.services.battery.kdeconnect import PhonePeer
from app.services.weather_service import Place
from app.widgets.battery.card_state import Options


def _pump(ms: int = 80):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _wait_until(pred, timeout_s: float = 5.0) -> bool:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        if pred():
            return True
        _pump(30)
    return pred()


class _FakeSkin(QObject):
    scale_applied = Signal(float)

    def __init__(self):
        super().__init__()
        self._scale = 1.0
        self._desktop = False
        self.raised = 0

    def scale(self) -> float:
        return self._scale

    def is_desktop_mode(self) -> bool:
        return self._desktop

    def raise_(self):
        self.raised += 1

    def activateWindow(self):
        pass


class _FakeWeatherSvc(QObject):
    search_results = Signal(str, list)
    reports_ready = Signal(object)
    cities_changed = Signal()

    def __init__(self):
        super().__init__()
        self._cities = ["auto", Place("São Paulo", -23.55, -46.63, "SP, BR")]
        self._model = "auto"

    def cities(self):
        return list(self._cities)

    def city_name(self, c):
        return "Minha localização" if c == "auto" else c.name

    def can_add(self):
        return len(self._cities) < 5

    def has_auto(self):
        return "auto" in self._cities

    def auto_location_source(self):
        return "ip"

    def windows_location_consent(self):
        return None

    def windows_location_failed(self):
        return False

    def forecast_model(self):
        return self._model

    def set_forecast_model(self, m):
        self._model = m

    def search(self, query, lang="pt"):
        self.search_results.emit(query, [Place("Curitiba", -25.43, -49.27, "PR, BR")])

    def contains_place(self, place):
        return any(isinstance(c, Place) and c.name == place.name for c in self._cities)

    def add_place(self, place):
        self._cities.append(place)
        self.cities_changed.emit()
        return "ok"

    def add_auto(self):
        return "ok"

    def set_windows_location_consent(self, v):
        pass

    def move_city(self, a, b):
        pass

    def remove_city(self, i):
        pass


class _FakeStorageSvc(QObject):
    folders_changed = Signal()

    def __init__(self):
        super().__init__()
        self._folders = [{"path": "C:\\Users", "label": "Users"}]

    def folders(self):
        return list(self._folders)

    def add_folder(self, p):
        self._folders.append({"path": p, "label": os.path.basename(p)})
        self.folders_changed.emit()

    def remove_folder(self, p):
        self._folders = [f for f in self._folders if f["path"] != p]
        self.folders_changed.emit()

    def move_folder(self, a, b):
        pass

    def restore_defaults(self):
        pass


class _FakePhoneSvc(QObject):
    peers_changed = Signal(list)

    def __init__(self):
        super().__init__()
        self._peers = [PhonePeer("dev1", "Pixel 8", paired=True, connected=True, percent=84.0, charging=True)]

    def peers(self):
        return list(self._peers)

    def broadcast_now(self):
        pass

    def broadcast_if_needed(self):
        pass

    def request_pair(self, d):
        pass

    def accept_pair(self, d):
        pass

    def cancel_pair(self, d):
        pass

    def unpair(self, d):
        pass

    def remove_device(self, d):
        pass

    def clear_ignored(self):
        pass


class _FakeCtrl(QObject):
    status_changed = Signal(bool)
    skin_changed = Signal(str)
    scale_changed = Signal(object)
    desktop_mode_changed = Signal(bool)
    remember_position_changed = Signal(bool)
    configure_requested = Signal()
    manage_skins_requested = Signal()
    manage_cities_requested = Signal()
    always_expanded_changed = Signal(bool)
    smart_hover_changed = Signal(bool)
    units_changed = Signal(str)
    forecast_mode_changed = Signal(str)
    midnight_theme_changed = Signal(str)
    fps_enabled_changed = Signal(bool)
    options_changed = Signal(object)
    ring_color_changed = Signal()
    phone_enabled_changed = Signal(bool)

    def __init__(self, skin_name="default", service=None, phone_service=None):
        super().__init__()
        self.active_skin_name = skin_name
        self.active_midnight_theme = "default"
        self.units = "c"
        self.forecast_mode = "daily"
        self.minimal_color = "blue"
        self.minimal_layout = "auto"
        self.options = Options()
        self.skin = _FakeSkin()
        self._shown = False
        self._scale = 1.0
        self._scale_auto = True
        self._desktop = False
        self._phone_enabled = False
        if service is not None:
            self.service = service
        if phone_service is not None:
            self.phone_service = phone_service

    def is_shown(self):
        return self._shown

    def is_hiding(self):
        return False

    def is_desktop_mode(self):
        return self._desktop

    def set_desktop_mode(self, v):
        self._desktop = bool(v)
        self.skin._desktop = self._desktop
        self.desktop_mode_changed.emit(self._desktop)

    def is_scale_auto(self):
        return self._scale_auto

    def scale(self):
        return self._scale

    def set_scale(self, s):
        self._scale_auto = s is None
        if s is not None:
            self._scale = float(s)
            self.skin._scale = self._scale
        self.scale_changed.emit(s)

    def apply_scale_live(self, s):
        self._scale = float(s)
        self.skin._scale = self._scale
        self.skin.scale_applied.emit(self._scale)

    def set_skin(self, s):
        self.active_skin_name = s
        self.skin_changed.emit(s)

    def set_units(self, u):
        self.units = u
        self.units_changed.emit(u)

    def set_option(self, k, v):
        setattr(self.options, k, v)
        self.options_changed.emit(self.options)

    def is_phone_battery_enabled(self):
        return self._phone_enabled

    def set_phone_battery_enabled(self, v):
        self._phone_enabled = bool(v)
        self.phone_enabled_changed.emit(self._phone_enabled)


class _FakeBridge(QObject):
    status_changed = Signal(str, bool)
    music_skin_changed = Signal(str)
    manage_music_skins_requested = Signal()
    music_scale_changed = Signal(object)
    active_skins_changed = Signal(list)
    timer_skin_changed = Signal(str)
    weather_skin_changed = Signal(str)
    performance_skin_changed = Signal(str)
    manage_weather_cities_requested = Signal()
    configure_widget_requested = Signal(str)
    osd_anchor_changed = Signal(str, str)

    def __init__(self):
        super().__init__()
        self._states = {
            "music_vinyl": True, "keys_osd": True, "vol_mixer": True,
            "timer": False, "weather": True, "performance": True, "storage": False, "battery": True, "file_tray": False,
        }
        self._edge = 24
        self.music_controller = _FakeCtrl("vinyl")
        self.timer_controller = _FakeCtrl("windows")
        self.weather_controller = _FakeCtrl("glass", service=_FakeWeatherSvc())
        self.performance_controller = _FakeCtrl("minimal")
        self.storage_controller = _FakeCtrl("default", service=_FakeStorageSvc())
        self.battery_controller = _FakeCtrl("default", phone_service=_FakePhoneSvc())
        self.file_tray_controller = _FakeCtrl("default")
        self.theme_applied = []

    def is_music_widget_enabled(self): return self._states["music_vinyl"]
    def is_keylock_enabled(self): return self._states["keys_osd"]
    def is_volume_mixer_enabled(self): return self._states["vol_mixer"]
    def is_timer_enabled(self): return self._states["timer"]
    def is_weather_enabled(self): return self._states["weather"]
    def is_performance_enabled(self): return self._states["performance"]
    def is_storage_enabled(self): return self._states["storage"]
    def is_battery_enabled(self): return self._states["battery"]
    def is_file_tray_enabled(self): return self._states["file_tray"]
    def get_keylock_edge_offset(self): return self._edge
    def set_keylock_edge_offset(self, v): self._edge = int(v)

    def set_weather_enabled(self, v):
        self._states["weather"] = bool(v)
        self.status_changed.emit("weather", bool(v))

    def theme_appliers(self):
        return {k: (lambda kk=k: self.theme_applied.append(kk)) for k in ("music", "timer", "weather", "performance", "keylock", "mixer")}

    def on_theme_changed(self, _t):
        pass

    def on_windows_mode_changed(self):
        pass


class HubIpcMultiProcessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_protocol_roundtrip_dataclasses_and_config_diff(self):
        p = Place("Florianópolis", -27.59, -48.55, "SC, BR")
        o = Options(face="both", label="type", show="header", count=False)
        peer = PhonePeer("abc", "Galaxy", paired=True, connected=True, percent=77.0, charging=False)
        self.assertEqual(deserialize_value(serialize_value(p)), p)
        self.assertEqual(deserialize_value(serialize_value(o)), o)
        self.assertEqual(deserialize_value(serialize_value(peer)), peer)

        old = {"hub": {"theme": "dark", "accent": "#111"}, "k": 1}
        new = {"hub": {"theme": "autumn_dark"}, "k": 1, "extra": True}
        patch = diff_config(old, new)
        target = {"hub": {"theme": "dark", "accent": "#111"}, "k": 1}
        self.assertTrue(apply_config_patch(target, patch))
        self.assertEqual(target, new)

    def test_ipc_server_and_remote_bridge_rpc_signals_and_subservices(self):
        pipe = f"aimedget-test-ipc-{os.getpid()}-{int(time.perf_counter()*1e6)}"
        fake = _FakeBridge()
        orig_save = config_manager._save
        config_manager._save = lambda: None
        srv = HubIpcServer(fake, pipe)
        remote = RemoteServiceBridge(pipe)
        try:
            self.assertTrue(srv.start())
            self.assertTrue(remote.connect_to_daemon(timeout_ms=3000))
            self.assertTrue(remote.is_weather_enabled())
            self.assertEqual(remote.weather_controller.active_skin_name, "glass")
            self.assertEqual(remote.battery_controller.phone_service.peers()[0].name, "Pixel 8")

            # RPC -> Daemon + sinal de volta -> Hub
            got_status = []
            remote.status_changed.connect(lambda wid, en: got_status.append((wid, en)))
            remote.set_weather_enabled(False)
            self.assertTrue(_wait_until(lambda: ("weather", False) in got_status, 2.0))
            self.assertFalse(remote.is_weather_enabled())

            # Controller RPC + skin.scale_applied live
            got_scale = []
            remote.weather_controller.skin.scale_applied.connect(got_scale.append)
            remote.weather_controller.apply_scale_live(1.15)
            self.assertTrue(_wait_until(lambda: any(abs(x - 1.15) < 1e-3 for x in got_scale), 2.0))

            # Weather sub-service search + Place dataclass roundtrip
            got_search = []
            remote.weather_controller.service.search_results.connect(lambda q, res: got_search.append((q, res)))
            remote.weather_controller.service.search("Curitiba", "pt")
            self.assertTrue(_wait_until(lambda: len(got_search) == 1, 2.0))
            self.assertIsInstance(got_search[0][1][0], Place)
            self.assertEqual(got_search[0][1][0].name, "Curitiba")

            # Storage sub-service
            got_folders = []
            remote.storage_controller.service.folders_changed.connect(lambda: got_folders.append(1))
            remote.storage_controller.service.add_folder("D:\\Jogos")
            self.assertTrue(_wait_until(lambda: len(got_folders) >= 1, 2.0))
            self.assertTrue(any(f["path"] == "D:\\Jogos" for f in remote.storage_controller.service.folders()))

            # theme_appliers proxy
            remote.theme_appliers()["weather"]()
            self.assertIn("weather", fake.theme_applied)

            # skin.raise_ fire-and-forget
            remote.battery_controller.skin.raise_()
            self.assertTrue(_wait_until(lambda: fake.battery_controller.skin.raised >= 1, 2.0))
        finally:
            remote.close()
            srv.close()
            config_manager._save = orig_save

    def test_hub_window_all_10_pages_work_over_remote_bridge(self):
        from app.hub.hub_window import AimedgetHubWindow
        pipe = f"aimedget-test-hubwin-{os.getpid()}-{int(time.perf_counter()*1e6)}"
        real_bridge = get_service_bridge()
        orig_save = config_manager._save
        orig_data = dict(config_manager._data)
        config_manager._save = lambda: None
        srv = HubIpcServer(real_bridge, pipe)
        remote = RemoteServiceBridge(pipe)
        win = None
        try:
            self.assertTrue(srv.start())
            self.assertTrue(remote.connect_to_daemon(timeout_ms=3000))
            set_service_bridge(remote)
            win = AimedgetHubWindow(defer_ui=False, create_tray=False)
            self.assertIsNone(win.tray_icon)
            win.resize(960, 640)
            win.show()
            _pump(80)
            for key in ("ov", "music", "keys", "vol", "timer", "weather", "performance", "storage", "battery", "file_tray", "gen"):
                win.sidebar.select_page(key)
                _pump(30)
                self.assertIn(key, win._pages_by_key)
                self.assertIsNotNone(win._pages_by_key[key])

            # Regressão: TimerController.available_skins() devolve dict no Processo 1 -> lista de IDs no Processo 2
            avail_timer = remote.timer_controller.available_skins()
            self.assertIsInstance(avail_timer, list)
            self.assertGreaterEqual(len(avail_timer), 1)
            self.assertIn("windows", avail_timer)
            # skin.pos() retorna QPoint válido e skin.update() não falha sobre IPC
            from PySide6.QtCore import QPoint
            self.assertIsInstance(remote.timer_controller.skin.pos(), QPoint)
            remote.timer_controller.skin.update()
        finally:
            if win is not None:
                win._theme_gen += 1
                win.close()
                win.deleteLater()
                _pump(50)
            set_service_bridge(real_bridge)
            remote.close()
            srv.close()
            config_manager._save = orig_save
            config_manager._data = orig_data

    def test_real_second_process_spawn_connect_and_clean_shutdown(self):
        pipe = f"aimedget-test-e2e-{os.getpid()}-{int(time.perf_counter()*1e6)}"
        fake = _FakeBridge()
        orig_save = config_manager._save
        config_manager._save = lambda: None
        sup = HubProcessSupervisor(fake, tray_icon=None, pipe_name=pipe)
        try:
            self.assertTrue(sup.start_server())
            sup.show_widget_page("battery")
            self.assertTrue(sup.is_hub_running())
            child_pid = sup._proc.pid
            self.assertNotEqual(child_pid, os.getpid())
            # Aguarda Processo 2 conectar no pipe IPC
            self.assertTrue(_wait_until(sup.server.is_connected, timeout_s=10.0), "Processo 2 não conectou no IPC")
            _pump(300)
            self.assertTrue(sup.is_hub_running())
            # Encerramento limpo
            sup.shutdown()
            self.assertFalse(sup.is_hub_running())
        finally:
            sup.shutdown()
            config_manager._save = orig_save

    def test_daemon_tray_theme_language_quit_and_config_patch_sync(self):
        pipe = f"aimedget-test-tray-{os.getpid()}-{int(time.perf_counter()*1e6)}"
        fake = _FakeBridge()
        orig_save = config_manager._save
        orig_data = copy.deepcopy(config_manager._data)
        saves = []
        config_manager._save = lambda: saves.append(1)
        srv = HubIpcServer(fake, pipe)
        remote = RemoteServiceBridge(pipe)
        try:
            self.assertTrue(srv.start())
            self.assertTrue(remote.connect_to_daemon(timeout_ms=3000))

            tray_themes = []
            tray_retrans = []
            tray_msgs = []
            quits = []
            srv.tray_theme_requested.connect(lambda th: tray_themes.append(th))
            srv.tray_retranslate_requested.connect(lambda: tray_retrans.append(1))
            srv.tray_message_requested.connect(lambda title, msg, ms: tray_msgs.append((title, msg, ms)))
            srv.quit_requested.connect(lambda: quits.append(1))

            # Patch de config vindo do Processo 2 aplica no Processo 1 e aciona _save único
            prev_saves = len(saves)
            remote.call("config.patch", {"hub_theme": "autumn"})
            self.assertEqual(config_manager._data.get("hub_theme"), "autumn")
            self.assertGreater(len(saves), prev_saves)

            # Tema -> atualiza daemon + tray
            remote.on_theme_changed()
            self.assertTrue(_wait_until(lambda: len(tray_themes) >= 1, 2.0))

            # Idioma -> atualiza tray
            remote.retranslate_tray()
            self.assertTrue(_wait_until(lambda: len(tray_retrans) >= 1, 2.0))

            # Balão da bandeja
            remote.show_tray_message("Update", "v9.9.9", 4000)
            self.assertTrue(_wait_until(lambda: tray_msgs == [("Update", "v9.9.9", 4000)], 2.0))

            # Encerrar daemon
            remote.quit_daemon()
            self.assertTrue(_wait_until(lambda: len(quits) == 1, 2.0))
        finally:
            remote.close()
            srv.close()
            config_manager._save = orig_save
            config_manager._data = orig_data


if __name__ == "__main__":
    unittest.main()
