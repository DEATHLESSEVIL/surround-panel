"""Per-app ("stereo") upmix via PipeWire stream.properties drop-ins.

Covers PulseAudio-API apps (pipewire-pulse) and native PipeWire / ALSA apps (client.conf).
Native apps pick the change up on their next start; Pulse apps after pipewire-pulse restarts.
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import time

from . import paths

FILENAME = "50-surround-panel-upmix.conf"
KINDS = ("pipewire-pulse", "client", "client-rt")
MARK = "# Managed by Surround Panel"


def render(u: dict) -> str:
    return f"""{MARK} - change it in the app, edits here are overwritten
stream.properties = {{
    channelmix.upmix        = true
    channelmix.upmix-method = {u['method']}
    channelmix.lfe-cutoff   = {float(u['lfe_cutoff'])}
    channelmix.fc-cutoff    = {float(u['fc_cutoff'])}
    channelmix.rear-delay   = {float(u['rear_delay'])}
    channelmix.stereo-widen = {float(u.get('stereo_widen', 0.0))}
    channelmix.mix-lfe      = true
    channelmix.normalize    = {'true' if u['normalize'] else 'false'}
}}
"""


def files():
    return {k: os.path.join(paths.pipewire_conf_dir(k), FILENAME) for k in KINDS}


def sync(enabled: bool, params: dict) -> set[str]:
    """Write or remove drop-ins. Returns the set of kinds whose file changed."""
    changed = set()
    text = render(params) if enabled else ""
    for kind, f in files().items():
        if enabled:
            old = open(f).read() if os.path.exists(f) else None
            if old != text:
                os.makedirs(os.path.dirname(f), exist_ok=True)
                with open(f, "w") as fh:
                    fh.write(text)
                changed.add(kind)
        elif os.path.exists(f):
            os.remove(f)
            changed.add(kind)
    return changed


_UPMIX_RE = re.compile(r"^\s*channelmix\.upmix\s*=\s*true", re.M)


def foreign_configs() -> list[str]:
    """Other config files that also enable upmix (they would override 'Off')."""
    found = []
    roots = [os.path.join(os.path.expanduser(os.environ.get("XDG_CONFIG_HOME", "~/.config")), "pipewire"),
             "/etc/pipewire"]
    for root in roots:
        for kind in KINDS:
            for f in sorted(glob.glob(os.path.join(root, f"{kind}.conf.d", "*.conf"))):
                if os.path.basename(f) == FILENAME:
                    continue
                try:
                    txt = open(f).read()
                except OSError:
                    continue
                if _UPMIX_RE.search(txt) and "context.modules" not in txt:
                    found.append(f)
            main = os.path.join(root, f"{kind}.conf")
            if os.path.exists(main):
                try:
                    if _UPMIX_RE.search(open(main).read()):
                        found.append(main)
                except OSError:
                    pass
    return found


def take_over(path: str) -> str:
    """Move a foreign upmix file (user-owned) into our backup folder."""
    dst = os.path.join(paths.backup_dir(), time.strftime("%Y%m%d-%H%M%S"), path.lstrip("/"))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.move(path, dst)
    return dst


def parse_params(path: str) -> dict:
    """Read upmix parameters out of a foreign file (to adopt its values)."""
    txt = open(path).read()
    get = lambda k: (re.search(rf"channelmix\.{re.escape(k)}\s*=\s*([^\s}}]+)", txt) or [None, None])[1]
    out = {}
    if get("upmix-method"):
        out["method"] = get("upmix-method")
    for k, key in (("lfe-cutoff", "lfe_cutoff"), ("fc-cutoff", "fc_cutoff"),
                   ("rear-delay", "rear_delay"), ("stereo-widen", "stereo_widen")):
        if get(k):
            out[key] = float(get(k))
    if get("normalize"):
        out["normalize"] = get("normalize") == "true"
    return out
