import os, shutil, tempfile, unittest
from surround_panel import detect as d

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "alc887")


def load(user=False):
    tmp = tempfile.mkdtemp()
    shutil.copy(f"{FIX}/init_pin_configs", tmp)
    if user:
        shutil.copy(f"{FIX}/retasked_user_pin_configs", f"{tmp}/user_pin_configs")
    with open(f"{FIX}/codec") as f:
        return d.parse_codec(f.read(), 0, sys_dir=tmp)


class PinDecode(unittest.TestCase):
    def test_fields(self):
        c = d.PinConfig(0x01014010)
        self.assertEqual((c.connectivity, c.location, c.device, c.color, c.assoc, c.seq),
                         ("Jack", "External Rear", "Line Out", "Green", 1, 0))
        m = d.PinConfig(0x02a19050)
        self.assertEqual((m.device, m.color, m.location), ("Mic In", "Pink", "External Front"))

    def test_build_roundtrip(self):
        for v in (0x01014010, 0x02a19050, 0x0181304f, 0x411111f0):
            c = d.PinConfig(v)
            self.assertEqual(d.PinConfig.build(
                (v >> 30) & 3, (v >> 24) & 0x3F, (v >> 20) & 0xF, (v >> 16) & 0xF,
                (v >> 12) & 0xF, c.misc, c.assoc, c.seq), v)


class Codec(unittest.TestCase):
    def test_header(self):
        c = load()
        self.assertEqual((c.name, c.vendor_id, c.subsystem_id, c.address),
                         ("Realtek ALC887-VD", 0x10ec0887, 0x104386c7, 0))
        self.assertFalse(c.retask_active)
        self.assertTrue(load(user=True).retask_active)

    def test_roles_from_driver_controls(self):
        roles = {p.nid: p.role for p in load().pins}
        self.assertEqual(roles[0x14], "Front")
        self.assertEqual(roles[0x18], "Center/LFE")   # pink, per the kernel's control names
        self.assertEqual(roles[0x1a], "Surround")     # blue
        self.assertEqual(roles[0x1b], "Headphone")


class Retask(unittest.TestCase):
    def test_plan_matches_known_working_retask(self):
        plan = d.retask_plan(load())
        self.assertIsNotNone(plan)
        ref = d._pin_table(open(f"{FIX}/retasked_user_pin_configs").read())
        mask = 0xFFFF0FFF          # ignore the cosmetic colour nibble
        for nid, val in ref.items():
            self.assertEqual(plan["new_configs"][nid] & mask, val & mask, hex(nid))
        self.assertEqual(plan["warnings"], [])

    def test_firmware_format(self):
        fw = d.retask_firmware(d.retask_plan(load()))
        self.assertTrue(fw.startswith("[codec]\n0x10ec0887 0x104386c7 0\n\n[pincfg]\n"))
        self.assertIn("0x18 0x01019011", fw)   # pink -> line out, C/LFE (seq 1)
        self.assertIn("0x1a 0x01013012", fw)   # blue -> line out, surround (seq 2)

    def test_no_plan_when_already_surround(self):
        c = load()
        for p in c.pins:          # pretend the board has native surround jacks
            if p.nid in (0x15, 0x16):
                p.hw_config = 0x01014011 + (p.nid - 0x15)
        self.assertIsNone(d.retask_plan(c))


class Misc(unittest.TestCase):
    def test_profile_channels(self):
        self.assertEqual(d.profile_channels("output:analog-surround-51"), 6)
        self.assertEqual(d.profile_channels("output:analog-surround-71+input:x"), 8)
        self.assertEqual(d.profile_channels("output:analog-stereo"), 2)

    def test_eld(self):
        t = "monitor_present\t\t1\neld_valid\t\t1\nmonitor_name\t\tTV\nsad_count 2\nsad0_coding_type\t[0x1] LPCM\nsad0_channels\t\t8\n"
        self.assertEqual(d.parse_eld(t)["max_channels"], 8)
        self.assertIsNone(d.parse_eld("monitor_present\t\t0\n"))


if __name__ == "__main__":
    unittest.main()
