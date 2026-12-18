"""Windows UI Automation (IUIAutomation) helpers via ctypes COM vtable.

Fail-soft: returns empty lists / False on COM or permission errors, never crashes.
Password fields (`CurrentIsPassword`) never have their value read.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import TYPE_CHECKING

from .._win32 import ensure_dpi_aware

if TYPE_CHECKING:
    from .ax import AXElement

_COINIT_APARTMENTTHREADED = 0x2
_CLSCTX_INPROC_SERVER = 0x1
_S_OK = 0
_S_FALSE = 1
_RPC_E_CHANGED_MODE = -2147417850  # 0x80010106 signed 32-bit

_UIA_INVOKE_PATTERN_ID = 10000
_UIA_VALUE_PATTERN_ID = 10002
_UIA_TOGGLE_PATTERN_ID = 10015

_CONTROL_ROLES = {
    50000: "button",
    50002: "checkbox",
    50003: "combobox",
    50004: "field",
    50005: "link",
    50006: "image",
    50007: "row",
    50011: "menuitem",
    50013: "radio",
    50015: "slider",
    50016: "slider",
    50019: "tab",
    50020: "text",
    50024: "row",
    50029: "cell",
    50030: "document",
    50031: "button",
    50032: "window",
}
_VALUE_TYPES = {50003, 50004}  # ComboBox, Edit


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> "_GUID":
        import uuid

        u = uuid.UUID(text)
        b = u.bytes_le
        return cls.from_buffer_copy(b)


_CLSID_CUIAUTOMATION = _GUID.from_str("{FF48DBA4-60EF-4201-AA87-54103EEF594E}")
_IID_IUIAUTOMATION = _GUID.from_str("{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}")
_IID_INVOKE_PATTERN = _GUID.from_str("{FB377FBE-8EA6-46D5-9C73-6499642D3059}")
_IID_VALUE_PATTERN = _GUID.from_str("{A94CD8B1-0844-4CD6-9D2D-640537AB39E9}")
_IID_TOGGLE_PATTERN = _GUID.from_str("{94CF8058-9B8D-4AB9-8BFD-4CD0A33C8C70}")

_ole32 = ctypes.OleDLL("ole32", use_last_error=False)
_oleaut32 = ctypes.WinDLL("oleaut32", use_last_error=False)

_ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
_ole32.CoInitializeEx.restype = ctypes.HRESULT
_ole32.CoCreateInstance.argtypes = [
    ctypes.POINTER(_GUID),
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(_GUID),
    ctypes.POINTER(ctypes.c_void_p),
]
_ole32.CoCreateInstance.restype = ctypes.HRESULT

_oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
_oleaut32.SysFreeString.restype = None


def _vcall(ptr: int, slot: int, restype, *argtypes):
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn_type = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return fn_type(vtable[slot])


def _release(ptr: int | None) -> None:
    if ptr:
        try:
            _vcall(ptr, 2, wintypes.ULONG)(ptr)
        except Exception:
            pass


class _ComRef:
    """Owns a COM interface pointer and releases it on garbage collection."""

    def __init__(self, ptr: int) -> None:
        self.ptr = ptr

    def __del__(self) -> None:
        ptr, self.ptr = self.ptr, 0
        _release(ptr)


def _ensure_com() -> None:
    try:
        hr = _ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
        if hr not in (_S_OK, _S_FALSE, _RPC_E_CHANGED_MODE) and hr < 0:
            raise OSError(f"CoInitializeEx failed: {hr:#x}")
    except OSError as exc:
        # OleDLL raises OSError on negative HRESULT; RPC_E_CHANGED_MODE is fine.
        if getattr(exc, "winerror", None) != _RPC_E_CHANGED_MODE:
            raise


def _create_uia() -> _ComRef | None:
    try:
        ensure_dpi_aware()
        _ensure_com()
        raw = ctypes.c_void_p()
        hr = _ole32.CoCreateInstance(
            ctypes.byref(_CLSID_CUIAUTOMATION),
            None,
            _CLSCTX_INPROC_SERVER,
            ctypes.byref(_IID_IUIAUTOMATION),
            ctypes.byref(raw),
        )
        if hr < 0 or not raw.value:
            return None
        return _ComRef(raw.value)
    except Exception:
        return None


def _bstr_to_str(ptr: int | None) -> str:
    if not ptr:
        return ""
    try:
        return ctypes.wstring_at(ptr)
    finally:
        _oleaut32.SysFreeString(ptr)


def _read_bstr(elem_ptr: int, slot: int) -> str:
    bstr = ctypes.c_void_p()
    try:
        hr = _vcall(elem_ptr, slot, ctypes.HRESULT, ctypes.POINTER(ctypes.c_void_p))(elem_ptr, ctypes.byref(bstr))
        if hr < 0:
            return ""
        return _bstr_to_str(bstr.value)
    except Exception:
        if bstr.value:
            _oleaut32.SysFreeString(bstr.value)
        return ""


def _read_value(elem_ptr: int) -> str:
    pat = ctypes.c_void_p()
    try:
        hr = _vcall(
            elem_ptr,
            14,  # GetCurrentPatternAs
            ctypes.HRESULT,
            ctypes.c_int,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        )(elem_ptr, _UIA_VALUE_PATTERN_ID, ctypes.byref(_IID_VALUE_PATTERN), ctypes.byref(pat))
        if hr < 0 or not pat.value:
            return ""
        return _read_bstr(pat.value, 4)  # CurrentValue
    except Exception:
        return ""
    finally:
        _release(pat.value)


def _describe(elem: _ComRef) -> tuple[AXElement, int, bool]:
    from .ax import AXElement

    ptr = elem.ptr
    ctrl = ctypes.c_int(0)
    try:
        _vcall(ptr, 21, ctypes.HRESULT, ctypes.POINTER(ctypes.c_int))(ptr, ctypes.byref(ctrl))
    except Exception:
        pass
    is_pwd = wintypes.BOOL(0)
    try:
        _vcall(ptr, 35, ctypes.HRESULT, ctypes.POINTER(wintypes.BOOL))(ptr, ctypes.byref(is_pwd))
    except Exception:
        pass
    rect = wintypes.RECT()
    try:
        _vcall(ptr, 43, ctypes.HRESULT, ctypes.POINTER(wintypes.RECT))(ptr, ctypes.byref(rect))
    except Exception:
        pass
    title = _read_bstr(ptr, 23)  # CurrentName
    desc = _read_bstr(ptr, 31)  # CurrentHelpText
    value = ""
    if not is_pwd.value and ctrl.value in _VALUE_TYPES:
        value = _read_value(ptr)
    role = _CONTROL_ROLES.get(ctrl.value, "group")
    el = AXElement(
        role=role,
        title=title,
        description=desc,
        value=value,
        x=float(rect.left),
        y=float(rect.top),
        w=float(max(0, rect.right - rect.left)),
        h=float(max(0, rect.bottom - rect.top)),
        ref=elem,
    )
    return el, ctrl.value, bool(is_pwd.value)


def element_chain(gx: float, gy: float, depth: int = 4) -> list[AXElement]:
    """The UI Automation element at physical pixel (gx, gy) plus up to `depth` ancestors."""
    uia = _create_uia()
    if uia is None:
        return []
    elem_raw = ctypes.c_void_p()
    try:
        pt = wintypes.POINT(int(round(gx)), int(round(gy)))
        hr = _vcall(
            uia.ptr,
            7,  # ElementFromPoint
            ctypes.HRESULT,
            wintypes.POINT,
            ctypes.POINTER(ctypes.c_void_p),
        )(uia.ptr, pt, ctypes.byref(elem_raw))
        if hr < 0 or not elem_raw.value:
            return []
    except Exception:
        return []

    walker_raw = ctypes.c_void_p()
    try:
        hr = _vcall(
            uia.ptr,
            14,  # ControlViewWalker
            ctypes.HRESULT,
            ctypes.POINTER(ctypes.c_void_p),
        )(uia.ptr, ctypes.byref(walker_raw))
        walker = _ComRef(walker_raw.value) if hr >= 0 and walker_raw.value else None
    except Exception:
        walker = None

    cur = _ComRef(elem_raw.value)
    first_el, first_ctrl, first_pwd = _describe(cur)
    items: list[tuple[AXElement, int, bool]] = [(first_el, first_ctrl, first_pwd)]
    if walker is not None:
        for _ in range(depth):
            parent_raw = ctypes.c_void_p()
            try:
                hr = _vcall(
                    walker.ptr,
                    3,  # GetParentElement
                    ctypes.HRESULT,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_void_p),
                )(walker.ptr, cur.ptr, ctypes.byref(parent_raw))
            except Exception:
                break
            if hr < 0 or not parent_raw.value:
                break
            cur = _ComRef(parent_raw.value)
            el, ctrl, is_pwd = _describe(cur)
            if ctrl == 50032 and len(items) >= 1 and el.title == "Desktop 1":
                break
            items.append((el, ctrl, is_pwd))
            if ctrl == 50032:  # UIA_WindowControlTypeId
                break
    # Never expose a value if any ancestor is a password container.
    if any(pwd for _, _, pwd in items):
        for el, _, _ in items:
            el.value = ""
    return [el for el, _, _ in items]


def press(element: AXElement) -> bool:
    """Invoke or toggle the UI Automation element. True on success."""
    ref = getattr(element, "ref", None)
    ptr = getattr(ref, "ptr", 0) if ref is not None else 0
    if not ptr:
        return False
    try:
        _ensure_com()
        get_pat = _vcall(
            ptr,
            14,  # GetCurrentPatternAs
            ctypes.HRESULT,
            ctypes.c_int,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        )
        inv = ctypes.c_void_p()
        if get_pat(ptr, _UIA_INVOKE_PATTERN_ID, ctypes.byref(_IID_INVOKE_PATTERN), ctypes.byref(inv)) >= 0 and inv.value:
            try:
                return _vcall(inv.value, 3, ctypes.HRESULT)(inv.value) >= 0
            finally:
                _release(inv.value)
        tog = ctypes.c_void_p()
        if get_pat(ptr, _UIA_TOGGLE_PATTERN_ID, ctypes.byref(_IID_TOGGLE_PATTERN), ctypes.byref(tog)) >= 0 and tog.value:
            try:
                return _vcall(tog.value, 3, ctypes.HRESULT)(tog.value) >= 0
            finally:
                _release(tog.value)
    except Exception:
        return False
    return False


def is_trusted() -> bool:
    return _create_uia() is not None
