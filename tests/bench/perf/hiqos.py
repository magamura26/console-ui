"""Ask Windows not to throttle this process (measurement runs only).

Windows moves a background process's busy thread to the efficiency cores
after a few seconds; that makes every timing 2-3 times longer. Importing
this module opts the process out (ProcessPowerThrottling, execution speed).
As a pytest plugin: -p hiqos."""
import ctypes
import sys


class _State(ctypes.Structure):
    _fields_ = [("Version", ctypes.c_ulong), ("ControlMask", ctypes.c_ulong),
                ("StateMask", ctypes.c_ulong)]


def high():
    if sys.platform != "win32":
        return False
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                                          ctypes.c_ulong]
    state = _State(1, 1, 0)         # control execution speed; state 0: never throttle
    return bool(k32.SetProcessInformation(k32.GetCurrentProcess(), 4, ctypes.byref(state),
                                          ctypes.sizeof(state)))


OK = high()
