"""Local-only monitor discovery. Never transmit window names or hardware IDs."""
import ctypes as c
import ctypes.wintypes as w
import hashlib
import os
import secrets
from contextlib import contextmanager

_SESSION = secrets.token_hex(16)


class Monitor(c.Structure):
    _fields_ = [("size", w.DWORD), ("rect", w.RECT), ("work", w.RECT),
                ("flags", w.DWORD), ("device", w.WCHAR * 32)]


class Device(c.Structure):
    _fields_ = [("size", w.DWORD), ("name", w.WCHAR * 32), ("label", w.WCHAR * 128),
                ("flags", w.DWORD), ("id", w.WCHAR * 128), ("key", w.WCHAR * 128)]


@contextmanager
def physical_pixels():
    if os.name != "nt":
        raise ValueError("仅 Windows 支持选屏")
    user = c.WinDLL("user32", use_last_error=True)
    dpi = user.SetThreadDpiAwarenessContext
    dpi.argtypes, dpi.restype = [c.c_void_p], c.c_void_p
    old = dpi(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    if not old:
        raise ValueError("无法确认显示器缩放比例")
    try:
        yield user
    finally:
        dpi(old)


def enumerate_screens(user):
    user.GetForegroundWindow.restype = w.HWND
    user.MonitorFromWindow.argtypes = [w.HWND, w.DWORD]
    user.MonitorFromWindow.restype = w.HANDLE
    hwnd = user.GetForegroundWindow()
    foreground = user.MonitorFromWindow(hwnd, 0) if hwnd else None
    displays = []

    @c.WINFUNCTYPE(w.BOOL, w.HANDLE, w.HDC, c.POINTER(w.RECT), w.LPARAM)
    def visit(handle, dc, bounds, data):
        info = Monitor(c.sizeof(Monitor))
        if not user.GetMonitorInfoW(w.HANDLE(handle), c.byref(info)):
            return False
        device = Device(c.sizeof(Device))
        user.EnumDisplayDevicesW(info.device, 0, c.byref(device), 1)
        rect = info.rect
        box = (rect.left, rect.top, rect.right, rect.bottom)
        number = info.device.rsplit("DISPLAY", 1)[-1]
        primary = bool(info.flags & 1)
        label = f"显示器 {number} · {rect.right-rect.left} × {rect.bottom-rect.top}" + (" · 主屏" if primary else "")
        identifier = hashlib.sha256((info.device + "|" + device.id + "|" + device.key).encode()).hexdigest()[:20]
        displays.append(dict(value=identifier, label=label, primary=primary, active=handle == foreground, box=box))
        return True

    if not user.EnumDisplayMonitors(None, None, visit, 0) or not displays:
        raise ValueError("未能读取显示器列表")
    return sorted(displays, key=lambda item: item["label"])


def resolve(displays, target):
    for item in displays:
        if (target == "primary" and item["primary"] or target == "foreground" and item["active"]
                or item["value"] == target):
            return item
    raise ValueError("前台窗口暂不可用" if target == "foreground" else "所选显示器已断开，请重新选择")


def window_region(user):
    # Bind only to this instance of the foreground window. No titles leave the PC.
    user.GetForegroundWindow.restype = w.HWND
    hwnd = user.GetForegroundWindow()
    if not hwnd:
        raise ValueError("前台窗口不可用")
    handle = w.HWND(hwnd)
    pid = w.DWORD()
    thread = user.GetWindowThreadProcessId(handle, c.byref(pid))
    rect, origin = w.RECT(), w.POINT()
    if (not thread or user.IsIconic(handle) or not user.IsWindowVisible(handle)
            or not user.GetClientRect(handle, c.byref(rect))
            or not user.ClientToScreen(handle, c.byref(origin))):
        raise ValueError("目标窗口不可见")
    key = f"{_SESSION}:{hwnd}:{pid.value}:{thread}"
    box = origin.x, origin.y, origin.x + rect.right, origin.y + rect.bottom
    return "window:" + hashlib.sha256(key.encode()).hexdigest()[:24], box


def pin_window():
    with physical_pixels() as user:
        return window_region(user)[0]


def region(user, displays, target):
    if not target.startswith("window:"):
        return resolve(displays, target)
    key, window = window_region(user)
    if key != target:
        raise ValueError("绑定窗口不在前台，已暂停。窗口或接口重启后请重新绑定")
    item = resolve(displays, "foreground")
    box = tuple(op(a, b) for op, a, b in zip((max, max, min, min), item["box"], window, strict=False))
    if box[2] <= box[0] or box[3] <= box[1]:
        raise ValueError("窗口不在可见范围内")
    return {**item, "box": box}


def selection(target):
    status = {"target": target, "displays": [], "resolved": "", "warning": ""}
    try:
        with physical_pixels() as user:
            displays = enumerate_screens(user)
            status["displays"] = [{"value": d["value"], "label": d["label"]} for d in displays]
            status["resolved"] = region(user, displays, target)["label"]
    except (ValueError, OSError, AttributeError) as exc:
        status["warning"] = str(exc)
    return status


def capture_selected(target):
    from app.screen import capture_jpeg

    if target == "primary":
        return capture_jpeg()
    with physical_pixels() as user:
        before = region(user, enumerate_screens(user), target)
        raw = capture_jpeg(box=before["box"])
        after = region(user, enumerate_screens(user), target)
        if before["value"] != after["value"] or before["box"] != after["box"]:
            raise ValueError("采录期间显示器发生变化，已丢弃本帧")
        return raw
