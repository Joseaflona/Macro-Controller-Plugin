"""PadMIDI: mando de Xbox -> MIDI CC para mapear en Ableton (Ctrl+M)."""
from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

from .engine import ConfigError, Engine, load_config
from .midiout import MidiOut, high_res_timer, list_ports
from .xinput import XInputPad

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config.toml"


class Rumbler:
    """Pulsos de vibración no bloqueantes, uno por lado del mando:
    el motor izquierdo avisa de la mitad izquierda y el derecho de la derecha."""

    def __init__(self, pad: XInputPad):
        self.pad = pad
        self.steps = {"L": [], "R": []}   # (instante, intensidad)
        self.level = {"L": 0.0, "R": 0.0}

    def pulses(self, side: str, count: int, now: float, on=0.07, off=0.09, strength=0.6) -> None:
        steps, t = [], now
        for _ in range(count):
            steps += [(t, strength), (t + on, 0.0)]
            t += on + off
        self.steps[side] = steps

    def tick(self, now: float) -> None:
        changed = False
        for side, steps in self.steps.items():
            while steps and steps[0][0] <= now:
                _, self.level[side] = steps.pop(0)
                changed = True
        if changed:
            self.pad.rumble(self.level["L"], self.level["R"])


def run_loop(engine: Engine, pad: XInputPad, midi: MidiOut | None, stop: threading.Event,
             verbose: bool = False) -> None:
    """Bucle de lectura del mando y envío MIDI. Corre hasta que `stop` se activa."""
    cfg = engine.cfg
    rumbler = Rumbler(pad)
    period = 1.0 / cfg.rate_hz
    side_name = {"L": "izquierda", "R": "derecha"}
    connected = None
    last = time.perf_counter()
    high_res_timer(True)
    try:
        while not stop.is_set():
            now = time.perf_counter()
            dt = min(now - last, 0.1)
            last = now

            state = pad.read()
            if state is None:
                if connected is not False:
                    print("Esperando mando... (conéctalo por USB)")
                    engine.disconnected()
                    connected = False
                stop.wait(0.5)
                last = time.perf_counter()
                continue
            if connected is not True:
                print(f"Mando conectado (slot {pad.index}). Bancos: izquierda {engine.halves['L']}, "
                      f"derecha {engine.halves['R']}")
                connected = True

            for ev in engine.update(state, dt):
                if midi:
                    midi.cc(ev.channel, ev.cc, ev.value)
                if verbose:
                    print(f"  ch{ev.channel:<2} CC{ev.cc:<3} = {ev.value:<3}  {ev.label}")

            if engine.link_changed:
                link = engine.link
                print({None: "Sticks independientes",
                       "L": "Enlace: el stick izquierdo mueve los dos (igual)",
                       "R": "Enlace: el stick derecho mueve los dos (el izquierdo, al revés)"}[link])
                if cfg.rumble:  # un pulso largo en el lado que manda; en los dos al soltar
                    for side in ([link] if link else ["L", "R"]):
                        rumbler.pulses(side, 1, now, on=0.15)

            for side in engine.changed_sides:
                n = engine.halves[side]
                print(f"Mitad {side_name[side]}: banco {n} (canal MIDI {engine.channel(n)})")
                if cfg.rumble:
                    rumbler.pulses(side, n, now)
            rumbler.tick(now)

            remaining = period - (time.perf_counter() - now)
            if remaining > 0:
                time.sleep(remaining)
    finally:
        pad.rumble(0, 0)
        high_res_timer(False)


def main() -> int:
    ap = argparse.ArgumentParser(prog="padmidi", description=__doc__)
    ap.add_argument("-c", "--config", default=str(DEFAULT_CONFIG), help="ruta a config.toml")
    ap.add_argument("-p", "--port", help="puerto MIDI (sustituye al de config.toml)")
    ap.add_argument("--list", action="store_true", help="lista los puertos MIDI de salida")
    ap.add_argument("--consola", action="store_true", help="sin ventana, solo consola")
    ap.add_argument("-m", "--monitor", action="store_true", help="muestra cada mensaje enviado")
    ap.add_argument("-l", "--learn", action="store_true",
                    help="modo aprendizaje: solo envía el control que más se mueve (para Ctrl+M)")
    ap.add_argument("--dry-run", action="store_true", help="no abre MIDI, solo muestra los mensajes")
    args = ap.parse_args()

    if args.list:
        for i, name in enumerate(list_ports()):
            print(f"{i}: {name}")
        return 0

    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"Error en la configuración: {e}", file=sys.stderr)
        return 1

    midi = None
    if not args.dry_run:
        try:
            midi = MidiOut(args.port or cfg.port)
        except RuntimeError as e:
            print(e, file=sys.stderr)
            return 1

    pad = XInputPad(cfg.controller)
    engine = Engine(cfg)
    engine.learn = args.learn
    verbose = args.monitor or args.learn or args.dry_run
    port_name = midi.name if midi else "(dry-run, sin MIDI)"
    print(f"PadMIDI -> {port_name} | {len(cfg.banks)} banco(s)"
          + (" | MODO APRENDIZAJE" if args.learn else ""))

    stop = threading.Event()
    try:
        if args.consola:
            print("Ctrl+C para salir.\n")
            run_loop(engine, pad, midi, stop, verbose)
        else:
            from .gui import App
            loop = threading.Thread(target=run_loop, args=(engine, pad, midi, stop, verbose), daemon=True)
            loop.start()
            App(engine, Path(args.config), port_name).run()
            stop.set()
            loop.join(timeout=2)
    except KeyboardInterrupt:
        print("\nSaliendo.")
    finally:
        stop.set()
        if midi:
            midi.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
