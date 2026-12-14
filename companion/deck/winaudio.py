"""Windows audio control with plain ctypes COM (no extra packages).

  list_outputs()            -> [{"id", "name", "default"}] for active playback devices
  set_default_output(id)    -> makes it the default for all roles (console, media, comms)
  get_volume() / set_volume(0..100) on the current default output
  find_output(match)        -> first active output whose name contains `match` (case-insensitive)

Switching the default device uses IPolicyConfig: undocumented, but it's what Windows'
own Sound panel uses and has been stable since Windows 7.
Call from one thread; COM is initialised per thread on first use.
"""

import ctypes
import threading
from ctypes import POINTER, WINFUNCTYPE, byref, c_float, c_int, c_uint, c_void_p, c_wchar_p
from ctypes import wintypes

ole32 = ctypes.OleDLL("ole32")


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]

    def __init__(self, text):
        super().__init__()
        ole32.CLSIDFromString(c_wchar_p("{" + text + "}"), byref(self))


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                ("r3", ctypes.c_ushort), ("ptr", c_void_p), ("pad", c_void_p)]


CLSID_MMDeviceEnumerator = GUID("BCDE0395-E52F-467C-8E3D-C4579291692E")
IID_IMMDeviceEnumerator = GUID("A95664D2-9614-4F35-A746-DE8DB63617E6")
IID_IAudioEndpointVolume = GUID("5CDF2C82-841E-4546-9722-0CF74078229A")
CLSID_PolicyConfig = GUID("870AF99C-171D-4F9E-AF0D-E63DF40C2BC9")
IID_IPolicyConfig = GUID("F8679F50-850A-41CF-9C72-430F290290C8")
PKEY_FriendlyName = PROPERTYKEY(GUID("A45C254E-DF1C-4EFD-8020-67D146A850E0"), 14)
CLSCTX_ALL = 23
eRender, eConsole, DEVICE_STATE_ACTIVE, STGM_READ = 0, 0, 1, 0

_local = threading.local()


def _init():
    if not getattr(_local, "ok", False):
        try:
            ole32.CoInitializeEx(None, 2)   # apartment threaded, like the tk thread
        except OSError:
            pass                            # already initialised in another mode: fine
        _local.ok = True


def _call(obj, index, restype, *args):
    """Call method `index` of COM interface pointer `obj` (a c_void_p)."""
    vtbl = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    # byref() results have no ctypes type of their own: declare them as plain pointers.
    argtypes = [c_void_p if type(a).__name__ == "CArgObject" else type(a) for a in args]
    fn = WINFUNCTYPE(restype, c_void_p, *argtypes)(vtbl[index])
    return fn(obj, *args)


def _release(obj):
    if obj:
        _call(obj, 2, c_uint)


def _hr(value):
    if value < 0:
        raise OSError(f"COM call failed: 0x{value & 0xFFFFFFFF:08X}")


def _enumerator():
    _init()
    e = c_void_p()
    ole32.CoCreateInstance(byref(CLSID_MMDeviceEnumerator), None, CLSCTX_ALL,
                           byref(IID_IMMDeviceEnumerator), byref(e))
    return e


def _device_id(dev):
    p = c_wchar_p()
    _hr(_call(dev, 5, c_int, byref(p)))                  # IMMDevice::GetId
    s = p.value
    ole32.CoTaskMemFree(p)
    return s


def _device_name(dev):
    store = c_void_p()
    _hr(_call(dev, 4, c_int, c_uint(STGM_READ), byref(store)))   # OpenPropertyStore
    pv = PROPVARIANT()
    try:
        _hr(_call(store, 5, c_int, byref(PKEY_FriendlyName), byref(pv)))   # GetValue
        return ctypes.wstring_at(pv.ptr) if pv.vt == 31 and pv.ptr else "?"
    finally:
        ole32.PropVariantClear(byref(pv))
        _release(store)


def _default_device(e):
    dev = c_void_p()
    _hr(_call(e, 4, c_int, c_int(eRender), c_int(eConsole), byref(dev)))   # GetDefaultAudioEndpoint
    return dev


def list_outputs():
    e = _enumerator()
    try:
        default = _default_device(e)
        default_id = _device_id(default)
        _release(default)
        coll = c_void_p()
        _hr(_call(e, 3, c_int, c_int(eRender), c_uint(DEVICE_STATE_ACTIVE), byref(coll)))
        n = c_uint()
        _hr(_call(coll, 3, c_int, byref(n)))
        out = []
        for i in range(n.value):
            dev = c_void_p()
            _hr(_call(coll, 4, c_int, c_uint(i), byref(dev)))
            did = _device_id(dev)
            out.append({"id": did, "name": _device_name(dev), "default": did == default_id})
            _release(dev)
        _release(coll)
        return out
    finally:
        _release(e)


def find_output(match):
    match = match.lower()
    for d in list_outputs():
        if match in d["name"].lower():
            return d
    return None


def default_output():
    return next((d for d in list_outputs() if d["default"]), None)


def set_default_output(device_id):
    _init()
    pc = c_void_p()
    ole32.CoCreateInstance(byref(CLSID_PolicyConfig), None, CLSCTX_ALL, byref(IID_IPolicyConfig), byref(pc))
    try:
        for role in (0, 1, 2):   # console, multimedia, communications
            _hr(_call(pc, 13, c_int, c_wchar_p(device_id), c_int(role)))   # SetDefaultEndpoint
    finally:
        _release(pc)


def _endpoint_volume():
    e = _enumerator()
    dev = _default_device(e)
    vol = c_void_p()
    try:
        _hr(_call(dev, 3, c_int, byref(IID_IAudioEndpointVolume), c_uint(CLSCTX_ALL), c_void_p(), byref(vol)))
    finally:
        _release(dev)
        _release(e)
    return vol


def get_volume():
    vol = _endpoint_volume()
    try:
        level = c_float()
        _hr(_call(vol, 9, c_int, byref(level)))      # GetMasterVolumeLevelScalar
        return round(level.value * 100)
    finally:
        _release(vol)


def set_volume(percent):
    vol = _endpoint_volume()
    try:
        _hr(_call(vol, 7, c_int, c_float(max(0, min(100, percent)) / 100), c_void_p()))   # SetMasterVolumeLevelScalar
    finally:
        _release(vol)


if __name__ == "__main__":
    for d in list_outputs():
        print(("* " if d["default"] else "  ") + d["name"])
    print("volume:", get_volume())
