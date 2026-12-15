"""Thin wrappers around pactl / systemctl for PipeWire (pipewire-pulse) control."""
from __future__ import annotations

import json
import math
import re
import subprocess

NORM = 65536            # PA_VOLUME_NORM (100 %, 0 dB)

PA_SHORT = {"front-left": "FL", "front-right": "FR", "rear-left": "RL", "rear-right": "RR",
            "front-center": "FC", "lfe": "LFE", "side-left": "SL", "side-right": "SR",
            "rear-center": "RC", "mono": "MONO", "front-left-of-center": "FLC",
            "front-right-of-center": "FRC"}
PRETTY = {"front-left": "Front Left", "front-right": "Front Right", "rear-left": "Rear Left",
          "rear-right": "Rear Right", "front-center": "Center", "lfe": "Subwoofer",
          "side-left": "Side Left", "side-right": "Side Right", "rear-center": "Rear Center",
          "mono": "Mono"}


def run(cmd, timeout=8, check=False):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        if check:
            raise RuntimeError(f"{cmd[0]}: {e}") from e
        return ""
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(cmd)}: {r.stderr.strip() or r.returncode}")
    return r.stdout


def pactl_json(*args):
    out = run(["pactl", "-f", "json", *args])
    try:
        return json.loads(out) if out.strip() else []
    except json.JSONDecodeError:
        return []


def sinks():
    res = []
    for s in pactl_json("list", "sinks"):
        chans = [c for c in s.get("channel_map", "").split(",") if c]
        vol = s.get("volume", {})
        props = s.get("properties", {})
        res.append({
            "index": s["index"], "name": s["name"], "description": s.get("description", s["name"]),
            "channels": chans,
            "volumes": [vol.get(c, {}).get("value", NORM) for c in chans],
            "mute": s.get("mute", False),
            "state": s.get("state", ""),
            "alsa_card": props.get("alsa.card"),
            "device_name": props.get("device.name"),     # pulse card name
            "is_virtual": props.get("device.api") is None or "media.class" in props and
                          props.get("node.virtual") == "true",
            "props": props,
            "active_port": s.get("active_port"),
        })
    return res


def default_sink():
    return run(["pactl", "get-default-sink"]).strip() or None


def set_default_sink(name):
    run(["pactl", "set-default-sink", name], check=True)


def set_channel_volumes(sink, values):
    run(["pactl", "set-sink-volume", sink, *[str(int(max(0, v))) for v in values]], check=True)


def set_mute(sink, mute):
    run(["pactl", "set-sink-mute", sink, "1" if mute else "0"], check=True)


def cards():
    return pactl_json("list", "cards")


def set_card_profile(card, profile):
    run(["pactl", "set-card-profile", card, profile], check=True)


def vol_to_db(v):
    return 60 * math.log10(v / NORM) if v > 0 else float("-inf")      # cubic mapping


def db_to_vol(db):
    return int(round(NORM * 10 ** (db / 60)))


def versions():
    pw = re.search(r"libpipewire ([\d.]+)", run(["pipewire", "--version"]))
    wp = re.search(r"libwireplumber ([\d.]+)", run(["wireplumber", "--version"]))
    info = run(["pactl", "info"])
    server = re.search(r"Server Name: (.*)", info)
    return {"pipewire": pw[1] if pw else None, "wireplumber": wp[1] if wp else None,
            "server": server[1] if server else None}


def systemctl_user(*args, timeout=20):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=timeout)


def restart_user_services(*units):
    systemctl_user("restart", *units)
