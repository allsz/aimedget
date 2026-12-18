"""
HubIpcServer (Processo 1 — Daemon de Widgets).

Expõe `HubServiceBridge`, seus 6 controllers, os 3 sub-serviços (weather, storage, phone) e a escrita única
do `config_manager` via `QLocalServer` (JSON-line). Mantém o Processo 2 (Hub UI) sincronizado em tempo real
empurrando eventos dos sinais Qt e comandos de abertura/navegação.
"""

from __future__ import annotations

import copy
import logging
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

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

_CTRL_ATTRS = {
    "music": "music_controller",
    "timer": "timer_controller",
    "weather": "weather_controller",
    "performance": "performance_controller",
    "storage": "storage_controller",
    "battery": "battery_controller",
    "file_tray": "file_tray_controller",
}


class HubIpcServer(QObject):
    """Servidor IPC no Processo 1 (Widgets + Tray + Serviços)."""

    client_connected = Signal()
    client_disconnected = Signal()
    quit_requested = Signal()
    tray_theme_requested = Signal(object)       # HubTheme
    tray_retranslate_requested = Signal()
    tray_message_requested = Signal(str, str, int)   # title, msg, duration_ms
    hub_hidden_changed = Signal(bool)           # True quando o Hub foi ocultado (keep_in_tray)

    def __init__(self, bridge, pipe_name: str, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._bridge = bridge
        self._pipe_name = pipe_name
        self._server = QLocalServer(self)
        self._client: Optional[QLocalSocket] = None
        self._client_pid: int = 0
        self._rx_buf = bytearray()
        self._hooked_skins: set[int] = set()
        self._applying_remote_cfg = False
        self._last_cfg: dict[str, Any] = copy.deepcopy(config_manager._data)
        self._orig_cfg_save: Optional[Callable] = None
        self._signals_wired = False

    def start(self) -> bool:
        QLocalServer.removeServer(self._pipe_name)
        if not self._server.listen(self._pipe_name):
            logger.error("HubIpcServer: falha ao ouvir em %s: %s", self._pipe_name, self._server.errorString())
            return False
        self._server.newConnection.connect(self._on_new_connection)
        if not self._signals_wired:
            self._wire_signals()
            self._hook_config_save()
            self._signals_wired = True
        logger.info("HubIpcServer: ouvindo em %s", self._pipe_name)
        return True

    @property
    def pipe_name(self) -> str:
        return self._pipe_name

    @property
    def client_pid(self) -> int:
        return self._client_pid

    def is_connected(self) -> bool:
        return self._client is not None and self._client.state() == QLocalSocket.LocalSocketState.ConnectedState

    def close(self):
        self._unhook_config_save()
        if self._client is not None:
            try:
                self._client.disconnectFromServer()
                self._client.close()
            except Exception:
                pass
            self._client = None
        if self._server.isListening():
            self._server.close()
        QLocalServer.removeServer(self._pipe_name)

    # --- Comandos Daemon -> Hub ---

    def send_command(self, cmd: str, **payload: Any) -> bool:
        return self._send({"event": f"cmd.{cmd}", "args": [payload]})

    def flush_client(self, timeout_ms: int = 200):
        sock = self._client
        if sock is not None and sock.state() == QLocalSocket.LocalSocketState.ConnectedState:
            try:
                sock.flush()
                if sock.bytesToWrite() > 0:
                    sock.waitForBytesWritten(timeout_ms)
            except Exception:
                pass

    def _send(self, msg: dict[str, Any]) -> bool:
        sock = self._client
        if sock is None or sock.state() != QLocalSocket.LocalSocketState.ConnectedState:
            return False
        try:
            sock.write(encode_msg(msg))
            sock.flush()
            return True
        except Exception as e:
            logger.debug("HubIpcServer._send falhou: %s", e)
            return False

    def _push_event(self, event_name: str, *args: Any):
        if not self.is_connected():
            return
        self._send({"event": event_name, "args": [serialize_value(a) for a in args]})

    # --- Conexão ---

    def _on_new_connection(self):
        sock = self._server.nextPendingConnection()
        if sock is None:
            return
        if self._client is not None:
            try:
                self._client.readyRead.disconnect()
                self._client.disconnected.disconnect()
                self._client.close()
            except Exception:
                pass
        self._client = sock
        self._rx_buf.clear()
        sock.readyRead.connect(self._on_ready_read)
        sock.disconnected.connect(self._on_client_disconnected)
        self.client_connected.emit()

    def _on_client_disconnected(self):
        sock = self._client
        self._client = None
        self._client_pid = 0
        if sock is not None:
            sock.deleteLater()
        self.client_disconnected.emit()

    def _on_ready_read(self):
        sock = self._client
        if sock is None:
            return
        self._rx_buf.extend(bytes(sock.readAll()))
        while True:
            nl = self._rx_buf.find(b"\n")
            if nl < 0:
                break
            line = bytes(self._rx_buf[:nl])
            del self._rx_buf[: nl + 1]
            msg = decode_msg(line)
            if msg is not None:
                self._handle_message(msg)

    # --- Dispatch RPC ---

    def _handle_message(self, msg: dict[str, Any]):
        req_id = msg.get("id")
        op = msg.get("op", "")
        args = [deserialize_value(a) for a in (msg.get("args") or ())]
        kwargs = {k: deserialize_value(v) for k, v in (msg.get("kwargs") or {}).items()}
        try:
            res = self._dispatch(op, args, kwargs)
            if req_id is not None:
                self._send({"id": req_id, "ok": True, "result": serialize_value(res)})
        except Exception as e:
            logger.exception("HubIpcServer erro em op=%s: %s", op, e)
            if req_id is not None:
                self._send({"id": req_id, "ok": False, "error": str(e)})

    def _ctrl(self, name: str):
        return getattr(self._bridge, _CTRL_ATTRS[name])

    def _dispatch(self, op: str, args: list, kwargs: dict) -> Any:
        if op == "snapshot":
            if args and isinstance(args[0], int) and args[0] > 0:
                self._client_pid = int(args[0])
            return self._build_snapshot()
        if op == "config.patch":
            patch = args[0] if args else {}
            self._apply_remote_config_patch(patch)
            return True
        if op == "daemon.quit":
            self.quit_requested.emit()
            return True
        if op == "daemon.tray_retranslate":
            self.tray_retranslate_requested.emit()
            return True
        if op == "daemon.tray_message":
            self.tray_message_requested.emit(str(args[0]), str(args[1]), int(args[2]) if len(args) > 2 else 6000)
            return True
        if op == "daemon.hub_hidden":
            self.hub_hidden_changed.emit(bool(args[0]) if args else True)
            return True
        if op == "bridge.sync_hub_theme":
            from app.hub.theme import resolve_theme
            resolved = resolve_theme(config_manager.get_hub_theme("system"))
            self._bridge.on_theme_changed(resolved)
            self.tray_theme_requested.emit(resolved)
            return True
        if op == "bridge.apply_theme_kind":
            kind = str(args[0])
            applier = self._bridge.theme_appliers().get(kind)
            if applier is not None:
                applier()
            return True

        parts = op.split(".")
        if len(parts) == 2 and parts[0] == "bridge":
            fn = getattr(self._bridge, parts[1])
            return fn(*args, **kwargs)

        if len(parts) == 3 and parts[0] == "ctrl":
            ctrl = self._ctrl(parts[1])
            attr = getattr(ctrl, parts[2])
            res = attr(*args, **kwargs) if callable(attr) else attr
            if parts[2] == "available_skins" and isinstance(res, dict):
                return list(res.keys())
            return res

        if len(parts) == 3 and parts[0] == "skin":
            ctrl = self._ctrl(parts[1])
            skin = getattr(ctrl, "skin", None)
            if skin is None:
                return None
            attr = getattr(skin, parts[2])
            return attr(*args, **kwargs) if callable(attr) else attr

        if len(parts) == 3 and parts[0] == "svc":
            svc_name, method = parts[1], parts[2]
            if svc_name == "weather":
                svc = self._bridge.weather_controller.service
            elif svc_name == "storage":
                svc = self._bridge.storage_controller.service
            elif svc_name == "phone":
                svc = self._bridge.battery_controller.phone_service
            else:
                raise ValueError(f"Sub-serviço desconhecido: {svc_name}")
            attr = getattr(svc, method)
            return attr(*args, **kwargs) if callable(attr) else attr

        raise ValueError(f"Operação IPC desconhecida: {op}")

    # --- Snapshot inicial (1 único round-trip na subida do Hub) ---

    def _build_snapshot(self) -> dict[str, Any]:
        b = self._bridge
        def _val(obj, attr, default):
            if obj is None or not hasattr(obj, attr):
                return default
            v = getattr(obj, attr)
            return v() if callable(v) else v

        ctrls = {}
        for name in _CTRL_ATTRS:
            c = self._ctrl(name)
            skin = getattr(c, "skin", None)
            skin_scale = float(_val(skin, "scale", 1.0))
            skin_desktop = bool(_val(skin, "is_desktop_mode", False))
            info: dict[str, Any] = {
                "active_skin_name": getattr(c, "active_skin_name", ""),
                "is_shown": bool(_val(c, "is_shown", False)),
                "is_hiding": bool(_val(c, "is_hiding", False)),
                "is_desktop_mode": bool(_val(c, "is_desktop_mode", skin_desktop)),
                "is_scale_auto": bool(_val(c, "is_scale_auto", False)),
                "scale": float(_val(c, "scale", skin_scale)),
                "skin_scale": skin_scale,
                "skin_desktop": skin_desktop,
            }
            if hasattr(c, "available_skins"):
                avail = c.available_skins() if callable(c.available_skins) else c.available_skins
                if isinstance(avail, dict):
                    info["available_skins"] = list(avail.keys())
                elif isinstance(avail, (list, tuple, set)):
                    info["available_skins"] = list(avail)
            for extra in ("active_midnight_theme", "units", "forecast_mode", "minimal_color", "minimal_layout", "options", "view_mode", "file_count"):
                if hasattr(c, extra):
                    val = getattr(c, extra)
                    info[extra] = serialize_value(val() if callable(val) else val)
            if hasattr(c, "is_phone_battery_enabled"):
                info["is_phone_battery_enabled"] = bool(c.is_phone_battery_enabled())
            ctrls[name] = info

        wsvc = b.weather_controller.service
        ssvc = b.storage_controller.service
        psvc = b.battery_controller.phone_service

        return {
            "config": copy.deepcopy(config_manager._data),
            "states": {
                "music_vinyl": b.is_music_widget_enabled(),
                "keys_osd": b.is_keylock_enabled(),
                "vol_mixer": b.is_volume_mixer_enabled(),
                "timer": b.is_timer_enabled(),
                "weather": b.is_weather_enabled(),
                "performance": b.is_performance_enabled(),
                "storage": b.is_storage_enabled(),
                "battery": b.is_battery_enabled(),
                "file_tray": b.is_file_tray_enabled(),
            },
            "keylock_edge_offset": b.get_keylock_edge_offset(),
            "controllers": ctrls,
            "weather_service": {
                "cities": serialize_value(wsvc.cities()),
                "can_add": bool(wsvc.can_add()),
                "has_auto": bool(wsvc.has_auto()),
                "auto_location_source": wsvc.auto_location_source(),
                "windows_location_consent": wsvc.windows_location_consent(),
                "windows_location_failed": bool(wsvc.windows_location_failed()),
                "forecast_model": wsvc.forecast_model(),
                "city_names": {city_key(c): wsvc.city_name(c) for c in wsvc.cities()},
            },
            "storage_service": {
                "folders": serialize_value(ssvc.folders()),
            },
            "phone_service": {
                "peers": serialize_value(psvc.peers()),
            },
        }

    # --- Sincronização de Config (Daemon é escritor único!) ---

    def _hook_config_save(self):
        self._orig_cfg_save = config_manager._save
        self._last_cfg = copy.deepcopy(config_manager._data)

        def wrapped_save():
            self._orig_cfg_save()
            if self._applying_remote_cfg:
                self._last_cfg = copy.deepcopy(config_manager._data)
                return
            patch = diff_config(self._last_cfg, config_manager._data)
            self._last_cfg = copy.deepcopy(config_manager._data)
            if patch and self.is_connected():
                self._push_event("config.patch", patch)

        config_manager._save = wrapped_save

    def _unhook_config_save(self):
        if self._orig_cfg_save is not None:
            config_manager._save = self._orig_cfg_save
            self._orig_cfg_save = None

    def _apply_remote_config_patch(self, patch: dict[str, Any]):
        if not patch:
            return
        self._applying_remote_cfg = True
        try:
            if apply_config_patch(config_manager._data, patch):
                (self._orig_cfg_save or config_manager._save)()
        finally:
            self._last_cfg = copy.deepcopy(config_manager._data)
            self._applying_remote_cfg = False

    # --- Encaminhamento de Sinais Qt -> Processo 2 ---

    def _wire_skin_signals(self, name: str, ctrl):
        skin = getattr(ctrl, "skin", None)
        if skin is None or id(skin) in self._hooked_skins:
            return
        sig = getattr(skin, "scale_applied", None)
        if sig is not None:
            self._hooked_skins.add(id(skin))
            sig.connect(lambda val, n=name: self._push_event(f"skin.{n}.scale_applied", float(val)))

    def _wire_signals(self):
        b = self._bridge
        for sig_name in (
            "status_changed",
            "music_skin_changed",
            "manage_music_skins_requested",
            "music_scale_changed",
            "active_skins_changed",
            "timer_skin_changed",
            "weather_skin_changed",
            "performance_skin_changed",
            "manage_weather_cities_requested",
            "configure_widget_requested",
            "osd_anchor_changed",
        ):
            sig = getattr(b, sig_name, None)
            if sig is not None:
                sig.connect(lambda *a, s=sig_name: self._push_event(f"bridge.{s}", *a))

        ctrl_signals = {
            "music": ("skin_changed", "scale_changed", "desktop_mode_changed", "manage_skins_requested", "configure_requested"),
            "timer": ("status_changed", "skin_changed", "scale_changed", "scale_applied",
                      "desktop_mode_changed", "remember_position_changed",
                      "always_expanded_changed", "smart_hover_changed", "configure_requested"),
            "weather": ("status_changed", "skin_changed", "scale_changed", "units_changed", "forecast_mode_changed",
                        "midnight_theme_changed", "desktop_mode_changed", "remember_position_changed",
                        "manage_cities_requested", "configure_requested"),
            "performance": ("status_changed", "skin_changed", "scale_changed", "fps_enabled_changed",
                            "desktop_mode_changed", "remember_position_changed", "configure_requested"),
            "storage": ("status_changed", "scale_changed", "always_expanded_changed",
                        "desktop_mode_changed", "remember_position_changed", "configure_requested"),
            "battery": ("status_changed", "options_changed", "ring_color_changed", "phone_enabled_changed",
                        "scale_changed", "desktop_mode_changed", "remember_position_changed", "configure_requested"),
            "file_tray": ("status_changed", "view_mode_changed", "files_changed",
                          "scale_changed", "desktop_mode_changed", "remember_position_changed", "configure_requested"),
        }
        for name, sigs in ctrl_signals.items():
            ctrl = self._ctrl(name)
            self._wire_skin_signals(name, ctrl)
            for sname in sigs:
                sig = getattr(ctrl, sname, None)
                if sig is not None:
                    if sname == "skin_changed":
                        sig.connect(lambda *a, n=name, c=ctrl: (
                            self._wire_skin_signals(n, c),
                            self._push_event(f"ctrl.{n}.skin_changed", *a),
                        ))
                    else:
                        sig.connect(lambda *a, n=name, sn=sname: self._push_event(f"ctrl.{n}.{sn}", *a))

        # Sub-serviços
        wsvc = b.weather_controller.service
        wsvc.search_results.connect(lambda q, res: self._push_event("svc.weather.search_results", q, res))
        wsvc.reports_ready.connect(lambda _r: self._push_weather_meta("svc.weather.reports_ready"))
        wsvc.cities_changed.connect(lambda: self._push_weather_meta("svc.weather.cities_changed"))

        ssvc = b.storage_controller.service
        ssvc.folders_changed.connect(lambda: self._push_event("svc.storage.folders_changed", ssvc.folders()))

        psvc = b.battery_controller.phone_service
        psvc.peers_changed.connect(lambda peers: self._push_event("svc.phone.peers_changed", peers))

    def _push_weather_meta(self, ev_name: str):
        if not self.is_connected():
            return
        wsvc = self._bridge.weather_controller.service
        cities = wsvc.cities()
        meta = {
            "cities": serialize_value(cities),
            "can_add": bool(wsvc.can_add()),
            "has_auto": bool(wsvc.has_auto()),
            "auto_location_source": wsvc.auto_location_source(),
            "windows_location_consent": wsvc.windows_location_consent(),
            "windows_location_failed": bool(wsvc.windows_location_failed()),
            "forecast_model": wsvc.forecast_model(),
            "city_names": {city_key(c): wsvc.city_name(c) for c in cities},
        }
        self._push_event(ev_name, meta)
