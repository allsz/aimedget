"""
Protocolo JSON-line sobre QLocalSocket entre Processo 1 (Daemon de Widgets) e Processo 2 (Hub UI).

Mensagens (uma linha UTF-8 terminada em '\\n' por quadro):
- Request RPC (Hub -> Daemon):   {"id": 1, "op": "ctrl.weather.set_units", "args": ["f"], "kwargs": {}}
- Fire-and-forget (Hub -> Daemon): {"op": "ctrl.music.apply_scale_live", "args": [0.85]}
- Response (Daemon -> Hub):      {"id": 1, "ok": true, "result": ...}  ou  {"id": 1, "ok": false, "error": "..."}
- Event/Command (Daemon -> Hub): {"event": "bridge.status_changed", "args": ["music_vinyl", true]}
"""

from __future__ import annotations

import dataclasses
import json
import os
from typing import Any


def default_pipe_name(pid: int | None = None) -> str:
    """Nome único do named pipe local para esta instância do daemon."""
    tag = "release" if getattr(__import__("sys"), "frozen", False) else "dev"
    return f"aimedget-hub-ipc-{tag}-{pid if pid is not None else os.getpid()}"


def city_key(c: Any) -> str:
    """Chave estável para uma entrada de `WeatherService.cities()` (dict, str ou Place)."""
    if isinstance(c, str):
        return c
    if isinstance(c, dict):
        return json.dumps(c, sort_keys=True, ensure_ascii=False)
    return f"{getattr(c, 'lat', 0.0):.4f},{getattr(c, 'lon', 0.0):.4f}"


def encode_msg(msg: dict[str, Any]) -> bytes:
    return (json.dumps(msg, separators=(",", ":"), ensure_ascii=False, default=_json_default) + "\n").encode("utf-8")


def decode_msg(line: bytes) -> dict[str, Any] | None:
    if not line:
        return None
    try:
        obj = json.loads(line.decode("utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _json_default(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        d = dataclasses.asdict(obj)
        d["__type__"] = type(obj).__name__
        return d
    raise TypeError(f"Tipo não serializável no IPC do Hub: {type(obj).__name__}")


def serialize_value(val: Any) -> Any:
    """Converte modelos conhecidos (Place, Options, PhonePeer) em dicts JSON puros com tag `__type__`."""
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if dataclasses.is_dataclass(val) and not isinstance(val, type):
        d = dataclasses.asdict(val)
        d["__type__"] = type(val).__name__
        return d
    if type(val).__name__ == "QPoint":
        return {"__type__": "QPoint", "x": int(val.x()), "y": int(val.y())}
    if isinstance(val, list):
        return [serialize_value(v) for v in val]
    if isinstance(val, tuple):
        return [serialize_value(v) for v in val]
    if isinstance(val, dict):
        return {str(k): serialize_value(v) for k, v in val.items()}
    return val


def deserialize_value(val: Any) -> Any:
    """Reconstrói dataclasses conhecidas (Place, Options, PhonePeer) a partir de dicts com `__type__`."""
    if isinstance(val, list):
        return [deserialize_value(v) for v in val]
    if isinstance(val, dict):
        tag = val.get("__type__")
        if tag == "Place":
            from app.services.weather_service import Place
            return Place(
                name=str(val.get("name", "")),
                lat=float(val.get("lat", 0.0)),
                lon=float(val.get("lon", 0.0)),
                detail=str(val.get("detail", "")),
            )
        if tag == "Options":
            from app.widgets.battery.card_state import Options
            fields = {f.name for f in dataclasses.fields(Options)}
            return Options(**{k: v for k, v in val.items() if k in fields})
        if tag == "PhonePeer":
            from app.services.battery.kdeconnect import PhonePeer
            fields = {f.name for f in dataclasses.fields(PhonePeer)}
            return PhonePeer(**{k: v for k, v in val.items() if k in fields})
        if tag == "QPoint":
            from PySide6.QtCore import QPoint
            return QPoint(int(val.get("x", 0)), int(val.get("y", 0)))
        return {k: deserialize_value(v) for k, v in val.items()}
    return val


def diff_config(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Calcula um patch mínimo (até 2 níveis: seção -> chave) entre dois snapshots de `config_manager._data`."""
    patch: dict[str, Any] = {}
    all_keys = set(old.keys()) | set(new.keys())
    for k in all_keys:
        if k not in new:
            patch[k] = {"__deleted__": True}
        elif k not in old:
            patch[k] = new[k]
        elif old[k] != new[k]:
            ov, nv = old[k], new[k]
            if isinstance(ov, dict) and isinstance(nv, dict):
                sub: dict[str, Any] = {}
                for sk in set(ov.keys()) | set(nv.keys()):
                    if sk not in nv:
                        sub[sk] = {"__deleted__": True}
                    elif sk not in ov or ov[sk] != nv[sk]:
                        sub[sk] = nv[sk]
                if sub:
                    patch[k] = {"__merge__": sub}
            else:
                patch[k] = nv
    return patch


def apply_config_patch(target: dict[str, Any], patch: dict[str, Any]) -> bool:
    """Aplica o patch produzido por `diff_config` em `target`. Retorna True se houve mudança."""
    changed = False
    for k, v in patch.items():
        if isinstance(v, dict) and v.get("__deleted__"):
            if k in target:
                del target[k]
                changed = True
        elif isinstance(v, dict) and "__merge__" in v:
            cur = target.get(k)
            if not isinstance(cur, dict):
                cur = {}
                target[k] = cur
                changed = True
            for sk, sv in v["__merge__"].items():
                if isinstance(sv, dict) and sv.get("__deleted__"):
                    if sk in cur:
                        del cur[sk]
                        changed = True
                elif cur.get(sk) != sv:
                    cur[sk] = sv
                    changed = True
        else:
            if target.get(k) != v:
                target[k] = v
                changed = True
    return changed
