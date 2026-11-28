"""Tiny CoreAudio helpers (ctypes only, no other dependencies).

PortAudio (and so sounddevice) snapshots the device list when it initialises, so after the user
switches the macOS default output/input (e.g. to Bluetooth earphones) a freshly opened stream still
goes to the old device. These helpers read the *current* system defaults straight from CoreAudio so
callers can notice a change and reinitialise PortAudio.

    from tts.coreaudio import default_input_id, default_output_id, reinit_portaudio
    # or, from inside tts/:  from coreaudio import ...

Reading the IDs never opens an audio stream. On non-macOS systems the getters return None.
"""

import ctypes
import ctypes.util
import struct
import sys

__all__ = ["default_output_id", "default_input_id", "device_name", "reinit_portaudio"]


def _fourcc(s: str) -> int:
    return struct.unpack(">I", s.encode("ascii"))[0]


K_SYSTEM_OBJECT = 1                       # kAudioObjectSystemObject
K_DEFAULT_OUTPUT = _fourcc("dOut")        # kAudioHardwarePropertyDefaultOutputDevice
K_DEFAULT_INPUT = _fourcc("dIn ")         # kAudioHardwarePropertyDefaultInputDevice
K_NAME = _fourcc("lnam")                  # kAudioObjectPropertyName (CFStringRef)
K_SCOPE_GLOBAL = _fourcc("glob")          # kAudioObjectPropertyScopeGlobal
K_ELEMENT_MAIN = 0                        # kAudioObjectPropertyElementMain


class _Address(ctypes.Structure):
    _fields_ = [("mSelector", ctypes.c_uint32),
                ("mScope", ctypes.c_uint32),
                ("mElement", ctypes.c_uint32)]


_ca = None
_cf = None
if sys.platform == "darwin":
    try:
        _ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        _ca.AudioObjectGetPropertyData.restype = ctypes.c_int32
        _ca.AudioObjectGetPropertyData.argtypes = [
            ctypes.c_uint32, ctypes.POINTER(_Address), ctypes.c_uint32, ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        _cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        _cf.CFStringGetCString.restype = ctypes.c_bool
        _cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        _cf.CFRelease.argtypes = [ctypes.c_void_p]
    except OSError:
        _ca = _cf = None


def _get_u32(obj: int, selector: int) -> int | None:
    if _ca is None:
        return None
    addr = _Address(selector, K_SCOPE_GLOBAL, K_ELEMENT_MAIN)
    val = ctypes.c_uint32(0)
    size = ctypes.c_uint32(ctypes.sizeof(val))
    err = _ca.AudioObjectGetPropertyData(obj, ctypes.byref(addr), 0, None,
                                         ctypes.byref(size), ctypes.byref(val))
    if err != 0 or val.value == 0:  # 0 = kAudioObjectUnknown
        return None
    return val.value


def default_output_id() -> int | None:
    """CoreAudio AudioObjectID of the current default output device (None if unknown)."""
    return _get_u32(K_SYSTEM_OBJECT, K_DEFAULT_OUTPUT)


def default_input_id() -> int | None:
    """CoreAudio AudioObjectID of the current default input device (None if unknown)."""
    return _get_u32(K_SYSTEM_OBJECT, K_DEFAULT_INPUT)


def device_name(device_id: int | None) -> str | None:
    """Human-readable name of a CoreAudio device (for logs)."""
    if _ca is None or _cf is None or not device_id:
        return None
    addr = _Address(K_NAME, K_SCOPE_GLOBAL, K_ELEMENT_MAIN)
    ref = ctypes.c_void_p(0)
    size = ctypes.c_uint32(ctypes.sizeof(ref))
    err = _ca.AudioObjectGetPropertyData(device_id, ctypes.byref(addr), 0, None,
                                         ctypes.byref(size), ctypes.byref(ref))
    if err != 0 or not ref.value:
        return None
    try:
        buf = ctypes.create_string_buffer(512)
        if _cf.CFStringGetCString(ref, buf, len(buf), 0x08000100):  # kCFStringEncodingUTF8
            return buf.value.decode("utf-8", "replace")
        return None
    finally:
        _cf.CFRelease(ref)


def reinit_portaudio() -> None:
    """Make PortAudio re-scan devices so new streams use the current system defaults.

    Only valid when this process has NO open sounddevice streams (close them first)."""
    import sounddevice as sd

    sd._terminate()
    sd._initialize()


if __name__ == "__main__":
    o, i = default_output_id(), default_input_id()
    print(f"default output: {o} ({device_name(o)})")
    print(f"default input:  {i} ({device_name(i)})")
