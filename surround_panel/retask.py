"""Apply / revert HD-Audio jack retasking (3 rear jacks -> 5.1). Needs root.

  python3 -m surround_panel.retask plan            # show what would change
  sudo python3 -m surround_panel.retask apply      # write firmware patch + modprobe option
  sudo python3 -m surround_panel.retask revert
Takes effect after a reboot.
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import sys

if __package__ in (None, ""):          # run as a plain script (e.g. via pkexec)
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from surround_panel import detect   # noqa: E402
else:
    from . import detect

FW_NAME = "surround-panel-retask.fw"
MODPROBE = "/etc/modprobe.d/surround-panel-retask.conf"


def fw_dir():
    for d in ("/usr/lib/firmware", "/lib/firmware"):
        if os.path.isdir(d):
            return d
    return "/usr/lib/firmware"


def candidates():
    out = []
    for card in detect.detect(include_pulse=False, include_jacks=False):
        for codec in card.codecs:
            plan = None if codec.retask_active else detect.retask_plan(codec)
            if plan:
                out.append((card, plan))
    return out


def foreign_patch_configs():
    found = []
    for f in glob.glob("/etc/modprobe.d/*.conf") + glob.glob("/usr/lib/modprobe.d/*.conf"):
        if f == MODPROBE:
            continue
        try:
            txt = open(f).read()
        except OSError:
            continue
        if re.search(r"^\s*options\s+snd[-_]hda[-_]intel\b.*\bpatch=", txt, re.M):
            found.append(f)
    return found


def status():
    ours = os.path.exists(MODPROBE)
    active = [c for card in detect.detect(include_pulse=False, include_jacks=False)
              for c in card.codecs if c.retask_active]
    return {"installed_by_us": ours, "foreign": foreign_patch_configs(),
            "active_codecs": [c.name for c in active],
            "patch_loader": os.path.exists("/sys/module/snd_hda_intel/parameters/patch")}


def _in_initramfs():
    """Return the command that rebuilds the initramfs if snd-hda-intel is inside it."""
    kver = os.uname().release
    checks = []
    if shutil.which("lsinitcpio") and shutil.which("mkinitcpio"):
        imgs = [i for i in glob.glob("/boot/initramfs-*.img") if "fallback" not in i]
        checks += [(["lsinitcpio", i], ["mkinitcpio", "-P"]) for i in imgs]
    if shutil.which("lsinitrd") and shutil.which("dracut"):
        checks.append((["lsinitrd"], ["dracut", "-f", "--regenerate-all"]))
    if shutil.which("lsinitramfs") and shutil.which("update-initramfs"):
        checks.append((["lsinitramfs", f"/boot/initrd.img-{kver}"], ["update-initramfs", "-u", "-k", "all"]))
    for lister, rebuild in checks:
        try:
            out = subprocess.run(lister, capture_output=True, text=True, timeout=120).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        if re.search(r"snd[-_]hda[-_]intel", out):
            return rebuild
    return None


def apply(card_index=None):
    if os.geteuid() != 0:
        sys.exit("apply needs root (sudo or pkexec)")
    foreign = foreign_patch_configs()
    if foreign:
        sys.exit("Another jack-retask config is already installed: " + ", ".join(foreign) +
                 "\nRemove it first (or keep using it).")
    cands = [(c, p) for c, p in candidates() if card_index is None or c.index == card_index]
    if not cands:
        sys.exit("No codec with the 3-rear-jack layout (green/blue/pink) was found.")
    card, plan = cands[0]
    fw = os.path.join(fw_dir(), FW_NAME)
    with open(fw, "w") as f:
        f.write(detect.retask_firmware(plan))
    # one entry per snd-hda-intel controller slot; the codec id inside the file makes the
    # kernel ignore it on every other controller (e.g. HDMI)
    with open(MODPROBE, "w") as f:
        f.write("# Surround Panel: 5.1 jack retasking. Remove this file (and the .fw) and reboot to undo.\n"
                f"options snd-hda-intel patch={','.join([FW_NAME] * 8)}\n")
    print(f"Wrote {fw} and {MODPROBE} for {plan['codec'].name} (card {card.index}).")
    for nid, text in plan["changes"]:
        print(f"  0x{nid:02x}: {text}")
    for w in plan["warnings"]:
        print("  warning:", w)
    rebuild = _in_initramfs()
    if rebuild:
        print("Rebuilding initramfs:", " ".join(rebuild))
        subprocess.run(rebuild, check=False)
    print("Reboot to activate.")


def revert():
    if os.geteuid() != 0:
        sys.exit("revert needs root (sudo or pkexec)")
    removed = []
    for f in (MODPROBE, os.path.join(fw_dir(), FW_NAME)):
        if os.path.exists(f):
            os.remove(f)
            removed.append(f)
    if not removed:
        print("Nothing installed by Surround Panel.", "Other configs: " + ", ".join(foreign_patch_configs())
              if foreign_patch_configs() else "")
        return
    print("Removed:", ", ".join(removed))
    rebuild = _in_initramfs()
    if rebuild:
        subprocess.run(rebuild, check=False)
    print("Reboot to restore the original jack functions.")


def plan_text():
    c = candidates()
    if not c:
        st = status()
        if st["active_codecs"]:
            return "Retasking already active on: " + ", ".join(st["active_codecs"])
        return "No codec with the 3-rear-jack (green/blue/pink) layout found; nothing to do."
    lines = []
    for card, plan in c:
        lines.append(f"Card {card.index}: {plan['codec'].name}")
        lines += [f"  0x{nid:02x}: {t}" for nid, t in plan["changes"]]
        lines += [f"  warning: {w}" for w in plan["warnings"]]
        lines.append("  firmware patch:")
        lines += ["    " + ln for ln in detect.retask_firmware(plan).splitlines()]
    return "\n".join(lines)


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    cmd = argv[0] if argv else "plan"
    if cmd == "plan":
        print(plan_text())
    elif cmd == "apply":
        card = int(argv[argv.index("--card") + 1]) if "--card" in argv else None
        apply(card)
    elif cmd == "revert":
        revert()
    elif cmd == "status":
        print(status())
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
