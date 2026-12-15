import json
import math
import os
import tempfile
import unittest
from unittest import mock

from surround_panel import effects, flatpak, settings, upmix, wiring

S = dict(settings.DEFAULTS, upmix="all", eq=[3, 0, 0, 0, 0, 0, 0, 0, 0, -2], eq_on=True,
         environment="Living Room", env_amount=1.0)


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": f"{self.tmp}/cfg",
                                                "XDG_CACHE_HOME": f"{self.tmp}/cache",
                                                "XDG_DATA_HOME": f"{self.tmp}/data"})
        self.env.start()

    def tearDown(self):
        self.env.stop()


class Upmix(Tmp):
    def test_render_and_parse_roundtrip(self):
        p = dict(settings.DEFAULTS["upmix_params"], lfe_cutoff=120, rear_delay=8.5, normalize=False)
        f = f"{self.tmp}/x.conf"
        open(f, "w").write(upmix.render(p))
        back = upmix.parse_params(f)
        self.assertEqual((back["lfe_cutoff"], back["rear_delay"], back["normalize"], back["method"]),
                         (120.0, 8.5, False, "psd"))

    def test_sync_writes_and_removes(self):
        changed = upmix.sync(True, settings.DEFAULTS["upmix_params"])
        self.assertEqual(changed, set(upmix.KINDS))
        self.assertEqual(upmix.sync(True, settings.DEFAULTS["upmix_params"]), set())   # idempotent
        self.assertEqual(upmix.sync(False, {}), set(upmix.KINDS))
        self.assertFalse(any(os.path.exists(f) for f in upmix.files().values()))

    def test_foreign_detection_ignores_ours_and_modules(self):
        d = f"{self.tmp}/cfg/pipewire/pipewire-pulse.conf.d"
        os.makedirs(d)
        open(f"{d}/upmix.conf", "w").write("stream.properties = {\n channelmix.upmix = true\n}\n")
        open(f"{d}/{upmix.FILENAME}", "w").write(upmix.render(settings.DEFAULTS["upmix_params"]))
        pd = f"{self.tmp}/cfg/pipewire/pipewire.conf.d"
        os.makedirs(pd)
        open(f"{pd}/loop.conf", "w").write("context.modules = [ { channelmix.upmix = true } ]")
        found = [f for f in upmix.foreign_configs() if f.startswith(self.tmp)]
        self.assertEqual(found, [f"{d}/upmix.conf"])


class Wiring(Tmp):
    def test_remap(self):
        base = ["FL", "FR", "RL", "RR", "FC", "LFE"]
        self.assertEqual(wiring.remap(base, "swap_clfe"), ["FL", "FR", "RL", "RR", "LFE", "FC"])
        self.assertEqual(wiring.remap(base, "swap_front_rear"), ["RL", "RR", "FL", "FR", "FC", "LFE"])
        self.assertEqual(wiring.remap(["FL", "FR"], "swap_clfe"), ["FL", "FR"])

    def test_sync(self):
        base = {"alsa_output.x": ["FL", "FR", "RL", "RR", "FC", "LFE"]}
        self.assertTrue(wiring.sync({"alsa_output.x": "swap_clfe"}, base))
        txt = open(wiring.path()).read()
        self.assertIn('node.name = "alsa_output.x"', txt)
        self.assertIn("audio.position = [ FL FR RL RR LFE FC ]", txt)
        self.assertFalse(wiring.sync({"alsa_output.x": "swap_clfe"}, base))
        self.assertTrue(wiring.sync({"alsa_output.x": "none"}, base))
        self.assertFalse(os.path.exists(wiring.path()))


class Effects(Tmp):
    def test_config_is_valid_json_with_expected_graph(self):
        conf = effects.build_config(S, "alsa_output.test", ["FL", "FR", "RL", "RR", "FC", "LFE"])
        body = json.loads(conf.split("\n", 1)[1])
        fc = body["context.modules"][-1]["args"]
        names = {n["name"] for n in fc["filter.graph"]["nodes"]}
        self.assertTrue({"eqL0", "eqR9", "mixL", "mixR", "convL", "convR"} <= names)
        self.assertEqual(fc["playback.props"]["target.object"], "alsa_output.test")
        self.assertTrue(fc["playback.props"]["channelmix.upmix"])
        self.assertTrue(fc["playback.props"]["node.dont-fallback"])   # never loop into itself
        for n in fc["filter.graph"]["nodes"]:
            if n["label"] == "convolver":
                self.assertTrue(os.path.exists(n["config"]["filename"]))

    def test_no_convolver_when_environment_off(self):
        conf = effects.build_config(dict(S, environment="Off"), "x", ["FL", "FR"])
        self.assertNotIn("convolver", conf)
        self.assertNotIn("channelmix.upmix", conf)   # stereo target: nothing to upmix

    def test_preamp_prevents_clipping(self):
        dry, wet = effects.mixer_gains(dict(S, environment="Off"))
        self.assertAlmostEqual(20 * math.log10(dry), -3.0, places=3)
        self.assertEqual(wet, 0.0)

    def test_live_params(self):
        lp = effects.live_params(dict(S, eq_on=False))
        self.assertEqual(lp["eqL0:Gain"], 0.0)
        self.assertEqual(len([k for k in lp if k.startswith("eq")]), 20)

    def test_ir_unit_energy_and_decay(self):
        p = effects.ENVIRONMENTS["Concert Hall"]
        ir = effects.generate_ir(p, 1)
        self.assertAlmostEqual(sum(x * x for x in ir), 1.0, places=6)
        sr = effects.SR
        early = sum(x * x for x in ir[int(.05 * sr):int(.25 * sr)])
        late = sum(x * x for x in ir[int(1.5 * sr):int(1.7 * sr)])
        self.assertGreater(early, late * 100)          # it decays
        l, r = effects.generate_ir(p, 1), effects.generate_ir(p, 2)
        corr = sum(a * b for a, b in zip(l, r))
        self.assertLess(abs(corr), 0.5)                # left/right decorrelated

    def test_every_environment_generates(self):
        for name, p in effects.ENVIRONMENTS.items():
            if p:
                ir = effects.generate_ir(p, 7)
                self.assertTrue(all(math.isfinite(x) for x in ir[:1000]), name)


class Flatpak(Tmp):
    def test_unroute_keeps_other_overrides(self):
        d = f"{self.tmp}/data/flatpak/overrides"
        os.makedirs(d)
        f = f"{d}/com.example.App"
        open(f, "w").write("[Context]\nfilesystems=/home/u/thing;!xdg-run/pipewire-0;\n\n"
                           "[Session Bus Policy]\norg.x=talk\n")
        self.assertTrue(flatpak.is_routed("com.example.App"))
        flatpak.set_routed("com.example.App", False)
        txt = open(f).read()
        self.assertIn("filesystems=/home/u/thing;", txt)
        self.assertNotIn("pipewire-0", txt)
        self.assertIn("org.x=talk", txt)
        self.assertFalse(flatpak.is_routed("com.example.App"))

    def test_unroute_removes_empty_file(self):
        d = f"{self.tmp}/data/flatpak/overrides"
        os.makedirs(d)
        f = f"{d}/com.example.B"
        open(f, "w").write("[Context]\nfilesystems=!xdg-run/pipewire-0;\n")
        flatpak.set_routed("com.example.B", False)
        self.assertFalse(os.path.exists(f))


class Settings(Tmp):
    def test_merge_keeps_new_defaults(self):
        os.makedirs(f"{self.tmp}/cfg/surround-panel")
        open(f"{self.tmp}/cfg/surround-panel/settings.json", "w").write('{"upmix": "all", "upmix_params": {"lfe_cutoff": 90}}')
        s = settings.load()
        self.assertEqual((s["upmix"], s["upmix_params"]["lfe_cutoff"], s["upmix_params"]["method"]),
                         ("all", 90, "psd"))


if __name__ == "__main__":
    unittest.main()
