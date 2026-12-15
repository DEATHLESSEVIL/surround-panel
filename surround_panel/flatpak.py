"""Route chosen Flatpak apps through the PulseAudio layer (where per-app upmix applies).

Some Flatpak apps talk to PipeWire directly from inside the sandbox, where the host's
upmix drop-ins are not read. Denying them the pipewire-0 socket makes them use the
Pulse socket instead. Only our own entry in the app's override file is touched.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess

ENTRY = "!xdg-run/pipewire-0"


def available():
    return shutil.which("flatpak") is not None


def apps() -> list[str]:
    if not available():
        return []
    out = subprocess.run(["flatpak", "list", "--app", "--columns=application"],
                         capture_output=True, text=True).stdout
    return [a.strip() for a in out.splitlines() if a.strip()]


def _override_file(app):
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "flatpak", "overrides", app)


def is_routed(app) -> bool:
    f = _override_file(app)
    if not os.path.exists(f):
        return False
    m = re.search(r"^filesystems=(.*)$", open(f).read(), re.M)
    return bool(m and ENTRY in m[1].split(";"))


def set_routed(app, on: bool):
    if on:
        subprocess.run(["flatpak", "override", "--user", f"--nofilesystem=xdg-run/pipewire-0", app],
                       check=True, capture_output=True)
        return
    f = _override_file(app)
    if not os.path.exists(f):
        return
    lines = open(f).read().splitlines()
    out = []
    for ln in lines:
        if ln.startswith("filesystems="):
            items = [i for i in ln[len("filesystems="):].split(";") if i and i != ENTRY]
            if not items:
                continue
            ln = "filesystems=" + ";".join(items) + ";"
        out.append(ln)
    # drop an empty [Context] section
    text = "\n".join(out).strip() + "\n"
    text = re.sub(r"\[Context\]\n(?=\[|\Z)", "", text)
    if text.strip():
        with open(f, "w") as fh:
            fh.write(text)
    else:
        os.remove(f)
