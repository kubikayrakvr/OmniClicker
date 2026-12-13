"""
OmniClicker - auto clicker, keyboard presser, macro recorder/editor with
logic, image & pixel triggers, scheduler, text expander, anti-idle and more.

Requires Windows + Python 3.8+:
    pip install pynput pillow pystray numpy opencv-python-headless
Run:
    python omniclicker.py
"""

import datetime
import json
import os
import queue
import threading
import time
import tkinter as tk
from collections import deque
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from pynput import keyboard, mouse

import oc_vision
from oc_engine import (ACTION_GROUPS, ACTION_LABELS, NEW_ACTION, AntiIdleWorker, ClickerWorker,
                       ExpanderWorker, InputHub, KeyboardWorker, MacroWorker, Recorder, TriggerWorker,
                       describe, read_macro_file, validate_macro, write_macro_file)
from oc_util import (APP_DIR, APP_NAME, BUTTONS, MACRO_DIR, PROFILE_DIR, SETTINGS_FILE, cursor_pos, get_pixel,
                     hex_to_rgb, list_window_titles, lock_pc, normalize_hotkey, parse_sequence,
                     pretty_combo, rgb_to_hex, shutdown_pc, sleep_pc, virtual_screen)
from oc_widgets import (ActionDialog, ClickViz, CountdownDialog, MiniStatus, ScreenPicker, Toast, Tray,
                        capture_image_dialog, make_icon_image)

DEFAULTS = {
    # mouse clicker
    "m_h": "0", "m_m": "0", "m_s": "0", "m_ms": "100", "m_jitter": "0",
    "m_button": "left", "m_type": "single", "m_hold": "100",
    "m_loc": "cursor", "m_x": "0", "m_y": "0",
    "m_x1": "0", "m_y1": "0", "m_x2": "200", "m_y2": "200", "m_offset": "0",
    "m_repeat": "forever", "m_count": "100", "m_duration": "60",
    # keyboard
    "k_mode": "press", "k_keys": "space", "k_press": "20",
    "k_text": "Hello world!{enter}", "k_char": "15",
    "k_h": "0", "k_m": "0", "k_s": "1", "k_ms": "0", "k_jitter": "0",
    "k_repeat": "forever", "k_count": "100", "k_duration": "60",
    # macro
    "mac_loops": "1", "mac_speed": "1.0", "mac_loop_delay": "0",
    "mac_rec_moves": True, "mac_move_ms": "20",
    # trigger
    "t_mode": "pixel", "p_x": "0", "p_y": "0", "p_color": "#FFFFFF", "p_tol": "10",
    "t_image": "", "t_conf": "0.85", "t_region_on": False,
    "t_x1": "0", "t_y1": "0", "t_x2": "800", "t_y2": "600",
    "p_cond": "match", "p_check": "100", "p_action": "click_point", "p_keys": "space",
    "p_cooldown": "500", "p_once": False,
    # tools
    "target_on": False, "target_title": "", "glide_ms": "0",
    "failsafe": True, "takeover": False, "finish": "none",
    "ai_minutes": "4", "ai_method": "jiggle", "ai_awake": True,
    # expander
    "exp_on": True,
    # settings
    "hk_mouse": "f6", "hk_keys": "f7", "hk_stop": "f8", "hk_record": "f9",
    "hk_play": "f10", "hk_pixel": "f11", "hold_mode": False,
    "topmost": False, "start_delay": "0", "sound": True,
    "tray": False, "mini": False, "viz": False,
}

HOTKEY_ACTIONS = [
    ("hk_mouse", "Start / stop mouse clicker"),
    ("hk_keys", "Start / stop keyboard presser"),
    ("hk_record", "Start / stop macro recording"),
    ("hk_play", "Play / stop current macro"),
    ("hk_pixel", "Start / stop trigger"),
    ("hk_stop", "STOP EVERYTHING"),
]

WORKER_LABELS = {"mouse": "Mouse clicker", "keys": "Keyboard presser", "macro": "Macro",
                 "trigger": "Trigger", "idle": "Anti-idle", "bound": "Hotkey macro"}
SCHED_TASKS = [("mouse", "Mouse clicker"), ("keys", "Keyboard presser"), ("macro", "Current macro"),
               ("trigger", "Trigger"), ("idle", "Anti-idle"), ("file", "Macro file")]
FINISH_ACTIONS = [("none", "Do nothing"), ("beep", "Play a sound"), ("notify", "Show a notification"),
                  ("lock", "Lock the PC"), ("sleep", "Sleep the PC (30 s countdown)"),
                  ("shutdown", "Shut down the PC (30 s countdown)")]
STATE_COLORS = {"mouse": "#2e7d32", "keys": "#1565c0", "macro": "#6a1b9a", "record": "#c62828",
                "trigger": "#ef6c00", "idle": "#5d4037", "bound": "#00838f"}


class App:
    def __init__(self, root):
        self.root = root
        root.title(APP_NAME)
        root.geometry("900x760")
        root.minsize(820, 700)
        try:
            from PIL import ImageTk
            self._icon = ImageTk.PhotoImage(make_icon_image(64))
            root.iconphoto(True, self._icon)
        except Exception:
            pass

        self.q = queue.Queue()
        self.mouse = mouse.Controller()
        self.kb = keyboard.Controller()
        self.stats = {"clicks": 0, "keys": 0, "macro_runs": 0, "triggers": 0}
        self.stats_lock = threading.Lock()
        self.cps_samples = deque()
        self.win_rect = (0, 0, 0, 0)
        self.last_color_t = 0.0
        self.last_viz = 0.0
        self.last_sched = 0.0
        self.last_mini = 0.0
        self.hotkey_map = {}
        self.expansions_map = {}
        self.takeover_armed = False
        self.grace_until = 0.0
        self.viz_on = False
        self.vizzer = None
        self.mini = None
        self.mini_pos = None
        self.stop_timers = {}
        self.undo_stack, self.redo_stack = [], []

        self.v = {k: tk.BooleanVar(value=d) if isinstance(d, bool) else tk.StringVar(value=d)
                  for k, d in DEFAULTS.items()}
        self.macro, self.macro_file = [], None
        self.points, self.bindings, self.schedules, self.expansions = [], [], [], []
        self.load_settings()

        self.workers = {
            "mouse": ClickerWorker(self, "mouse", WORKER_LABELS["mouse"]),
            "keys": KeyboardWorker(self, "keys", WORKER_LABELS["keys"]),
            "macro": MacroWorker(self, "macro", WORKER_LABELS["macro"]),
            "trigger": TriggerWorker(self, "trigger", WORKER_LABELS["trigger"]),
            "idle": AntiIdleWorker(self, "idle", WORKER_LABELS["idle"]),
            "bound": MacroWorker(self, "bound", WORKER_LABELS["bound"]),
        }
        self.expander = ExpanderWorker(self, "expand", "Text expander")
        self.cfg_fns = {"mouse": self.mouse_cfg, "keys": self.keys_cfg, "macro": self.macro_cfg,
                        "trigger": self.trigger_cfg, "idle": self.idle_cfg}
        self.recorder = Recorder(self)

        self.build_ui()
        for key, _ in HOTKEY_ACTIONS:
            self.v[key].trace_add("write", lambda *a: self.refresh_hotkeys())
        self.v["topmost"].trace_add("write", lambda *a: root.attributes("-topmost", self.v["topmost"].get()))
        self.v["exp_on"].trace_add("write", lambda *a: self.refresh_expansions())
        self.v["viz"].trace_add("write", lambda *a: self.apply_viz())
        self.v["mini"].trace_add("write", lambda *a: self.apply_mini())
        root.attributes("-topmost", self.v["topmost"].get())
        self.refresh_hotkeys()
        self.refresh_expansions()
        self.apply_viz()
        self.apply_mini()

        self.hub = InputHub(self)
        self.hub.start()
        self.tray = Tray(self)
        root.bind("<Unmap>", self._on_unmap)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.poll()

    # =================================================================== misc
    def post(self, *item):
        self.q.put(item)

    def stat(self, key, n=1):
        with self.stats_lock:
            self.stats[key] += n

    def viz(self, x, y):
        """Called from worker threads after each click."""
        if self.viz_on:
            now = time.perf_counter()
            if now - self.last_viz > 0.03:
                self.last_viz = now
                self.post("viz", x, y)

    def inside_app(self, x, y):
        x1, y1, x2, y2 = self.win_rect
        return x1 <= x <= x2 and y1 <= y <= y2

    def num(self, name, cast=float, minimum=None):
        try:
            val = cast(float(self.v[name].get()))
        except (ValueError, tk.TclError):
            raise ValueError("'%s' is not a valid number" % self.v[name].get())
        if minimum is not None and val < minimum:
            val = minimum
        return val

    def interval(self, p):
        return (self.num(p + "_h", minimum=0) * 3600 + self.num(p + "_m", minimum=0) * 60
                + self.num(p + "_s", minimum=0) + self.num(p + "_ms", minimum=0) / 1000.0)

    def beep(self, up):
        if self.v["sound"].get():
            import winsound
            threading.Thread(target=winsound.Beep, args=(880 if up else 440, 70), daemon=True).start()

    def set_msg(self, text):
        self.msg.set(text)

    def toast(self, text):
        Toast(self.root, text)

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _on_unmap(self, e):
        if e.widget is self.root and self.v["tray"].get() and self.tray.icon and self.root.state() == "iconic":
            self.root.after(10, self.root.withdraw)

    def common_cfg(self):
        target = self.v["target_title"].get().strip() if self.v["target_on"].get() else ""
        return {"target": target, "glide": self.num("glide_ms", minimum=0),
                "start_delay": self.num("start_delay", minimum=0)}

    # =============================================================== building
    def build_ui(self):
        style = ttk.Style()
        style.configure("Start.TButton", font=("Segoe UI", 10, "bold"))
        style.configure("Big.TButton", font=("Segoe UI", 10, "bold"), foreground="#b00020")
        style.configure("Hint.TLabel", foreground="#666")
        style.configure("Treeview", rowheight=22)

        top = ttk.Frame(self.root, padding=(8, 8, 8, 0))
        top.pack(fill="x")
        ttk.Label(top, text=APP_NAME, font=("Segoe UI", 14, "bold")).pack(side="left")
        ttk.Label(top, text="   Profile:").pack(side="left")
        self.profile_var = tk.StringVar()
        self.profile_box = ttk.Combobox(top, textvariable=self.profile_var, state="readonly", width=16,
                                        postcommand=self.refresh_profiles)
        self.profile_box.pack(side="left", padx=4)
        self.profile_box.bind("<<ComboboxSelected>>", lambda e: self.load_profile(self.profile_var.get()))
        ttk.Button(top, text="Save as...", command=self.save_profile).pack(side="left")
        ttk.Button(top, text="Delete", command=self.delete_profile).pack(side="left", padx=4)
        self.stop_all_btn = ttk.Button(top, text="STOP ALL", style="Big.TButton", command=self.stop_all)
        self.stop_all_btn.pack(side="right")
        ttk.Checkbutton(top, text="Always on top", variable=self.v["topmost"]).pack(side="right", padx=10)

        self.nb = nb = ttk.Notebook(self.root)
        nb.pack(fill="both", expand=True, padx=8, pady=8)
        tabs = {}
        for name, title in (("mouse", " Mouse "), ("keys", " Keyboard "), ("macro", " Macros "),
                            ("trigger", " Triggers "), ("sched", " Scheduler "), ("exp", " Text Expander "),
                            ("tools", " Tools "), ("settings", " Hotkeys & Settings ")):
            tabs[name] = ttk.Frame(nb, padding=8)
            nb.add(tabs[name], text=title)
        self.tab_index = {name: i for i, name in enumerate(tabs)}
        self.build_mouse(tabs["mouse"])
        self.build_keys(tabs["keys"])
        self.build_macro(tabs["macro"])
        self.build_trigger(tabs["trigger"])
        self.build_scheduler(tabs["sched"])
        self.build_expander(tabs["exp"])
        self.build_tools(tabs["tools"])
        self.build_settings(tabs["settings"])

        sb = ttk.Frame(self.root, padding=(8, 0, 8, 6))
        sb.pack(fill="x", side="bottom")
        self.pos_var = tk.StringVar(value="X: 0  Y: 0")
        ttk.Label(sb, textvariable=self.pos_var, font=("Consolas", 9), width=18).pack(side="left")
        self.swatch = tk.Label(sb, width=2, bg="#000000", relief="solid", bd=1)
        self.swatch.pack(side="left")
        self.hex_var = tk.StringVar(value="#000000")
        ttk.Label(sb, textvariable=self.hex_var, font=("Consolas", 9), width=9).pack(side="left", padx=(4, 10))
        self.stats_var = tk.StringVar()
        ttk.Label(sb, textvariable=self.stats_var, font=("Consolas", 9)).pack(side="right")

        sb2 = ttk.Frame(self.root, padding=(8, 0, 8, 2))
        sb2.pack(fill="x", side="bottom")
        self.state_labels = {}
        for name, label in (("mouse", "Mouse"), ("keys", "Keys"), ("macro", "Macro"), ("record", "Rec"),
                            ("trigger", "Trigger"), ("idle", "Idle"), ("bound", "Hotkey macro")):
            lb = tk.Label(sb2, text=" %s " % label, bg="#e0e0e0", fg="#555", font=("Segoe UI", 8, "bold"))
            lb.pack(side="left", padx=(0, 4))
            self.state_labels[name] = lb
        self.msg = tk.StringVar(value="Ready.")
        ttk.Label(sb2, textvariable=self.msg, style="Hint.TLabel").pack(side="left", padx=8)

    # ---------------------------------------------------------- form helpers
    def spin(self, parent, var, width=6, frm=0, to=999999, inc=1):
        return ttk.Spinbox(parent, textvariable=self.v[var], from_=frm, to=to, increment=inc, width=width)

    def hint(self, parent, text, **grid):
        lb = ttk.Label(parent, text=text, style="Hint.TLabel", wraplength=780, justify="left")
        if grid:
            lb.grid(**grid)
        else:
            lb.pack(fill="x", anchor="w")
        return lb

    def interval_frame(self, parent, p, title):
        f = ttk.LabelFrame(parent, text=title, padding=8)
        f.pack(fill="x", pady=(0, 6))
        col = 0
        for suffix, label, to in (("_h", "hours", 999), ("_m", "mins", 59), ("_s", "secs", 59), ("_ms", "ms", 999)):
            self.spin(f, p + suffix, width=5, to=to).grid(row=0, column=col, padx=(0, 2))
            ttk.Label(f, text=label).grid(row=0, column=col + 1, padx=(0, 10))
            col += 2
        ttk.Label(f, text="Random +/-").grid(row=0, column=col, padx=(10, 2))
        self.spin(f, p + "_jitter", width=4, to=100).grid(row=0, column=col + 1)
        ttk.Label(f, text="%").grid(row=0, column=col + 2, padx=(2, 0))
        rate = tk.StringVar()
        ttk.Label(f, textvariable=rate, style="Hint.TLabel").grid(row=1, column=0, columnspan=12, sticky="w", pady=(4, 0))

        def update(*_):
            try:
                s = self.interval(p)
                rate.set("= %.3f s between actions  (~%.1f per second)" % (s, 1 / s if s > 0 else float("inf")))
            except ValueError:
                rate.set("invalid number")
        for suffix in ("_h", "_m", "_s", "_ms"):
            self.v[p + suffix].trace_add("write", update)
        update()

    def repeat_frame(self, parent, p, count_label):
        f = ttk.LabelFrame(parent, text="Repeat", padding=8)
        f.pack(fill="x", pady=(0, 6))
        r = self.v[p + "_repeat"]
        ttk.Radiobutton(f, text="Until stopped", variable=r, value="forever").grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(f, text="Fixed number:", variable=r, value="count").grid(row=0, column=1, sticky="w", padx=(16, 4))
        self.spin(f, p + "_count", width=8, frm=1).grid(row=0, column=2)
        ttk.Label(f, text=count_label).grid(row=0, column=3, padx=(4, 0))
        ttk.Radiobutton(f, text="For a duration:", variable=r, value="duration").grid(row=0, column=4, sticky="w", padx=(16, 4))
        self.spin(f, p + "_duration", width=7, frm=1).grid(row=0, column=5)
        ttk.Label(f, text="sec").grid(row=0, column=6, padx=(4, 0))

    def start_stop_row(self, parent, worker, toggle):
        f = ttk.Frame(parent)
        f.pack(fill="x", pady=(6, 0))
        b1 = ttk.Button(f, text="Start", style="Start.TButton", command=toggle)
        b1.pack(side="left", ipadx=20, ipady=4)
        ttk.Button(f, text="Stop", command=lambda: self.workers[worker].stop()).pack(side="left", padx=8, ipadx=10, ipady=4)
        return b1

    def pick(self, mode, callback):
        """Hide the window, show the full-screen picker, restore afterwards."""
        self.root.withdraw()

        def done(*args):
            self.root.deiconify()
            callback(*args)
        self.root.after(200, lambda: ScreenPicker(self.root, mode, done, self.root.deiconify))

    # ------------------------------------------------------------- workers
    def start_worker(self, name, cfg):
        self.grace_until = time.perf_counter() + cfg.get("start_delay", 0) + 1.5
        return self.workers[name].start(cfg)

    def toggle(self, name):
        w = self.workers[name]
        if w.running:
            w.stop()
            return
        self.start_task(name, interactive=True)

    def start_task(self, name, interactive=False, file=None):
        """Start a worker with the current settings of its tab."""
        if self.workers[name if name != "file" else "bound"].running:
            return False
        try:
            if name == "file":
                cfg = dict(self.common_cfg(), actions=read_macro_file(file), loops=1, speed=1.0, loop_delay=0)
                return self.start_worker("bound", cfg)
            cfg = self.cfg_fns[name]()
        except Exception as e:
            if interactive:
                self.root.deiconify()
                messagebox.showerror(APP_NAME, str(e))
            else:
                self.toast("Could not start %s: %s" % (WORKER_LABELS.get(name, name), e))
            return False
        return self.start_worker(name, cfg)

    # ================================================================== mouse
    def build_mouse(self, tab):
        self.interval_frame(tab, "m", "Click interval")

        f = ttk.LabelFrame(tab, text="Click options", padding=8)
        f.pack(fill="x", pady=(0, 6))
        ttk.Label(f, text="Button").grid(row=0, column=0, sticky="w")
        ttk.Combobox(f, textvariable=self.v["m_button"], values=list(BUTTONS), state="readonly", width=8).grid(row=0, column=1, padx=(4, 16))
        ttk.Label(f, text="Click type").grid(row=0, column=2, sticky="w")
        ttk.Combobox(f, textvariable=self.v["m_type"], values=["single", "double", "triple", "hold"],
                     state="readonly", width=8).grid(row=0, column=3, padx=(4, 16))
        ttk.Label(f, text="Hold time (ms)").grid(row=0, column=4, sticky="w")
        self.spin(f, "m_hold", width=6).grid(row=0, column=5, padx=4)

        f = ttk.LabelFrame(tab, text="Click location", padding=8)
        f.pack(fill="x", pady=(0, 6))
        loc = self.v["m_loc"]
        ttk.Radiobutton(f, text="Wherever the cursor is", variable=loc, value="cursor").grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Radiobutton(f, text="Fixed point", variable=loc, value="fixed").grid(row=1, column=0, sticky="w")
        r = ttk.Frame(f)
        r.grid(row=1, column=1, columnspan=3, sticky="w", pady=2)
        ttk.Label(r, text="X").pack(side="left")
        self.spin(r, "m_x", width=6, frm=-99999).pack(side="left", padx=(2, 8))
        ttk.Label(r, text="Y").pack(side="left")
        self.spin(r, "m_y", width=6, frm=-99999).pack(side="left", padx=(2, 8))
        ttk.Button(r, text="Pick", command=self.pick_mouse_point).pack(side="left")

        ttk.Radiobutton(f, text="Random spot in area", variable=loc, value="area").grid(row=2, column=0, sticky="w")
        r = ttk.Frame(f)
        r.grid(row=2, column=1, columnspan=3, sticky="w", pady=2)
        for var, lab in (("m_x1", "X1"), ("m_y1", "Y1"), ("m_x2", "X2"), ("m_y2", "Y2")):
            ttk.Label(r, text=lab).pack(side="left")
            self.spin(r, var, width=6, frm=-99999).pack(side="left", padx=(2, 6))
        ttk.Button(r, text="Select area", command=self.pick_mouse_area).pack(side="left")

        ttk.Radiobutton(f, text="Cycle through points", variable=loc, value="points").grid(row=3, column=0, sticky="nw", pady=(4, 0))
        r = ttk.Frame(f)
        r.grid(row=3, column=1, columnspan=3, sticky="w", pady=(4, 0))
        self.points_list = tk.Listbox(r, height=3, width=22, activestyle="none")
        self.points_list.pack(side="left")
        pb = ttk.Frame(r)
        pb.pack(side="left", padx=6)
        ttk.Button(pb, text="Add point", command=self.add_point).pack(fill="x")
        ttk.Button(pb, text="Remove", command=self.remove_point).pack(fill="x", pady=2)
        ttk.Button(pb, text="Clear", command=self.clear_points).pack(fill="x")
        self.refresh_points()

        r = ttk.Frame(f)
        r.grid(row=4, column=0, columnspan=4, sticky="w", pady=(6, 0))
        ttk.Label(r, text="Random offset +/-").pack(side="left")
        self.spin(r, "m_offset", width=4, to=500).pack(side="left", padx=4)
        ttk.Label(r, text="px  (fixed point / points)   -   smooth human-like movement: Tools tab",
                  style="Hint.TLabel").pack(side="left")

        self.repeat_frame(tab, "m", "clicks")
        self.mouse_btn = self.start_stop_row(tab, "mouse", lambda: self.toggle("mouse"))

    def pick_mouse_point(self):
        def done(x, y):
            self.v["m_x"].set(str(x))
            self.v["m_y"].set(str(y))
            self.v["m_loc"].set("fixed")
        self.pick("point", done)

    def pick_mouse_area(self):
        def done(x1, y1, x2, y2):
            for k, val in zip(("m_x1", "m_y1", "m_x2", "m_y2"), (x1, y1, x2, y2)):
                self.v[k].set(str(val))
            self.v["m_loc"].set("area")
        self.pick("area", done)

    def add_point(self):
        def done(x, y):
            self.points.append((x, y))
            self.refresh_points()
            self.v["m_loc"].set("points")
        self.pick("point", done)

    def remove_point(self):
        for i in reversed(self.points_list.curselection()):
            del self.points[i]
        self.refresh_points()

    def clear_points(self):
        self.points.clear()
        self.refresh_points()

    def refresh_points(self):
        self.points_list.delete(0, "end")
        for i, (x, y) in enumerate(self.points, 1):
            self.points_list.insert("end", "%d.  (%d, %d)" % (i, x, y))

    def mouse_cfg(self):
        c = dict(self.common_cfg(),
                 interval=self.interval("m"), jitter=self.num("m_jitter", minimum=0),
                 button=self.v["m_button"].get(), type=self.v["m_type"].get(),
                 hold=self.num("m_hold", minimum=0) / 1000.0, loc=self.v["m_loc"].get(),
                 x=self.num("m_x", int), y=self.num("m_y", int),
                 x1=self.num("m_x1", int), y1=self.num("m_y1", int),
                 x2=self.num("m_x2", int), y2=self.num("m_y2", int),
                 offset=self.num("m_offset", int, minimum=0), points=list(self.points),
                 repeat=self.v["m_repeat"].get(), count=self.num("m_count", int, minimum=1),
                 duration=self.num("m_duration", minimum=0))
        if c["loc"] == "points" and not c["points"]:
            raise ValueError("Add at least one point to the points list.")
        return c

    # =============================================================== keyboard
    def build_keys(self, tab):
        f = ttk.LabelFrame(tab, text="Mode", padding=8)
        f.pack(fill="x", pady=(0, 6))
        for i, (val, txt) in enumerate((("press", "Press keys repeatedly"), ("hold", "Hold a key down"),
                                        ("text", "Type text repeatedly"))):
            ttk.Radiobutton(f, text=txt, variable=self.v["k_mode"], value=val).grid(row=0, column=i, sticky="w", padx=(0, 20))

        f = ttk.LabelFrame(tab, text="Keys  (press & hold modes)", padding=8)
        f.pack(fill="x", pady=(0, 6))
        ttk.Entry(f, textvariable=self.v["k_keys"], width=44).grid(row=0, column=0, sticky="we")
        ttk.Button(f, text="Add key from keyboard", command=lambda: self.capture_into("k_keys")).grid(row=0, column=1, padx=6)
        ttk.Label(f, text="Hold each press for").grid(row=0, column=2, padx=(6, 2))
        self.spin(f, "k_press", width=5).grid(row=0, column=3)
        ttk.Label(f, text="ms").grid(row=0, column=4, padx=(2, 0))
        self.hint(f, "Comma-separated sequence, pressed one per interval in a cycle. Combos with +.\n"
                     "Examples:  space    |    1, 2, 3, 4    |    ctrl+c, alt+tab, ctrl+v    |    shift+f5, enter",
                  row=1, column=0, columnspan=5, sticky="w", pady=(4, 0))
        f.columnconfigure(0, weight=1)

        f = ttk.LabelFrame(tab, text="Text  (type text mode)", padding=8)
        f.pack(fill="x", pady=(0, 6))
        self.k_text = tk.Text(f, height=3, width=60, wrap="word", font=("Segoe UI", 10))
        self.k_text.insert("1.0", self.v["k_text"].get())
        self.k_text.grid(row=0, column=0, columnspan=4, sticky="we")
        self.k_text.bind("<<Modified>>", self._text_changed)
        ttk.Label(f, text="Delay per character").grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.spin(f, "k_char", width=5).grid(row=1, column=1, sticky="w", pady=(4, 0))
        self.hint(f, "ms   Tokens: {enter} {tab} {esc} {ctrl+a} {wait:500} {loop} {date} {time} {rand:1:100}",
                  row=1, column=2, sticky="w", pady=(4, 0))
        f.columnconfigure(3, weight=1)

        self.interval_frame(tab, "k", "Interval between presses / repetitions")
        self.repeat_frame(tab, "k", "times")
        self.keys_btn = self.start_stop_row(tab, "keys", lambda: self.toggle("keys"))

    def _text_changed(self, _e=None):
        self.v["k_text"].set(self.k_text.get("1.0", "end-1c"))
        self.k_text.edit_modified(False)

    def capture_into(self, var):
        self.set_msg("Press the key or combo to add...")

        def got(combo):
            cur = self.v[var].get().strip()
            self.v[var].set((cur + ", " if cur else "") + combo)
            self.set_msg("Added '%s'." % combo)
        self.hub.capture(got)

    def keys_cfg(self):
        mode = self.v["k_mode"].get()
        c = dict(self.common_cfg(),
                 mode=mode, interval=self.interval("k"), jitter=self.num("k_jitter", minimum=0),
                 press=self.num("k_press", minimum=0) / 1000.0,
                 text=self.v["k_text"].get(), char_delay=self.num("k_char", minimum=0) / 1000.0,
                 repeat=self.v["k_repeat"].get(), count=self.num("k_count", int, minimum=1),
                 duration=self.num("k_duration", minimum=0))
        if mode != "text":
            c["seq"] = parse_sequence(self.v["k_keys"].get())
        elif not c["text"]:
            raise ValueError("Enter some text to type.")
        if c["interval"] == 0 and c["repeat"] == "forever" and mode == "text":
            raise ValueError("Use an interval above 0 for endless typing.")
        return c

    # ================================================================= macros
    def build_macro(self, tab):
        bar = ttk.Frame(tab)
        bar.pack(fill="x")
        self.rec_btn = ttk.Button(bar, text="Record", style="Start.TButton", command=self.toggle_record)
        self.rec_btn.pack(side="left", ipady=3)
        self.play_btn = ttk.Button(bar, text="Play", style="Start.TButton", command=self.toggle_play)
        self.play_btn.pack(side="left", padx=6, ipady=3)
        ttk.Button(bar, text="Stop", command=self.stop_macro).pack(side="left", ipady=3)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=10)
        for txt, cmd in (("New", self.macro_new), ("Open...", self.macro_open),
                         ("Save", self.macro_save), ("Save as...", self.macro_save_as)):
            ttk.Button(bar, text=txt, command=cmd, width=9).pack(side="left", padx=1)
        self.macro_name = tk.StringVar()
        ttk.Label(tab, textvariable=self.macro_name, style="Hint.TLabel").pack(fill="x", pady=(4, 2))

        mid = ttk.Frame(tab)
        mid.pack(fill="both", expand=True)
        cols = ("n", "delay", "action", "details")
        self.tree = tree = ttk.Treeview(mid, columns=cols, show="headings", selectmode="extended")
        for c, txt, w, st in (("n", "#", 45, False), ("delay", "Delay (ms)", 80, False),
                              ("action", "Step", 160, False), ("details", "Details", 320, True)):
            tree.heading(c, text=txt)
            tree.column(c, width=w, stretch=st, anchor="w")
        tree.tag_configure("label", background="#fff3cd", font=("Segoe UI", 9, "bold"))
        tree.tag_configure("flow", foreground="#6a1b9a")
        ys = ttk.Scrollbar(mid, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=ys.set)
        tree.pack(side="left", fill="both", expand=True)
        ys.pack(side="left", fill="y")
        tree.bind("<Double-1>", lambda e: self.edit_action())
        tree.bind("<Delete>", lambda e: self.delete_actions())
        tree.bind("<Control-z>", lambda e: self.undo())
        tree.bind("<Control-y>", lambda e: self.redo())

        side = ttk.Frame(mid)
        side.pack(side="left", fill="y", padx=(8, 0))
        add = ttk.Menubutton(side, text="+ Add step")
        menu = tk.Menu(add, tearoff=False)
        for group, items in ACTION_GROUPS:
            sub = tk.Menu(menu, tearoff=False)
            for t, label in items:
                sub.add_command(label=label, command=lambda t=t: self.add_action(t))
            menu.add_cascade(label=group, menu=sub)
        add["menu"] = menu
        add.pack(fill="x", pady=(0, 4))
        for txt, cmd in (("Edit", self.edit_action), ("Duplicate", self.duplicate_actions),
                         ("Delete", self.delete_actions), ("Move up", lambda: self.move_actions(-1)),
                         ("Move down", lambda: self.move_actions(1)), (None, None),
                         ("Undo  (Ctrl+Z)", self.undo), ("Redo  (Ctrl+Y)", self.redo), (None, None),
                         ("Remove moves", self.strip_moves), ("Delays / pauses...", self.scale_delays),
                         ("Clear all", self.clear_macro)):
            if txt is None:
                ttk.Separator(side).pack(fill="x", pady=6)
            else:
                ttk.Button(side, text=txt, command=cmd).pack(fill="x", pady=1)

        opt = ttk.LabelFrame(tab, text="Playback & recording", padding=8)
        opt.pack(fill="x", pady=(6, 0))
        ttk.Label(opt, text="Loops (0 = forever)").grid(row=0, column=0, sticky="w")
        self.spin(opt, "mac_loops", width=6).grid(row=0, column=1, padx=(4, 14))
        ttk.Label(opt, text="Speed x").grid(row=0, column=2, sticky="w")
        self.spin(opt, "mac_speed", width=5, frm=0.1, to=20, inc=0.25).grid(row=0, column=3, padx=(4, 14))
        ttk.Label(opt, text="Pause between loops (s)").grid(row=0, column=4, sticky="w")
        self.spin(opt, "mac_loop_delay", width=5, inc=0.5).grid(row=0, column=5, padx=4)
        r = ttk.Frame(opt)
        r.grid(row=1, column=0, columnspan=6, sticky="w", pady=(6, 0))
        ttk.Checkbutton(r, text="Record mouse movement", variable=self.v["mac_rec_moves"]).pack(side="left")
        ttk.Label(r, text="   min. gap between recorded moves (ms)").pack(side="left")
        self.spin(r, "mac_move_ms", width=5).pack(side="left", padx=4)
        self.hint(opt, "Logic: add a Label, then 'Go to label' to loop; 'If pixel/image' to branch; "
                       "'Read next line from file' fills {line} {col1} {col2}... for typing CSV data. "
                       "Clicks on this window are never recorded.",
                  row=2, column=0, columnspan=6, sticky="w", pady=(6, 0))
        self.refresh_tree()

    def refresh_tree(self, select=None):
        tree = self.tree
        tree.delete(*tree.get_children())
        flow = {"goto", "if_pixel", "if_image", "stop", "wait_pixel", "wait_image", "call", "next_line"}
        for i, a in enumerate(self.macro):
            tag = ("label",) if a["type"] == "label" else ("flow",) if a["type"] in flow else ()
            tree.insert("", "end", iid=str(i), tags=tag, values=(
                i + 1, a.get("delay", 0), ACTION_LABELS.get(a["type"], a["type"]), describe(a)))
        if select:
            sel = [str(i) for i in select if 0 <= i < len(self.macro)]
            if sel:
                tree.selection_set(sel)
                tree.see(sel[0])
        total = sum(a.get("delay", 0) for a in self.macro) / 1000.0
        name = os.path.basename(self.macro_file) if self.macro_file else "unsaved macro"
        self.macro_name.set("%s  -  %d steps, ~%.1f s of delays per run" % (name, len(self.macro), total))

    def selected(self):
        return sorted(int(i) for i in self.tree.selection())

    def macro_busy(self):
        if self.recorder.active or self.workers["macro"].running:
            messagebox.showinfo(APP_NAME, "Stop recording/playback first.")
            return True
        return False

    def push_undo(self):
        self.undo_stack.append(json.dumps(self.macro))
        del self.undo_stack[:-100]
        self.redo_stack.clear()

    def undo(self):
        if self.undo_stack and not self.macro_busy():
            self.redo_stack.append(json.dumps(self.macro))
            self.macro = json.loads(self.undo_stack.pop())
            self.refresh_tree()

    def redo(self):
        if self.redo_stack and not self.macro_busy():
            self.undo_stack.append(json.dumps(self.macro))
            self.macro = json.loads(self.redo_stack.pop())
            self.refresh_tree()

    def add_action(self, t):
        if self.macro_busy():
            return
        d = ActionDialog(self, dict(NEW_ACTION[t], type=t))
        if d.result:
            self.push_undo()
            sel = self.selected()
            pos = sel[-1] + 1 if sel else len(self.macro)
            self.macro.insert(pos, d.result)
            self.refresh_tree([pos])

    def edit_action(self):
        sel = self.selected()
        if not sel or self.macro_busy():
            return
        d = ActionDialog(self, self.macro[sel[0]])
        if d.result:
            self.push_undo()
            self.macro[sel[0]] = d.result
            self.refresh_tree([sel[0]])

    def duplicate_actions(self):
        sel = self.selected()
        if not sel or self.macro_busy():
            return
        self.push_undo()
        copies = [dict(self.macro[i]) for i in sel]
        pos = sel[-1] + 1
        self.macro[pos:pos] = copies
        self.refresh_tree(range(pos, pos + len(copies)))

    def delete_actions(self):
        sel = self.selected()
        if not sel or self.macro_busy():
            return
        self.push_undo()
        for i in reversed(sel):
            del self.macro[i]
        self.refresh_tree([min(sel[0], len(self.macro) - 1)])

    def move_actions(self, d):
        sel = self.selected()
        if not sel or self.macro_busy():
            return
        if (d < 0 and sel[0] == 0) or (d > 0 and sel[-1] == len(self.macro) - 1):
            return
        self.push_undo()
        for i in (sel if d < 0 else list(reversed(sel))):
            self.macro[i], self.macro[i + d] = self.macro[i + d], self.macro[i]
        self.refresh_tree([i + d for i in sel])

    def strip_moves(self):
        if self.macro_busy():
            return
        self.push_undo()
        out, carry = [], 0
        for a in self.macro:  # keep total timing by carrying removed delays forward
            if a["type"] == "move":
                carry += a.get("delay", 0)
                continue
            out.append(dict(a, delay=a.get("delay", 0) + carry))
            carry = 0
        removed = len(self.macro) - len(out)
        self.macro = out
        self.refresh_tree()
        self.set_msg("Removed %d move steps." % removed)

    def scale_delays(self):
        if self.macro_busy() or not self.macro:
            return
        top = tk.Toplevel(self.root)
        top.title("Delays")
        top.transient(self.root)
        top.resizable(False, False)
        fr = ttk.Frame(top, padding=12)
        fr.pack()
        factor, fixed, cap = tk.StringVar(value="1.0"), tk.StringVar(), tk.StringVar()
        rows = (("Multiply delays by (0.5 = twice as fast):", factor),
                ("Or set every delay to (ms, blank = ignore):", fixed),
                ("Shorten pauses longer than (ms, blank = ignore):", cap))
        for r, (txt, var) in enumerate(rows):
            ttk.Label(fr, text=txt).grid(row=r * 2, column=0, columnspan=2, sticky="w", pady=(6 if r else 0, 0))
            ttk.Entry(fr, textvariable=var, width=10).grid(row=r * 2 + 1, column=0, sticky="w", pady=2)
        only_sel = tk.BooleanVar(value=bool(self.selected()))
        ttk.Checkbutton(fr, text="Only selected steps", variable=only_sel).grid(row=6, column=0, columnspan=2, sticky="w", pady=(6, 0))

        def apply():
            try:
                f = float(factor.get() or 1)
                fx = int(float(fixed.get())) if fixed.get().strip() else None
                cp = int(float(cap.get())) if cap.get().strip() else None
            except ValueError:
                messagebox.showerror(APP_NAME, "Enter numbers.", parent=top)
                return
            self.push_undo()
            idx = self.selected() if only_sel.get() else range(len(self.macro))
            for i in idx:
                a = self.macro[i]
                d = fx if fx is not None else int(round(a.get("delay", 0) * f))
                if cp is not None:
                    d = min(d, cp)
                a["delay"] = max(0, d)
            top.destroy()
            self.refresh_tree(list(idx) if only_sel.get() else None)
        ttk.Button(fr, text="Apply", command=apply).grid(row=7, column=0, sticky="w", pady=(10, 0))
        ttk.Button(fr, text="Cancel", command=top.destroy).grid(row=7, column=1, sticky="e", pady=(10, 0))
        top.grab_set()

    def clear_macro(self):
        if self.macro_busy() or not self.macro:
            return
        if messagebox.askyesno(APP_NAME, "Delete all %d steps?" % len(self.macro)):
            self.push_undo()
            self.macro = []
            self.refresh_tree()

    def macro_new(self):
        if self.macro_busy():
            return
        self.push_undo()
        self.macro, self.macro_file = [], None
        self.refresh_tree()

    def macro_open(self):
        if self.macro_busy():
            return
        os.makedirs(MACRO_DIR, exist_ok=True)
        path = filedialog.askopenfilename(initialdir=MACRO_DIR, filetypes=[("Macro", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            actions = read_macro_file(path)
        except Exception as e:
            messagebox.showerror(APP_NAME, "Could not open macro:\n%s" % e)
            return
        self.push_undo()
        self.macro, self.macro_file = actions, path
        self.refresh_tree()

    def macro_save(self):
        if not self.macro_file:
            return self.macro_save_as()
        try:
            write_macro_file(self.macro_file, self.macro)
            self.set_msg("Saved %s" % os.path.basename(self.macro_file))
        except OSError as e:
            messagebox.showerror(APP_NAME, "Could not save:\n%s" % e)
        self.refresh_tree()

    def macro_save_as(self):
        os.makedirs(MACRO_DIR, exist_ok=True)
        path = filedialog.asksaveasfilename(initialdir=MACRO_DIR, defaultextension=".json",
                                            filetypes=[("Macro", "*.json")])
        if path:
            self.macro_file = path
            self.macro_save()

    def toggle_record(self):
        if self.recorder.active:
            events = self.recorder.stop()
            self.push_undo()
            self.macro, self.macro_file = events, None
            self.refresh_tree()
            self.set_msg("Recorded %d steps." % len(events))
            self.update_states()
            self.beep(False)
            return
        if self.workers["macro"].running:
            self.set_msg("Stop playback before recording.")
            return
        try:
            move_ms = self.num("mac_move_ms", minimum=0)
        except ValueError as e:
            messagebox.showerror(APP_NAME, str(e))
            return
        self.nb.select(self.tab_index["macro"])
        self.recorder.start(self.v["mac_rec_moves"].get(), move_ms)
        self.set_msg("Recording... press %s to stop." % pretty_combo(normalize_hotkey(self.v["hk_record"].get())))
        self.update_states()
        self.beep(True)

    def macro_cfg(self):
        if not self.macro:
            raise ValueError("The macro is empty. Record it or add steps first.")
        validate_macro(self.macro)
        return dict(self.common_cfg(), actions=[dict(a) for a in self.macro],
                    loops=self.num("mac_loops", int, minimum=0), speed=self.num("mac_speed", minimum=0.01),
                    loop_delay=self.num("mac_loop_delay", minimum=0))

    def toggle_play(self):
        if self.recorder.active:
            self.set_msg("Stop recording before playing.")
            return
        self.toggle("macro")

    def stop_macro(self):
        if self.recorder.active:
            self.toggle_record()
        self.workers["macro"].stop()

    # =============================================================== triggers
    def build_trigger(self, tab):
        self.hint(tab, "Watch the screen and react: click a button the moment it appears, press a key when a "
                       "health bar turns red, continue when a loading screen ends...")
        f = ttk.LabelFrame(tab, text="Watch", padding=8)
        f.pack(fill="x", pady=(6, 6))
        mode = self.v["t_mode"]
        ttk.Radiobutton(f, text="A pixel's color", variable=mode, value="pixel").grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(f, text="An image on screen", variable=mode, value="image").grid(row=3, column=0, sticky="w", pady=(10, 0))

        r = ttk.Frame(f)
        r.grid(row=1, column=0, columnspan=6, sticky="w", padx=(22, 0))
        ttk.Label(r, text="X").pack(side="left")
        self.spin(r, "p_x", width=6, frm=-99999).pack(side="left", padx=(2, 8))
        ttk.Label(r, text="Y").pack(side="left")
        self.spin(r, "p_y", width=6, frm=-99999).pack(side="left", padx=(2, 8))
        ttk.Button(r, text="Pick point + grab color", command=self.pick_pixel).pack(side="left", padx=4)
        ttk.Button(r, text="Grab color now", command=self.grab_pixel_color).pack(side="left")
        r = ttk.Frame(f)
        r.grid(row=2, column=0, columnspan=6, sticky="w", padx=(22, 0), pady=(4, 0))
        ttk.Label(r, text="Color").pack(side="left")
        ttk.Entry(r, textvariable=self.v["p_color"], width=9).pack(side="left", padx=4)
        self.p_swatch = tk.Label(r, width=3, relief="solid", bd=1)
        self.p_swatch.pack(side="left", padx=(0, 10))
        ttk.Label(r, text="Tolerance").pack(side="left")
        self.spin(r, "p_tol", width=4, to=255).pack(side="left", padx=4)
        self.p_live = tk.StringVar(value="Now: -")
        ttk.Label(r, textvariable=self.p_live, font=("Consolas", 9)).pack(side="left", padx=10)
        self.v["p_color"].trace_add("write", lambda *a: self._update_p_swatch())
        self._update_p_swatch()

        r = ttk.Frame(f)
        r.grid(row=4, column=0, columnspan=6, sticky="w", padx=(22, 0))
        ttk.Label(r, text="Image").pack(side="left")
        ttk.Entry(r, textvariable=self.v["t_image"], width=42).pack(side="left", padx=4)
        ttk.Button(r, text="Capture from screen", command=self.capture_trigger_image).pack(side="left")
        ttk.Button(r, text="Browse", command=self.browse_trigger_image).pack(side="left", padx=4)
        ttk.Button(r, text="Test", command=self.test_trigger_image).pack(side="left")
        r = ttk.Frame(f)
        r.grid(row=5, column=0, columnspan=6, sticky="w", padx=(22, 0), pady=(4, 0))
        ttk.Label(r, text="Confidence").pack(side="left")
        self.spin(r, "t_conf", width=5, frm=0.5, to=1.0, inc=0.01).pack(side="left", padx=(4, 12))
        ttk.Checkbutton(r, text="Only search area", variable=self.v["t_region_on"]).pack(side="left")
        for var in ("t_x1", "t_y1", "t_x2", "t_y2"):
            self.spin(r, var, width=5, frm=-99999).pack(side="left", padx=1)
        ttk.Button(r, text="Select", command=self.pick_trigger_area).pack(side="left", padx=4)

        r = ttk.Frame(f)
        r.grid(row=6, column=0, columnspan=6, sticky="w", pady=(10, 0))
        ttk.Radiobutton(r, text="Act when it matches / appears", variable=self.v["p_cond"], value="match").pack(side="left")
        ttk.Radiobutton(r, text="Act when it differs / is missing", variable=self.v["p_cond"], value="differs").pack(side="left", padx=12)

        f = ttk.LabelFrame(tab, text="Then", padding=8)
        f.pack(fill="x", pady=(0, 6))
        a = self.v["p_action"]
        ttk.Radiobutton(f, text="Left-click the pixel / the found image", variable=a, value="click_point").grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(f, text="Left-click where the cursor is", variable=a, value="click_cursor").grid(row=1, column=0, sticky="w")
        ttk.Radiobutton(f, text="Press keys:", variable=a, value="keys").grid(row=2, column=0, sticky="w")
        r = ttk.Frame(f)
        r.grid(row=2, column=1, sticky="w")
        ttk.Entry(r, textvariable=self.v["p_keys"], width=26).pack(side="left")
        ttk.Button(r, text="Add key", command=lambda: self.capture_into("p_keys")).pack(side="left", padx=4)
        ttk.Radiobutton(f, text="Play the current macro (Macros tab)", variable=a, value="macro").grid(row=3, column=0, columnspan=2, sticky="w")

        f = ttk.LabelFrame(tab, text="Timing", padding=8)
        f.pack(fill="x", pady=(0, 6))
        ttk.Label(f, text="Check every (ms)").grid(row=0, column=0)
        self.spin(f, "p_check", width=6, frm=1).grid(row=0, column=1, padx=(4, 16))
        ttk.Label(f, text="Cooldown after acting (ms)").grid(row=0, column=2)
        self.spin(f, "p_cooldown", width=6).grid(row=0, column=3, padx=(4, 16))
        ttk.Checkbutton(f, text="Stop after first trigger", variable=self.v["p_once"]).grid(row=0, column=4)
        self.trigger_btn = self.start_stop_row(tab, "trigger", lambda: self.toggle("trigger"))

    def _update_p_swatch(self):
        try:
            self.p_swatch.configure(bg=rgb_to_hex(hex_to_rgb(self.v["p_color"].get())))
        except (ValueError, tk.TclError):
            pass

    def grab_pixel_color(self):
        try:
            rgb = get_pixel(self.num("p_x", int), self.num("p_y", int))
        except ValueError as e:
            messagebox.showerror(APP_NAME, str(e))
            return
        if rgb:
            self.v["p_color"].set(rgb_to_hex(rgb))

    def pick_pixel(self):
        def done(x, y):
            self.v["p_x"].set(str(x))
            self.v["p_y"].set(str(y))
            self.v["t_mode"].set("pixel")
            self.root.after(250, self.grab_pixel_color)
        self.pick("point", done)

    def capture_trigger_image(self):
        self.root.withdraw()

        def saved(path):
            self.root.deiconify()
            self.v["t_image"].set(path)
            self.v["t_mode"].set("image")
        self.root.after(200, lambda: capture_image_dialog(self.root, saved, self.root.deiconify))

    def browse_trigger_image(self):
        path = filedialog.askopenfilename(filetypes=[("Images", "*.png;*.jpg;*.bmp")])
        if path:
            self.v["t_image"].set(path)
            self.v["t_mode"].set("image")

    def pick_trigger_area(self):
        def done(x1, y1, x2, y2):
            for k, val in zip(("t_x1", "t_y1", "t_x2", "t_y2"), (x1, y1, x2, y2)):
                self.v[k].set(str(val))
            self.v["t_region_on"].set(True)
        self.pick("area", done)

    def trigger_region(self):
        if not self.v["t_region_on"].get():
            return None
        return tuple(self.num(k, int) for k in ("t_x1", "t_y1", "t_x2", "t_y2"))

    def test_trigger_image(self):
        try:
            t0 = time.perf_counter()
            r = oc_vision.find_image(self.v["t_image"].get(), self.num("t_conf"), self.trigger_region())
            ms = (time.perf_counter() - t0) * 1000
        except Exception as e:
            messagebox.showerror(APP_NAME, str(e))
            return
        if r:
            if self.vizzer:
                self.vizzer.show(r[0], r[1])
            messagebox.showinfo(APP_NAME, "Found at (%d, %d), match %.0f%%  (search took %.0f ms)" % (r[0], r[1], r[2] * 100, ms))
        else:
            messagebox.showinfo(APP_NAME, "Not found on screen (took %.0f ms). Lower the confidence or re-capture." % ms)

    def trigger_cfg(self):
        mode = self.v["t_mode"].get()
        c = dict(self.common_cfg(),
                 mode=mode, x=self.num("p_x", int), y=self.num("p_y", int), color=self.v["p_color"].get(),
                 tol=self.num("p_tol", int, minimum=0), cond=self.v["p_cond"].get(),
                 image=self.v["t_image"].get(), confidence=self.num("t_conf", minimum=0.1),
                 region=self.trigger_region(),
                 check=self.num("p_check", minimum=1) / 1000.0, cooldown=self.num("p_cooldown", minimum=0) / 1000.0,
                 once=self.v["p_once"].get(), action=self.v["p_action"].get())
        hex_to_rgb(c["color"])
        if mode == "image":
            if not os.path.exists(c["image"]):
                raise ValueError("Capture or choose the image to look for.")
            if not oc_vision.available():
                oc_vision._libs()
        if c["action"] == "keys":
            c["seq"] = parse_sequence(self.v["p_keys"].get())
        if c["action"] == "macro":
            if not self.macro:
                raise ValueError("The current macro is empty.")
            validate_macro(self.macro)
            c["actions"] = [dict(a) for a in self.macro]
        return c

    # ============================================================== scheduler
    def build_scheduler(self, tab):
        self.hint(tab, "Start tasks automatically. A task uses the settings currently on its tab. "
                       "The app must be running (it can sit in the tray).")
        f = ttk.Frame(tab)
        f.pack(fill="both", expand=True, pady=(6, 0))
        cols = ("on", "task", "when", "stop", "next")
        self.sched_tree = t = ttk.Treeview(f, columns=cols, show="headings", height=10)
        for c, txt, w, st in (("on", "On", 40, False), ("task", "Task", 200, True), ("when", "When", 170, False),
                              ("stop", "Stop after", 90, False), ("next", "Next run", 140, False)):
            t.heading(c, text=txt)
            t.column(c, width=w, stretch=st)
        t.pack(side="left", fill="both", expand=True)
        t.bind("<Double-1>", lambda e: self.edit_schedule())
        side = ttk.Frame(f)
        side.pack(side="left", fill="y", padx=(8, 0))
        for txt, cmd in (("Add...", self.add_schedule), ("Edit...", self.edit_schedule),
                         ("Remove", self.remove_schedule), ("Enable / disable", self.toggle_schedule),
                         ("Run now", self.run_schedule_now)):
            ttk.Button(side, text=txt, command=cmd).pack(fill="x", pady=1)
        self.refresh_schedules()

    def sched_task_name(self, s):
        if s["task"] == "file":
            return "Macro file: %s" % os.path.basename(s.get("file", ""))
        return dict(SCHED_TASKS).get(s["task"], s["task"])

    def sched_next_time(self, s):
        now = datetime.datetime.now()
        if s["mode"] == "every":
            nxt = s.get("_next")
            if nxt is None:
                nxt = s["_next"] = time.time() + s["minutes"] * 60
            return datetime.datetime.fromtimestamp(nxt)
        hh, mm = (int(x) for x in s["time"].split(":"))
        cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= now - datetime.timedelta(seconds=59) or s.get("last") == cand.strftime("%Y-%m-%d %H:%M"):
            cand += datetime.timedelta(days=1)
        return cand

    def refresh_schedules(self):
        t = self.sched_tree
        t.delete(*t.get_children())
        for i, s in enumerate(self.schedules):
            when = {"daily": "Every day at %s" % s.get("time"), "once": "Once at %s" % s.get("time"),
                    "every": "Every %s min" % s.get("minutes")}[s["mode"]]
            nxt = self.sched_next_time(s).strftime("%a %H:%M:%S") if s.get("enabled") else "-"
            t.insert("", "end", iid=str(i), values=("yes" if s.get("enabled") else "no", self.sched_task_name(s), when,
                                                    "%s min" % s["stop_after"] if s.get("stop_after") else "-", nxt))

    def schedule_dialog(self, s=None):
        s = dict(s or {"task": "mouse", "mode": "daily", "time": "09:00", "minutes": 30, "stop_after": 0,
                       "enabled": True, "file": ""})
        top = tk.Toplevel(self.root)
        top.title("Scheduled task")
        top.transient(self.root)
        top.resizable(False, False)
        fr = ttk.Frame(top, padding=12)
        fr.pack()
        labels = [l for _, l in SCHED_TASKS]
        task = tk.StringVar(value=dict(SCHED_TASKS)[s["task"]])
        file = tk.StringVar(value=s.get("file", ""))
        mode = tk.StringVar(value=s["mode"])
        at = tk.StringVar(value=s.get("time", "09:00"))
        mins = tk.StringVar(value=str(s.get("minutes", 30)))
        stop = tk.StringVar(value=str(s.get("stop_after", 0)))
        ttk.Label(fr, text="Task").grid(row=0, column=0, sticky="w")
        ttk.Combobox(fr, textvariable=task, values=labels, state="readonly", width=20).grid(row=0, column=1, sticky="w", padx=6)
        ttk.Label(fr, text="Macro file").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(fr, textvariable=file, width=30).grid(row=1, column=1, sticky="w", padx=6)
        ttk.Button(fr, text="Browse", command=lambda: file.set(filedialog.askopenfilename(
            parent=top, initialdir=MACRO_DIR, filetypes=[("Macro", "*.json")]) or file.get())).grid(row=1, column=2)
        ttk.Radiobutton(fr, text="Every day at", variable=mode, value="daily").grid(row=2, column=0, sticky="w", pady=(8, 0))
        ttk.Radiobutton(fr, text="Once at", variable=mode, value="once").grid(row=3, column=0, sticky="w")
        ttk.Entry(fr, textvariable=at, width=7).grid(row=2, column=1, rowspan=2, sticky="w", padx=6)
        ttk.Label(fr, text="(HH:MM, 24h)", style="Hint.TLabel").grid(row=2, column=1, rowspan=2, sticky="w", padx=(70, 0))
        ttk.Radiobutton(fr, text="Every N minutes", variable=mode, value="every").grid(row=4, column=0, sticky="w", pady=(4, 0))
        ttk.Entry(fr, textvariable=mins, width=7).grid(row=4, column=1, sticky="w", padx=6, pady=(4, 0))
        ttk.Label(fr, text="Stop it after (minutes, 0 = let it finish)").grid(row=5, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Entry(fr, textvariable=stop, width=7).grid(row=5, column=2, sticky="w", pady=(10, 0))
        result = {}

        def ok():
            key = {l: k for k, l in SCHED_TASKS}[task.get()]
            try:
                if mode.get() in ("daily", "once"):
                    hh, mm = (int(x) for x in at.get().strip().split(":"))
                    if not (0 <= hh < 24 and 0 <= mm < 60):
                        raise ValueError
                    tstr = "%02d:%02d" % (hh, mm)
                else:
                    tstr = at.get()
                m = max(1, int(float(mins.get())))
                st = max(0, float(stop.get() or 0))
            except ValueError:
                messagebox.showerror(APP_NAME, "Check the time (HH:MM) and the numbers.", parent=top)
                return
            if key == "file" and not os.path.exists(file.get()):
                messagebox.showerror(APP_NAME, "Choose the macro file.", parent=top)
                return
            result.update(task=key, file=file.get(), mode=mode.get(), time=tstr, minutes=m, stop_after=st,
                          enabled=s.get("enabled", True), last="")
            top.destroy()
        b = ttk.Frame(fr)
        b.grid(row=6, column=0, columnspan=3, sticky="e", pady=(12, 0))
        ttk.Button(b, text="OK", command=ok).pack(side="left", padx=4)
        ttk.Button(b, text="Cancel", command=top.destroy).pack(side="left")
        top.grab_set()
        self.root.wait_window(top)
        return result or None

    def sched_sel(self):
        return sorted(int(i) for i in self.sched_tree.selection())

    def add_schedule(self):
        s = self.schedule_dialog()
        if s:
            self.schedules.append(s)
            self.refresh_schedules()

    def edit_schedule(self):
        sel = self.sched_sel()
        if sel:
            s = self.schedule_dialog(self.schedules[sel[0]])
            if s:
                self.schedules[sel[0]] = s
                self.refresh_schedules()

    def remove_schedule(self):
        for i in reversed(self.sched_sel()):
            del self.schedules[i]
        self.refresh_schedules()

    def toggle_schedule(self):
        for i in self.sched_sel():
            s = self.schedules[i]
            s["enabled"] = not s.get("enabled")
            s.pop("_next", None)
        self.refresh_schedules()

    def run_schedule_now(self):
        for i in self.sched_sel():
            self.fire_schedule(self.schedules[i])

    def fire_schedule(self, s):
        name = s["task"]
        if self.start_task(name, file=s.get("file")):
            self.toast("Scheduled start: %s" % self.sched_task_name(s))
            if s.get("stop_after"):
                self.stop_timers["bound" if name == "file" else name] = time.time() + s["stop_after"] * 60

    def check_schedules(self):
        now = datetime.datetime.now()
        key = now.strftime("%Y-%m-%d %H:%M")
        changed = False
        for s in self.schedules:
            if not s.get("enabled"):
                continue
            if s["mode"] == "every":
                if s.get("_next") is None:
                    s["_next"] = time.time() + s["minutes"] * 60
                if time.time() >= s["_next"]:
                    s["_next"] = time.time() + s["minutes"] * 60
                    self.fire_schedule(s)
                    changed = True
            elif now.strftime("%H:%M") == s["time"] and s.get("last") != key:
                s["last"] = key
                if s["mode"] == "once":
                    s["enabled"] = False
                self.fire_schedule(s)
                changed = True
        for name, t in list(self.stop_timers.items()):
            if time.time() >= t:
                del self.stop_timers[name]
                if self.workers[name].running:
                    self.workers[name].stop()
                    self.toast("Scheduled stop: %s" % WORKER_LABELS[name])
        if changed:
            self.refresh_schedules()

    # =========================================================== text expander
    def build_expander(self, tab):
        top = ttk.Frame(tab)
        top.pack(fill="x")
        ttk.Checkbutton(top, text="Text expander enabled", variable=self.v["exp_on"]).pack(side="left")
        self.hint(tab, "Type an abbreviation anywhere (e.g. ;sig) and it is replaced with the full text. "
                       "The replacement can use {enter} {tab} {date} {time} {date:%d.%m.%Y} {rand:1:100} tokens. "
                       "Tip: start abbreviations with a symbol like ; so they never trigger by accident.")
        f = ttk.Frame(tab)
        f.pack(fill="both", expand=True, pady=(6, 0))
        self.exp_tree = t = ttk.Treeview(f, columns=("abbr", "text"), show="headings")
        t.heading("abbr", text="Abbreviation")
        t.heading("text", text="Replaced with")
        t.column("abbr", width=140, stretch=False)
        t.column("text", width=500)
        t.pack(side="left", fill="both", expand=True)
        t.bind("<Double-1>", lambda e: self.edit_expansion())
        side = ttk.Frame(f)
        side.pack(side="left", fill="y", padx=(8, 0))
        ttk.Button(side, text="Add...", command=self.add_expansion).pack(fill="x")
        ttk.Button(side, text="Edit...", command=self.edit_expansion).pack(fill="x", pady=2)
        ttk.Button(side, text="Remove", command=self.remove_expansion).pack(fill="x")
        if not self.expansions:
            self.expansions = [{"abbr": ";date", "text": "{date}"},
                               {"abbr": ";shrug", "text": "¯\\_(ツ)_/¯"}]
        self.refresh_expansions()

    def refresh_expansions(self):
        if hasattr(self, "exp_tree"):
            self.exp_tree.delete(*self.exp_tree.get_children())
            for i, e in enumerate(self.expansions):
                self.exp_tree.insert("", "end", iid=str(i), values=(e["abbr"], e["text"].replace("\n", " ↵ ")))
        self.expansions_map = ({e["abbr"]: e["text"] for e in self.expansions if e.get("abbr")}
                               if self.v["exp_on"].get() else {})

    def expansion_dialog(self, e=None):
        e = e or {"abbr": ";", "text": ""}
        top = tk.Toplevel(self.root)
        top.title("Text expansion")
        top.transient(self.root)
        fr = ttk.Frame(top, padding=12)
        fr.pack(fill="both", expand=True)
        abbr = tk.StringVar(value=e["abbr"])
        ttk.Label(fr, text="Abbreviation").grid(row=0, column=0, sticky="w")
        ttk.Entry(fr, textvariable=abbr, width=20).grid(row=0, column=1, sticky="w", padx=6)
        ttk.Label(fr, text="Replace with").grid(row=1, column=0, sticky="nw", pady=(6, 0))
        txt = tk.Text(fr, width=50, height=6, wrap="word", font=("Segoe UI", 10))
        txt.insert("1.0", e["text"])
        txt.grid(row=1, column=1, padx=6, pady=(6, 0))
        res = {}

        def ok():
            a = abbr.get()
            if len(a.strip()) < 2:
                messagebox.showerror(APP_NAME, "Use at least 2 characters.", parent=top)
                return
            res.update(abbr=a, text=txt.get("1.0", "end-1c"))
            top.destroy()
        b = ttk.Frame(fr)
        b.grid(row=2, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(b, text="OK", command=ok).pack(side="left", padx=4)
        ttk.Button(b, text="Cancel", command=top.destroy).pack(side="left")
        top.grab_set()
        self.root.wait_window(top)
        return res or None

    def add_expansion(self):
        e = self.expansion_dialog()
        if e:
            self.expansions.append(e)
            self.refresh_expansions()

    def edit_expansion(self):
        sel = [int(i) for i in self.exp_tree.selection()]
        if sel:
            e = self.expansion_dialog(self.expansions[sel[0]])
            if e:
                self.expansions[sel[0]] = e
                self.refresh_expansions()

    def remove_expansion(self):
        for i in sorted((int(i) for i in self.exp_tree.selection()), reverse=True):
            del self.expansions[i]
        self.refresh_expansions()

    # ================================================================== tools
    def build_tools(self, tab):
        f = ttk.LabelFrame(tab, text="Window targeting", padding=8)
        f.pack(fill="x", pady=(0, 6))
        ttk.Checkbutton(f, text="Only act while this window is in front:", variable=self.v["target_on"]).grid(row=0, column=0, sticky="w")
        self.target_box = ttk.Combobox(f, textvariable=self.v["target_title"], width=48)
        self.target_box.configure(postcommand=lambda: self.target_box.configure(values=list_window_titles()))
        self.target_box.grid(row=0, column=1, padx=6)
        self.hint(f, "Everything pauses (instead of clicking/typing into the wrong app) while another window is active. "
                     "Matches if the window title contains this text - shorten it, e.g. 'Notepad'.",
                  row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))

        f = ttk.LabelFrame(tab, text="Human-like mouse", padding=8)
        f.pack(fill="x", pady=(0, 6))
        ttk.Label(f, text="Glide the cursor to each target over up to").pack(side="left")
        self.spin(f, "glide_ms", width=5, to=5000, inc=50).pack(side="left", padx=4)
        ttk.Label(f, text="ms   (0 = jump instantly. Clicker, macros and triggers)",
                  style="Hint.TLabel").pack(side="left")

        f = ttk.LabelFrame(tab, text="Safety", padding=8)
        f.pack(fill="x", pady=(0, 6))
        ttk.Checkbutton(f, text="Failsafe: slam the mouse into the top-left screen corner to stop everything",
                        variable=self.v["failsafe"]).pack(anchor="w")
        ttk.Checkbutton(f, text="Stop everything when I take over (I move the mouse, click or type myself)",
                        variable=self.v["takeover"]).pack(anchor="w", pady=(2, 0))

        f = ttk.LabelFrame(tab, text="When a run finishes on its own (click count / duration reached, macro done)", padding=8)
        f.pack(fill="x", pady=(0, 6))
        labels = [l for _, l in FINISH_ACTIONS]
        self.finish_label = tk.StringVar(value=dict(FINISH_ACTIONS).get(self.v["finish"].get(), labels[0]))
        cb = ttk.Combobox(f, textvariable=self.finish_label, values=labels, state="readonly", width=34)
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self.v["finish"].set({l: k for k, l in FINISH_ACTIONS}[self.finish_label.get()]))
        self.v["finish"].trace_add("write", lambda *a: self.finish_label.set(dict(FINISH_ACTIONS).get(self.v["finish"].get(), labels[0])))

        f = ttk.LabelFrame(tab, text="Anti-idle  (stay 'online' / stop the screen locking)", padding=8)
        f.pack(fill="x", pady=(0, 6))
        r = ttk.Frame(f)
        r.pack(fill="x")
        ttk.Label(r, text="Every").pack(side="left")
        self.spin(r, "ai_minutes", width=5, frm=0.1, inc=0.5).pack(side="left", padx=4)
        ttk.Label(r, text="minutes:").pack(side="left", padx=(0, 8))
        for val, txt in (("jiggle", "Nudge the mouse 1 px"), ("shift", "Tap Shift"),
                         ("f15", "Tap F15 (invisible key)"), ("awake", "Nothing (only keep awake)")):
            ttk.Radiobutton(r, text=txt, variable=self.v["ai_method"], value=val).pack(side="left", padx=4)
        ttk.Checkbutton(f, text="Keep the PC and screen awake while anti-idle runs",
                        variable=self.v["ai_awake"]).pack(anchor="w", pady=(4, 0))
        self.idle_btn = self.start_stop_row(f, "idle", lambda: self.toggle("idle"))
        self.idle_btn.configure(text="Start anti-idle")

    def idle_cfg(self):
        return {"interval": self.num("ai_minutes", minimum=0.05) * 60, "method": self.v["ai_method"].get(),
                "awake": self.v["ai_awake"].get(), "start_delay": 0}

    # =============================================================== settings
    def build_settings(self, tab):
        f = ttk.LabelFrame(tab, text="Global hotkeys  (work while other apps are in front)", padding=8)
        f.pack(fill="x", pady=(0, 6))
        for r, (key, label) in enumerate(HOTKEY_ACTIONS):
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", pady=2)
            ttk.Entry(f, textvariable=self.v[key], width=18).grid(row=r, column=1, padx=6)
            ttk.Button(f, text="Set...", width=7, command=lambda k=key: self.capture_hotkey(k)).grid(row=r, column=2)
        n = len(HOTKEY_ACTIONS)
        ttk.Checkbutton(f, text="Hold-to-run: mouse & keyboard hotkeys only run while held down",
                        variable=self.v["hold_mode"]).grid(row=n, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self.hk_warn = tk.StringVar()
        ttk.Label(f, textvariable=self.hk_warn, foreground="#b00020").grid(row=n + 1, column=0, columnspan=3, sticky="w")

        f = ttk.LabelFrame(tab, text="Hotkey macros  (a hotkey plays / stops a saved macro file)", padding=8)
        f.pack(fill="both", expand=True, pady=(0, 6))
        self.bind_tree = ttk.Treeview(f, columns=("hk", "loops", "file"), show="headings", height=4)
        for c, txt, w, st in (("hk", "Hotkey", 100, False), ("loops", "Loops", 60, False), ("file", "Macro file", 300, True)):
            self.bind_tree.heading(c, text=txt)
            self.bind_tree.column(c, width=w, stretch=st)
        self.bind_tree.pack(side="left", fill="both", expand=True)
        bb = ttk.Frame(f)
        bb.pack(side="left", fill="y", padx=(8, 0))
        ttk.Button(bb, text="Add...", command=self.add_binding).pack(fill="x")
        ttk.Button(bb, text="Remove", command=self.remove_binding).pack(fill="x", pady=2)
        self.refresh_bindings()

        f = ttk.LabelFrame(tab, text="General", padding=8)
        f.pack(fill="x", pady=(0, 6))
        r = ttk.Frame(f)
        r.pack(fill="x")
        ttk.Label(r, text="Start delay before clicker / keyboard / macro / trigger runs (s)").pack(side="left")
        self.spin(r, "start_delay", width=5, inc=0.5).pack(side="left", padx=6)
        r = ttk.Frame(f)
        r.pack(fill="x", pady=(4, 0))
        ttk.Checkbutton(r, text="Beep on start / stop", variable=self.v["sound"]).pack(side="left")
        ttk.Checkbutton(r, text="Minimize to system tray", variable=self.v["tray"]).pack(side="left", padx=14)
        ttk.Checkbutton(r, text="Mini status window", variable=self.v["mini"]).pack(side="left")
        ttk.Checkbutton(r, text="Show clicks on screen", variable=self.v["viz"]).pack(side="left", padx=14)
        r = ttk.Frame(f)
        r.pack(fill="x", pady=(8, 0))
        ttk.Button(r, text="Export profile...", command=self.export_profile).pack(side="left")
        ttk.Button(r, text="Import profile...", command=self.import_profile).pack(side="left", padx=6)
        ttk.Button(r, text="Reset stats", command=self.reset_stats).pack(side="left")
        ttk.Button(r, text="Reset all settings", command=self.reset_settings).pack(side="left", padx=6)

    def capture_hotkey(self, key):
        self.v[key].set("press keys...")
        self.hub.capture(lambda combo: self.v[key].set(combo))

    def refresh_hotkeys(self):
        mapping, warn, seen = {}, [], set()
        entries = [(self.v[k].get(), k) for k, _ in HOTKEY_ACTIONS]
        entries += [(b["hotkey"], "bind:%d" % i) for i, b in enumerate(self.bindings)]
        for text, action in entries:
            combo = normalize_hotkey(text)
            if not combo:
                continue
            if combo in seen:
                warn.append("%s is used twice" % pretty_combo(combo))
            seen.add(combo)
            mapping[combo] = action
        self.hotkey_map = mapping
        self.hk_warn.set("   ".join(warn))
        hk = lambda k: pretty_combo(normalize_hotkey(self.v[k].get()))
        self.mouse_btn.configure(text="Start  (%s)" % hk("hk_mouse"))
        self.keys_btn.configure(text="Start  (%s)" % hk("hk_keys"))
        self.rec_btn.configure(text="Record  (%s)" % hk("hk_record"))
        self.play_btn.configure(text="Play  (%s)" % hk("hk_play"))
        self.trigger_btn.configure(text="Start  (%s)" % hk("hk_pixel"))
        self.stop_all_btn.configure(text="STOP ALL  (%s)" % hk("hk_stop"))

    def refresh_bindings(self):
        self.bind_tree.delete(*self.bind_tree.get_children())
        for i, b in enumerate(self.bindings):
            self.bind_tree.insert("", "end", iid=str(i), values=(
                pretty_combo(normalize_hotkey(b["hotkey"])), b.get("loops", 1) or "forever", b["file"]))

    def add_binding(self):
        os.makedirs(MACRO_DIR, exist_ok=True)
        path = filedialog.askopenfilename(title="Choose a macro file", initialdir=MACRO_DIR,
                                          filetypes=[("Macro", "*.json")])
        if not path:
            return
        top = tk.Toplevel(self.root)
        top.title("Hotkey macro")
        top.transient(self.root)
        top.resizable(False, False)
        fr = ttk.Frame(top, padding=12)
        fr.pack()
        ttk.Label(fr, text=os.path.basename(path), font=("Segoe UI", 10, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
        hk, loops = tk.StringVar(value="ctrl+1"), tk.StringVar(value="1")
        ttk.Label(fr, text="Hotkey").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(fr, textvariable=hk, width=16).grid(row=1, column=1, padx=6)
        ttk.Button(fr, text="Set...", command=lambda: (hk.set("press keys..."), self.hub.capture(hk.set))).grid(row=1, column=2)
        ttk.Label(fr, text="Loops (0 = forever)").grid(row=2, column=0, sticky="w")
        ttk.Entry(fr, textvariable=loops, width=6).grid(row=2, column=1, sticky="w", padx=6)

        def ok():
            if not normalize_hotkey(hk.get()):
                messagebox.showerror(APP_NAME, "Choose a hotkey.", parent=top)
                return
            try:
                n = max(0, int(loops.get()))
            except ValueError:
                messagebox.showerror(APP_NAME, "Loops must be a whole number.", parent=top)
                return
            self.bindings.append({"hotkey": hk.get(), "file": path, "loops": n})
            self.refresh_bindings()
            self.refresh_hotkeys()
            top.destroy()
        ttk.Button(fr, text="OK", command=ok).grid(row=3, column=1, pady=(10, 0), sticky="e")
        ttk.Button(fr, text="Cancel", command=top.destroy).grid(row=3, column=2, pady=(10, 0))
        top.grab_set()

    def remove_binding(self):
        for i in sorted((int(s) for s in self.bind_tree.selection()), reverse=True):
            del self.bindings[i]
        self.refresh_bindings()
        self.refresh_hotkeys()

    def run_binding(self, i):
        w = self.workers["bound"]
        if w.running:
            w.stop()
            return
        if i >= len(self.bindings):
            return
        b = self.bindings[i]
        try:
            actions = read_macro_file(b["file"])
            validate_macro(actions)
            cfg = dict(self.common_cfg(), actions=actions, loops=b.get("loops", 1), speed=1.0, loop_delay=0, start_delay=0)
        except Exception as e:
            self.toast("Hotkey macro failed: %s" % e)
            return
        self.start_worker("bound", cfg)
        self.set_msg("Playing %s" % os.path.basename(b["file"]))

    def apply_viz(self):
        on = self.v["viz"].get()
        if on and not self.vizzer:
            self.vizzer = ClickViz(self.root)
        elif not on and self.vizzer:
            self.vizzer.destroy()
            self.vizzer = None
        self.viz_on = on

    def apply_mini(self):
        if self.v["mini"].get() and not self.mini:
            self.mini = MiniStatus(self.root, self.mini_pos)
        elif not self.v["mini"].get() and self.mini:
            self.mini_pos = self.mini.position()
            self.mini.destroy()
            self.mini = None

    def reset_stats(self):
        with self.stats_lock:
            for k in self.stats:
                self.stats[k] = 0
        self.cps_samples.clear()

    def reset_settings(self):
        if not messagebox.askyesno(APP_NAME, "Reset every setting to its default?"):
            return
        for k, d in DEFAULTS.items():
            self.v[k].set(d)
        self.k_text.delete("1.0", "end")
        self.k_text.insert("1.0", DEFAULTS["k_text"])

    # ===================================================== profiles / settings
    def settings_dict(self):
        return {"vars": {k: v.get() for k, v in self.v.items()}, "bindings": self.bindings,
                "points": self.points, "expansions": self.expansions}

    def apply_settings_dict(self, data):
        for k, val in data.get("vars", {}).items():
            if k in self.v:
                try:
                    self.v[k].set(val)
                except tk.TclError:
                    pass
        self.bindings = [b for b in data.get("bindings", []) if isinstance(b, dict) and "hotkey" in b and "file" in b]
        self.points = [tuple(p) for p in data.get("points", []) if isinstance(p, (list, tuple)) and len(p) == 2]
        if "expansions" in data:
            self.expansions = [e for e in data["expansions"] if isinstance(e, dict) and "abbr" in e and "text" in e]

    def after_settings_loaded(self):
        self.k_text.delete("1.0", "end")
        self.k_text.insert("1.0", self.v["k_text"].get())
        self.refresh_points()
        self.refresh_bindings()
        self.refresh_hotkeys()
        self.refresh_expansions()

    def load_settings(self):
        if not os.path.exists(SETTINGS_FILE):
            return
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            self.apply_settings_dict(data)
            self.macro = [a for a in data.get("macro", []) if isinstance(a, dict) and a.get("type") in ACTION_LABELS]
            self.macro_file = data.get("macro_file")
            self.schedules = [s for s in data.get("schedules", []) if isinstance(s, dict) and "task" in s]
            self.mini_pos = tuple(data["mini_pos"]) if data.get("mini_pos") else None
        except Exception as e:
            print("Could not load settings:", e)

    def save_settings(self):
        data = self.settings_dict()
        data["macro"] = self.macro
        data["macro_file"] = self.macro_file
        data["schedules"] = [{k: v for k, v in s.items() if not k.startswith("_")} for s in self.schedules]
        data["mini_pos"] = self.mini.position() if self.mini else self.mini_pos
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=1)
        except OSError as e:
            print("Could not save settings:", e)

    def refresh_profiles(self):
        os.makedirs(PROFILE_DIR, exist_ok=True)
        names = sorted(f[:-5] for f in os.listdir(PROFILE_DIR) if f.lower().endswith(".json"))
        self.profile_box.configure(values=names)
        return names

    def save_profile(self):
        name = simpledialog.askstring(APP_NAME, "Profile name:", initialvalue=self.profile_var.get() or "My profile",
                                      parent=self.root)
        if not name:
            return
        name = "".join(c for c in name if c not in '\\/:*?"<>|').strip()
        if not name:
            return
        os.makedirs(PROFILE_DIR, exist_ok=True)
        with open(os.path.join(PROFILE_DIR, name + ".json"), "w", encoding="utf-8") as fh:
            json.dump(self.settings_dict(), fh, indent=1)
        self.refresh_profiles()
        self.profile_var.set(name)
        self.set_msg("Profile '%s' saved." % name)

    def load_profile(self, name):
        try:
            with open(os.path.join(PROFILE_DIR, name + ".json"), "r", encoding="utf-8") as fh:
                self.apply_settings_dict(json.load(fh))
        except Exception as e:
            messagebox.showerror(APP_NAME, "Could not load profile:\n%s" % e)
            return
        self.after_settings_loaded()
        self.set_msg("Profile '%s' loaded." % name)

    def delete_profile(self):
        name = self.profile_var.get()
        if name and messagebox.askyesno(APP_NAME, "Delete profile '%s'?" % name):
            try:
                os.remove(os.path.join(PROFILE_DIR, name + ".json"))
            except OSError:
                pass
            self.profile_var.set("")
            self.refresh_profiles()

    def export_profile(self):
        path = filedialog.asksaveasfilename(defaultextension=".json", initialfile="profile.json",
                                            filetypes=[("Profile", "*.json")])
        if path:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(self.settings_dict(), fh, indent=1)
            self.set_msg("Profile exported.")

    def import_profile(self):
        path = filedialog.askopenfilename(filetypes=[("Profile", "*.json")])
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as fh:
                self.apply_settings_dict(json.load(fh))
        except Exception as e:
            messagebox.showerror(APP_NAME, "Could not import:\n%s" % e)
            return
        self.after_settings_loaded()
        self.set_msg("Profile imported.")

    # ================================================================ runtime
    def stop_all(self, keep_idle=False):
        for name, w in self.workers.items():
            if not (keep_idle and name == "idle"):
                w.stop()
        self.stop_timers.clear()
        if self.recorder.active:
            self.toggle_record()
        self.set_msg("Everything stopped.")

    def finish_action(self, name):
        act = self.v["finish"].get()
        what = WORKER_LABELS.get(name, name)
        if act == "beep":
            import winsound
            threading.Thread(target=lambda: [winsound.Beep(f, 120) for f in (660, 880, 1100)], daemon=True).start()
        elif act == "notify":
            self.toast("%s finished." % what)
        elif act == "lock":
            lock_pc()
        elif act == "sleep":
            CountdownDialog(self.root, "%s finished. Sleeping the PC" % what, 30, sleep_pc)
        elif act == "shutdown":
            CountdownDialog(self.root, "%s finished. Shutting down" % what, 30, shutdown_pc)

    def handle(self, item):
        kind = item[0]
        if kind == "state":
            _, name, running, completed = item
            self.update_states()
            self.beep(running)
            label = WORKER_LABELS.get(name, name)
            self.set_msg("%s running." % label if running else "%s %s." % (label, "finished" if completed else "stopped"))
            if not running and completed and name != "idle":
                self.finish_action(name)
        elif kind == "error":
            self.set_msg("%s error: %s" % (item[1], item[2]))
            if self.root.state() == "withdrawn":
                self.toast("%s stopped: %s" % (item[1], item[2]))
            else:
                messagebox.showerror(APP_NAME, "%s stopped because of an error:\n%s" % (item[1], item[2]))
        elif kind == "msg":
            self.set_msg(item[1])
        elif kind == "call":
            item[1](item[2])
        elif kind == "call0":
            item[1]()
        elif kind == "hotkey":
            self.run_hotkey(item[1])
        elif kind == "hotkey_up":
            if self.v["hold_mode"].get() and item[1] in ("hk_mouse", "hk_keys"):
                self.workers["mouse" if item[1] == "hk_mouse" else "keys"].stop()
        elif kind == "viz":
            if self.vizzer:
                self.vizzer.show(item[1], item[2])
        elif kind == "takeover":
            if any(w.running for n, w in self.workers.items() if n != "idle"):
                self.stop_all(keep_idle=True)
                self.toast("Stopped because you took over the mouse / keyboard.")
        elif kind == "expand":
            if not self.expander.running:
                self.expander.start({"erase": len(item[1]), "text": item[2]})

    def run_hotkey(self, action):
        hold = self.v["hold_mode"].get()
        if action in ("hk_mouse", "hk_keys"):
            name = "mouse" if action == "hk_mouse" else "keys"
            if hold:
                self.start_task(name)
            else:
                self.toggle(name)
        elif action == "hk_record":
            self.toggle_record()
        elif action == "hk_play":
            self.toggle_play()
        elif action == "hk_pixel":
            self.toggle("trigger")
        elif action == "hk_stop":
            self.stop_all()
        elif action.startswith("bind:"):
            self.run_binding(int(action[5:]))

    def update_states(self):
        for name, lb in self.state_labels.items():
            on = self.recorder.active if name == "record" else self.workers[name].running
            lb.configure(bg=STATE_COLORS[name] if on else "#e0e0e0", fg="white" if on else "#555")

    def poll(self):
        try:
            while True:
                try:
                    item = self.q.get_nowait()
                except queue.Empty:
                    break
                try:
                    self.handle(item)
                except Exception as e:
                    print("UI handler error:", e)

            x, y = cursor_pos()
            self.pos_var.set("X: %-5d Y: %-5d" % (x, y))
            now = time.perf_counter()
            if now - self.last_color_t > 0.15:
                self.last_color_t = now
                rgb = get_pixel(x, y)
                if rgb:
                    h = rgb_to_hex(rgb)
                    self.hex_var.set(h)
                    self.swatch.configure(bg=h)
                try:
                    prgb = get_pixel(int(float(self.v["p_x"].get())), int(float(self.v["p_y"].get())))
                    self.p_live.set("Now: %s" % rgb_to_hex(prgb) if prgb else "Now: -")
                except ValueError:
                    pass

            busy = [n for n, w in self.workers.items() if w.running]
            if self.v["failsafe"].get() and busy:
                vx, vy, _, _ = virtual_screen()
                if x <= vx + 1 and y <= vy + 1:
                    for w in self.workers.values():
                        w.stop()
                    self.set_msg("Failsafe triggered: everything stopped.")
            self.takeover_armed = (self.v["takeover"].get() and not self.recorder.active
                                   and any(n != "idle" for n in busy))

            if self.root.state() not in ("withdrawn", "iconic"):
                rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
                self.win_rect = (rx - 8, ry - 40, rx + self.root.winfo_width() + 8, ry + self.root.winfo_height() + 8)
            else:
                self.win_rect = (0, 0, -1, -1)

            with self.stats_lock:
                s = dict(self.stats)
            self.cps_samples.append((now, s["clicks"]))
            while self.cps_samples and now - self.cps_samples[0][0] > 1.0:
                self.cps_samples.popleft()
            t0, c0 = self.cps_samples[0]
            cps = (s["clicks"] - c0) / (now - t0) if now - t0 > 0.2 else 0.0
            extra = "  |  Recording: %d" % len(self.recorder.events) if self.recorder.active else ""
            self.stats_var.set("Clicks %d  |  CPS %.1f  |  Keys %d  |  Macro runs %d  |  Triggers %d%s" % (
                s["clicks"], cps, s["keys"], s["macro_runs"], s["triggers"], extra))

            if self.mini and now - self.last_mini > 0.25:
                self.last_mini = now
                lines = ["%s  %s" % ("●", WORKER_LABELS[n]) for n in busy]
                if self.recorder.active:
                    lines.insert(0, "●  RECORDING (%d)" % len(self.recorder.events))
                lines = lines or ["○  idle"]
                lines.append("Clicks %d  CPS %.0f  Keys %d" % (s["clicks"], cps, s["keys"]))
                self.mini.set("\n".join(lines))

            if now - self.last_sched > 1.0:
                self.last_sched = now
                self.check_schedules()
        except Exception as e:
            print("poll error:", e)
        self.root.after(50, self.poll)

    def on_close(self):
        for w in self.workers.values():
            w.stop()
        self.recorder.active = False
        self.save_settings()
        self.hub.stop()
        self.tray.stop()
        self.root.destroy()


def selftest():
    """OmniClicker.exe --selftest  -> writes omniclicker_selftest.txt (diagnostics)."""
    import sys
    import tempfile
    from oc_util import APP_DIR
    lines = []

    def check(name, fn):
        try:
            lines.append("OK    %s: %s" % (name, fn()))
        except Exception as e:
            lines.append("FAIL  %s: %r" % (name, e))
    check("python", lambda: sys.version.split()[0])
    check("screen", lambda: virtual_screen())
    check("pixel", lambda: get_pixel(10, 10))
    check("windows", lambda: len(list_window_titles()))
    check("pystray", lambda: __import__("pystray").__name__)

    def vision():
        p = os.path.join(tempfile.gettempdir(), "oc_selftest.png")
        oc_vision.capture_region((100, 100, 160, 140), p)
        return oc_vision.find_image(p, 0.9, region=(90, 90, 200, 200))
    check("image search", vision)
    with open(os.path.join(APP_DIR, "omniclicker_selftest.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main():
    import sys
    if "--selftest" in sys.argv:
        selftest()
        return
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
