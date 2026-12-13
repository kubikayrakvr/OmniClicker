"""Tk widgets & windows: screen picker, action editor, overlays, tray icon."""

import os
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import oc_vision
from oc_engine import ACTION_FIELDS, ACTION_LABELS
from oc_util import (APP_NAME, BUTTONS, IMAGE_DIR, MACRO_DIR, get_pixel, hex_to_rgb, name_to_key,
                     parse_combo, primary_size, rgb_to_hex, set_window_noactivate, virtual_screen)


# --------------------------------------------------------------------------
# App icon (drawn, so no image files are needed)
# --------------------------------------------------------------------------
def make_icon_image(size=64):
    from PIL import Image, ImageDraw
    s = size / 64.0
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([2 * s, 2 * s, 62 * s, 62 * s], radius=14 * s, fill=(61, 90, 254, 255))
    d.ellipse([34 * s, 34 * s, 58 * s, 58 * s], outline=(255, 214, 0, 255), width=max(1, int(4 * s)))
    arrow = [(16, 10), (16, 48), (25, 39), (31, 53), (38, 50), (32, 36), (45, 36)]
    d.polygon([(x * s, y * s) for x, y in arrow], fill=(255, 255, 255, 255), outline=(20, 20, 60, 255))
    return img


# --------------------------------------------------------------------------
# Full-screen point / area picker
# --------------------------------------------------------------------------
class ScreenPicker:
    def __init__(self, root, mode, callback, on_cancel=None):
        self.mode, self.callback, self.on_cancel = mode, callback, on_cancel
        self.vx, self.vy, vw, vh = virtual_screen()
        self.top = t = tk.Toplevel(root)
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        t.attributes("-alpha", 0.35)
        t.geometry("%dx%d+%d+%d" % (vw, vh, self.vx, self.vy))
        self.c = c = tk.Canvas(t, bg="black", highlightthickness=0, cursor="crosshair")
        c.pack(fill="both", expand=True)
        msg = ("Click a point" if mode == "point" else "Drag to select an area") + "   (Esc / right-click = cancel)"
        cx, cy = -self.vx + 40, -self.vy + 40
        c.create_text(cx, cy, text=msg, fill="white", anchor="nw", font=("Segoe UI", 20, "bold"))
        self.info = c.create_text(cx, cy + 45, text="", fill="yellow", anchor="nw", font=("Consolas", 16))
        self.rect = None
        self.start = None
        c.bind("<Motion>", self.motion)
        c.bind("<ButtonPress-1>", self.press)
        c.bind("<B1-Motion>", self.drag)
        c.bind("<ButtonRelease-1>", self.release)
        c.bind("<Button-3>", lambda e: self.cancel())
        t.bind("<Escape>", lambda e: self.cancel())
        t.after(50, t.focus_force)

    def motion(self, e):
        self.c.itemconfigure(self.info, text="X: %d   Y: %d" % (e.x_root, e.y_root))

    def press(self, e):
        if self.mode == "point":
            self.close()
            self.callback(e.x_root, e.y_root)
            return
        self.start = (e.x, e.y, e.x_root, e.y_root)
        self.rect = self.c.create_rectangle(e.x, e.y, e.x, e.y, outline="red", width=3, fill="white")

    def drag(self, e):
        self.motion(e)
        if self.mode == "area" and self.start:
            self.c.coords(self.rect, self.start[0], self.start[1], e.x, e.y)

    def release(self, e):
        if self.mode == "area" and self.start:
            x1, y1 = self.start[2:]
            self.close()
            if abs(e.x_root - x1) < 3 or abs(e.y_root - y1) < 3:
                if self.on_cancel:
                    self.on_cancel()
                return
            self.callback(min(x1, e.x_root), min(y1, e.y_root), max(x1, e.x_root), max(y1, e.y_root))

    def cancel(self):
        self.close()
        if self.on_cancel:
            self.on_cancel()

    def close(self):
        try:
            self.top.destroy()
        except tk.TclError:
            pass


def capture_image_dialog(root, on_saved, on_cancel=None):
    """Let the user drag an area; save it as a PNG in images/ and return the path."""
    def done(x1, y1, x2, y2):
        def save():
            path = os.path.join(IMAGE_DIR, "img_%s.png" % time.strftime("%Y%m%d_%H%M%S"))
            try:
                oc_vision.capture_region((x1, y1, x2, y2), path)
            except Exception as e:
                messagebox.showerror(APP_NAME, str(e))
                if on_cancel:
                    on_cancel()
                return
            on_saved(path)
        root.after(250, save)  # wait until the dark overlay is gone
    ScreenPicker(root, "area", done, on_cancel)


# --------------------------------------------------------------------------
# Macro action editor
# --------------------------------------------------------------------------
class ActionDialog:
    def __init__(self, app, action):
        self.app = app
        self.orig = action
        self.result = None
        self.top = top = tk.Toplevel(app.root)
        top.title("Step: " + ACTION_LABELS[action["type"]])
        top.transient(app.root)
        top.resizable(False, False)
        if app.v["topmost"].get():
            top.attributes("-topmost", True)
        body = ttk.Frame(top, padding=12)
        body.pack(fill="both", expand=True)
        self.fields = [("delay", "Delay before this step (ms)", "int")] + ACTION_FIELDS[action["type"]]
        self.vars = {}
        row = 0
        for key, label, kind in self.fields:
            ttk.Label(body, text=label).grid(row=row, column=0, sticky="w", pady=3, padx=(0, 8))
            val = action.get(key)
            if kind == "bool":
                var = tk.BooleanVar(value=bool(val))
                ttk.Checkbutton(body, variable=var).grid(row=row, column=1, sticky="w")
            else:
                var = tk.StringVar(value="" if val is None else str(val))
                if kind == "button":
                    w = ttk.Combobox(body, textvariable=var, values=list(BUTTONS), state="readonly", width=24)
                elif kind.startswith("choice:"):
                    w = ttk.Combobox(body, textvariable=var, values=kind[7:].split("|"), state="readonly", width=24)
                else:
                    w = ttk.Entry(body, textvariable=var, width=40 if kind in ("text", "file", "image") else 26)
                w.grid(row=row, column=1, sticky="we", pady=3)
                if kind == "file":
                    ttk.Button(body, text="Browse...", command=lambda v=var: self.browse(v)).grid(row=row, column=2, padx=(4, 0))
                elif kind == "image":
                    bf = ttk.Frame(body)
                    bf.grid(row=row, column=2, padx=(4, 0))
                    ttk.Button(bf, text="Capture", command=lambda v=var: self.capture_image(v)).pack(side="left")
                    ttk.Button(bf, text="Browse", command=lambda v=var: self.browse(v, image=True)).pack(side="left")
            self.vars[key] = var
            row += 1
        if "x" in self.vars:
            txt = "Pick position (+ grab its color)" if "color" in self.vars else "Pick position on screen"
            ttk.Button(body, text=txt, command=self.pick).grid(row=row, column=1, sticky="we", pady=(6, 0))
            row += 1
        if action["type"] in ("key_tap", "key_down", "key_up"):
            ttk.Button(body, text="Capture key from keyboard", command=self.capture).grid(
                row=row, column=1, sticky="we", pady=(6, 0))
            row += 1
        btns = ttk.Frame(body)
        btns.grid(row=row, column=0, columnspan=3, sticky="e", pady=(12, 0))
        ttk.Button(btns, text="OK", command=self.ok).pack(side="left", padx=4)
        ttk.Button(btns, text="Cancel", command=top.destroy).pack(side="left")
        top.bind("<Return>", lambda e: self.ok())
        top.bind("<Escape>", lambda e: top.destroy())
        top.grab_set()
        top.focus_force()
        app.root.wait_window(top)

    def _hide(self):
        self.top.grab_release()
        self.top.withdraw()

    def _restore(self):
        try:
            self.top.deiconify()
            self.top.grab_set()
        except tk.TclError:
            pass

    def browse(self, var, image=False):
        types = [("Images", "*.png;*.jpg;*.bmp")] if image else [("All files", "*.*")]
        path = filedialog.askopenfilename(parent=self.top, filetypes=types,
                                          initialdir=IMAGE_DIR if image else MACRO_DIR)
        if path:
            var.set(path)

    def capture_image(self, var):
        self._hide()

        def saved(path):
            var.set(path)
            self._restore()
        self.app.root.after(150, lambda: capture_image_dialog(self.app.root, saved, self._restore))

    def pick(self):
        self._hide()

        def done(x, y):
            self.vars["x"].set(str(x))
            self.vars["y"].set(str(y))
            if "color" in self.vars:
                def grab():
                    rgb = get_pixel(x, y)
                    if rgb:
                        self.vars["color"].set(rgb_to_hex(rgb))
                    self._restore()
                self.app.root.after(250, grab)
            else:
                self._restore()
        self.app.root.after(150, lambda: ScreenPicker(self.app.root, "point", done, self._restore))

    def capture(self):
        self.vars["key"].set("press a key...")
        self.app.hub.capture(lambda combo: self.vars["key"].set(combo))

    def ok(self):
        a = {"type": self.orig["type"]}
        label = ""
        try:
            for key, label, kind in self.fields:
                if kind == "bool":
                    a[key] = bool(self.vars[key].get())
                    continue
                s = self.vars[key].get().strip()
                if kind == "int":
                    a[key] = int(float(s or 0))
                elif kind == "optint":
                    a[key] = int(float(s)) if s else None
                elif kind == "float":
                    a[key] = float(s or 0)
                elif kind == "key":
                    name_to_key(s)
                    a[key] = s
                elif kind == "combo":
                    parse_combo(s)
                    a[key] = s
                elif kind == "color":
                    a[key] = rgb_to_hex(hex_to_rgb(s))
                elif kind == "text":
                    a[key] = self.vars[key].get()
                else:
                    a[key] = s
        except ValueError as e:
            messagebox.showerror("Invalid value", "%s\n\n%s" % (label, e), parent=self.top)
            return
        if "x" in a and "y" in a and (a.get("x") is None) != (a.get("y") is None):
            messagebox.showerror("Invalid value", "Give both X and Y, or leave both blank.", parent=self.top)
            return
        if a["type"] in ("wait_image", "if_image") and not os.path.exists(a.get("image", "")):
            messagebox.showerror("Invalid value", "Pick or capture an image first.", parent=self.top)
            return
        if a["type"] in ("label", "goto") and not a.get("name"):
            messagebox.showerror("Invalid value", "Give the label a name.", parent=self.top)
            return
        if "vk" in self.orig and self.orig.get("key") == a.get("key"):
            a["vk"] = self.orig["vk"]  # keep the recorded key code if unchanged
        a["delay"] = max(0, a.get("delay", 0))
        self.result = a
        self.top.destroy()


# --------------------------------------------------------------------------
# Overlays
# --------------------------------------------------------------------------
class ClickViz:
    """Red rings flashed where clicks happen. Click-through and never focused."""
    SIZE = 40

    def __init__(self, root, count=8):
        self.wins = []
        self.i = 0
        s = self.SIZE
        for _ in range(count):
            t = tk.Toplevel(root)
            t.overrideredirect(True)
            t.attributes("-topmost", True)
            t.configure(bg="#ff00ff")
            t.attributes("-transparentcolor", "#ff00ff")
            c = tk.Canvas(t, width=s, height=s, bg="#ff00ff", highlightthickness=0)
            c.pack()
            c.create_oval(4, 4, s - 4, s - 4, outline="#ff1744", width=4)
            c.create_oval(s / 2 - 2, s / 2 - 2, s / 2 + 2, s / 2 + 2, outline="#ff1744")
            t.geometry("%dx%d+-4000+-4000" % (s, s))
            set_window_noactivate(t, click_through=True)
            self.wins.append([t, None])

    def show(self, x, y):
        w = self.wins[self.i]
        self.i = (self.i + 1) % len(self.wins)
        t = w[0]
        if w[1]:
            t.after_cancel(w[1])
        t.geometry("+%d+%d" % (x - self.SIZE // 2, y - self.SIZE // 2))
        w[1] = t.after(280, lambda: t.geometry("+-4000+-4000"))

    def destroy(self):
        for t, _ in self.wins:
            try:
                t.destroy()
            except tk.TclError:
                pass


class MiniStatus:
    """Small draggable always-on-top status box."""

    def __init__(self, root, pos=None):
        self.top = t = tk.Toplevel(root)
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        t.attributes("-alpha", 0.88)
        t.configure(bg="#1e1f24")
        self.label = tk.Label(t, text="", bg="#1e1f24", fg="#e8eaed", font=("Consolas", 9),
                              justify="left", padx=10, pady=6)
        self.label.pack()
        w, _ = primary_size()
        x, y = pos if pos else (w - 300, 12)
        t.geometry("+%d+%d" % (x, y))
        for wdg in (t, self.label):
            wdg.bind("<ButtonPress-1>", self._press)
            wdg.bind("<B1-Motion>", self._drag)
        set_window_noactivate(t)
        self._off = (0, 0)

    def _press(self, e):
        self._off = (e.x_root - self.top.winfo_x(), e.y_root - self.top.winfo_y())

    def _drag(self, e):
        self.top.geometry("+%d+%d" % (e.x_root - self._off[0], e.y_root - self._off[1]))

    def position(self):
        return self.top.winfo_x(), self.top.winfo_y()

    def set(self, text):
        if self.label.cget("text") != text:
            self.label.configure(text=text)

    def destroy(self):
        try:
            self.top.destroy()
        except tk.TclError:
            pass


class Toast:
    """Small notification in the bottom-right corner."""
    active = []

    def __init__(self, root, text, seconds=4):
        t = tk.Toplevel(root)
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        t.configure(bg="#3d5afe")
        tk.Label(t, text=APP_NAME, bg="#3d5afe", fg="white", font=("Segoe UI", 9, "bold"),
                 anchor="w").pack(fill="x", padx=12, pady=(8, 0))
        tk.Label(t, text=text, bg="#3d5afe", fg="white", font=("Segoe UI", 10), justify="left",
                 wraplength=320, anchor="w").pack(fill="x", padx=12, pady=(0, 10))
        t.update_idletasks()
        w, h = primary_size()
        offset = sum(x.winfo_height() + 8 for x in Toast.active if x.winfo_exists())
        t.geometry("+%d+%d" % (w - t.winfo_width() - 16, h - t.winfo_height() - 60 - offset))
        set_window_noactivate(t)
        t.bind("<Button-1>", lambda e: self.close())
        Toast.active.append(t)
        self.t = t
        t.after(int(seconds * 1000), self.close)

    def close(self):
        if self.t in Toast.active:
            Toast.active.remove(self.t)
        try:
            self.t.destroy()
        except tk.TclError:
            pass


class CountdownDialog:
    """'Shutting down in 30 s' with a Cancel button."""

    def __init__(self, root, what, seconds, action):
        self.left = seconds
        self.action = action
        self.what = what
        self.top = t = tk.Toplevel(root)
        t.title(APP_NAME)
        t.attributes("-topmost", True)
        t.resizable(False, False)
        f = ttk.Frame(t, padding=16)
        f.pack()
        self.var = tk.StringVar()
        ttk.Label(f, textvariable=self.var, font=("Segoe UI", 12, "bold")).pack(pady=(0, 10))
        b = ttk.Frame(f)
        b.pack()
        ttk.Button(b, text="Cancel", command=t.destroy).pack(side="left", padx=4)
        ttk.Button(b, text="Do it now", command=self.fire).pack(side="left", padx=4)
        self.tick()

    def tick(self):
        if not self.top.winfo_exists():
            return
        if self.left <= 0:
            self.fire()
            return
        self.var.set("%s in %d s..." % (self.what, self.left))
        self.left -= 1
        self.top.after(1000, self.tick)

    def fire(self):
        try:
            self.top.destroy()
        except tk.TclError:
            pass
        self.action()


class Tray:
    """System tray icon (pystray). Silently disabled if unavailable."""

    def __init__(self, app):
        self.icon = None
        try:
            import pystray
        except Exception:
            return
        post = app.post
        menu = pystray.Menu(
            pystray.MenuItem("Show %s" % APP_NAME, lambda: post("call0", app.show_window), default=True),
            pystray.MenuItem("Stop everything", lambda: post("call0", app.stop_all)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit", lambda: post("call0", app.on_close)),
        )
        try:
            self.icon = pystray.Icon(APP_NAME, make_icon_image(64), APP_NAME, menu)
            self.icon.run_detached()
        except Exception:
            self.icon = None

    def stop(self):
        if self.icon:
            try:
                self.icon.stop()
            except Exception:
                pass
