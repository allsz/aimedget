"""
Drag & Drop nativo via Windows Shell (`SHCreateDataObject` + `IDragSourceHelper2` + `SHDoDragDrop`).

Por que existe este módulo:
- `QDrag.setPixmap()` no Qt 6 cria apenas uma janela estática do Qt, sem registrar `DragImageBits` no
  `IDataObject` do Windows Shell. Quando o cursor entra em alvos que usam `IDropTargetHelper`
  (WhatsApp, Chrome, Teams, Explorer), o Shell sintetiza um ícone genérico gigante do Windows + caixa
  "Copiar" numa banda Z do DWM acima das janelas TOPMOST comuns, cobrindo nosso `DragPhysicsOverlay`.
- Ao fornecer um `IDataObject` oficial do Shell com `CF_HDROP`, `IDragSourceHelper2::SetFlags(0)`,
  um `SHDRAGIMAGE` 1x1 totalmente transparente (`DragImageBits`) e `DisableDragText = 1`, o Shell
  respeita a nossa imagem transparente (0 pixels visíveis) e deixa nossa animação física 100% limpa.
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
from ctypes import wintypes
from typing import Optional

IS_WINDOWS = sys.platform == "win32"

CF_HDROP = 15
DVASPECT_CONTENT = 1
TYMED_HGLOBAL = 1
GMEM_MOVEABLE = 0x0002
CLSCTX_INPROC_SERVER = 1

DROPEFFECT_NONE = 0
DROPEFFECT_COPY = 1

DRAGDROP_S_DROP = 0x00040100
DRAGDROP_S_CANCEL = 0x00040101

_COLOR_KEY = 0x00FF00FF   # magenta transparente (alpha = 0)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _FORMATETC(ctypes.Structure):
    _fields_ = [
        ("cfFormat", wintypes.WORD),
        ("ptd", ctypes.c_void_p),
        ("dwAspect", wintypes.DWORD),
        ("lindex", wintypes.LONG),
        ("tymed", wintypes.DWORD),
    ]


class _STGMEDIUM(ctypes.Structure):
    _fields_ = [
        ("tymed", wintypes.DWORD),
        ("hGlobal", ctypes.c_void_p),
        ("pUnkForRelease", ctypes.c_void_p),
    ]


class _DROPFILES(ctypes.Structure):
    _fields_ = [
        ("pFiles", wintypes.DWORD),
        ("pt", wintypes.POINT),
        ("fNC", wintypes.BOOL),
        ("fWide", wintypes.BOOL),
    ]


class _SHDRAGIMAGE(ctypes.Structure):
    _fields_ = [
        ("sizeDragImage", wintypes.SIZE),
        ("ptOffset", wintypes.POINT),
        ("hbmpDragImage", wintypes.HBITMAP),
        ("crColorKey", wintypes.COLORREF),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


if IS_WINDOWS:
    _ole32 = ctypes.windll.ole32
    _shell32 = ctypes.windll.shell32
    _kernel32 = ctypes.windll.kernel32
    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32

    _ole32.IIDFromString.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(_GUID)]
    _ole32.IIDFromString.restype = ctypes.c_long
    _ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID), ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
    ]
    _ole32.CoCreateInstance.restype = ctypes.c_long

    _shell32.SHCreateDataObject.argtypes = [
        ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
    ]
    _shell32.SHCreateDataObject.restype = ctypes.c_long
    _shell32.SHDoDragDrop.argtypes = [
        wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    ]
    _shell32.SHDoDragDrop.restype = ctypes.c_long

    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = ctypes.c_void_p
    _kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    _kernel32.GlobalLock.restype = ctypes.c_void_p
    _kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    _kernel32.GlobalFree.argtypes = [ctypes.c_void_p]

    _user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    _user32.RegisterClipboardFormatW.restype = wintypes.UINT

    _gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]


def _make_guid(text: str) -> _GUID:
    g = _GUID()
    _ole32.IIDFromString(text, ctypes.byref(g))
    return g


def _make_hglobal(raw: bytes) -> Optional[int]:
    handle = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(raw))
    if not handle:
        return None
    ptr = _kernel32.GlobalLock(handle)
    if not ptr:
        _kernel32.GlobalFree(handle)
        return None
    ctypes.memmove(ptr, raw, len(raw))
    _kernel32.GlobalUnlock(handle)
    return int(handle)


def _vtable(com_ptr: int):
    return ctypes.cast(ctypes.c_void_p.from_address(com_ptr), ctypes.POINTER(ctypes.c_void_p))


def _release(com_ptr: int):
    if com_ptr:
        vt = _vtable(com_ptr)
        ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vt[2])(com_ptr)


def _set_hglobal_data(p_data: int, cf_format: int, payload: bytes) -> bool:
    handle = _make_hglobal(payload)
    if not handle:
        return False
    vt = _vtable(p_data)
    set_data = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_FORMATETC), ctypes.POINTER(_STGMEDIUM), wintypes.BOOL
    )(vt[7])
    fe = _FORMATETC(cf_format, None, DVASPECT_CONTENT, -1, TYMED_HGLOBAL)
    med = _STGMEDIUM(TYMED_HGLOBAL, handle, None)
    hr = set_data(p_data, ctypes.byref(fe), ctypes.byref(med), True)
    if hr < 0:
        _kernel32.GlobalFree(handle)
        return False
    return True


def _attach_transparent_drag_image(p_data: int) -> bool:
    """Registra um `SHDRAGIMAGE` 1x1 totalmente transparente e desliga o balão de texto do Shell."""
    clsid_helper = _make_guid("{4657278A-411B-11D2-839A-00C04FD918D0}")
    iid_helper2 = _make_guid("{83E07D0D-0C5F-4163-BF1A-60B274051E40}")
    p_helper = ctypes.c_void_p()
    hr = _ole32.CoCreateInstance(
        ctypes.byref(clsid_helper), None, CLSCTX_INPROC_SERVER,
        ctypes.byref(iid_helper2), ctypes.byref(p_helper),
    )
    if hr < 0 or not p_helper.value:
        return False

    try:
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = 1
        bmi.biHeight = -1
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bits = ctypes.c_void_p()
        hbmp = _gdi32.CreateDIBSection(None, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not hbmp or not bits.value:
            return False
        ctypes.c_uint32.from_address(bits.value).value = _COLOR_KEY

        shdi = _SHDRAGIMAGE(wintypes.SIZE(1, 1), wintypes.POINT(0, 0), hbmp, _COLOR_KEY)
        vt = _vtable(p_helper.value)
        set_flags = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.DWORD)(vt[5])
        init_from_bmp = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_SHDRAGIMAGE), ctypes.c_void_p
        )(vt[3])

        # Flags = 0 desativa DSH_ALLOWDROPDESCRIPTIONTEXT (sem caixa "Copiar" do Shell)
        set_flags(p_helper.value, 0)
        hr_init = init_from_bmp(p_helper.value, ctypes.byref(shdi), p_data)
        if hr_init < 0:
            _gdi32.DeleteObject(hbmp)
            return False

        # Garantia dupla: sinaliza DisableDragText = 1 no IDataObject
        cf_disable_text = _user32.RegisterClipboardFormatW("DisableDragText")
        if cf_disable_text:
            _set_hglobal_data(p_data, cf_disable_text, struct.pack("<I", 1))
        return True
    finally:
        _release(p_helper.value)


def create_shell_file_data_object(paths: list[str]) -> Optional[int]:
    """
    Cria um `IDataObject` do Windows Shell com `CF_HDROP` + `DragImageBits` (1x1 transparente)
    + `DisableDragText = 1`. O chamador deve liberar via `release_com_object(ptr)`.
    """
    if not IS_WINDOWS or not paths:
        return None
    norm = [os.path.normpath(str(p)) for p in paths if str(p).strip()]
    if not norm:
        return None

    iid_data = _make_guid("{0000010e-0000-0000-C000-000000000046}")
    p_data = ctypes.c_void_p()
    hr = _shell32.SHCreateDataObject(None, 0, None, None, ctypes.byref(iid_data), ctypes.byref(p_data))
    if hr < 0 or not p_data.value:
        return None

    try:
        df = _DROPFILES(ctypes.sizeof(_DROPFILES), wintypes.POINT(0, 0), False, True)
        hdrop_payload = bytes(df) + ("\0".join(norm) + "\0\0").encode("utf-16-le")
        if not _set_hglobal_data(p_data.value, CF_HDROP, hdrop_payload):
            _release(p_data.value)
            return None

        _attach_transparent_drag_image(p_data.value)
        return int(p_data.value)
    except Exception:
        _release(p_data.value)
        return None


def release_com_object(com_ptr: Optional[int]):
    if IS_WINDOWS and com_ptr:
        _release(int(com_ptr))


def query_data_object_has_format(p_data: int, cf_format: int) -> bool:
    """Inspeciona se um `IDataObject` possui o formato pedido (usado em testes)."""
    if not IS_WINDOWS or not p_data or not cf_format:
        return False
    vt = _vtable(p_data)
    query_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_FORMATETC))(vt[5])
    fe = _FORMATETC(cf_format, None, DVASPECT_CONTENT, -1, TYMED_HGLOBAL)
    return query_fn(p_data, ctypes.byref(fe)) == 0


def run_shell_file_drag(hwnd: int, paths: list[str]) -> Optional[bool]:
    """
    Executa o drag & drop OLE nativo via `SHDoDragDrop` com imagem do Shell 1x1 transparente.
    Retorna:
      - `True` se solto em um alvo válido (`DRAGDROP_S_DROP` + efeito != 0);
      - `False` se cancelado / solto fora;
      - `None` se indisponível (permite fallback transparente para `QDrag`).
    """
    if not IS_WINDOWS or not paths:
        return None
    p_data = create_shell_file_data_object(paths)
    if not p_data:
        return None
    try:
        effect = wintypes.DWORD(DROPEFFECT_NONE)
        hr = _shell32.SHDoDragDrop(
            wintypes.HWND(int(hwnd or 0)),
            ctypes.c_void_p(p_data),
            None,
            DROPEFFECT_COPY,
            ctypes.byref(effect),
        )
        return (hr == DRAGDROP_S_DROP) and (effect.value != DROPEFFECT_NONE)
    except Exception:
        return None
    finally:
        _release(p_data)
