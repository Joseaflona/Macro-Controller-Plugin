"""Lógica de mapeo mando -> MIDI CC. No toca hardware, así que se puede testear.

El mando se divide en dos MITADES iguales (izquierda y derecha). Cada mitad
muestra un BANCO (medio banco): stick X, stick Y y 4 botones por posición
(arriba, derecha, abajo, izquierda).

- Un banco envía siempre por SU canal MIDI (channel + número - 1) y con los
  mismos CC, esté en la mitad que esté. Así se mapea una vez en Ableton y
  funciona en cualquier lado. En la izquierda los 4 botones son la cruceta;
  en la derecha, Y B A X.
- LB / RB: banco siguiente en la mitad izquierda / derecha.
  LT / RT: banco anterior. Se salta el banco que tiene la otra mitad.
- Enlace de sticks: clic LS = el stick izquierdo mueve los dos sticks igual;
  clic RS = el derecho mueve los dos y el izquierdo hace lo inverso. El otro
  stick no hace nada. Pulsar el mismo clic lo quita; el otro clic cambia de modo.
- El primer valor de cada control se registra sin enviarse (priming), para
  no mover parámetros de Ableton al arrancar o al cambiar de modo.
"""
from __future__ import annotations

import json
import math
import os
import threading
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

MAX_BANKS = 8
SIDES = ("L", "R")
AXIS_SLOTS = ("x", "y")
BUTTON_SLOTS = ("up", "right", "down", "left")
# Control físico que ocupa cada hueco del banco según la mitad.
PHYSICAL = {
    "L": {"x": "LX", "y": "LY", "up": "UP", "right": "RIGHT", "down": "DOWN", "left": "LEFT"},
    "R": {"x": "RX", "y": "RY", "up": "Y", "right": "B", "down": "A", "left": "X"},
}
LINK_BUTTON = {"L": "LS", "R": "RS"}  # clic del stick: activa el enlace de sticks
NAV = {"L": ("LB", "LT"), "R": ("RB", "RT")}  # (siguiente, anterior)
TRIGGER_ON, TRIGGER_OFF = 0.6, 0.3            # umbral de gatillo con histéresis
# CC de cada hueco (iguales en todos los bancos; cambia el canal).
# Ejes: (principal / dirección positiva, dirección negativa en modo throws).
AXIS_CC = {"x": (20, 21), "y": (22, 23)}
BUTTON_CC = {"up": 102, "right": 103, "down": 104, "left": 105}
AXIS_MODES = ("absolute", "throws", "relative")
BUTTON_MODES = ("momentary", "toggle")

# Rango permitido de cada ajuste numérico: (mínimo, máximo, ¿entero?)
AXIS_LIMITS = {
    "deadzone": (0.0, 0.95, False),
    "curve": (0.1, 5.0, False),
    "min": (0, 127, True),
    "max": (0, 127, True),
    "smoothing": (0.0, 2.0, False),
    "speed": (0.01, 20.0, False),
    "start": (0.0, 1.0, False),
}
BUTTON_LIMITS = {"on": (0, 127, True), "off": (0, 127, True)}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class PadState:
    axes: dict           # nombre -> float (sticks -1..1, gatillos 0..1)
    buttons: frozenset   # nombres de botones pulsados


@dataclass
class AxisMap:
    mode: str = "throws"
    deadzone: float = 0.12
    curve: float = 1.0
    min: int = 0
    max: int = 127
    invert: bool = False
    smoothing: float = 0.0
    speed: float = 0.6
    start: float = 0.0
    label: str = ""       # nombre (o dirección positiva en throws: derecha / arriba)
    label_neg: str = ""   # solo throws: dirección negativa (izquierda / abajo)


@dataclass
class ButtonMap:
    mode: str = "momentary"
    on: int = 127
    off: int = 0
    label: str = ""


@dataclass
class Bank:
    number: int
    name: str = ""
    axes: dict = field(default_factory=dict)     # "x"/"y" -> AxisMap
    buttons: dict = field(default_factory=dict)  # hueco -> ButtonMap


def default_bank(number: int) -> Bank:
    return Bank(
        number=number,
        name=f"Banco {number}",
        axes={s: AxisMap(mode="throws", curve=1.5, smoothing=0.02) for s in AXIS_SLOTS},
        buttons={s: ButtonMap() for s in BUTTON_SLOTS},
    )


@dataclass
class Config:
    port: str = "loopMIDI"
    channel: int = 1
    rate_hz: float = 250.0
    controller: int | None = None
    rumble: bool = True
    banks: dict = field(default_factory=dict)  # número (1..8) -> Bank


def default_config() -> Config:
    cfg = Config()
    cfg.banks = {1: default_bank(1), 2: default_bank(2)}
    return cfg


@dataclass(frozen=True)
class MidiEvent:
    channel: int
    cc: int
    value: int
    label: str


# ---------------------------------------------------------------- config

def _check_keys(table: dict, allowed: set, where: str) -> None:
    if not isinstance(table, dict):
        raise ConfigError(f"{where}: debe ser una tabla")
    unknown = set(table) - allowed
    if unknown:
        raise ConfigError(f"{where}: clave(s) desconocida(s): {', '.join(sorted(unknown))}")


def _num(table, key, default, lo, hi, where, integer=False):
    v = table.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or (integer and not isinstance(v, int)):
        raise ConfigError(f"{where}: '{key}' debe ser un número{' entero' if integer else ''}")
    if not lo <= v <= hi:
        raise ConfigError(f"{where}: '{key}' = {v} fuera de rango ({lo}..{hi})")
    return v if integer else float(v)


def _choice(table, key, default, options, where):
    v = table.get(key, default)
    if not isinstance(v, str) or v.lower() not in options:
        raise ConfigError(f"{where}: '{key}' = {v!r} no válido. Opciones: {', '.join(options)}")
    return v.lower()


def _bool(table, key, default, where):
    v = table.get(key, default)
    if not isinstance(v, bool):
        raise ConfigError(f"{where}: '{key}' debe ser true o false")
    return v


def _str(table, key, default, where):
    v = table.get(key, default)
    if not isinstance(v, str):
        raise ConfigError(f"{where}: '{key}' debe ser texto")
    return v


def _parse_axis(t: dict, base: AxisMap, w: str) -> AxisMap:
    _check_keys(t, {f.name for f in fields(AxisMap)}, w)
    kw = {k: _num(t, k, getattr(base, k), lo, hi, w, integer)
          for k, (lo, hi, integer) in AXIS_LIMITS.items()}
    return AxisMap(
        mode=_choice(t, "mode", base.mode, AXIS_MODES, w),
        invert=_bool(t, "invert", base.invert, w),
        label=_str(t, "label", base.label, w),
        label_neg=_str(t, "label_neg", base.label_neg, w),
        **kw,
    )


def _parse_button(t: dict, base: ButtonMap, w: str) -> ButtonMap:
    _check_keys(t, {f.name for f in fields(ButtonMap)}, w)
    return ButtonMap(
        mode=_choice(t, "mode", base.mode, BUTTON_MODES, w),
        on=_num(t, "on", base.on, 0, 127, w, integer=True),
        off=_num(t, "off", base.off, 0, 127, w, integer=True),
        label=_str(t, "label", base.label, w),
    )


def parse_config(data: dict) -> Config:
    _check_keys(data, {"midi", "general", "bank"}, "config")
    cfg = Config()

    midi = data.get("midi", {})
    _check_keys(midi, {"port", "channel"}, "[midi]")
    cfg.port = _str(midi, "port", cfg.port, "[midi]")
    cfg.channel = _num(midi, "channel", 1, 1, 17 - MAX_BANKS, "[midi]", integer=True)

    gen = data.get("general", {})
    _check_keys(gen, {"rate_hz", "controller", "rumble"}, "[general]")
    cfg.rate_hz = _num(gen, "rate_hz", 250, 30, 1000, "[general]")
    if gen.get("controller", "auto") == "auto":
        cfg.controller = None
    else:
        cfg.controller = _num(gen, "controller", 0, 0, 3, "[general]", integer=True)
    cfg.rumble = _bool(gen, "rumble", True, "[general]")

    for i, bt in enumerate(data.get("bank", []), 1):
        w = f"[[bank]] #{i}"
        # "click" existía en versiones anteriores: ahora el clic es el enlace de sticks.
        _check_keys(bt, {"number", "name", "click"} | set(AXIS_SLOTS) | set(BUTTON_SLOTS), w)
        num = _num(bt, "number", 0, 1, MAX_BANKS, w, integer=True)
        if num in cfg.banks:
            raise ConfigError(f"{w}: el banco {num} está repetido")
        base = default_bank(num)
        wb = f"banco {num}"
        cfg.banks[num] = Bank(
            number=num,
            name=_str(bt, "name", base.name, w),
            axes={s: _parse_axis(bt.get(s, {}), base.axes[s], f"{wb} [{s}]") for s in AXIS_SLOTS},
            buttons={s: _parse_button(bt.get(s, {}), base.buttons[s], f"{wb} [{s}]") for s in BUTTON_SLOTS},
        )

    # Siempre al menos 2 bancos: uno por mitad.
    n = 1
    while len(cfg.banks) < 2:
        cfg.banks.setdefault(n, default_bank(n))
        n += 1
    return cfg


def load_config(path: str | Path) -> Config:
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"No encuentro el archivo de configuración: {path}")
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"Error de sintaxis en {path}: {e}")
    return parse_config(data)


_HEADER = """\
# ============================================================
#  PadMIDI - configuración
#  La ventana de PadMIDI reescribe este archivo al guardar:
#  las notas que añadas a mano (líneas con #) se pierden.
#
#  Mitades: izquierda = stick izq + cruceta
#           derecha   = stick der + Y B A X
#  LB / RB = banco siguiente,  LT / RT = banco anterior.
#  Clic LS = el stick izq mueve los dos sticks (igual).
#  Clic RS = el stick der mueve los dos (el izq, al revés).
#  Cada banco envía por su canal MIDI (channel + número - 1)
#  y con los mismos CC, esté en la mitad que esté:
#    stick X: CC20 (derecha / valor)  CC21 (izquierda, throws)
#    stick Y: CC22 (arriba / valor)   CC23 (abajo, throws)
#    botones: arriba 102, derecha 103, abajo 104, izquierda 105
#
#  Ejes  mode: "absolute" (centro 64), "throws" (0 en reposo,
#              un CC por dirección), "relative" (knob, se queda)
#  Botones mode: "momentary" (hold) o "toggle"
# ============================================================
"""


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, float):
        return repr(round(v, 4))
    return str(v)


def dump_config(cfg: Config) -> str:
    out = [_HEADER, "[midi]",
           f"port = {_toml_value(cfg.port)}",
           f"channel = {cfg.channel}", "",
           "[general]",
           f"rate_hz = {_toml_value(float(cfg.rate_hz))}",
           f"controller = {_toml_value('auto' if cfg.controller is None else cfg.controller)}",
           f"rumble = {_toml_value(cfg.rumble)}", ""]
    for num in sorted(cfg.banks):
        b = cfg.banks[num]
        out += ["", "[[bank]]", f"number = {num}", f"name = {_toml_value(b.name)}"]
        for slot in AXIS_SLOTS + BUTTON_SLOTS:
            m = b.axes[slot] if slot in AXIS_SLOTS else b.buttons[slot]
            out.append(f"\n[bank.{slot}]")
            out += [f"{f.name} = {_toml_value(getattr(m, f.name))}" for f in fields(m)]
    return "\n".join(out) + "\n"


def save_config(cfg: Config, path: str | Path) -> None:
    """Guarda de forma atómica (no deja el archivo a medias si algo falla)."""
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(dump_config(cfg), encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------- engine

def apply_deadzone(x: float, dz: float) -> float:
    a = abs(x)
    if a <= dz:
        return 0.0
    return math.copysign(min((a - dz) / (1.0 - dz), 1.0), x)


def linked_axes(axes: dict, link: str | None) -> dict:
    """Ejes que "ven" los bancos según el enlace de sticks.
    "L": el stick izquierdo manda en los dos (igual).
    "R": el derecho manda; el izquierdo recibe lo inverso.
    El stick que no manda se ignora."""
    if link is None:
        return axes
    out = dict(axes)
    if link == "L":
        out["RX"], out["RY"] = axes.get("LX", 0.0), axes.get("LY", 0.0)
    else:
        out["LX"], out["LY"] = -axes.get("RX", 0.0), -axes.get("RY", 0.0)
    return out


def _clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else 1.0 if v > 1.0 else v


def _scale(m: AxisMap, v: float) -> int:
    return round(m.min + v * (m.max - m.min))


class Engine:
    """Convierte estados del mando en eventos MIDI CC.

    Es seguro usarlo desde dos hilos (bucle MIDI y ventana): todos los métodos
    públicos toman `self.lock`. La ventana solo cambia la configuración a
    través de los métodos de abajo (`edit`, `select`, `add_bank`...).
    """

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.lock = threading.RLock()
        nums = sorted(cfg.banks)
        self.halves = {"L": nums[0], "R": nums[1]}
        self.learn = False
        self.link: str | None = None         # None, "L" (izq manda, igual) o "R" (der manda, inverso)
        self.link_changed = False
        self.changed_sides: list[str] = []   # mitades que cambiaron en el último update
        self.pad: PadState | None = None
        self.last_event: MidiEvent | None = None
        self._prev_buttons: frozenset = frozenset()
        self._trig = {"LT": False, "RT": False}
        self._pending: list[MidiEvent] = []  # eventos generados desde la ventana
        self._smooth: dict = {}
        self._accum: dict = {}
        self._toggle: dict = {}
        self._sent: dict = {}

    def channel(self, number: int) -> int:
        return self.cfg.channel + number - 1

    # ------------------------------------------------------------ bucle

    def update(self, pad: PadState, dt: float) -> list[MidiEvent]:
        with self.lock:
            self.pad = pad
            self.changed_sides = []
            self.link_changed = False
            pressed = set(pad.buttons - self._prev_buttons)
            self._prev_buttons = pad.buttons
            for t in ("LT", "RT"):  # gatillos como botones, con histéresis
                v = pad.axes.get(t, 0.0)
                if not self._trig[t] and v >= TRIGGER_ON:
                    self._trig[t] = True
                    pressed.add(t)
                elif self._trig[t] and v <= TRIGGER_OFF:
                    self._trig[t] = False

            events, self._pending = self._pending, []
            for side in SIDES:
                nxt, prv = NAV[side]
                step = (nxt in pressed) - (prv in pressed)
                if step:
                    new = self._cycle(side, step)
                    if new != self.halves[side]:
                        events += self._release(self.halves[side])
                        self.halves[side] = new
                        self.changed_sides.append(side)

            for side in SIDES:
                if LINK_BUTTON[side] in pressed:
                    self.link = None if self.link == side else side
                    self.link_changed = True

            axes = linked_axes(pad.axes, self.link)
            candidates = []  # (key, value, delta, event)
            for side in SIDES:
                self._side(side, axes, pad, pressed, dt, candidates)
            if self.learn and candidates:
                # Modo aprendizaje: solo el control que más se ha movido, para
                # que el MIDI Map de Ableton no pille el eje equivocado.
                candidates = [max(candidates, key=lambda c: c[2])]
            for key, val, _, _ in candidates:
                self._sent[key] = val
            events += [c[3] for c in candidates]
            if events:
                self.last_event = events[-1]
            return events

    def disconnected(self) -> None:
        with self.lock:
            self.pad = None

    def _cycle(self, side: str, step: int) -> int:
        other = self.halves["R" if side == "L" else "L"]
        avail = [n for n in sorted(self.cfg.banks) if n != other]
        cur = self.halves[side]
        if len(avail) <= 1:
            return cur
        return avail[(avail.index(cur) + step) % len(avail)]

    def _side(self, side, axes, pad, pressed, dt, candidates) -> None:
        bank = self.cfg.banks[self.halves[side]]
        n, ch, phys = bank.number, self.channel(bank.number), PHYSICAL[side]

        for slot in AXIS_SLOTS:
            m = bank.axes[slot]
            cc_pos, cc_neg = AXIS_CC[slot]
            name = m.label or f"{bank.name} {slot.upper()}"
            x = apply_deadzone(axes.get(phys[slot], 0.0), m.deadzone)
            x = math.copysign(abs(x) ** m.curve, x)
            if m.invert:
                x = -x
            if m.mode == "relative":
                key = (n, slot, "+")
                acc = _clamp01(self._accum.get(key, m.start) + x * m.speed * dt)
                self._accum[key] = acc
                val = _scale(m, acc)
                self._offer(candidates, key, val, MidiEvent(ch, cc_pos, val, name))
                continue
            if m.smoothing > 0.0:
                s = self._smooth.get((n, slot), x)
                s += (x - s) * (1.0 - math.exp(-dt / m.smoothing))
                self._smooth[(n, slot)] = x = s
            if m.mode == "absolute":
                val = _scale(m, (x + 1.0) / 2.0)
                self._offer(candidates, (n, slot, "+"), val, MidiEvent(ch, cc_pos, val, name))
            else:  # throws
                vp, vn = _scale(m, max(x, 0.0)), _scale(m, max(-x, 0.0))
                name_neg = m.label_neg or f"{bank.name} {slot.upper()}-"
                self._offer(candidates, (n, slot, "+"), vp, MidiEvent(ch, cc_pos, vp, name))
                self._offer(candidates, (n, slot, "-"), vn, MidiEvent(ch, cc_neg, vn, name_neg))

        for slot in BUTTON_SLOTS:
            m = bank.buttons[slot]
            key = (n, slot, "b")
            if m.mode == "toggle":
                if phys[slot] in pressed:
                    self._toggle[key] = not self._toggle.get(key, False)
                on = self._toggle.get(key, False)
            else:
                on = phys[slot] in pad.buttons
            val = m.on if on else m.off
            self._offer(candidates, key, val,
                        MidiEvent(ch, BUTTON_CC[slot], val, m.label or f"{bank.name} {slot}"))

    def _offer(self, candidates, key, val, event) -> None:
        prev = self._sent.get(key)
        if prev is None:
            self._sent[key] = val  # primer valor: registrar sin enviar
        elif prev != val:
            candidates.append((key, val, abs(val - prev), event))

    def _release(self, number: int) -> list[MidiEvent]:
        """Al quitar un banco de una mitad, sus controles "vuelven a reposo"
        como si soltaras el mando: throws a 0, centro a 64, hold a off.
        Los knobs y toggles se quedan como estaban."""
        bank = self.cfg.banks[number]
        ch, out = self.channel(number), []

        def send(key, val, cc, label):
            if self._sent.get(key, val) != val:
                self._sent[key] = val
                out.append(MidiEvent(ch, cc, val, label))

        for slot in AXIS_SLOTS:
            m = bank.axes[slot]
            if m.mode == "relative":
                continue
            self._smooth[(number, slot)] = 0.0
            cc_pos, cc_neg = AXIS_CC[slot]
            if m.mode == "absolute":
                send((number, slot, "+"), _scale(m, 0.5), cc_pos, m.label)
            else:
                send((number, slot, "+"), _scale(m, 0.0), cc_pos, m.label)
                send((number, slot, "-"), _scale(m, 0.0), cc_neg, m.label_neg)
        for slot in BUTTON_SLOTS:
            m = bank.buttons[slot]
            if m.mode == "momentary":
                send((number, slot, "b"), m.off, BUTTON_CC[slot], m.label)
        return out

    def _forget(self, number: int, slot: str | None = None) -> None:
        """Olvida el estado de un banco (o de un hueco): vuelve a hacer priming."""
        for d in (self._sent, self._smooth, self._accum, self._toggle):
            for k in [k for k in d if k[0] == number and (slot is None or k[1] == slot)]:
                del d[k]

    # ------------------------------------------------------------ ventana

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "pad": self.pad,
                "halves": dict(self.halves),
                "sent": dict(self._sent),
                "last": self.last_event,
                "learn": self.learn,
                "link": self.link,
            }

    def select(self, side: str, number: int) -> bool:
        """Pone un banco concreto en una mitad (no puede estar en la otra)."""
        with self.lock:
            other = self.halves["R" if side == "L" else "L"]
            if number not in self.cfg.banks or number == other:
                return False
            if number != self.halves[side]:
                self._pending += self._release(self.halves[side])
                self.halves[side] = number
            return True

    def add_bank(self) -> int | None:
        with self.lock:
            free = [n for n in range(1, MAX_BANKS + 1) if n not in self.cfg.banks]
            if not free:
                return None
            self.cfg.banks[free[0]] = default_bank(free[0])
            return free[0]

    def remove_bank(self, side: str) -> int | None:
        """Borra el banco de esa mitad y pone en su lugar otro libre.
        Devuelve el número borrado, o None si no hay otro banco libre."""
        with self.lock:
            free = [n for n in sorted(self.cfg.banks) if n not in self.halves.values()]
            if not free:
                return None
            old = self.halves[side]
            self._pending += self._release(old)
            self.halves[side] = free[0]
            del self.cfg.banks[old]
            self._forget(old)
            return old

    def rename(self, number: int, name: str) -> None:
        with self.lock:
            self.cfg.banks[number].name = name

    def edit(self, number: int, slot: str, **changes) -> None:
        """Cambia ajustes de un hueco. Los números se recortan a su rango.
        Si cambia el modo, ese hueco vuelve a hacer priming."""
        with self.lock:
            bank = self.cfg.banks[number]
            is_axis = slot in AXIS_SLOTS
            m = bank.axes[slot] if is_axis else bank.buttons[slot]
            limits = AXIS_LIMITS if is_axis else BUTTON_LIMITS
            modes = AXIS_MODES if is_axis else BUTTON_MODES
            for k, v in changes.items():
                if k == "mode":
                    if v not in modes:
                        raise ValueError(f"modo no válido: {v}")
                    if v != m.mode:
                        m.mode = v
                        self._forget(number, slot)
                elif k in limits:
                    lo, hi, integer = limits[k]
                    v = min(max(v, lo), hi)
                    setattr(m, k, int(round(v)) if integer else float(v))
                elif k in ("label", "label_neg", "invert") and hasattr(m, k):
                    setattr(m, k, v)
                else:
                    raise ValueError(f"ajuste desconocido: {k}")
