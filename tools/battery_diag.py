"""
Diagnóstico passivo de telemetria de bateria no Windows (HID + Bluetooth PnP + CompX conhecido).

Captura o material bruto do sistema sem abrir ou escrever em dispositivos desconhecidos:
- Interfaces HID presentes + descritores `HidP_GetValueCaps` (destacando usos padrão de bateria `0x06/0x20`, `0x84`/`0x85`).
- Todos os nós `BTHENUM` e `BTHLE` com TODAS as propriedades `DEVPROPKEY` via `CM_Get_DevNode_Property_Keys`
  (incluindo `IsConnected` do nó de serviço, `Bluetooth_Battery`, timestamps `FILETIME`, `ContainerId`, etc.).
- Opcionalmente (`--probe-known`), envia somente pedidos de leitura conhecidos (`0x04` bateria e `0x03` online) para
  famílias já catalogadas em `mouse_1k.FAMILIES` — nunca escreve em VID/PID desconhecidos.

Uso:
  python tools/battery_diag.py
  python tools/battery_diag.py --probe-known --label ajazz_wired_on --out capture.json
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import json
import sys
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.services.battery import bluetooth, hid_win, mouse_1k  # noqa: E402

# Nomes legíveis para DEVPROPKEYs comuns do Windows PnP / Bluetooth
KNOWN_DEVPROPKEYS: dict[tuple[str, int], str] = {
    ("{104EA319-6EE2-4701-BD47-8DDBF425BBE5}", 2): "DEVPKEY_Bluetooth_Battery",
    ("{104EA319-6EE2-4701-BD47-8DDBF425BBE5}", 3): "DEVPKEY_Bluetooth_BatteryCharging",
    ("{104EA319-6EE2-4701-BD47-8DDBF425BBE5}", 7): "DEVPKEY_Bluetooth_BatteryLastUpdated",
    ("{83DA6326-97A6-4088-9453-A1923F573B29}", 15): "DEVPKEY_Device_IsConnected",
    ("{83DA6326-97A6-4088-9453-A1923F573B29}", 10): "DEVPKEY_Device_InstallDate",
    ("{83DA6326-97A6-4088-9453-A1923F573B29}", 102): "DEVPKEY_Device_LastArrivalDate",
    ("{83DA6326-97A6-4088-9453-A1923F573B29}", 103): "DEVPKEY_Device_LastRemovalDate",
    ("{A45C254E-DF1C-4EFD-8020-67D146A850E0}", 14): "DEVPKEY_Device_FriendlyName",
    ("{A45C254E-DF1C-4EFD-8020-67D146A850E0}", 4): "DEVPKEY_Device_DeviceDesc",
    ("{A45C254E-DF1C-4EFD-8020-67D146A850E0}", 24): "DEVPKEY_Device_EnumeratorName",
    ("{78C34FC8-104A-4ACA-9EA4-524D52996E57}", 90): "DEVPKEY_Aep_Category",
    ("{2BD67D8B-8BEB-48D5-87E0-6CDA3428040A}", 1): "DEVPKEY_Bluetooth_DeviceAddress",
    ("{2BD67D8B-8BEB-48D5-87E0-6CDA3428040A}", 2): "DEVPKEY_Bluetooth_ServiceGUID",
    ("{2BD67D8B-8BEB-48D5-87E0-6CDA3428040A}", 5): "DEVPKEY_Bluetooth_DeviceFlags",
    ("{2BD67D8B-8BEB-48D5-87E0-6CDA3428040A}", 10): "DEVPKEY_Bluetooth_ClassOfDevice",
    ("{2BD67D8B-8BEB-48D5-87E0-6CDA3428040A}", 11): "DEVPKEY_Bluetooth_LastConnectedTime",
    ("{8C7ED206-3F8A-4827-B3AB-AE9E1FAEFC6C}", 2): "DEVPKEY_Device_ContainerId",
    ("{540B947E-8B40-45BC-A8A2-6A0B894CBDA2}", 5): "DEVPKEY_Device_IsPresent",
    ("{4340A6C5-93FA-4706-972C-7B648008A5A7}", 2): "DEVPKEY_Device_DevNodeStatus",
    ("{4340A6C5-93FA-4706-972C-7B648008A5A7}", 3): "DEVPKEY_Device_ProblemCode",
}

DEVPROP_TYPE_SBYTE = 0x02
DEVPROP_TYPE_BYTE = 0x03
DEVPROP_TYPE_UINT16 = 0x05
DEVPROP_TYPE_INT32 = 0x06
DEVPROP_TYPE_UINT32 = 0x07
DEVPROP_TYPE_UINT64 = 0x09
DEVPROP_TYPE_GUID = 0x0D
DEVPROP_TYPE_FILETIME = 0x10
DEVPROP_TYPE_BOOLEAN = 0x11
DEVPROP_TYPE_STRING = 0x12
DEVPROP_TYPE_BINARY = 0x1003
DEVPROP_TYPE_STRING_LIST = 0x2012

_WIN_EPOCH = dt.datetime(1601, 1, 1, tzinfo=dt.timezone.utc)


def _format_guid(g: bluetooth._GUID) -> str:
    d4 = bytes(g.Data4)
    return (f"{{{g.Data1:08X}-{g.Data2:04X}-{g.Data3:04X}-"
            f"{d4[:2].hex().upper()}-{d4[2:].hex().upper()}}}")


def _decode_prop(ptype: int, raw: bytes):
    if ptype == DEVPROP_TYPE_BYTE and len(raw) >= 1:
        return raw[0]
    if ptype == DEVPROP_TYPE_SBYTE and len(raw) >= 1:
        return int.from_bytes(raw[:1], "little", signed=True)
    if ptype == DEVPROP_TYPE_BOOLEAN and len(raw) >= 1:
        return raw[0] != 0
    if ptype == DEVPROP_TYPE_UINT16 and len(raw) >= 2:
        return int.from_bytes(raw[:2], "little")
    if ptype == DEVPROP_TYPE_INT32 and len(raw) >= 4:
        return int.from_bytes(raw[:4], "little", signed=True)
    if ptype == DEVPROP_TYPE_UINT32 and len(raw) >= 4:
        return int.from_bytes(raw[:4], "little")
    if ptype == DEVPROP_TYPE_UINT64 and len(raw) >= 8:
        return int.from_bytes(raw[:8], "little")
    if ptype == DEVPROP_TYPE_FILETIME and len(raw) >= 8:
        ticks = int.from_bytes(raw[:8], "little")
        if ticks == 0:
            return None
        try:
            return (_WIN_EPOCH + dt.timedelta(microseconds=ticks / 10)).isoformat()
        except OverflowError:
            return ticks
    if ptype == DEVPROP_TYPE_GUID and len(raw) >= 16:
        d1 = int.from_bytes(raw[0:4], "little")
        d2 = int.from_bytes(raw[4:6], "little")
        d3 = int.from_bytes(raw[6:8], "little")
        return f"{{{d1:08X}-{d2:04X}-{d3:04X}-{raw[8:10].hex().upper()}-{raw[10:16].hex().upper()}}}"
    if ptype in (DEVPROP_TYPE_STRING, DEVPROP_TYPE_STRING_LIST):
        text = raw.decode("utf-16-le", errors="ignore")
        return [s for s in text.split("\0") if s] if ptype == DEVPROP_TYPE_STRING_LIST else text.rstrip("\0")
    if ptype == DEVPROP_TYPE_BINARY:
        return raw.hex(" ")
    return {"type": f"0x{ptype:X}", "hex": raw.hex(" ")}


def dump_bluetooth_nodes() -> list[dict]:
    cfg = bluetooth._load()
    if not cfg:
        return []
    cfg.CM_Get_DevNode_Property_Keys.argtypes = [
        wintypes.DWORD, ctypes.POINTER(bluetooth._DEVPROPKEY), ctypes.POINTER(wintypes.ULONG), wintypes.ULONG
    ]
    cfg.CM_Get_DevNode_Property_Keys.restype = wintypes.ULONG

    out: list[dict] = []
    for enumerator in ("BTHENUM", "BTHLE"):
        for iid in bluetooth._ids(cfg, enumerator):
            devinst = wintypes.DWORD(0)
            if cfg.CM_Locate_DevNodeW(ctypes.byref(devinst), iid, 0) != bluetooth.CR_SUCCESS:
                continue
            inst = devinst.value
            count = wintypes.ULONG(0)
            cr = cfg.CM_Get_DevNode_Property_Keys(inst, None, ctypes.byref(count), 0)
            if cr != bluetooth.CR_BUFFER_SMALL or count.value == 0:
                continue
            keys_arr = (bluetooth._DEVPROPKEY * count.value)()
            if cfg.CM_Get_DevNode_Property_Keys(inst, keys_arr, ctypes.byref(count), 0) != bluetooth.CR_SUCCESS:
                continue
            props: dict[str, object] = {}
            for i in range(count.value):
                k = keys_arr[i]
                guid_s = _format_guid(k.fmtid)
                pid = int(k.pid)
                ptype = wintypes.ULONG(0)
                size = wintypes.ULONG(0)
                if cfg.CM_Get_DevNode_PropertyW(inst, ctypes.byref(k), ctypes.byref(ptype), None,
                                                ctypes.byref(size), 0) != bluetooth.CR_BUFFER_SMALL or size.value == 0:
                    continue
                buf = (ctypes.c_ubyte * size.value)()
                if cfg.CM_Get_DevNode_PropertyW(inst, ctypes.byref(k), ctypes.byref(ptype), buf,
                                                ctypes.byref(size), 0) != bluetooth.CR_SUCCESS:
                    continue
                label = KNOWN_DEVPROPKEYS.get((guid_s, pid), f"{guid_s},{pid}")
                props[label] = _decode_prop(int(ptype.value), bytes(buf))
            out.append({
                "enumerator": enumerator,
                "instance_id": iid,
                "address": bluetooth.address_of(iid),
                "is_device_node": bluetooth.is_device_node(iid),
                "service": bluetooth.service_of(iid),
                "properties": props,
            })
    return out


def dump_hid_interfaces() -> list[dict]:
    out: list[dict] = []
    for info in hid_win.enumerate_hid():
        caps = hid_win.value_caps(info)
        battery_caps = [c for c in caps if c.has_usage(0x06, 0x20) or c.usage_page in (0x84, 0x85)]
        out.append({
            "vid": f"{info.vid:04X}",
            "pid": f"{info.pid:04X}",
            "usage_page": f"{info.usage_page:04X}",
            "usage": f"{info.usage:04X}",
            "input_len": info.input_len,
            "output_len": info.output_len,
            "feature_len": info.feature_len,
            "product": info.product,
            "serial": info.serial,
            "is_bluetooth": info.is_bluetooth,
            "path": info.path,
            "battery_value_caps": [
                {
                    "report_type": "input" if c.report_type == hid_win.HIDP_INPUT else "feature",
                    "report_id": c.report_id,
                    "usage_page": f"0x{c.usage_page:04X}",
                    "usage_min": f"0x{c.usage_min:04X}",
                    "usage_max": f"0x{c.usage_max:04X}",
                    "logical_min": c.logical_min,
                    "logical_max": c.logical_max,
                    "bit_size": c.bit_size,
                    "report_count": c.report_count,
                }
                for c in battery_caps
            ],
            "value_caps_count": len(caps),
        })
    return out


def _send_raw_1k(fam: mouse_1k.Family, request: hid_win.HidInfo, reply: hid_win.HidInfo, command: int) -> dict:
    pkt = mouse_1k.build_request(command=command)
    raw = None
    sent = False
    error = ""
    try:
        if fam.same_collection:
            with hid_win.HidHandle(request, write=True) as handle:
                mouse_1k._drain(handle)
                sent = handle.set_feature(pkt) if fam.send == mouse_1k.SEND_FEATURE else handle.write(pkt)
                if sent:
                    raw = handle.read(mouse_1k.READ_WINDOW_MS)
        else:
            with hid_win.HidHandle(reply) as listener, hid_win.HidHandle(request, write=True) as sender:
                mouse_1k._drain(listener)
                sent = sender.set_feature(pkt) if fam.send == mouse_1k.SEND_FEATURE else sender.write(pkt)
                if sent:
                    raw = listener.read(mouse_1k.READ_WINDOW_MS)
    except OSError as exc:
        error = str(exc)
    return {
        "command": f"0x{command:02X}",
        "request_hex": pkt.hex(" "),
        "sent": sent,
        "reply_hex": raw.hex(" ") if raw else None,
        "error": error,
    }


def probe_known_1k(commands: tuple[int, ...] = (0x03, 0x04)) -> list[dict]:
    hids = hid_win.enumerate_hid(mouse_1k.vendor_ids())
    out: list[dict] = []
    for fam in mouse_1k.FAMILIES:
        for req, rep in mouse_1k._endpoints(fam, hids):
            out.append({
                "family": fam.source,
                "vid": f"{req.vid:04X}",
                "pid": f"{req.pid:04X}",
                "wired": req.pid in fam.wired_pids,
                "product": req.product,
                "serial": req.serial,
                "card_key": mouse_1k._card_key(fam, req),
                "probes": [_send_raw_1k(fam, req, rep, cmd) for cmd in commands],
            })
    return out


def collect(label: str = "", probe_known: bool = False) -> dict:
    payload = {
        "captured_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "label": label,
        "bluetooth_nodes": dump_bluetooth_nodes(),
        "hid_interfaces": dump_hid_interfaces(),
    }
    if probe_known:
        payload["known_1k_probes"] = probe_known_1k((0x03, 0x04))
    return payload


def _print_summary(data: dict) -> None:
    print(f"=== Aimedget Battery Diag ({data['label'] or 'unlabeled'}) @ {data['captured_at_utc']} ===")
    print(f"\n[HID interfaces: {len(data['hid_interfaces'])}]")
    for h in data["hid_interfaces"]:
        b = h["battery_value_caps"]
        if b or h["usage_page"].startswith("FF"):
            tag = f" [STD_BATTERY:{len(b)}]" if b else ""
            print(f"  {h['vid']}:{h['pid']} UP={h['usage_page']} U={h['usage']} "
                  f"in={h['input_len']} out={h['output_len']} feat={h['feature_len']} "
                  f"prod={h['product']!r} ser={h['serial']!r}{tag}")
            for cap in b:
                print(f"    -> {cap}")

    print(f"\n[Bluetooth nodes: {len(data['bluetooth_nodes'])}]")
    for n in data["bluetooth_nodes"]:
        p = n["properties"]
        batt = p.get("DEVPKEY_Bluetooth_Battery")
        conn = p.get("DEVPKEY_Device_IsConnected")
        name = p.get("DEVPKEY_Device_FriendlyName") or p.get("DEVPKEY_Device_DeviceDesc") or ""
        last_conn = p.get("DEVPKEY_Bluetooth_LastConnectedTime")
        last_arr = p.get("DEVPKEY_Device_LastArrivalDate")
        if batt is not None or n["is_device_node"]:
            print(f"  {n['instance_id']}")
            print(f"    name={name!r} connected={conn} battery={batt} last_conn={last_conn} last_arrival={last_arr}")

    if "known_1k_probes" in data:
        print(f"\n[Known 1K probes: {len(data['known_1k_probes'])}]")
        for item in data["known_1k_probes"]:
            print(f"  {item['family']} {item['vid']}:{item['pid']} wired={item['wired']} key={item['card_key']}")
            for pr in item["probes"]:
                print(f"    cmd {pr['command']} ({pr['request_hex']}) -> {pr['reply_hex'] or pr['error'] or 'TIMEOUT'}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Aimedget read-only battery hardware diagnostic dumper")
    parser.add_argument("--label", default="", help="State label (e.g. ajazz_wired_on, phone_bt_idle)")
    parser.add_argument("--probe-known", action="store_true",
                        help="Also send safe read-only 0x03/0x04 queries to known mouse_1k VID/PIDs")
    parser.add_argument("--json", action="store_true", help="Print full JSON to stdout")
    parser.add_argument("--out", type=Path, default=None, help="Write full JSON capture to file")
    args = parser.parse_args()

    data = collect(label=args.label, probe_known=args.probe_known)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Wrote capture to {args.out}")
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        _print_summary(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
