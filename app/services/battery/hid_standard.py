"""
Leitor passivo de bateria padrão USB/Bluetooth HID (`UsagePage 0x06 / Usage 0x20` — Battery Strength).

Cobre mouses, teclados, controles, canetas e headsets que seguem o padrão USB-IF HID Usage Tables sem depender de
tabelas por marca/PID e SEM enviar nenhum comando de escrita (`WriteFile` / `SetFeature`) para aparelhos desconhecidos:
- Descoberta 100% passiva via `HidP_GetValueCaps` (handle aberto com acesso 0).
- Leitura somente do que o próprio descritor HID declarou: `HidD_GetFeature` (para Feature reports) ou escuta passiva
  curta (`ReadFile`, sem escrita) para Input reports, extraindo o valor via `HidP_GetUsageValue`.
- Coleções de nobreak/UPS (`UsagePage 0x84`, Power Device) são ignoradas.
"""

from __future__ import annotations

from typing import Callable, Iterable, Optional

from app.services.battery import hid_win
from app.services.battery.models import (
    KIND_CONTROLLER,
    KIND_HEADSET,
    KIND_KEYBOARD,
    KIND_MOUSE,
    KIND_OTHER,
    BatteryDevice,
)

SOURCE = "hid_std"

PAGE_GENERIC_DESKTOP = 0x01
PAGE_GENERIC_DEVICE = 0x06
PAGE_TELEPHONY = 0x0B
PAGE_CONSUMER = 0x0C
PAGE_POWER_DEVICE = 0x84
PAGE_BATTERY_SYSTEM = 0x85

USAGE_BATTERY_STRENGTH = 0x20       # Generic Device Controls (0x06) -> Battery Strength
USAGE_REMAINING_CAPACITY = 0x66     # Battery System (0x85) -> RemainingCapacity
USAGE_CHARGING = 0x44               # Battery System (0x85) -> Charging

READ_WINDOW_MS = 180

_CAPS_CACHE: dict[str, tuple[hid_win.ValueCap, ...]] = {}


def is_battery_cap(cap: hid_win.ValueCap) -> bool:
    """True se o ValueCap descreve nível de bateria padrão de periférico (fora de coleções UPS 0x84)."""
    if cap.link_usage_page == PAGE_POWER_DEVICE:
        return False
    return (cap.has_usage(PAGE_GENERIC_DEVICE, USAGE_BATTERY_STRENGTH)
            or cap.has_usage(PAGE_BATTERY_SYSTEM, USAGE_REMAINING_CAPACITY))


def _battery_usage(cap: hid_win.ValueCap) -> tuple[int, int]:
    if cap.has_usage(PAGE_GENERIC_DEVICE, USAGE_BATTERY_STRENGTH):
        return PAGE_GENERIC_DEVICE, USAGE_BATTERY_STRENGTH
    return PAGE_BATTERY_SYSTEM, USAGE_REMAINING_CAPACITY


def normalize_percent(raw: int, logical_min: int, logical_max: int) -> Optional[tuple[float, bool]]:
    """Converte o valor bruto do descritor em (porcentagem 0..100, aproximada), ou None se fora da faixa."""
    if logical_max <= logical_min:
        return (float(raw), False) if 0 <= raw <= 100 else None
    if raw < logical_min or raw > logical_max:
        return None
    span = logical_max - logical_min
    pct = float(round((raw - logical_min) * 100.0 / span))
    return max(0.0, min(100.0, pct)), span <= 10


def infer_kind(info: hid_win.HidInfo, cap: hid_win.ValueCap) -> str:
    """Infere o tipo do periférico pela coleção pai / coleção HID."""
    for page, usage in ((info.usage_page, info.usage), (cap.link_usage_page, cap.link_usage)):
        if page == PAGE_GENERIC_DESKTOP:
            if usage in (0x02, 0x01):   # Mouse / Pointer
                return KIND_MOUSE
            if usage in (0x06, 0x07):   # Keyboard / Keypad
                return KIND_KEYBOARD
            if usage in (0x04, 0x05):   # Joystick / Game Pad
                return KIND_CONTROLLER
        if page in (PAGE_TELEPHONY, PAGE_CONSUMER) and usage in (0x01, 0x05):
            return KIND_HEADSET
    return KIND_OTHER


def _card_key(info: hid_win.HidInfo) -> str:
    return (info.serial or info.path).lower()


def _caps_for(info: hid_win.HidInfo, get_caps: Callable[[hid_win.HidInfo], list[hid_win.ValueCap]]) -> tuple[hid_win.ValueCap, ...]:
    if get_caps is hid_win.value_caps:
        cached = _CAPS_CACHE.get(info.path)
        if cached is None:
            cached = tuple(c for c in get_caps(info) if is_battery_cap(c))
            _CAPS_CACHE[info.path] = cached
        return cached
    return tuple(c for c in get_caps(info) if is_battery_cap(c))


def _pick_cap(caps: tuple[hid_win.ValueCap, ...]) -> Optional[hid_win.ValueCap]:
    """Prefere Feature report (leitura sob demanda) antes de Input report (escuta passiva)."""
    if not caps:
        return None
    for c in caps:
        if c.report_type == hid_win.HIDP_FEATURE:
            return c
    return caps[0]


def _read_cap(info: hid_win.HidInfo, cap: hid_win.ValueCap,
              parse_value: Callable = hid_win.parse_usage_value) -> Optional[tuple[float, bool, bool]]:
    """Lê (porcentagem, carregando, aproximada) de um ValueCap padrão sem nenhuma escrita."""
    usage_page, usage = _battery_usage(cap)
    report: Optional[bytes] = None
    if cap.report_type == hid_win.HIDP_FEATURE:
        with hid_win.FeatureHandle(info) as handle:
            report = handle.get_feature(cap.report_id)
    elif cap.report_type == hid_win.HIDP_INPUT:
        with hid_win.HidHandle(info, write=False) as handle:
            remaining, step = READ_WINDOW_MS, 45
            while remaining > 0:
                data = handle.read(step)
                remaining -= step
                if data is None:
                    continue
                if cap.report_id == 0 or (len(data) > 0 and data[0] == cap.report_id):
                    report = data
                    break
    if not report:
        return None
    raw = parse_value(info, cap.report_type, usage_page, usage, report)
    if raw is None:
        return None
    norm = normalize_percent(raw, cap.logical_min, cap.logical_max)
    if norm is None:
        return None
    charging = False
    if usage_page == PAGE_BATTERY_SYSTEM:
        ch = parse_value(info, cap.report_type, PAGE_BATTERY_SYSTEM, USAGE_CHARGING, report)
        charging = bool(ch) if ch is not None else False
    return norm[0], charging, norm[1]


def present_ids(hids: Iterable[hid_win.HidInfo]) -> set[str]:
    """Ids dos periféricos HID padrão (já conhecidos no cache de descritores) que continuam espetados."""
    return {f"{SOURCE}:{_card_key(info)}" for info in hids if _CAPS_CACHE.get(info.path)}


def read_devices(hids: list[hid_win.HidInfo], skip_vids: Optional[set[int]] = None,
                 get_caps: Callable[[hid_win.HidInfo], list[hid_win.ValueCap]] = hid_win.value_caps,
                 parse_value: Callable = hid_win.parse_usage_value) -> list[BatteryDevice]:
    skip = skip_vids or set()
    if get_caps is hid_win.value_caps:
        active = {i.path for i in hids}
        for stale in list(_CAPS_CACHE):
            if stale not in active:
                del _CAPS_CACHE[stale]

    found: list[tuple[str, str, str, float, bool, bool]] = []
    seen_keys: set[str] = set()
    for info in hids:
        if info.vid in skip or info.usage_page == PAGE_POWER_DEVICE:
            continue
        cap = _pick_cap(_caps_for(info, get_caps))
        if cap is None:
            continue
        key = _card_key(info)
        if key in seen_keys:
            continue
        try:
            reading = _read_cap(info, cap, parse_value=parse_value)
        except OSError:
            continue
        if reading is None:
            continue
        seen_keys.add(key)
        pct, charging, approx = reading
        name = (info.product or f"HID {info.vid:04X}:{info.pid:04X}").strip()
        found.append((name, key, infer_kind(info, cap), pct, charging, approx))

    found.sort(key=lambda f: (f[0], f[1]))
    counts: dict[str, int] = {}
    for name, *_ in found:
        counts[name] = counts.get(name, 0) + 1
    seen: dict[str, int] = {}
    out: list[BatteryDevice] = []
    for name, key, kind, pct, charging, approx in found:
        seen[name] = seen.get(name, 0) + 1
        label = f"{name} {seen[name]}" if counts[name] > 1 else name
        out.append(BatteryDevice(id=f"{SOURCE}:{key}", name=label, kind=kind, percent=pct,
                                 charging=charging, approximate=approx, source=SOURCE))
    return out
