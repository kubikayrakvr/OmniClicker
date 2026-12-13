"""Shared helpers: Win32 calls, colors, key parsing, paths, system actions."""

import ctypes
import os
import random
import re
import subprocess
import sys
import time
from ctypes import wintypes

# Real pixel coordinates on scaled displays + 1 ms timer resolution
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
try:
    ctypes.windll.winmm.timeBeginPeriod(1)
except Exception:
    pass

from pynput.keyboard import Key, KeyCode  # noqa: E402
from pynput.mouse import Button  # noqa: E402

APP_NAME = "OmniClicker"
if getattr(sys, "frozen", False):  # running as a PyInstaller .exe
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(APP_DIR, "omniclicker_settings.json")
MACRO_DIR = os.path.join(APP_DIR, "macros")
IMAGE_DIR = os.path.join(APP_DIR, "images")
PROFILE_DIR = os.path.join(APP_DIR, "profiles")

BUTTONS = {"left": Button.left, "right": Button.right, "middle": Button.middle}
BUTTON_NAMES = {v: k for k, v in BUTTONS.items()}

# --------------------------------------------------------------------------
# Win32
# --------------------------------------------------------------------------
_user32 = ctypes.windll.user32
_gdi32 = ctypes.windll.gdi32
_kernel32 = ctypes.windll.kernel32
_user32.GetDC.restype = ctypes.c_void_p
_user32.GetDC.argtypes = [ctypes.c_void_p]
_user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_gdi32.GetPixel.restype = ctypes.c_uint32
_gdi32.GetPixel.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.GetParent.restype = wintypes.HWND
_user32.GetParent.argtypes = [wintypes.HWND]
_user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def cursor_pos():
    pt = _POINT()
    _user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def get_pixel(x, y):
    """(r, g, b) of a screen pixel, or None."""
    hdc = _user32.GetDC(None)
    try:
        c = _gdi32.GetPixel(hdc, int(x), int(y))
    finally:
        _user32.ReleaseDC(None, hdc)
    if c == 0xFFFFFFFF:
        return None
    return (c & 0xFF, (c >> 8) & 0xFF, (c >> 16) & 0xFF)


def virtual_screen():
    """(x, y, w, h) of the whole multi-monitor desktop."""
    g = _user32.GetSystemMetrics
    return g(76), g(77), g(78), g(79)


def primary_size():
    return _user32.GetSystemMetrics(0), _user32.GetSystemMetrics(1)


def _window_text(hwnd):
    n = _user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    _user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def foreground_title():
    hwnd = _user32.GetForegroundWindow()
    return _window_text(hwnd) if hwnd else ""


def list_window_titles():
    titles = []

    def cb(hwnd, _lparam):
        if _user32.IsWindowVisible(hwnd):
            t = _window_text(hwnd)
            if t and t not in ("Program Manager", "Default IME", "MSCTFIME UI"):
                titles.append(t)
        return True

    _user32.EnumWindows(_WNDENUMPROC(cb), 0)
    return sorted(set(titles), key=str.lower)


def _toplevel_hwnd(tkwin):
    tkwin.update_idletasks()
    hwnd = _user32.GetParent(tkwin.winfo_id())
    return hwnd or tkwin.winfo_id()


def set_window_noactivate(tkwin, click_through=False):
    """Make a Tk toplevel never steal focus (and optionally ignore the mouse)."""
    try:
        hwnd = _toplevel_hwnd(tkwin)
        style = _user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
        style |= 0x08000000 | 0x80 | 0x8  # NOACTIVATE | TOOLWINDOW | TOPMOST
        if click_through:
            style |= 0x80000 | 0x20  # LAYERED | TRANSPARENT
        _user32.SetWindowLongW(hwnd, -20, style)
    except Exception:
        pass


def keep_awake(on):
    """Prevent sleep / screen-off while the calling thread is alive."""
    flags = 0x80000000  # ES_CONTINUOUS
    if on:
        flags |= 0x00000001 | 0x00000002  # SYSTEM_REQUIRED | DISPLAY_REQUIRED
    try:
        _kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


def lock_pc():
    _user32.LockWorkStation()


def sleep_pc():
    ctypes.windll.powrprof.SetSuspendState(False, True, False)


def shutdown_pc():
    subprocess.Popen(["shutdown", "/s", "/t", "0"], creationflags=0x08000000)


def run_command(cmd):
    """Open a URL / file / program, or run a command line."""
    cmd = cmd.strip()
    if not cmd:
        return
    if re.match(r"^[a-z][a-z0-9+.-]*:", cmd, re.I) and not re.match(r"^[a-z]:\\", cmd, re.I) or os.path.exists(cmd):
        os.startfile(cmd)
    else:
        subprocess.Popen(cmd, shell=True, creationflags=0x08000000)


# --------------------------------------------------------------------------
# Colors
# --------------------------------------------------------------------------
def rgb_to_hex(rgb):
    return "#%02X%02X%02X" % tuple(rgb) if rgb else "#000000"


def hex_to_rgb(h):
    h = str(h).strip().lstrip("#")
    if len(h) != 6:
        raise ValueError("Color must look like #RRGGBB")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def color_close(a, b, tol):
    return a is not None and all(abs(x - y) <= tol for x, y in zip(a, b))


# --------------------------------------------------------------------------
# Keys
# --------------------------------------------------------------------------
MOD_ORDER = ("ctrl", "shift", "alt", "win")
MODIFIERS = set(MOD_ORDER)
MODIFIER_ALIASES = {
    "ctrl_l": "ctrl", "ctrl_r": "ctrl", "shift_l": "shift", "shift_r": "shift",
    "alt_l": "alt", "alt_r": "alt", "alt_gr": "alt",
    "cmd": "win", "cmd_l": "win", "cmd_r": "win",
}
NAME_ALIASES = {
    "return": "enter", "escape": "esc", "del": "delete", "ins": "insert",
    "pgup": "page_up", "pageup": "page_up", "pgdn": "page_down",
    "pagedown": "page_down", "control": "ctrl", "win": "cmd", "windows": "cmd",
    "super": "cmd", "bksp": "backspace", "spacebar": "space", "caps": "caps_lock",
    "capslock": "caps_lock", "prtsc": "print_screen", "printscreen": "print_screen",
    "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
    "numlock": "num_lock", "scrolllock": "scroll_lock",
}


def key_to_name(key):
    """Canonical lowercase name of a pynput key (hotkeys, capture)."""
    if isinstance(key, Key):
        return MODIFIER_ALIASES.get(key.name, key.name)
    if isinstance(key, KeyCode):
        vk = key.vk
        if vk is not None and (0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A):
            return chr(vk).lower()
        if key.char and key.char.isprintable():
            return key.char.lower()
        if vk is not None:
            return "vk%d" % vk
    return str(key)


def name_to_key(name):
    """'a', 'space', 'f5', 'ctrl', 'vk186' -> pynput key"""
    raw = name.strip()
    if not raw:
        if name == " ":
            return Key.space
        raise ValueError("Empty key name")
    if len(raw) == 1:
        return KeyCode.from_char(raw)
    n = raw.lower().replace(" ", "_")
    n = NAME_ALIASES.get(n, n)
    if n in Key.__members__:
        return Key[n]
    if n.startswith("vk") and n[2:].isdigit():
        return KeyCode.from_vk(int(n[2:]))
    raise ValueError("Unknown key: %r" % raw)


def parse_combo(text):
    """'ctrl+shift+a' -> [Key.ctrl, Key.shift, KeyCode('a')]"""
    text = text.strip()
    if not text:
        raise ValueError("Empty key combo")
    if text == "+":
        parts = ["+"]
    elif text.endswith("++"):
        parts = [p for p in text[:-2].split("+") if p.strip()] + ["+"]
    else:
        parts = [p for p in text.split("+") if p.strip()]
    if len(parts) > 1:  # with modifiers send the physical key
        parts = [p.lower() if len(p.strip()) == 1 else p for p in parts]
    return [name_to_key(p) for p in parts]


def parse_sequence(text):
    seq = [parse_combo(s) for s in text.split(",") if s.strip()]
    if not seq:
        raise ValueError("No keys given")
    return seq


def normalize_hotkey(text):
    parts = [p.strip().lower() for p in text.split("+") if p.strip()]
    mods, key = set(), None
    for p in parts:
        p = NAME_ALIASES.get(p, p)
        p = MODIFIER_ALIASES.get(p, p)
        if p in MODIFIERS:
            mods.add(p)
        else:
            key = p
    if key is None:
        return ""
    return "+".join([m for m in MOD_ORDER if m in mods] + [key])


def pretty_combo(combo):
    if not combo:
        return "none"
    return "+".join(p.upper() if len(p) <= 3 else p.replace("_", " ").title() for p in combo.split("+"))


def key_to_record(key):
    if isinstance(key, Key):
        return {"key": key.name}
    d = {"key": key_to_name(key)}
    if key.vk is not None:
        d["vk"] = key.vk
    return d


def key_from_record(a):
    if a.get("vk") is not None:
        return KeyCode.from_vk(a["vk"])
    return name_to_key(a["key"])


# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------
TOKEN_RE = re.compile(r"\{([^{}]+)\}")
VAR_RE = re.compile(r"\{(\w+)(?::([^{}]*))?\}")


def expand_vars(text, variables):
    """Replace {line}, {col1}, {loop}, {date}, {time}, {rand:1:100} ..."""
    def rep(m):
        name, arg = m.group(1).lower(), m.group(2)
        if arg is None and name in variables:
            return str(variables[name])
        if name == "date":
            return time.strftime(arg or "%Y-%m-%d")
        if name == "time":
            return time.strftime(arg or "%H:%M:%S")
        if name in ("rand", "random"):
            try:
                lo, hi = (int(float(x)) for x in (arg or "1:100").split(":"))
                return str(random.randint(min(lo, hi), max(lo, hi)))
            except ValueError:
                return m.group(0)
        return m.group(0)
    return VAR_RE.sub(rep, text)


def jittered(seconds, pct):
    if pct <= 0:
        return seconds
    return max(0.0, seconds * (1 + random.uniform(-pct, pct) / 100.0))
