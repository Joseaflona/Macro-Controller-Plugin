import unittest
from pathlib import Path

from padmidi.engine import (AxisMap, Config, ConfigError, Engine, PadState, default_bank,
                            default_config, dump_config, load_config, parse_config)

ROOT = Path(__file__).resolve().parent.parent


def pad(buttons=(), **axes):
    return PadState(axes, frozenset(buttons))


def engine(n_banks=2, **axis_overrides):
    """Engine con n bancos. axis_overrides: x=AxisMap(...) se aplica a todos."""
    cfg = Config(banks={n: default_bank(n) for n in range(1, n_banks + 1)})
    for b in cfg.banks.values():
        for slot, m in axis_overrides.items():
            b.axes[slot] = AxisMap(**vars(m))
    return Engine(cfg)


def cc(events):
    return [(e.channel, e.cc, e.value) for e in events]


def tap(e, button=None, trigger=None):
    """Pulsa y suelta un botón (o un gatillo a fondo)."""
    if button:
        e.update(pad([button]), 0.01)
    else:
        e.update(pad(**{trigger: 1.0}), 0.01)
    e.update(pad(), 0.01)


class AxisTests(unittest.TestCase):
    def test_first_value_is_primed_not_sent(self):
        e = engine(x=AxisMap(mode="absolute", deadzone=0))
        self.assertEqual(e.update(pad(LX=0.0), 0.01), [])
        self.assertEqual(cc(e.update(pad(LX=1.0), 0.01)), [(1, 20, 127)])

    def test_absolute_rests_at_64(self):
        e = engine(x=AxisMap(mode="absolute", deadzone=0))
        e.update(pad(LX=0.0), 0.01)
        e.update(pad(LX=-1.0), 0.01)
        self.assertEqual(cc(e.update(pad(LX=0.0), 0.01)), [(1, 20, 64)])

    def test_throws_split_into_two_ccs(self):
        e = engine(y=AxisMap(mode="throws", deadzone=0))
        e.update(pad(), 0.01)
        self.assertEqual(cc(e.update(pad(LY=1.0), 0.01)), [(1, 22, 127)])
        self.assertEqual(cc(e.update(pad(LY=-1.0), 0.01)), [(1, 22, 0), (1, 23, 127)])

    def test_deadzone_blocks_noise(self):
        e = engine(x=AxisMap(mode="throws", deadzone=0.2))
        e.update(pad(), 0.01)
        self.assertEqual(e.update(pad(LX=0.15), 0.01), [])

    def test_relative_accumulates_and_holds(self):
        e = engine(x=AxisMap(mode="relative", deadzone=0, speed=1.0))
        e.update(pad(), 0.01)
        for _ in range(50):
            e.update(pad(RX=1.0), 0.01)       # 0.5 s a tope -> ~mitad
        self.assertEqual(e.update(pad(RX=0.0), 0.01), [])  # soltar: se queda
        self.assertAlmostEqual(e._sent[(2, "x", "+")], 64, delta=1)


class ButtonTests(unittest.TestCase):
    def test_right_half_buttons_are_YBAX(self):
        e = engine()
        e.update(pad(), 0.01)
        self.assertEqual(cc(e.update(pad(["Y"]), 0.01)), [(2, 102, 127)])
        e.update(pad(), 0.01)
        self.assertEqual(cc(e.update(pad(["A"]), 0.01)), [(2, 104, 127)])

    def test_left_half_buttons_are_dpad(self):
        e = engine()
        e.update(pad(), 0.01)
        self.assertEqual(cc(e.update(pad(["UP"]), 0.01)), [(1, 102, 127)])

    def test_toggle_button(self):
        e = engine()  # el clic del stick es toggle por defecto
        e.update(pad(), 0.01)
        self.assertEqual(cc(e.update(pad(["LS"]), 0.01)), [(1, 106, 127)])
        self.assertEqual(e.update(pad(), 0.01), [])
        self.assertEqual(cc(e.update(pad(["LS"]), 0.01)), [(1, 106, 0)])


class BankTests(unittest.TestCase):
    def test_two_banks_navigation_does_nothing(self):
        e = engine(2)
        e.update(pad(), 0.01)
        tap(e, "LB")
        tap(e, trigger="RT")
        self.assertEqual(e.halves, {"L": 1, "R": 2})

    def test_halves_change_independently_and_skip_other(self):
        e = engine(4)                      # L=1, R=2
        e.update(pad(), 0.01)
        e.update(pad(["LB"]), 0.01)
        self.assertEqual(e.changed_sides, ["L"])
        e.update(pad(), 0.01)
        self.assertEqual(e.halves, {"L": 3, "R": 2})
        tap(e, "LB")
        tap(e, "LB")                       # 4 -> 1 (salta el 2)
        self.assertEqual(e.halves, {"L": 1, "R": 2})
        tap(e, "RB")                       # 2 -> 3
        self.assertEqual(e.halves, {"L": 1, "R": 3})

    def test_trigger_goes_back_with_hysteresis(self):
        e = engine(4)
        e.update(pad(), 0.01)
        e.update(pad(LT=0.7), 0.01)        # 1 -> 4 (atrás, salta el 2)
        self.assertEqual(e.halves["L"], 4)
        e.update(pad(LT=0.9), 0.01)        # sigue apretado: nada
        e.update(pad(LT=0.5), 0.01)        # no ha soltado del todo: nada
        e.update(pad(LT=0.7), 0.01)
        self.assertEqual(e.halves["L"], 4)
        e.update(pad(LT=0.1), 0.01)        # suelta
        e.update(pad(LT=0.7), 0.01)        # 4 -> 3
        self.assertEqual(e.halves["L"], 3)

    def test_triggers_send_no_midi(self):
        e = engine(2)
        e.update(pad(), 0.01)
        self.assertEqual(e.update(pad(LT=1.0, RT=1.0), 0.01), [])

    def test_bank_sends_same_midi_on_either_half(self):
        e = engine(3)                      # L=1, R=2
        e.update(pad(), 0.01)
        self.assertEqual(cc(e.update(pad(["Y"]), 0.01)), [(2, 102, 127)])
        e.update(pad(), 0.01)
        tap(e, "RB")                       # R: 2 -> 3
        tap(e, "LB")                       # L: 1 -> 2 (el banco 2 pasa a la izquierda)
        self.assertEqual(e.halves, {"L": 2, "R": 3})
        self.assertEqual(cc(e.update(pad(["UP"]), 0.01)), [(2, 102, 127)])

    def test_toggle_state_travels_with_bank(self):
        e = engine(3)
        e.update(pad(), 0.01)
        tap(e, "RS")                       # toggle del banco 2 -> on
        tap(e, "RB")
        tap(e, "LB")                       # banco 2 a la izquierda
        self.assertEqual(cc(e.update(pad(["LS"]), 0.01)), [(2, 106, 0)])  # sigue el estado: ahora off

    def test_leaving_bank_releases_held_controls(self):
        e = engine(3, y=AxisMap(mode="throws", deadzone=0))
        e.update(pad(), 0.01)
        e.update(pad(["A"], RY=1.0), 0.01)          # banco 2: A y throw arriba
        ev = e.update(pad(["A", "RB"], RY=1.0), 0.01)  # cambia sin soltar
        self.assertIn((2, 104, 0), cc(ev))
        self.assertIn((2, 22, 0), cc(ev))
        self.assertNotIn(3, [x.channel for x in ev])  # el banco 3 nuevo hace priming
        self.assertEqual(cc(e.update(pad(), 0.01)), [(3, 22, 0), (3, 104, 0)])  # al soltar, a reposo

    def test_learn_sends_only_dominant(self):
        e = engine(x=AxisMap(mode="throws", deadzone=0), y=AxisMap(mode="throws", deadzone=0))
        e.update(pad(), 0.01)
        e.learn = True
        self.assertEqual([x.cc for x in e.update(pad(LX=0.1, LY=0.9), 0.01)], [22])


class EditTests(unittest.TestCase):
    def test_add_bank_uses_lowest_free_number_up_to_8(self):
        e = engine(2)
        self.assertEqual([e.add_bank() for _ in range(7)], [3, 4, 5, 6, 7, 8, None])

    def test_remove_bank_needs_a_free_one(self):
        e = engine(2)
        self.assertIsNone(e.remove_bank("L"))
        e.add_bank()
        self.assertEqual(e.remove_bank("L"), 1)
        self.assertEqual(e.halves, {"L": 3, "R": 2})
        self.assertEqual(e.add_bank(), 1)          # el número 1 queda libre otra vez

    def test_select_rejects_bank_on_other_half(self):
        e = engine(3)
        self.assertFalse(e.select("L", 2))
        self.assertTrue(e.select("L", 3))
        self.assertEqual(e.halves, {"L": 3, "R": 2})

    def test_mode_change_primes_again(self):
        e = engine(x=AxisMap(mode="throws", deadzone=0))
        e.update(pad(LX=0.0), 0.01)
        e.edit(1, "x", mode="absolute")
        self.assertEqual(e.update(pad(LX=0.0), 0.01), [])  # no salta a 64
        self.assertEqual(cc(e.update(pad(LX=1.0), 0.01)), [(1, 20, 127)])

    def test_edit_clamps_numbers(self):
        e = engine()
        e.edit(1, "x", deadzone=5, max=300.4)
        self.assertEqual((e.cfg.banks[1].axes["x"].deadzone, e.cfg.banks[1].axes["x"].max), (0.95, 127))
        with self.assertRaises(ValueError):
            e.edit(1, "up", mode="throws")


class ConfigTests(unittest.TestCase):
    def test_dump_and_parse_roundtrip(self):
        import tomllib
        cfg = default_config()
        cfg.banks[3] = default_bank(3)
        cfg.banks[2].name = 'Delay "dub" ñ'
        cfg.banks[2].axes["x"].mode = "absolute"
        cfg.banks[2].buttons["up"].label = "Reverb"
        back = parse_config(tomllib.loads(dump_config(cfg)))
        self.assertEqual(back, cfg)

    def test_missing_banks_filled_to_two(self):
        self.assertEqual(sorted(parse_config({}).banks), [1, 2])

    def test_typo_key_rejected(self):
        with self.assertRaises(ConfigError):
            parse_config({"bank": [{"number": 1, "x": {"dedzone": 0.1}}]})

    def test_bank_number_limits(self):
        with self.assertRaises(ConfigError):
            parse_config({"bank": [{"number": 9}]})
        with self.assertRaises(ConfigError):
            parse_config({"bank": [{"number": 1}, {"number": 1}]})

    def test_bad_mode_rejected(self):
        with self.assertRaises(ConfigError):
            parse_config({"bank": [{"number": 1, "up": {"mode": "throws"}}]})

    def test_shipped_config_loads(self):
        c = load_config(ROOT / "config.toml")
        self.assertGreaterEqual(len(c.banks), 2)


if __name__ == "__main__":
    unittest.main()
