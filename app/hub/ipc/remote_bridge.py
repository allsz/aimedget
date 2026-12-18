"""
RemoteServiceBridge (Processo 2 — Hub UI).

Implementa o mesmo contrato polimórfico de `HubServiceBridge`, dos 6 controllers (`music`, `timer`,
`weather`, `performance`, `storage`, `battery`), dos seus `.skin` e dos 3 sub-serviços (`weather.service`,
`storage.service`, `battery.phone_service`) sobre `QLocalSocket`.

As 10 páginas do Hub usam `get_service_bridge()` sem precisar saber se estão no mesmo processo ou no 2º processo.
"""

from __future__ import annotations

import copy
import logging
import os
import time
from typing import Any, Callable, Optional

from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, QPoint, QTimer, Signal
from PySide6.QtNetwork import QLocalSocket

from app.core.config_manager import config_manager
from app.hub.ipc.protocol import (
    apply_config_patch,
    city_key,
    decode_msg,
    deserialize_value,
    diff_config,
    encode_msg,
    serialize_value,
)

logger = logging.getLogger(__name__)

# Métodos de alta frequência (arrasto de slider ao vivo): enviados fire-and-forget sem bloquear o frame do Hub!
_ASYNC_OPS = frozenset({
    "bridge.apply_music_scale_live",
    "bridge.preview_keylock_edge_offset",
    "ctrl.music.apply_scale_live",
    "ctrl.timer.apply_scale_live",
    "ctrl.weather.apply_scale_live",
    "ctrl.performance.apply_scale_live",
    "ctrl.storage.apply_scale_live",
    "ctrl.battery.apply_scale_live",
    "skin.music.raise_",
    "skin.music.activateWindow",
    "skin.timer.raise_",
    "skin.timer.activateWindow",
    "skin.weather.raise_",
    "skin.weather.activateWindow",
    "skin.performance.raise_",
    "skin.performance.activateWindow",
    "skin.storage.raise_",
    "skin.storage.activateWindow",
    "skin.battery.raise_",
    "skin.battery.activateWindow",
    "skin.music.update",
    "skin.timer.update",
    "skin.weather.update",
    "skin.performance.update",
    "skin.storage.update",
    "skin.battery.update",
})


class _CallableFloat(float):
    """Compatível tanto com `skin.scale` (float no Music) quanto `skin.scale()` (método no FloatingCard)."""

    def __call__(self) -> float:
        return float(self)


class _RemoteSkinProxy(QObject):
    """Proxy leve para `controller.skin` (scale_applied, scale, is_desktop_mode, raise_, activateWindow)."""

    scale_applied = Signal(float)

    def __init__(self, bridge: "RemoteServiceBridge", name: str, initial: dict[str, Any]):
        super().__init__(bridge)
        self._bridge = bridge
        self._name = name
        self._scale = float(initial.get("skin_scale", initial.get("scale", 1.0)))
        self._desktop = bool(initial.get("skin_desktop", initial.get("is_desktop_mode", False)))

    @property
    def scale(self) -> _CallableFloat:
        return _CallableFloat(self._scale)

    def is_desktop_mode(self) -> bool:
        return self._desktop

    def raise_(self):
        self._bridge.notify(f"skin.{self._name}.raise_")

    def activateWindow(self):
        self._bridge.notify(f"skin.{self._name}.activateWindow")

    def update(self):
        self._bridge.notify(f"skin.{self._name}.update")

    def pos(self) -> QPoint:
        res = self._bridge.call(f"skin.{self._name}.pos")
        return res if isinstance(res, QPoint) else QPoint(0, 0)


class _RemoteWeatherService(QObject):
    search_results = Signal(str, list)
    reports_ready = Signal(object)
    cities_changed = Signal()

    def __init__(self, bridge: "RemoteServiceBridge", meta: dict[str, Any]):
        super().__init__(bridge)
        self._bridge = bridge
        self._meta = meta
        self._update_meta(meta)

    def _update_meta(self, meta: dict[str, Any]):
        self._meta = meta
        self._cities = deserialize_value(meta.get("cities", []))
        self._city_names: dict[str, str] = dict(meta.get("city_names", {}))

    def cities(self) -> list:
        return list(self._cities)

    def city_name(self, city) -> str:
        key = city_key(city)
        if key in self._city_names:
            return self._city_names[key]
        if isinstance(city, dict):
            return str(city.get("name", ""))
        return getattr(city, "name", str(city))

    def can_add(self) -> bool:
        return bool(self._meta.get("can_add", True))

    def has_auto(self) -> bool:
        return bool(self._meta.get("has_auto", False))

    def auto_location_source(self):
        return self._meta.get("auto_location_source")

    def windows_location_consent(self):
        return self._meta.get("windows_location_consent")

    def windows_location_failed(self) -> bool:
        return bool(self._meta.get("windows_location_failed", False))

    def forecast_model(self) -> str:
        return str(self._meta.get("forecast_model", "auto"))

    def set_forecast_model(self, model: str):
        self._meta["forecast_model"] = model
        self._bridge.call("svc.weather.set_forecast_model", model)

    def add_auto(self) -> str:
        res = self._bridge.call("svc.weather.add_auto")
        self._refresh_meta()
        return res

    def set_windows_location_consent(self, consent: bool):
        self._meta["windows_location_consent"] = consent
        self._bridge.call("svc.weather.set_windows_location_consent", consent)

    def search(self, query: str, lang: str = "pt"):
        self._bridge.notify("svc.weather.search", query, lang)

    def contains_place(self, place) -> bool:
        return bool(self._bridge.call("svc.weather.contains_place", place))

    def add_place(self, place) -> str:
        res = self._bridge.call("svc.weather.add_place", place)
        self._refresh_meta()
        return res

    def move_city(self, src: int, dst: int):
        self._bridge.call("svc.weather.move_city", src, dst)
        self._refresh_meta()

    def remove_city(self, index: int):
        self._bridge.call("svc.weather.remove_city", index)
        self._refresh_meta()

    def _refresh_meta(self):
        snap = self._bridge.call("snapshot")
        if isinstance(snap, dict) and "weather_service" in snap:
            self._update_meta(snap["weather_service"])


class _RemoteStorageService(QObject):
    folders_changed = Signal()

    def __init__(self, bridge: "RemoteServiceBridge", meta: dict[str, Any]):
        super().__init__(bridge)
        self._bridge = bridge
        self._folders: list = deserialize_value(meta.get("folders", []))

    def folders(self) -> list:
        return list(self._folders)

    def add_folder(self, path: str):
        res = self._bridge.call("svc.storage.add_folder", path)
        self._folders = self._bridge.call("svc.storage.folders") or []
        return res

    def remove_folder(self, path: str):
        res = self._bridge.call("svc.storage.remove_folder", path)
        self._folders = self._bridge.call("svc.storage.folders") or []
        return res

    def move_folder(self, src: int, dst: int):
        res = self._bridge.call("svc.storage.move_folder", src, dst)
        self._folders = self._bridge.call("svc.storage.folders") or []
        return res

    def restore_defaults(self):
        res = self._bridge.call("svc.storage.restore_defaults")
        self._folders = self._bridge.call("svc.storage.folders") or []
        return res


class _RemotePhoneService(QObject):
    peers_changed = Signal(list)

    def __init__(self, bridge: "RemoteServiceBridge", meta: dict[str, Any]):
        super().__init__(bridge)
        self._bridge = bridge
        self._peers: list = deserialize_value(meta.get("peers", []))

    def peers(self) -> list:
        return list(self._peers)

    def broadcast_now(self):
        self._bridge.notify("svc.phone.broadcast_now")

    def broadcast_if_needed(self):
        self._bridge.notify("svc.phone.broadcast_if_needed")

    def request_pair(self, device_id: str):
        self._bridge.notify("svc.phone.request_pair", device_id)

    def accept_pair(self, device_id: str):
        self._bridge.notify("svc.phone.accept_pair", device_id)

    def cancel_pair(self, device_id: str):
        self._bridge.notify("svc.phone.cancel_pair", device_id)

    def unpair(self, device_id: str):
        self._bridge.notify("svc.phone.unpair", device_id)

    def remove_device(self, device_id: str):
        self._bridge.notify("svc.phone.remove_device", device_id)

    def clear_ignored(self):
        self._bridge.notify("svc.phone.clear_ignored")


class RemoteControllerProxy(QObject):
    """Proxy polimórfico para qualquer um dos 6 widget controllers do Hub."""

    status_changed = Signal(bool)
    skin_changed = Signal(str)
    scale_changed = Signal(object)
    scale_applied = Signal(float)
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
    view_mode_changed = Signal(str)
    files_changed = Signal()

    def __init__(self, bridge: "RemoteServiceBridge", name: str, initial: dict[str, Any],
                 service=None, phone_service=None):
        super().__init__(bridge)
        self._bridge = bridge
        self._name = name
        self._state: dict[str, Any] = dict(initial)
        if "options" in self._state:
            self._state["options"] = deserialize_value(self._state["options"])
        self.skin = _RemoteSkinProxy(bridge, name, initial)
        if service is not None:
            self.service = service
        if phone_service is not None:
            self.phone_service = phone_service

    # --- Propriedades cacheadas (leitura 0 ms sem bloquear IPC!) ---

    @property
    def active_skin_name(self) -> str:
        return str(self._state.get("active_skin_name", ""))

    @property
    def active_midnight_theme(self) -> str:
        return str(self._state.get("active_midnight_theme", ""))

    def units(self) -> str:
        return str(self._state.get("units", "c"))

    def forecast_mode(self) -> str:
        return str(self._state.get("forecast_mode", "daily"))

    def minimal_color(self) -> str:
        return str(self._state.get("minimal_color", "blue"))

    def minimal_layout(self) -> str:
        return str(self._state.get("minimal_layout", "auto"))

    def view_mode(self) -> str:
        return str(self._state.get("view_mode", "fan"))

    def file_count(self) -> int:
        return int(self._state.get("file_count", 0))

    @property
    def options(self):
        return self._state.get("options")

    def available_skins(self) -> list:
        return list(self._state.get("available_skins", []))

    def is_shown(self) -> bool:
        return bool(self._state.get("is_shown", False))

    def is_hiding(self) -> bool:
        return bool(self._state.get("is_hiding", False))

    def is_desktop_mode(self) -> bool:
        return bool(self._state.get("is_desktop_mode", False))

    def is_scale_auto(self) -> bool:
        return bool(self._state.get("is_scale_auto", False))

    def scale(self) -> float:
        return float(self._state.get("scale", 1.0))

    def is_phone_battery_enabled(self) -> bool:
        return bool(self._state.get("is_phone_battery_enabled", False))

    # --- Encaminhamento genérico de comandos para Processo 1 ---

    def set_desktop_mode(self, enabled: bool):
        self._state["is_desktop_mode"] = bool(enabled)
        self.skin._desktop = bool(enabled)
        self._bridge.call(f"ctrl.{self._name}.set_desktop_mode", bool(enabled))

    def set_scale(self, scale):
        self._state["is_scale_auto"] = scale is None
        if scale is not None:
            self._state["scale"] = float(scale)
            self.skin._scale = float(scale)
        res = self._bridge.call(f"ctrl.{self._name}.set_scale", scale)
        if scale is None:
            # Auto-scale devolve o tamanho calculado pelo monitor no Processo 1
            cur = self._bridge.call(f"ctrl.{self._name}.scale")
            if isinstance(cur, (int, float)):
                self._state["scale"] = float(cur)
                self.skin._scale = float(cur)
        return res

    def apply_scale_live(self, scale: float):
        self._state["scale"] = float(scale)
        self.skin._scale = float(scale)
        self._bridge.notify(f"ctrl.{self._name}.apply_scale_live", float(scale))

    def set_skin(self, skin_id: str):
        self._state["active_skin_name"] = str(skin_id)
        return self._bridge.call(f"ctrl.{self._name}.set_skin", skin_id)

    def set_units(self, units: str):
        self._state["units"] = str(units)
        return self._bridge.call(f"ctrl.{self._name}.set_units", units)

    def set_forecast_mode(self, mode: str):
        self._state["forecast_mode"] = str(mode)
        return self._bridge.call(f"ctrl.{self._name}.set_forecast_mode", mode)

    def set_midnight_theme(self, theme_id: str):
        self._state["active_midnight_theme"] = str(theme_id)
        return self._bridge.call(f"ctrl.{self._name}.set_midnight_theme", theme_id)

    def set_minimal_color(self, mode: str):
        self._state["minimal_color"] = str(mode)
        return self._bridge.call(f"ctrl.{self._name}.set_minimal_color", mode)

    def set_minimal_layout(self, layout: str):
        self._state["minimal_layout"] = str(layout)
        return self._bridge.call(f"ctrl.{self._name}.set_minimal_layout", layout)

    def set_phone_battery_enabled(self, enabled: bool):
        self._state["is_phone_battery_enabled"] = bool(enabled)
        return self._bridge.call(f"ctrl.{self._name}.set_phone_battery_enabled", bool(enabled))

    def __getattr__(self, item: str):
        if item.startswith("_"):
            raise AttributeError(item)
        op = f"ctrl.{self._name}.{item}"
        if op in _ASYNC_OPS:
            return lambda *a, **kw: self._bridge.notify(op, *a, **kw)
        return lambda *a, **kw: self._bridge.call(op, *a, **kw)


class RemoteServiceBridge(QObject):
    """Cliente IPC no Processo 2 — drop-in replacement de `HubServiceBridge`."""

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

    # Comandos vindos do Processo 1 para a janela do Hub
    command_received = Signal(str, dict)
    disconnected = Signal()

    def __init__(self, pipe_name: str, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._pipe_name = pipe_name
        self._sock = QLocalSocket(self)
        self._rx_buf = bytearray()
        self._next_id = 1
        self._pending_events: list[dict[str, Any]] = []
        self._in_sync_call = False
        self._states: dict[str, bool] = {}
        self._keylock_edge_offset: int = 24
        self._last_cfg: dict[str, Any] = {}
        self._applying_remote_cfg = False
        self._orig_cfg_save: Optional[Callable] = None

        self._sock.readyRead.connect(self._on_ready_read)
        self._sock.disconnected.connect(self.disconnected.emit)

    def connect_to_daemon(self, timeout_ms: int = 5000) -> bool:
        self._sock.connectToServer(self._pipe_name)
        if not self._sock.waitForConnected(timeout_ms):
            logger.error("RemoteServiceBridge: falha ao conectar em %s: %s", self._pipe_name, self._sock.errorString())
            return False
        snap = self.call("snapshot", os.getpid(), timeout_ms=timeout_ms)
        if not isinstance(snap, dict):
            return False
        self._hydrate_from_snapshot(snap)
        self._hook_config_save()
        return True

    def close(self):
        self._unhook_config_save()
        try:
            self._sock.disconnectFromServer()
            self._sock.close()
        except Exception:
            pass

    def _hydrate_from_snapshot(self, snap: dict[str, Any]):
        cfg = snap.get("config")
        if isinstance(cfg, dict):
            config_manager._data.clear()
            config_manager._data.update(cfg)
            self._last_cfg = copy.deepcopy(config_manager._data)
        self._states = dict(snap.get("states", {}))
        self._keylock_edge_offset = int(snap.get("keylock_edge_offset", 24))

        wsvc = _RemoteWeatherService(self, snap.get("weather_service", {}))
        ssvc = _RemoteStorageService(self, snap.get("storage_service", {}))
        psvc = _RemotePhoneService(self, snap.get("phone_service", {}))

        ctrls = snap.get("controllers", {})
        self.music_controller = RemoteControllerProxy(self, "music", ctrls.get("music", {}))
        self.timer_controller = RemoteControllerProxy(self, "timer", ctrls.get("timer", {}))
        self.weather_controller = RemoteControllerProxy(self, "weather", ctrls.get("weather", {}), service=wsvc)
        self.performance_controller = RemoteControllerProxy(self, "performance", ctrls.get("performance", {}))
        self.storage_controller = RemoteControllerProxy(self, "storage", ctrls.get("storage", {}), service=ssvc)
        self.battery_controller = RemoteControllerProxy(self, "battery", ctrls.get("battery", {}), phone_service=psvc)
        self.file_tray_controller = RemoteControllerProxy(self, "file_tray", ctrls.get("file_tray", {}))
        self._controllers = {
            "music": self.music_controller,
            "timer": self.timer_controller,
            "weather": self.weather_controller,
            "performance": self.performance_controller,
            "storage": self.storage_controller,
            "battery": self.battery_controller,
            "file_tray": self.file_tray_controller,
        }

    # --- Config Sync (Processo 2 envia patch ao Processo 1 em vez de tocar no disco!) ---

    def _hook_config_save(self):
        self._orig_cfg_save = config_manager._save

        def remote_save():
            if self._applying_remote_cfg:
                self._last_cfg = copy.deepcopy(config_manager._data)
                return
            patch = diff_config(self._last_cfg, config_manager._data)
            self._last_cfg = copy.deepcopy(config_manager._data)
            if patch:
                self.notify("config.patch", patch)

        config_manager._save = remote_save

    def _unhook_config_save(self):
        if self._orig_cfg_save is not None:
            config_manager._save = self._orig_cfg_save
            self._orig_cfg_save = None

    def flush_config(self):
        patch = diff_config(self._last_cfg, config_manager._data)
        self._last_cfg = copy.deepcopy(config_manager._data)
        if patch:
            self.call("config.patch", patch)

    # --- Transporte RPC ---

    def notify(self, op: str, *args: Any, **kwargs: Any):
        if self._sock.state() != QLocalSocket.LocalSocketState.ConnectedState:
            return
        msg: dict[str, Any] = {"op": op}
        if args:
            msg["args"] = [serialize_value(a) for a in args]
        if kwargs:
            msg["kwargs"] = {k: serialize_value(v) for k, v in kwargs.items()}
        self._sock.write(encode_msg(msg))
        self._sock.flush()

    def call(self, op: str, *args: Any, timeout_ms: int = 4000, **kwargs: Any) -> Any:
        if self._sock.state() != QLocalSocket.LocalSocketState.ConnectedState:
            return None
        req_id = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {"id": req_id, "op": op}
        if args:
            msg["args"] = [serialize_value(a) for a in args]
        if kwargs:
            msg["kwargs"] = {k: serialize_value(v) for k, v in kwargs.items()}
        self._sock.write(encode_msg(msg))
        self._sock.flush()

        self._in_sync_call = True
        deadline = time.perf_counter() + timeout_ms / 1000.0
        try:
            while True:
                resp = self._pop_response(req_id)
                if resp is not None:
                    if not resp.get("ok", True):
                        logger.warning("RemoteServiceBridge RPC %s erro: %s", op, resp.get("error"))
                        return None
                    return deserialize_value(resp.get("result"))
                if any(ev.get("event") == "cmd.quit" for ev in self._pending_events):
                    return None
                if self._sock.state() != QLocalSocket.LocalSocketState.ConnectedState:
                    return None
                rem_ms = int((deadline - time.perf_counter()) * 1000.0)
                if rem_ms <= 0:
                    logger.warning("RemoteServiceBridge timeout em %s", op)
                    return None
                if self._sock.waitForReadyRead(min(20, rem_ms)):
                    self._rx_buf.extend(bytes(self._sock.readAll()))
                else:
                    # Permite que testes in-process (servidor na mesma thread) processem o socket sem deadlock
                    QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents, 10)
                    if self._sock.bytesAvailable() > 0:
                        self._rx_buf.extend(bytes(self._sock.readAll()))
        finally:
            self._in_sync_call = False
            if self._pending_events:
                QTimer.singleShot(0, self._drain_pending_events)

    def _pop_response(self, req_id: int) -> Optional[dict[str, Any]]:
        while True:
            nl = self._rx_buf.find(b"\n")
            if nl < 0:
                return None
            line = bytes(self._rx_buf[:nl])
            del self._rx_buf[: nl + 1]
            msg = decode_msg(line)
            if msg is None:
                continue
            if msg.get("id") == req_id:
                return msg
            if "event" in msg:
                self._pending_events.append(msg)

    def _on_ready_read(self):
        if self._in_sync_call:
            return
        self._rx_buf.extend(bytes(self._sock.readAll()))
        while True:
            nl = self._rx_buf.find(b"\n")
            if nl < 0:
                break
            line = bytes(self._rx_buf[:nl])
            del self._rx_buf[: nl + 1]
            msg = decode_msg(line)
            if msg is not None and "event" in msg:
                self._handle_event(msg)

    def _drain_pending_events(self):
        while self._pending_events:
            ev = self._pending_events.pop(0)
            self._handle_event(ev)

    def _handle_event(self, msg: dict[str, Any]):
        ev = str(msg.get("event", ""))
        args = [deserialize_value(a) for a in (msg.get("args") or ())]
        if ev == "config.patch" and args:
            self._applying_remote_cfg = True
            try:
                apply_config_patch(config_manager._data, args[0])
            finally:
                self._last_cfg = copy.deepcopy(config_manager._data)
                self._applying_remote_cfg = False
            return
        if ev.startswith("cmd."):
            cmd = ev[4:]
            payload = args[0] if args and isinstance(args[0], dict) else {}
            self.command_received.emit(cmd, payload)
            return

        parts = ev.split(".")
        if len(parts) == 2 and parts[0] == "bridge":
            sig_name = parts[1]
            if sig_name == "status_changed" and len(args) >= 2:
                self._states[str(args[0])] = bool(args[1])
            elif sig_name.endswith("_skin_changed") and args:
                # "bridge.weather_skin_changed" chega ANTES de "ctrl.weather.skin_changed" (a ponte liga o sinal do
                # controller primeiro): quem ouve o da ponte e lê `active_skin_name` veria a skin antiga.
                ctrl = self._controllers.get(sig_name[: -len("_skin_changed")])
                if ctrl is not None:
                    ctrl._state["active_skin_name"] = str(args[0])
            sig = getattr(self, sig_name, None)
            if sig is not None:
                sig.emit(*args)
            return

        if len(parts) == 3 and parts[0] == "ctrl":
            ctrl = self._controllers.get(parts[1])
            if ctrl is None:
                return
            sname = parts[2]
            if sname == "skin_changed" and args:
                ctrl._state["active_skin_name"] = str(args[0])
            elif sname == "status_changed" and args:
                ctrl._state["is_shown"] = bool(args[0])
            elif sname == "desktop_mode_changed" and args:
                ctrl._state["is_desktop_mode"] = bool(args[0])
                ctrl.skin._desktop = bool(args[0])
            elif sname == "scale_changed" and args:
                if args[0] is None:
                    ctrl._state["is_scale_auto"] = True
                else:
                    ctrl._state["is_scale_auto"] = False
                    ctrl._state["scale"] = float(args[0])
                    ctrl.skin._scale = float(args[0])
            elif sname == "scale_applied" and args:
                val = float(args[0])
                ctrl._state["scale"] = val
                ctrl.skin._scale = val
            elif sname == "options_changed" and args:
                ctrl._state["options"] = args[0]
            elif sname == "phone_enabled_changed" and args:
                ctrl._state["is_phone_battery_enabled"] = bool(args[0])
            elif sname == "units_changed" and args:
                ctrl._state["units"] = str(args[0])
            elif sname == "forecast_mode_changed" and args:
                ctrl._state["forecast_mode"] = str(args[0])
            elif sname == "midnight_theme_changed" and args:
                ctrl._state["active_midnight_theme"] = str(args[0])
            elif sname == "view_mode_changed" and args:
                ctrl._state["view_mode"] = str(args[0])
            elif sname == "files_changed":
                files = config_manager.get_file_tray("files", [])
                ctrl._state["file_count"] = len(files) if isinstance(files, list) else 0
            sig = getattr(ctrl, sname, None)
            if sig is not None:
                sig.emit(*args)
            return

        if len(parts) == 3 and parts[0] == "skin":
            ctrl = self._controllers.get(parts[1])
            if ctrl is not None and parts[2] == "scale_applied" and args:
                val = float(args[0])
                ctrl.skin._scale = val
                ctrl._state["scale"] = val
                ctrl.skin.scale_applied.emit(val)
            return

        if len(parts) == 3 and parts[0] == "svc":
            svc_name, sname = parts[1], parts[2]
            if svc_name == "weather":
                wsvc = self.weather_controller.service
                if sname == "search_results" and len(args) >= 2:
                    wsvc.search_results.emit(str(args[0]), args[1])
                elif sname == "reports_ready" and args:
                    wsvc._update_meta(args[0])
                    wsvc.reports_ready.emit({})
                elif sname == "cities_changed" and args:
                    wsvc._update_meta(args[0])
                    wsvc.cities_changed.emit()
            elif svc_name == "storage" and sname == "folders_changed":
                ssvc = self.storage_controller.service
                if args:
                    ssvc._folders = args[0]
                ssvc.folders_changed.emit()
            elif svc_name == "phone" and sname == "peers_changed":
                psvc = self.battery_controller.phone_service
                peers = args[0] if args else []
                psvc._peers = peers
                psvc.peers_changed.emit(peers)

    # --- Métodos explícitos de HubServiceBridge ---

    def is_music_widget_enabled(self) -> bool:
        return bool(self._states.get("music_vinyl", True))

    def is_keylock_enabled(self) -> bool:
        return bool(self._states.get("keys_osd", True))

    def is_volume_mixer_enabled(self) -> bool:
        return bool(self._states.get("vol_mixer", True))

    def is_timer_enabled(self) -> bool:
        return bool(self._states.get("timer", False))

    def is_weather_enabled(self) -> bool:
        return bool(self._states.get("weather", False))

    def is_performance_enabled(self) -> bool:
        return bool(self._states.get("performance", False))

    def is_storage_enabled(self) -> bool:
        return bool(self._states.get("storage", False))

    def is_battery_enabled(self) -> bool:
        return bool(self._states.get("battery", False))

    def is_file_tray_enabled(self) -> bool:
        return bool(self._states.get("file_tray", False))

    def get_keylock_edge_offset(self) -> int:
        return int(self._keylock_edge_offset)

    def set_keylock_edge_offset(self, px: int):
        self._keylock_edge_offset = int(px)
        self.call("bridge.set_keylock_edge_offset", int(px))

    def theme_appliers(self) -> dict:
        return {
            kind: (lambda k=kind: self.call("bridge.apply_theme_kind", k))
            for kind in ("keylock", "mixer", "music", "timer", "weather", "performance")
        }

    def on_theme_changed(self, _resolved_theme=None):
        self.flush_config()
        self.notify("bridge.sync_hub_theme")

    def on_windows_mode_changed(self):
        self.flush_config()
        self.notify("bridge.on_windows_mode_changed")

    def retranslate_tray(self):
        self.flush_config()
        self.notify("daemon.tray_retranslate")

    def show_tray_message(self, title: str, message: str, duration_ms: int = 6000):
        self.notify("daemon.tray_message", title, message, int(duration_ms))

    def notify_hub_hidden(self, hidden: bool):
        self.notify("daemon.hub_hidden", bool(hidden))

    def quit_daemon(self):
        self.flush_config()
        self.call("daemon.quit")

    def __getattr__(self, item: str):
        if item.startswith("_"):
            raise AttributeError(item)
        op = f"bridge.{item}"
        if op in _ASYNC_OPS:
            return lambda *a, **kw: self.notify(op, *a, **kw)
        return lambda *a, **kw: self.call(op, *a, **kw)
