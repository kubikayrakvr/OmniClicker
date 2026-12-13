"""Background workers, macro interpreter, recorder and global input hub."""

import csv
import json
import math
import random
import threading
import time
from collections import deque

from pynput import keyboard, mouse
from pynput.keyboard import Key, KeyCode

import oc_vision
from oc_util import (APP_NAME, BUTTON_NAMES, BUTTONS, MOD_ORDER, MODIFIERS, TOKEN_RE,
                     color_close, expand_vars, foreground_title, get_pixel, hex_to_rgb,
                     jittered, keep_awake, key_from_record, key_to_name, key_to_record,
                     parse_combo, run_command)

# --------------------------------------------------------------------------
# Macro action catalogue
# --------------------------------------------------------------------------
ACTION_GROUPS = [
    ("Mouse", [("click", "Mouse click"), ("move", "Mouse move"), ("mouse_down", "Mouse button down"),
               ("mouse_up", "Mouse button up"), ("scroll", "Mouse scroll")]),
    ("Keyboard", [("key_tap", "Key press (combo)"), ("key_down", "Key down"), ("key_up", "Key up"),
                  ("text", "Type text")]),
    ("Timing", [("wait", "Wait"), ("random_wait", "Random wait"), ("wait_pixel", "Wait for pixel color"),
                ("wait_image", "Wait for image")]),
    ("Flow control", [("label", "Label"), ("goto", "Go to label / loop"), ("if_pixel", "If pixel color..."),
                      ("if_image", "If image on screen..."), ("stop", "Stop macro")]),
    ("Other", [("next_line", "Read next line from file"), ("call", "Run another macro file"),
               ("run", "Open program / file / URL")]),
]
ACTION_TYPES = [t for _, items in ACTION_GROUPS for t in items]
ACTION_LABELS = dict(ACTION_TYPES)

_POS = [("x", "X (blank = cursor)", "optint"), ("y", "Y (blank = cursor)", "optint")]
_PIX = [("x", "X", "int"), ("y", "Y", "int"), ("color", "Color (#RRGGBB)", "color"),
        ("tol", "Tolerance (0-255)", "int"), ("cond", "Condition", "choice:match|differs")]
_IMG = [("image", "Image file", "image"), ("confidence", "Match confidence (0.5-1.0)", "float"),
        ("click", "Click the image when found", "bool")]
_LBL = "  (blank = next, 'stop' = end)"

# (field, label, kind)   kinds: int optint float str text button key combo file image color bool choice:a|b
ACTION_FIELDS = {
    "move": [("x", "X", "int"), ("y", "Y", "int")],
    "click": [("button", "Button", "button"), ("count", "Click count", "int")] + _POS,
    "mouse_down": [("button", "Button", "button")] + _POS,
    "mouse_up": [("button", "Button", "button")] + _POS,
    "scroll": [("dx", "Horizontal steps", "int"), ("dy", "Vertical steps (+up / -down)", "int")] + _POS,
    "key_tap": [("key", "Key / combo (e.g. ctrl+c)", "combo"), ("hold", "Hold (ms)", "int")],
    "key_down": [("key", "Key (e.g. shift, a, f5)", "key")],
    "key_up": [("key", "Key (e.g. shift, a, f5)", "key")],
    "text": [("text", "Text  ({enter} {tab} {ctrl+a} {wait:500} {col1} {loop})", "text"),
             ("char_delay", "Delay per character (ms)", "int")],
    "wait": [],
    "random_wait": [("min_ms", "Min extra wait (ms)", "int"), ("max_ms", "Max extra wait (ms)", "int")],
    "wait_pixel": _PIX + [("timeout", "Give up after (ms, 0 = never)", "int"),
                          ("on_timeout", "On timeout go to label" + _LBL, "str")],
    "wait_image": _IMG + [("timeout", "Give up after (ms, 0 = never)", "int"),
                          ("on_timeout", "On timeout go to label" + _LBL, "str")],
    "label": [("name", "Label name", "str")],
    "goto": [("name", "Go to label", "str"), ("times", "Times (0 = forever, N = loop N extra times)", "int")],
    "if_pixel": _PIX + [("then", "If true go to" + _LBL, "str"), ("else", "Otherwise go to" + _LBL, "str")],
    "if_image": _IMG + [("then", "If found go to" + _LBL, "str"), ("else", "Otherwise go to" + _LBL, "str")],
    "stop": [],
    "next_line": [("file", "Text / CSV file", "file"), ("on_end", "When no lines are left go to" + _LBL, "str")],
    "call": [("file", "Macro file (.json)", "file"), ("loops", "Times to run", "int")],
    "run": [("command", "Program, file, URL or command", "str")],
}

NEW_ACTION = {
    "click": {"button": "left", "count": 1, "x": None, "y": None, "delay": 100},
    "move": {"x": 0, "y": 0, "delay": 100},
    "mouse_down": {"button": "left", "x": None, "y": None, "delay": 100},
    "mouse_up": {"button": "left", "x": None, "y": None, "delay": 100},
    "scroll": {"dx": 0, "dy": -3, "x": None, "y": None, "delay": 100},
    "key_tap": {"key": "enter", "hold": 20, "delay": 100},
    "key_down": {"key": "shift", "delay": 100},
    "key_up": {"key": "shift", "delay": 100},
    "text": {"text": "Hello!", "char_delay": 10, "delay": 100},
    "wait": {"delay": 1000},
    "random_wait": {"min_ms": 100, "max_ms": 500, "delay": 0},
    "wait_pixel": {"x": 0, "y": 0, "color": "#FFFFFF", "tol": 10, "cond": "match", "timeout": 10000,
                   "on_timeout": "", "delay": 0},
    "wait_image": {"image": "", "confidence": 0.85, "click": True, "timeout": 10000, "on_timeout": "", "delay": 0},
    "label": {"name": "start", "delay": 0},
    "goto": {"name": "start", "times": 0, "delay": 0},
    "if_pixel": {"x": 0, "y": 0, "color": "#FFFFFF", "tol": 10, "cond": "match", "then": "", "else": "",
                 "delay": 0},
    "if_image": {"image": "", "confidence": 0.85, "click": False, "then": "", "else": "", "delay": 0},
    "stop": {"delay": 0},
    "next_line": {"file": "", "on_end": "stop", "delay": 0},
    "call": {"file": "", "loops": 1, "delay": 0},
    "run": {"command": "notepad", "delay": 0},
}


def _go(label):
    return " -> %s" % label if label else ""


def describe(a):
    t = a["type"]
    has_pos = a.get("x") is not None and a.get("y") is not None
    pos = " @ (%s, %s)" % (a.get("x"), a.get("y")) if has_pos else " @ cursor"
    name = lambda p: (p or "").replace("\\", "/").rsplit("/", 1)[-1] or "(none)"
    if t == "move":
        return "to (%s, %s)" % (a["x"], a["y"])
    if t == "click":
        return "%s x%s%s" % (a.get("button", "left"), a.get("count", 1), pos)
    if t in ("mouse_down", "mouse_up"):
        return a.get("button", "left") + pos
    if t == "scroll":
        return "dx=%s dy=%s%s" % (a.get("dx", 0), a.get("dy", 0), pos)
    if t in ("key_tap", "key_down", "key_up"):
        return a.get("key", "")
    if t == "text":
        s = a.get("text", "")
        return repr(s if len(s) <= 50 else s[:50] + "...")
    if t == "wait":
        return "%s ms" % a.get("delay", 0)
    if t == "random_wait":
        return "+%s..%s ms" % (a.get("min_ms", 0), a.get("max_ms", 0))
    if t in ("wait_pixel", "if_pixel"):
        s = "(%s, %s) %s %s" % (a.get("x"), a.get("y"), "is" if a.get("cond") == "match" else "is not", a.get("color"))
        if t == "if_pixel":
            return s + "  then%s  else%s" % (_go(a.get("then")) or " next", _go(a.get("else")) or " next")
        return s + "  (timeout %s ms%s)" % (a.get("timeout", 0), _go(a.get("on_timeout")))
    if t in ("wait_image", "if_image"):
        s = "%s%s" % (name(a.get("image")), " + click" if a.get("click") else "")
        if t == "if_image":
            return s + "  then%s  else%s" % (_go(a.get("then")) or " next", _go(a.get("else")) or " next")
        return s + "  (timeout %s ms%s)" % (a.get("timeout", 0), _go(a.get("on_timeout")))
    if t == "label":
        return "[%s]" % a.get("name", "")
    if t == "goto":
        n = a.get("times", 0)
        return "-> [%s]  %s" % (a.get("name", ""), "forever" if n <= 0 else "%d more times" % n)
    if t == "next_line":
        return "%s  (at end%s)" % (name(a.get("file")), _go(a.get("on_end")) or " -> next")
    if t == "call":
        return "%s x%s" % (name(a.get("file")), a.get("loops", 1))
    if t == "run":
        return a.get("command", "")
    return ""


def read_macro_file(path):
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    actions = data["actions"] if isinstance(data, dict) else data
    if not isinstance(actions, list) or not all(isinstance(a, dict) and a.get("type") in ACTION_LABELS for a in actions):
        raise ValueError("Not a valid %s macro file." % APP_NAME)
    return actions


def write_macro_file(path, actions):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"app": APP_NAME, "version": 2, "actions": actions}, fh, indent=1)


def validate_macro(actions):
    """Raise ValueError if a goto / branch points at a missing label."""
    labels = {str(a.get("name", "")).strip().lower() for a in actions if a["type"] == "label"}
    refs = []
    for i, a in enumerate(actions, 1):
        keys = {"goto": ["name"], "if_pixel": ["then", "else"], "if_image": ["then", "else"],
                "wait_pixel": ["on_timeout"], "wait_image": ["on_timeout"], "next_line": ["on_end"]}.get(a["type"], [])
        for k in keys:
            lab = str(a.get(k) or "").strip().lower()
            if lab and lab != "stop" and lab not in labels:
                refs.append("step %d: label '%s' does not exist" % (i, a.get(k)))
    if refs:
        raise ValueError("Macro has broken jumps:\n" + "\n".join(refs[:10]))


class MacroStop(Exception):
    """Raised by a 'stop' step to end the whole run."""


# --------------------------------------------------------------------------
# Workers
# --------------------------------------------------------------------------
class Worker:
    quiet = False  # quiet workers don't report start/stop

    def __init__(self, app, name, label):
        self.app = app
        self.name = name
        self.label = label
        self.thread = None
        self.stop_event = threading.Event()
        self.cfg = {}
        self.completed = False

    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, cfg):
        if self.running:
            return False
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._wrap, args=(cfg,), daemon=True)
        self.thread.start()
        return True

    def stop(self):
        self.stop_event.set()

    def _wrap(self, cfg):
        self.cfg = cfg
        self.completed = False
        if not self.quiet:
            self.app.post("state", self.name, True, False)
        try:
            delay = cfg.get("start_delay", 0)
            if delay > 0:
                self.app.post("msg", "%s starts in %.1f s..." % (self.label, delay))
            if self.sleep(delay):
                self.run(cfg)
                self.completed = not self.stop_event.is_set()
        except MacroStop:
            self.completed = True
        except Exception as e:
            self.app.post("error", self.label, str(e))
        finally:
            if not self.quiet:
                self.app.post("state", self.name, False, self.completed)

    def run(self, cfg):
        raise NotImplementedError

    # ---------------------------------------------------------------- basics
    def sleep(self, seconds):
        """Precise, interruptible sleep. False if stopped."""
        end = time.perf_counter() + max(0.0, seconds)
        while True:
            if self.stop_event.is_set():
                return False
            rem = end - time.perf_counter()
            if rem <= 0:
                return True
            time.sleep(min(rem, 0.02))

    def wait_target(self):
        """Pause while the target window is not in front. False if stopped."""
        target = (self.cfg.get("target") or "").lower()
        if not target:
            return not self.stop_event.is_set()
        told = False
        while not self.stop_event.is_set():
            if target in foreground_title().lower():
                if told:
                    self.app.post("msg", "%s resumed." % self.label)
                return True
            if not told:
                self.app.post("msg", "%s paused - waiting for window '%s'" % (self.label, self.cfg["target"]))
                told = True
            time.sleep(0.1)
        return False

    def keep_going(self, cfg, done, t0):
        if self.stop_event.is_set():
            return False
        if cfg.get("repeat") == "count" and done >= cfg["count"]:
            return False
        if cfg.get("repeat") == "duration" and time.perf_counter() - t0 >= cfg["duration"]:
            return False
        return True

    # ------------------------------------------------------------------ mouse
    def move_to(self, x, y):
        """Jump - or glide along a curved, eased path if 'glide' ms is set."""
        m = self.app.mouse
        glide = self.cfg.get("glide", 0)
        if glide > 0:
            sx, sy = m.position
            dist = math.hypot(x - sx, y - sy)
            dur = glide / 1000.0 * min(1.0, dist / 600.0)
            if dist >= 3 and dur >= 0.01:
                off = dist * random.uniform(-0.2, 0.2)
                nx, ny = -(y - sy) / dist, (x - sx) / dist
                cx, cy = (sx + x) / 2 + nx * off, (sy + y) / 2 + ny * off
                t0 = time.perf_counter()
                while True:
                    if self.stop_event.is_set():
                        return False
                    p = min(1.0, (time.perf_counter() - t0) / dur)
                    e = p * p * (3 - 2 * p)
                    bx = (1 - e) ** 2 * sx + 2 * (1 - e) * e * cx + e * e * x
                    by = (1 - e) ** 2 * sy + 2 * (1 - e) * e * cy + e * e * y
                    m.position = (int(round(bx)), int(round(by)))
                    if p >= 1:
                        break
                    time.sleep(0.008)
        m.position = (x, y)
        return True

    def click(self, button="left", n=1, pos=None):
        if pos is not None and not self.move_to(*pos):
            return False
        self.app.mouse.click(BUTTONS[button], n)
        self.app.stat("clicks", n)
        self.app.viz(*(pos or self.app.mouse.position))
        return True

    # --------------------------------------------------------------- keyboard
    def tap(self, keys, hold=0.0):
        kb = self.app.kb
        pressed = []
        try:
            for k in keys:
                kb.press(k)
                pressed.append(k)
            if hold > 0:
                self.sleep(hold)
        finally:
            for k in reversed(pressed):
                kb.release(k)
        self.app.stat("keys")

    def type_text(self, text, char_delay, variables=None):
        """Type text; {enter} {tab} {ctrl+a} {wait:500} tokens + variables."""
        text = expand_vars(text, variables or {})
        pos = 0
        for m in list(TOKEN_RE.finditer(text)) + [None]:
            chunk = text[pos:m.start()] if m else text[pos:]
            for ch in chunk:
                if not self.wait_target():
                    return False
                self.app.kb.type(ch)
                self.app.stat("keys")
                if char_delay > 0 and not self.sleep(char_delay):
                    return False
            if m is None:
                break
            pos = m.end()
            tok = m.group(1).strip()
            if tok.lower().startswith("wait:"):
                try:
                    ms = float(tok[5:])
                except ValueError:
                    ms = 0
                if not self.sleep(ms / 1000.0):
                    return False
                continue
            try:
                keys = parse_combo(tok)
            except ValueError:
                self.app.kb.type(m.group(0))  # not a key: type it literally
                continue
            self.tap(keys, 0.01)
            if char_delay > 0 and not self.sleep(char_delay):
                return False
        return True

    # ------------------------------------------------------------- conditions
    @staticmethod
    def pixel_true(a):
        hit = color_close(get_pixel(a["x"], a["y"]), hex_to_rgb(a.get("color", "#000000")), a.get("tol", 10))
        return hit if a.get("cond", "match") == "match" else not hit

    def image_check(self, a):
        found = oc_vision.find_image(a.get("image", ""), float(a.get("confidence", 0.85)), a.get("region"))
        if found and a.get("click"):
            self.click("left", 1, (found[0], found[1]))
        return found

    # ------------------------------------------------------------ interpreter
    def play_actions(self, actions, speed=1.0, ctx=None, depth=0):
        """Run macro actions with labels/jumps/conditions. False if stopped."""
        if depth > 8:
            raise RuntimeError("Macros call each other too deeply (max 8 levels).")
        if ctx is None:
            ctx = {"vars": {"loop": 1}, "files": {}}
        m, kb = self.app.mouse, self.app.kb
        speed = max(0.01, speed)
        end = len(actions)
        labels = {str(a.get("name", "")).strip().lower(): i for i, a in enumerate(actions) if a["type"] == "label"}
        counters = {}
        held_keys, held_btns = [], []

        def jump(label, i):
            lab = str(label or "").strip().lower()
            if not lab:
                return i + 1
            if lab == "stop":
                raise MacroStop()
            if lab not in labels:
                raise ValueError("Unknown label '%s' (step %d)" % (label, i + 1))
            return labels[lab]

        def wait_until(check, timeout_ms):
            t0 = time.perf_counter()
            while True:
                if self.stop_event.is_set():
                    return None
                r = check()
                if r:
                    return True
                if timeout_ms > 0 and (time.perf_counter() - t0) * 1000 >= timeout_ms:
                    return False
                if not self.sleep(0.05):
                    return None

        try:
            i = 0
            while i < end:
                a = actions[i]
                if not self.sleep(a.get("delay", 0) / 1000.0 / speed):
                    return False
                if not self.wait_target():
                    return False
                t = a["type"]
                nxt = i + 1
                has_pos = a.get("x") is not None and a.get("y") is not None
                pos = (a["x"], a["y"]) if has_pos else None
                if t == "move":
                    if not self.move_to(a["x"], a["y"]):
                        return False
                elif t in ("mouse_down", "mouse_up"):
                    if pos and not self.move_to(*pos):
                        return False
                    b = BUTTONS[a.get("button", "left")]
                    if t == "mouse_down":
                        m.press(b)
                        held_btns.append(b)
                    else:
                        m.release(b)
                        if b in held_btns:
                            held_btns.remove(b)
                        self.app.stat("clicks")
                        self.app.viz(*(pos or m.position))
                elif t == "click":
                    if not self.click(a.get("button", "left"), int(a.get("count", 1)), pos):
                        return False
                elif t == "scroll":
                    if pos and not self.move_to(*pos):
                        return False
                    m.scroll(a.get("dx", 0), a.get("dy", 0))
                elif t == "key_down":
                    k = key_from_record(a)
                    kb.press(k)
                    held_keys.append(k)
                elif t == "key_up":
                    k = key_from_record(a)
                    kb.release(k)
                    if k in held_keys:
                        held_keys.remove(k)
                    self.app.stat("keys")
                elif t == "key_tap":
                    self.tap(parse_combo(a["key"]), a.get("hold", 20) / 1000.0)
                elif t == "text":
                    if not self.type_text(a.get("text", ""), a.get("char_delay", 10) / 1000.0, ctx["vars"]):
                        return False
                elif t == "random_wait":
                    lo, hi = sorted((a.get("min_ms", 0), a.get("max_ms", 0)))
                    if not self.sleep(random.uniform(lo, hi) / 1000.0 / speed):
                        return False
                elif t in ("wait_pixel", "wait_image"):
                    check = (lambda: self.pixel_true(a)) if t == "wait_pixel" else (lambda: self.image_check(a))
                    r = wait_until(check, a.get("timeout", 0))
                    if r is None:
                        return False
                    if r is False:
                        nxt = jump(a.get("on_timeout"), i)
                elif t == "if_pixel":
                    nxt = jump(a.get("then") if self.pixel_true(a) else a.get("else"), i)
                elif t == "if_image":
                    nxt = jump(a.get("then") if self.image_check(a) else a.get("else"), i)
                elif t == "goto":
                    times = int(a.get("times", 0))
                    if times <= 0:
                        nxt = jump(a.get("name"), i)
                    else:
                        left = counters.get(i, times)
                        if left > 0:
                            counters[i] = left - 1
                            nxt = jump(a.get("name"), i)
                        else:
                            counters.pop(i, None)  # reset so an outer loop can reuse it
                elif t == "stop":
                    raise MacroStop()
                elif t == "next_line":
                    nxt = self._next_line(a, ctx, i, jump)
                elif t == "call":
                    sub = read_macro_file(a["file"])
                    for _ in range(max(1, int(a.get("loops", 1)))):
                        if not self.play_actions(sub, speed, ctx, depth + 1):
                            return False
                elif t == "run":
                    run_command(a.get("command", ""))
                # "label" and "wait" need no work (wait's delay already elapsed)
                if nxt <= i:
                    time.sleep(0.001)  # tight backward loops must not hog the CPU
                i = nxt
            return True
        finally:  # never leave keys / buttons stuck down
            for k in reversed(held_keys):
                try:
                    kb.release(k)
                except Exception:
                    pass
            for b in held_btns:
                try:
                    m.release(b)
                except Exception:
                    pass

    @staticmethod
    def _next_line(a, ctx, i, jump):
        path = a.get("file", "")
        files = ctx["files"]
        if path not in files:
            with open(path, "r", encoding="utf-8-sig") as fh:
                files[path] = {"lines": [ln.rstrip("\r\n") for ln in fh if ln.strip()], "pos": 0}
        f = files[path]
        if f["pos"] >= len(f["lines"]):
            return jump(a.get("on_end", "stop"), i)
        line = f["lines"][f["pos"]]
        f["pos"] += 1
        v = ctx["vars"]
        for k in [k for k in v if k.startswith("col")]:
            del v[k]
        v["line"] = line
        v["line_no"] = f["pos"]
        cols = next(csv.reader([line], delimiter="\t" if "\t" in line else ","))
        for n, val in enumerate(cols, 1):
            v["col%d" % n] = val
        return i + 1


class ClickerWorker(Worker):
    def target(self, c, i):
        mode = c["loc"]
        if mode == "fixed":
            x, y = c["x"], c["y"]
        elif mode == "area":
            x1, x2 = sorted((c["x1"], c["x2"]))
            y1, y2 = sorted((c["y1"], c["y2"]))
            return random.randint(x1, x2), random.randint(y1, y2)
        elif mode == "points":
            x, y = c["points"][i % len(c["points"])]
        else:
            return None
        off = c["offset"]
        if off > 0:
            x += random.randint(-off, off)
            y += random.randint(-off, off)
        return x, y

    def run(self, c):
        m = self.app.mouse
        n = {"single": 1, "double": 2, "triple": 3}.get(c["type"], 1)
        done, t0 = 0, time.perf_counter()
        while self.keep_going(c, done, t0):
            if not self.wait_target():
                break
            if self.stop_event.is_set():
                break
            pos = self.target(c, done)
            if c["type"] == "hold":
                if pos and not self.move_to(*pos):
                    break
                btn = BUTTONS[c["button"]]
                m.press(btn)
                try:
                    ok = self.sleep(c["hold"])
                finally:
                    m.release(btn)
                self.app.stat("clicks")
                self.app.viz(*(pos or m.position))
                if not ok:
                    break
            elif not self.click(c["button"], n, pos):
                break
            done += 1
            if not self.keep_going(c, done, t0):
                break
            if not self.sleep(jittered(c["interval"], c["jitter"])):
                break



class KeyboardWorker(Worker):
    def run(self, c):
        kb = self.app.kb
        if c["mode"] == "hold":
            if not self.wait_target():
                return
            keys = c["seq"][0]
            for k in keys:
                kb.press(k)
            try:
                if c["repeat"] == "duration":
                    self.sleep(c["duration"])
                else:
                    self.stop_event.wait()
            finally:
                for k in reversed(keys):
                    kb.release(k)
            self.app.stat("keys")
            return

        done, t0 = 0, time.perf_counter()
        while self.keep_going(c, done, t0):
            if not self.wait_target():
                break
            if c["mode"] == "text":
                if not self.type_text(c["text"], c["char_delay"], {"loop": done + 1}):
                    break
            else:
                self.tap(c["seq"][done % len(c["seq"])], c["press"])
            done += 1
            if not self.keep_going(c, done, t0):
                break
            if not self.sleep(jittered(c["interval"], c["jitter"])):
                break


class MacroWorker(Worker):
    def run(self, c):
        loops = c["loops"]
        ctx = {"vars": {"loop": 1}, "files": {}}
        i = 0
        while not self.stop_event.is_set() and (loops <= 0 or i < loops):
            ctx["vars"]["loop"] = i + 1
            if not self.play_actions(c["actions"], c["speed"], ctx):
                break
            i += 1
            self.app.stat("macro_runs")
            if loops > 0 and i >= loops:
                break
            if not self.sleep(c["loop_delay"]):
                break


class TriggerWorker(Worker):
    """Watches a pixel color or an image and reacts."""

    def run(self, c):
        while not self.stop_event.is_set():
            if not self.wait_target():
                break
            found = None
            if c["mode"] == "image":
                r = oc_vision.find_image(c["image"], c["confidence"], c.get("region"))
                hit = r is not None
                if c["cond"] == "differs":
                    hit = not hit
                found = (r[0], r[1]) if r else None
            else:
                hit = self.pixel_true(c)
                found = (c["x"], c["y"])
            if hit:
                act = c["action"]
                if act == "click_point":
                    if found and not self.click("left", 1, found):
                        break
                elif act == "click_cursor":
                    self.click("left", 1)
                elif act == "keys":
                    for combo in c["seq"]:
                        self.tap(combo, 0.02)
                elif act == "macro":
                    if not self.play_actions(c["actions"], 1.0):
                        break
                self.app.stat("triggers")
                if c["once"]:
                    break
                if not self.sleep(c["cooldown"]):
                    break
            if not self.sleep(c["check"]):
                break


class AntiIdleWorker(Worker):
    def run(self, c):
        if c["awake"]:
            keep_awake(True)
        try:
            while self.sleep(jittered(c["interval"], 15)):
                if c["method"] == "jiggle":
                    m = self.app.mouse
                    x, y = m.position
                    m.position = (x + 1, y + 1)
                    time.sleep(0.05)
                    m.position = (x, y)
                elif c["method"] == "shift":
                    self.tap([Key.shift], 0.02)
                elif c["method"] == "f15":
                    self.tap([Key.f15], 0.02)
                # "awake" method only keeps the PC awake
                if c["awake"]:
                    keep_awake(True)
        finally:
            keep_awake(False)


class ExpanderWorker(Worker):
    quiet = True

    def run(self, c):
        time.sleep(0.04)  # let the last real keystroke arrive first
        for _ in range(c["erase"]):
            self.tap([Key.backspace])
        self.type_text(c["text"], 0.003)


# --------------------------------------------------------------------------
# Recorder
# --------------------------------------------------------------------------
class Recorder:
    def __init__(self, app):
        self.app = app
        self.active = False
        self.lock = threading.Lock()
        self.events = []
        self.record_moves = False

    def start(self, record_moves, move_ms):
        with self.lock:
            self.events = []
            self.last = time.perf_counter()
            self.last_move = 0.0
            self.record_moves = record_moves
            self.move_gap = max(0, move_ms) / 1000.0
            self.btns_down = set()
            self.keys_down = {}
            self.active = True

    def stop(self):
        with self.lock:
            self.active = False
            for rec in self.keys_down.values():  # close keys still held (e.g. Ctrl of Ctrl+F9)
                self.events.append(dict(rec, type="key_up", delay=0))
            for b in self.btns_down:
                self.events.append({"type": "mouse_up", "button": b, "x": None, "y": None, "delay": 0})
            return list(self.events)

    def _add(self, action):
        now = time.perf_counter()
        action["delay"] = int(round((now - self.last) * 1000))
        self.last = now
        self.events.append(action)

    def on_move(self, x, y):
        if not (self.active and self.record_moves) or self.app.inside_app(x, y):
            return
        now = time.perf_counter()
        if now - self.last_move < self.move_gap:
            return
        with self.lock:
            if self.active:
                self.last_move = now
                self._add({"type": "move", "x": x, "y": y})

    def on_click(self, x, y, button, pressed):
        if not self.active:
            return
        name = BUTTON_NAMES.get(button)
        if name is None:
            return
        with self.lock:
            if not self.active:
                return
            if pressed:
                if self.app.inside_app(x, y):
                    return
                self.btns_down.add(name)
                self._add({"type": "mouse_down", "button": name, "x": x, "y": y})
            elif name in self.btns_down:
                self.btns_down.discard(name)
                self._add({"type": "mouse_up", "button": name, "x": x, "y": y})

    def on_scroll(self, x, y, dx, dy):
        if not self.active or self.app.inside_app(x, y):
            return
        with self.lock:
            if self.active:
                self._add({"type": "scroll", "dx": dx, "dy": dy, "x": x, "y": y})

    def on_key(self, key, pressed):
        if not self.active:
            return
        rec = key_to_record(key)
        ident = (rec["key"], rec.get("vk"))
        with self.lock:
            if not self.active:
                return
            if pressed:
                if ident in self.keys_down:  # ignore auto-repeat
                    return
                self.keys_down[ident] = rec
                self._add(dict(rec, type="key_down"))
            elif ident in self.keys_down:
                del self.keys_down[ident]
                self._add(dict(rec, type="key_up"))


# --------------------------------------------------------------------------
# Global input hub: hotkeys, capture, recording, takeover detection, expander
# --------------------------------------------------------------------------
class InputHub:
    def __init__(self, app):
        self.app = app
        self.mods = set()
        self.suppressed = set()
        self.held = {}  # key name -> hotkey action (for hold-to-run)
        self.capture_cb = None
        self.capture_other = False
        self.buf = ""
        self.real_moves = deque()
        self.kl = keyboard.Listener(on_press=self.on_press, on_release=self.on_release)
        self.ml = mouse.Listener(on_move=self.on_move, on_click=self.on_click, on_scroll=self.on_scroll)

    def start(self):
        self.kl.start()
        self.ml.start()

    def stop(self):
        for listener in (self.kl, self.ml):
            try:
                listener.stop()
            except Exception:
                pass

    def capture(self, callback):
        self.capture_other = False
        self.capture_cb = callback

    def _finish_capture(self, combo, name):
        cb, self.capture_cb = self.capture_cb, None
        self.suppressed.add(name)
        self.app.post("call", cb, combo)

    def _takeover(self):
        if self.app.takeover_armed and time.perf_counter() > self.app.grace_until:
            self.app.takeover_armed = False
            self.app.post("takeover")

    # ------------------------------------------------------------- keyboard
    def on_press(self, key, injected=False):
        try:
            if injected or key is None:
                return
            name = key_to_name(key)
            if name in MODIFIERS:
                self.mods.add(name)
                if self.capture_cb is None:
                    self.app.recorder.on_key(key, True)
                return
            combo = "+".join([m for m in MOD_ORDER if m in self.mods] + [name])
            if self.capture_cb is not None:
                self.capture_other = True
                self._finish_capture(combo, name)
                return
            if name in self.suppressed:  # auto-repeat of a held hotkey
                return
            hk = self.app.hotkey_map
            action = hk.get(combo) or hk.get(name)
            if action:
                self.suppressed.add(name)
                self.held[name] = action
                self.app.post("hotkey", action)
                return
            self._takeover()
            self.app.recorder.on_key(key, True)
            self._expander(key)
        except Exception:
            pass  # a listener must never die

    def on_release(self, key, injected=False):
        try:
            if injected or key is None:
                return
            name = key_to_name(key)
            if name in MODIFIERS:
                self.mods.discard(name)
                if self.capture_cb is not None and not self.capture_other:
                    self._finish_capture(name, name)  # a modifier on its own
                    self.suppressed.discard(name)
                    return
                self.app.recorder.on_key(key, False)
                return
            if name in self.suppressed:
                self.suppressed.discard(name)
                action = self.held.pop(name, None)
                if action:
                    self.app.post("hotkey_up", action)
                return
            self.app.recorder.on_key(key, False)
        except Exception:
            pass

    def _expander(self, key):
        exp = self.app.expansions_map
        if not exp or self.app.recorder.active:
            self.buf = ""
            return
        ch = None
        if key == Key.space:
            ch = " "
        elif isinstance(key, KeyCode) and key.char and key.char.isprintable() and not (self.mods & {"ctrl", "alt", "win"}):
            ch = key.char
        if ch is None:
            self.buf = self.buf[:-1] if key == Key.backspace else ""
            return
        self.buf = (self.buf + ch)[-80:]
        for abbr, text in exp.items():
            if self.buf.endswith(abbr):
                self.buf = ""
                self.app.post("expand", abbr, text)
                return

    # ---------------------------------------------------------------- mouse
    def on_move(self, x, y, injected=False):
        if injected:
            return
        self.app.recorder.on_move(x, y)
        if self.app.takeover_armed:
            now = time.perf_counter()
            self.real_moves.append(now)
            while self.real_moves and now - self.real_moves[0] > 0.3:
                self.real_moves.popleft()
            if len(self.real_moves) >= 8:  # sustained real movement, not a bump
                self.real_moves.clear()
                self._takeover()

    def on_click(self, x, y, button, pressed, injected=False):
        if injected:
            return
        self.buf = ""
        if pressed:
            self._takeover()
        self.app.recorder.on_click(x, y, button, pressed)

    def on_scroll(self, x, y, dx, dy, injected=False):
        if not injected:
            self.app.recorder.on_scroll(x, y, dx, dy)
