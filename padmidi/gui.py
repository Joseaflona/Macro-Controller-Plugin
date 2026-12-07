"""Ventana provisional de PadMIDI (tkinter).

Funcional, no bonita: se sustituirá por el diseño del usuario. Corre en el hilo
principal; el bucle MIDI va en otro hilo y la ventana solo lee una instantánea
del motor ~60 veces por segundo, así que no añade latencia al MIDI.
"""
from __future__ import annotations

import ctypes
import os
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from .engine import (AXIS_CC, AXIS_SLOTS, BUTTON_CC, BUTTON_SLOTS, LINK_BUTTON, MAX_BANKS, PHYSICAL,
                     Engine, dump_config, linked_axes)

BG, FIELD, FG, DIM, ACCENT, LINE = "#1e1e1e", "#333333", "#dddddd", "#8a8a8a", "#ff9f1c", "#555555"
LINKED = "#4fc3f7"  # color del stick que sigue a otro
FRAME_MS = 16
SAVE_DELAY_MS = 600

AXIS_MODES = {"absolute": "Centro 64 (pan)", "throws": "Throws (0 en reposo)", "relative": "Knob (se queda)"}
BUTTON_MODES = {"momentary": "Hold (mientras pulsas)", "toggle": "Toggle (on / off)"}
SIDE_TITLE = {"L": "MITAD IZQUIERDA    LB = siguiente · LT = anterior · clic LS = enlace",
              "R": "MITAD DERECHA    RB = siguiente · RT = anterior · clic RS = enlace inverso"}
LINK_TEXT = {"L": {"L": "⇄ Este stick mueve los dos (igual)",
                   "R": "⇄ Lo mueve el stick derecho, al revés: este stick no hace nada"},
             "R": {"L": "⇄ Lo mueve el stick izquierdo: este stick no hace nada",
                   "R": "⇄ Este stick mueve los dos (el izquierdo, al revés)"}}
SLOT_TITLE = {
    "L": {"x": "Stick izq ← →", "y": "Stick izq ↑ ↓", "up": "Cruceta ↑", "right": "Cruceta →",
          "down": "Cruceta ↓", "left": "Cruceta ←"},
    "R": {"x": "Stick der ← →", "y": "Stick der ↑ ↓", "up": "Y", "right": "B",
          "down": "A", "left": "X"},
}
DIRS = {"x": ("→", "←"), "y": ("↑", "↓")}
# (ajuste, texto, mínimo, máximo, paso)
AXIS_NUMS = [("deadzone", "Zona muerta", 0, 0.95, 0.01), ("curve", "Curva", 0.1, 5, 0.1),
             ("min", "Mín", 0, 127, 1), ("max", "Máx", 0, 127, 1),
             ("smoothing", "Suavizado", 0, 2, 0.01), ("speed", "Velocidad", 0.01, 20, 0.1)]


def _fmt(v) -> str:
    return str(v) if isinstance(v, int) else f"{v:g}"


def _key_of(names: dict, text: str) -> str:
    return next(k for k, t in names.items() if t == text)


class AxisEditor:
    """Ajustes de un eje (stick X o Y) del banco que muestra la mitad."""

    def __init__(self, parent, panel: "HalfPanel", slot: str):
        self.panel, self.slot = panel, slot
        pos, neg = DIRS[slot]
        box = ttk.LabelFrame(parent, text=SLOT_TITLE[panel.side][slot])
        box.pack(fill="x", pady=3)

        row = ttk.Frame(box)
        row.pack(fill="x", padx=4, pady=2)
        self.mode = tk.StringVar()
        cb = ttk.Combobox(row, state="readonly", width=20, textvariable=self.mode,
                          values=list(AXIS_MODES.values()))
        cb.bind("<<ComboboxSelected>>", lambda e: self._set(mode=_key_of(AXIS_MODES, self.mode.get())))
        cb.pack(side="left")
        self.label = tk.StringVar()
        self.label_neg = tk.StringVar()
        self.lbl_pos = ttk.Label(row, text=f"Nombre {pos}")
        self.lbl_pos.pack(side="left", padx=(8, 2))
        ttk.Entry(row, width=14, textvariable=self.label).pack(side="left")
        self.lbl_neg = ttk.Label(row, text=f"Nombre {neg}")
        self.ent_neg = ttk.Entry(row, width=14, textvariable=self.label_neg)
        self._neg_widgets = (self.lbl_neg, self.ent_neg)
        self.label.trace_add("write", lambda *_: self._text("label", self.label))
        self.label_neg.trace_add("write", lambda *_: self._text("label_neg", self.label_neg))

        nums = ttk.Frame(box)
        nums.pack(fill="x", padx=4, pady=2)
        self.nums, self.spins = {}, {}
        for i, (key, text, lo, hi, inc) in enumerate(AXIS_NUMS):
            var = tk.StringVar()
            ttk.Label(nums, text=text, foreground=DIM).grid(row=0, column=i, sticky="w", padx=2)
            sp = ttk.Spinbox(nums, from_=lo, to=hi, increment=inc, width=6, textvariable=var)
            sp.grid(row=1, column=i, padx=2)
            sp.bind("<FocusOut>", lambda e, k=key: self._reload_num(k))
            var.trace_add("write", lambda *_, k=key, v=var: self._num(k, v))
            self.nums[key], self.spins[key] = var, sp
        self.invert = tk.BooleanVar()
        ttk.Checkbutton(nums, text="Invertir", variable=self.invert,
                        command=lambda: self._set(invert=self.invert.get())).grid(row=1, column=len(AXIS_NUMS), padx=6)

        self.value = ttk.Label(box, foreground=ACCENT, font=("Consolas", 10))
        self.value.pack(fill="x", padx=6, pady=(0, 3))

    def _model(self):
        return self.panel.bank().axes[self.slot]

    def _set(self, **kw):
        self.panel.edit(self.slot, **kw)
        self._update_state()

    def _text(self, key, var):
        if not self.panel.loading:
            self.panel.edit(self.slot, **{key: var.get()})

    def _num(self, key, var):
        if self.panel.loading:
            return
        try:
            self.panel.edit(self.slot, **{key: float(var.get().replace(",", "."))})
        except ValueError:
            pass  # a medio escribir: se ignora hasta que sea un número

    def _reload_num(self, key):
        self.panel.loading = True
        self.nums[key].set(_fmt(getattr(self._model(), key)))
        self.panel.loading = False

    def _update_state(self):
        mode = self._model().mode
        self.spins["speed"].state(["!disabled"] if mode == "relative" else ["disabled"])
        self.spins["smoothing"].state(["disabled"] if mode == "relative" else ["!disabled"])
        if mode == "throws":
            self.lbl_neg.pack(side="left", padx=(8, 2))
            self.ent_neg.pack(side="left")
            self.lbl_pos.config(text=f"Nombre {DIRS[self.slot][0]}")
        else:
            for w in self._neg_widgets:
                w.pack_forget()
            self.lbl_pos.config(text="Nombre")

    def load(self):
        m = self._model()
        self.mode.set(AXIS_MODES[m.mode])
        self.label.set(m.label)
        self.label_neg.set(m.label_neg)
        for key, var in self.nums.items():
            var.set(_fmt(getattr(m, key)))
        self.invert.set(m.invert)
        self._update_state()

    def refresh(self, sent: dict, number: int, channel: int):
        m = self._model()
        cc_pos, cc_neg = AXIS_CC[self.slot]
        pos, neg = DIRS[self.slot]
        vp = sent.get((number, self.slot, "+"), "—")
        if m.mode == "throws":
            vn = sent.get((number, self.slot, "-"), "—")
            text = (f"{pos} {m.label or 'sin nombre'} = {vp:<3}  ·  {neg} {m.label_neg or 'sin nombre'} = {vn:<3}"
                    f"   (canal {channel}, CC{cc_pos}/{cc_neg})")
        else:
            text = f"{m.label or 'sin nombre'} → {vp:<3}   (canal {channel}, CC{cc_pos})"
        if self.value.cget("text") != text:
            self.value.config(text=text)


class ButtonRow:
    """Ajustes de un botón del banco: modo, nombre y valor."""

    def __init__(self, grid, panel: "HalfPanel", slot: str, row: int):
        self.panel, self.slot = panel, slot
        ttk.Label(grid, text=SLOT_TITLE[panel.side][slot], width=10).grid(row=row, column=0, sticky="w", padx=4)
        self.mode = tk.StringVar()
        cb = ttk.Combobox(grid, state="readonly", width=20, textvariable=self.mode,
                          values=list(BUTTON_MODES.values()))
        cb.bind("<<ComboboxSelected>>",
                lambda e: panel.edit(slot, mode=_key_of(BUTTON_MODES, self.mode.get())))
        cb.grid(row=row, column=1, padx=2, pady=1)
        self.label = tk.StringVar()
        ttk.Entry(grid, width=16, textvariable=self.label).grid(row=row, column=2, padx=2)
        self.label.trace_add("write", lambda *_: None if panel.loading
                             else panel.edit(slot, label=self.label.get()))
        self.value = ttk.Label(grid, foreground=ACCENT, font=("Consolas", 10), width=22)
        self.value.grid(row=row, column=3, sticky="w", padx=4)

    def load(self):
        m = self.panel.bank().buttons[self.slot]
        self.mode.set(BUTTON_MODES[m.mode])
        self.label.set(m.label)

    def refresh(self, sent: dict, number: int):
        v = sent.get((number, self.slot, "b"), "—")
        text = f"→ {v:<3}  (CC{BUTTON_CC[self.slot]})"
        if self.value.cget("text") != text:
            self.value.config(text=text)


class HalfPanel(ttk.Frame):
    """Una mitad del mando: elegir banco, verlo en vivo y configurarlo."""

    def __init__(self, master, app: "App", side: str):
        super().__init__(master, padding=6)
        self.app, self.side = app, side
        self.number: int | None = None
        self.loading = False
        self._choices: dict[str, int] = {}

        ttk.Label(self, text=SIDE_TITLE[side], foreground=ACCENT,
                  font=("Segoe UI", 10, "bold")).pack(anchor="w")
        self.link_label = ttk.Label(self, text="", foreground=LINKED)
        self.link_label.pack(anchor="w")
        head = ttk.Frame(self)
        head.pack(fill="x", pady=4)
        ttk.Label(head, text="Banco").pack(side="left")
        self.bank_var = tk.StringVar()
        self.bank_combo = ttk.Combobox(head, state="readonly", width=18, textvariable=self.bank_var)
        self.bank_combo.bind("<<ComboboxSelected>>", self._on_select)
        self.bank_combo.pack(side="left", padx=4)
        ttk.Label(head, text="Nombre").pack(side="left", padx=(8, 2))
        self.name_var = tk.StringVar()
        ttk.Entry(head, width=16, textvariable=self.name_var).pack(side="left")
        self.name_var.trace_add("write", self._on_name)
        self.remove_btn = ttk.Button(head, text="Eliminar banco", command=lambda: app.remove_bank(side))
        self.remove_btn.pack(side="right")

        self.canvas = tk.Canvas(self, width=300, height=120, bg=BG, highlightthickness=0)
        self.canvas.pack(pady=2)
        self._build_canvas()

        self.axes = [AxisEditor(self, self, s) for s in AXIS_SLOTS]
        grid = ttk.LabelFrame(self, text="Botones")
        grid.pack(fill="x", pady=3)
        self.buttons = [ButtonRow(grid, self, s, i) for i, s in enumerate(BUTTON_SLOTS)]

    # --- vista en vivo
    def _build_canvas(self):
        c = self.canvas
        self.cx, self.cy, self.r = 70, 60, 50
        c.create_oval(self.cx - self.r, self.cy - self.r, self.cx + self.r, self.cy + self.r, outline=LINE, width=2)
        self.dot = c.create_oval(0, 0, 0, 0, fill=FG, outline="")
        self.btn_items = {}
        bx, by, d = 220, 60, 36
        pos = {"up": (bx, by - d), "right": (bx + d, by), "down": (bx, by + d), "left": (bx - d, by)}
        for slot, (x, y) in pos.items():
            oval = c.create_oval(x - 15, y - 15, x + 15, y + 15, outline=LINE, width=2, fill=BG)
            text = SLOT_TITLE[self.side][slot]
            c.create_text(x, y, text=text[-1] if self.side == "L" else text, fill=FG, font=("Segoe UI", 10, "bold"))
            self.btn_items[slot] = oval

    def _draw(self, snap):
        pad, c = snap["pad"], self.canvas
        phys = PHYSICAL[self.side]
        link = snap["link"]
        axes = linked_axes(pad.axes, link) if pad else {}  # lo que recibe el banco
        x, y = axes.get(phys["x"], 0.0), axes.get(phys["y"], 0.0)
        px, py = self.cx + x * self.r, self.cy - y * self.r
        clicked = bool(pad and LINK_BUTTON[self.side] in pad.buttons)
        dr = 13 if clicked else 9
        c.coords(self.dot, px - dr, py - dr, px + dr, py + dr)
        color = FG if link is None else ACCENT if link == self.side else LINKED
        c.itemconfig(self.dot, fill=color)
        text = LINK_TEXT[self.side][link] if link else ""
        if self.link_label.cget("text") != text:
            self.link_label.config(text=text)
        bank = self.bank()
        for slot, item in self.btn_items.items():
            lit = snap["sent"].get((self.number, slot, "b")) == bank.buttons[slot].on
            held = bool(pad and phys[slot] in pad.buttons)
            c.itemconfig(item, fill=ACCENT if lit else BG, outline=FG if held else LINE)

    # --- banco mostrado
    def bank(self):
        return self.app.engine.cfg.banks[self.number]

    def sync(self, halves: dict):
        """Ajusta el desplegable y recarga si el banco de esta mitad ha cambiado."""
        cfg = self.app.engine.cfg
        other = halves["R" if self.side == "L" else "L"]
        self._choices = {f"{n} · {cfg.banks[n].name}": n for n in sorted(cfg.banks) if n != other}
        self.bank_combo.config(values=list(self._choices))
        current = halves[self.side]
        self.bank_var.set(next(t for t, n in self._choices.items() if n == current))
        free = len(cfg.banks) > 2
        self.remove_btn.state(["!disabled"] if free else ["disabled"])
        if current != self.number:
            self.number = current
            self.loading = True
            self.name_var.set(self.bank().name)
            for ed in self.axes + self.buttons:
                ed.load()
            self.loading = False

    def refresh(self, snap):
        sent, ch = snap["sent"], self.app.engine.channel(self.number)
        for ed in self.axes:
            ed.refresh(sent, self.number, ch)
        for b in self.buttons:
            b.refresh(sent, self.number)
        self._draw(snap)

    # --- cambios del usuario
    def edit(self, slot, **kw):
        self.app.engine.edit(self.number, slot, **kw)
        self.app.schedule_save()

    def _on_name(self, *_):
        if not self.loading:
            self.app.engine.rename(self.number, self.name_var.get())
            self.app.schedule_save()

    def _on_select(self, _e):
        n = self._choices.get(self.bank_var.get())
        if n is not None:
            self.app.engine.select(self.side, n)


class App:
    def __init__(self, engine: Engine, config_path: Path, port_name: str):
        try:  # nitidez con escalado de pantalla de Windows (125-150 %)
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
        self.engine, self.config_path, self.port_name = engine, config_path, port_name
        self._save_job = None
        self._sig = None
        self._save_error = ""

        self.root = root = tk.Tk()
        root.title("PadMIDI")
        root.configure(bg=BG)
        self._style()

        top = ttk.Frame(root, padding=(8, 6))
        top.pack(fill="x")
        self.status = ttk.Label(top, text="")
        self.status.pack(side="left")
        self.add_btn = ttk.Button(top, text="+ Añadir banco", command=self.add_bank)
        self.add_btn.pack(side="right", padx=4)
        self.topmost = tk.BooleanVar()
        ttk.Checkbutton(top, text="Siempre encima", variable=self.topmost,
                        command=lambda: root.attributes("-topmost", self.topmost.get())).pack(side="right", padx=6)
        self.learn = tk.BooleanVar(value=engine.learn)
        ttk.Checkbutton(top, text="Modo aprender (Ctrl+M)", variable=self.learn,
                        command=self._on_learn).pack(side="right", padx=6)

        self.info = ttk.Label(root, text="", foreground=DIM, padding=(8, 0))
        self.info.pack(fill="x")

        body = ttk.Frame(root)
        body.pack(fill="both", expand=True)
        self.panels = [HalfPanel(body, self, s) for s in ("L", "R")]
        self.panels[0].pack(side="left", fill="both", expand=True)
        ttk.Separator(body, orient="vertical").pack(side="left", fill="y", padx=4)
        self.panels[1].pack(side="left", fill="both", expand=True)

        self.last = ttk.Label(root, text="", foreground=DIM, padding=(8, 4), font=("Consolas", 10))
        self.last.pack(fill="x")
        root.protocol("WM_DELETE_WINDOW", self.close)

    def _style(self):
        s = ttk.Style(self.root)
        s.theme_use("clam")
        s.configure(".", background=BG, foreground=FG, fieldbackground=FIELD, bordercolor=LINE,
                    lightcolor=BG, darkcolor=BG, troughcolor=FIELD, insertcolor=FG, arrowcolor=FG,
                    selectbackground=ACCENT, selectforeground="#000000")
        s.configure("TLabelframe.Label", foreground=DIM)
        s.configure("TButton", background=FIELD)
        s.map("TButton", background=[("disabled", BG), ("active", "#444444")],
              foreground=[("disabled", DIM)])
        s.map("TCheckbutton", background=[("active", BG)], indicatorbackground=[("selected", ACCENT)])
        s.map("TCombobox", fieldbackground=[("readonly", FIELD)], foreground=[("readonly", FG)],
              selectbackground=[("readonly", FIELD)], selectforeground=[("readonly", FG)])
        s.map("TSpinbox", fieldbackground=[("disabled", BG)], foreground=[("disabled", DIM)])
        for k, v in {"background": FIELD, "foreground": FG, "selectBackground": ACCENT,
                     "selectForeground": "#000000"}.items():
            self.root.option_add(f"*TCombobox*Listbox.{k}", v)

    # --- bucle de la ventana (~60 fps)
    def run(self):
        self.root.after(0, self._tick)
        self.root.mainloop()

    def _tick(self):
        snap = self.engine.snapshot()
        cfg = self.engine.cfg
        sig = (tuple((n, b.name) for n, b in sorted(cfg.banks.items())), tuple(snap["halves"].items()))
        if sig != self._sig:
            self._sig = sig
            for p in self.panels:
                p.sync(snap["halves"])
            self.add_btn.state(["!disabled"] if len(cfg.banks) < MAX_BANKS else ["disabled"])
            self.info.config(text=f"Bancos: {len(cfg.banks)}/{MAX_BANKS}  ·  "
                                  "Cada banco envía por su canal MIDI, esté en la mitad que esté")
        for p in self.panels:
            p.refresh(snap)

        pad = "Mando conectado" if snap["pad"] else "Esperando mando (conéctalo por USB)…"
        status = f"{pad}   ·   MIDI: {self.port_name}"
        if self._save_error:
            status += f"   ·   ⚠ {self._save_error}"
        if self.status.cget("text") != status:
            self.status.config(text=status)
        ev = snap["last"]
        last = f"Último: canal {ev.channel}  CC{ev.cc} = {ev.value}  {ev.label}" if ev else ""
        if self.last.cget("text") != last:
            self.last.config(text=last)
        self.root.after(FRAME_MS, self._tick)

    # --- acciones
    def _on_learn(self):
        with self.engine.lock:
            self.engine.learn = self.learn.get()

    def add_bank(self):
        if self.engine.add_bank() is not None:
            self.schedule_save()

    def remove_bank(self, side):
        if self.engine.remove_bank(side) is not None:
            self.schedule_save()

    def schedule_save(self):
        if self._save_job:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(SAVE_DELAY_MS, self.save)

    def save(self):
        self._save_job = None
        with self.engine.lock:
            text = dump_config(self.engine.cfg)
        tmp = self.config_path.with_suffix(self.config_path.suffix + ".tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, self.config_path)
            self._save_error = ""
        except OSError as e:
            self._save_error = f"No se pudo guardar config.toml: {e.strerror}"

    def close(self):
        if self._save_job:
            self.root.after_cancel(self._save_job)
            self.save()
        self.root.destroy()
