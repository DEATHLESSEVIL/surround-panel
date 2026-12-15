"""Effects path: a PipeWire filter-chain virtual sink.

  apps -> [Surround Panel sink, stereo] -> 10-band EQ -> room reverb (convolution)
       -> playback stream (upmixed to the speaker layout) -> hardware sink

Room "environments" are synthetic impulse responses generated here (no third-party
assets): exponentially decaying noise with separate high/low decay, pre-delay,
early reflections, discrete echoes and flutter, decorrelated left/right.
"""
from __future__ import annotations

import array
import json
import math
import os
import random
import struct
import subprocess
import sys

from . import paths

SR = 48000
IR_VERSION = 2

EQ_FREQS = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
EQ_Q = 1.41

EQ_PRESETS = {
    "Flat":        [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    "Bass Boost":  [7, 6, 4, 2, 0, 0, 0, 0, 0, 0],
    "Treble Boost": [0, 0, 0, 0, 0, 0, 2, 4, 6, 7],
    "Loudness":    [6, 4, 2, 0, -1, -1, 0, 2, 4, 5],
    "Vocal":       [-3, -2, -1, 1, 3, 4, 3, 1, 0, -1],
    "Pop":         [-1, 1, 3, 4, 2, 0, -1, -1, 1, 2],
    "Rock":        [5, 4, 2, -1, -2, -1, 2, 3, 4, 4],
    "Club":        [0, 0, 2, 3, 3, 3, 2, 1, 0, 0],
    "Dance":       [6, 5, 2, 0, 0, -2, -2, -2, 0, 2],
    "Live":        [-2, 0, 2, 3, 3, 3, 2, 1, 1, 1],
    "Soft":        [2, 1, 0, -1, -1, 0, 1, 2, 3, 4],
    "Night (quiet)": [-4, -3, -1, 0, 1, 2, 2, 1, -1, -2],
}

# rt60: decay time (s); predelay: ms; hf: high-frequency decay ratio (1 = as long as lows)
# tone: lowpass of the diffuse tail (Hz); er: early reflections [(ms, gain)];
# echoes: discrete repeats [(ms, gain)]; flutter: (spacing ms, count, decay per bounce);
# density: diffuse tail level; wet/dry: default mix; direct_lp: muffled direct sound (Hz)
ENVIRONMENTS: dict[str, dict | None] = {
    "Off": None,
    "Room":           dict(rt60=0.45, predelay=4, hf=0.6, tone=7000, er=[(7, .5), (11, .4), (17, .3)], wet=.22),
    "Living Room":    dict(rt60=0.55, predelay=6, hf=0.45, tone=5000,
                           er=[(6, .45), (13, .35), (19, .25), (27, .2)], wet=.25),
    "Padded Cell":    dict(rt60=0.18, predelay=2, hf=0.3, tone=2500, er=[(3, .3), (5, .2)], wet=.18),
    "Bathroom":       dict(rt60=1.4, predelay=3, hf=0.9, tone=10000, er=[(4, .6), (8, .5), (12, .4), (16, .3)], wet=.35),
    "Hallway":        dict(rt60=1.3, predelay=10, hf=0.6, tone=6000, flutter=(14, 10, .72), wet=.3),
    "Carpeted Hallway": dict(rt60=0.5, predelay=8, hf=0.3, tone=3000, flutter=(14, 6, .55), wet=.22),
    "Stone Corridor": dict(rt60=2.1, predelay=12, hf=0.8, tone=9000, flutter=(11, 16, .8), wet=.35),
    "Alley":          dict(rt60=1.1, predelay=18, hf=0.6, tone=6000,
                           echoes=[(75, .55), (150, .32), (225, .18), (300, .1)], density=.6, wet=.35),
    "City":           dict(rt60=1.3, predelay=20, hf=0.5, tone=5000,
                           echoes=[(55, .35), (110, .28), (185, .2), (260, .12)], density=.5, wet=.25),
    "Parking Lot":    dict(rt60=1.7, predelay=8, hf=0.85, tone=9000, er=[(9, .5), (21, .4), (33, .3)], wet=.3),
    "Concert Hall":   dict(rt60=2.3, predelay=25, hf=0.55, tone=6500,
                           er=[(19, .35), (28, .3), (41, .25), (57, .2)], wet=.3),
    "Auditorium":     dict(rt60=3.0, predelay=30, hf=0.5, tone=6000, er=[(25, .3), (39, .25), (61, .2)], wet=.3),
    "Arena":          dict(rt60=4.5, predelay=45, hf=0.5, tone=5500, echoes=[(140, .3), (280, .15)], wet=.3),
    "Hangar":         dict(rt60=6.0, predelay=30, hf=0.8, tone=8000, er=[(35, .3), (70, .25)], wet=.32),
    "Cave":           dict(rt60=3.8, predelay=15, hf=0.4, tone=3500,
                           echoes=[(90, .3), (210, .2), (370, .12)], wet=.4),
    "Sewer Pipe":     dict(rt60=2.8, predelay=6, hf=0.7, tone=4000, flutter=(8, 30, .88), wet=.45),
    "Forest":         dict(rt60=1.0, predelay=30, hf=0.3, tone=3000,
                           echoes=[(45, .25), (95, .2), (160, .14), (240, .08)], density=.35, wet=.2),
    "Mountains":      dict(rt60=2.5, predelay=0, hf=0.35, tone=2500,
                           echoes=[(320, .42), (680, .26), (1050, .15), (1400, .08)], density=.25, wet=.3),
    "Underwater":     dict(rt60=1.2, predelay=2, hf=0.15, tone=600, er=[(5, .3)], density=.5,
                           direct_lp=380, wet=1.0, dry=0.0),
}


# ------------------------------------------------------------------ impulse responses
def _write_wav_float(path, samples, sr=SR):
    data = array.array("f", samples)
    if sys.byteorder == "big":
        data.byteswap()
    raw = data.tobytes()
    hdr = b"RIFF" + struct.pack("<I", 36 + len(raw)) + b"WAVE"
    hdr += b"fmt " + struct.pack("<IHHIIHH", 16, 3, 1, sr, sr * 4, 4, 32)
    hdr += b"data" + struct.pack("<I", len(raw))
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(hdr + raw)
    os.replace(tmp, path)


def generate_ir(p: dict, seed: int) -> list[float]:
    rng = random.Random(seed)
    rt60 = p["rt60"]
    echoes = p.get("echoes", [])
    fl = p.get("flutter")
    tail_end = max([rt60 * 1.2] + [ms / 1000 + rt60 * .6 for ms, _ in echoes])
    n = int(min(tail_end, 6.5) * SR)
    ir = [0.0] * n
    pre = int(p.get("predelay", 0) * SR / 1000)

    # diffuse tail: dark band decays at rt60, bright band at rt60*hf
    a = math.exp(-2 * math.pi * p.get("tone", 6000) / SR)
    d_lo = 10 ** (-3 / (rt60 * SR))
    d_hi = 10 ** (-3 / (max(rt60 * p.get("hf", .5), .02) * SR))
    g_lo = g_hi = 1.0
    ramp_n = int(.012 * SR)
    lp = 0.0
    dens = p.get("density", 1.0)
    gauss = rng.gauss
    for i in range(pre, n):
        w = gauss(0.0, 1.0)
        lp += (1 - a) * (w - lp)
        t = i - pre
        r = t / ramp_n if t < ramp_n else 1.0
        ir[i] = dens * r * (lp * g_lo * 1.4 + (w - lp) * g_hi * 0.5)
        g_lo *= d_lo
        g_hi *= d_hi

    def tap(ms, gain, width=4):
        # a short, slightly smeared reflection with per-side jitter
        c = int((ms * (1 + rng.uniform(-.04, .04))) * SR / 1000) + pre
        sign = 1 if rng.random() > .3 else -1
        for k in range(-width, width + 1):
            j = c + k
            if 0 <= j < n:
                ir[j] += sign * gain * 2.2 * (1 - abs(k) / (width + 1))

    for ms, g in p.get("er", []):
        tap(ms, g)
    for ms, g in echoes:
        tap(ms, g, width=12)
        for k in range(1, 4):      # small diffuse cluster after each echo
            tap(ms + k * rng.uniform(4, 9), g * .35 / k, width=8)
    if fl:
        spacing, count, decay = fl
        g = .5
        for k in range(1, count + 1):
            tap(spacing * k, g)
            g *= decay

    # normalise to unit energy so the wet level is predictable
    e = math.sqrt(sum(x * x for x in ir)) or 1.0
    ir = [x / e for x in ir]

    if p.get("direct_lp"):       # muffled direct sound (e.g. underwater), dry path is muted
        b = math.exp(-2 * math.pi * p["direct_lp"] / SR)
        direct = [(1 - b) * b ** k for k in range(int(.03 * SR))]
        mix = .25
        ir = [x * mix for x in ir]
        for k, v in enumerate(direct):
            ir[k] += v * 3.2
    return ir


def ir_paths(name: str) -> tuple[str, str]:
    slug = name.lower().replace(" ", "-")
    d = paths.ir_dir()
    return (os.path.join(d, f"{slug}-v{IR_VERSION}-L.wav"), os.path.join(d, f"{slug}-v{IR_VERSION}-R.wav"))


def ensure_ir(name: str) -> tuple[str, str] | None:
    p = ENVIRONMENTS.get(name)
    if not p:
        return None
    left, right = ir_paths(name)
    seed = sum(ord(c) for c in name) * 7919
    if not os.path.exists(left):
        _write_wav_float(left, generate_ir(p, seed))
    if not os.path.exists(right):
        _write_wav_float(right, generate_ir(p, seed + 1))
    return left, right


# ------------------------------------------------------------------ filter-chain config
def _db(x):
    return 10 ** (x / 20)


def preamp_db(eq_gains, eq_on):
    """Headroom so EQ boosts can't clip."""
    return -max([0] + list(eq_gains)) if eq_on else 0.0


def mixer_gains(s: dict):
    env = ENVIRONMENTS.get(s["environment"]) or {}
    amount = s.get("env_amount", 1.0)           # 0..2 multiplier of the preset's wet level
    pre = _db(preamp_db(s["eq"], s["eq_on"]))
    dry = env.get("dry", 1.0) if env else 1.0
    wet = env.get("wet", 0) * amount if env else 0.0
    if env and env.get("dry", 1.0) == 0.0:
        dry, wet = 0.0, 1.0                     # fully processed preset; amount does not apply
    return dry * pre, wet * pre


def live_params(s: dict) -> dict:
    """Parameters that can be changed on the running chain without restarting."""
    out = {}
    for side in "LR":
        for i, g in enumerate(s["eq"]):
            out[f"eq{side}{i}:Gain"] = float(g if s["eq_on"] else 0.0)
        dry, wet = mixer_gains(s)
        out[f"mix{side}:Gain 1"] = round(dry, 5)
        out[f"mix{side}:Gain 2"] = round(wet, 5)
    return out


def channel_positions(pa_map: str) -> list[str]:
    names = {"front-left": "FL", "front-right": "FR", "rear-left": "RL", "rear-right": "RR",
             "front-center": "FC", "lfe": "LFE", "side-left": "SL", "side-right": "SR",
             "mono": "MONO", "rear-center": "RC", "front-left-of-center": "FLC",
             "front-right-of-center": "FRC"}
    return [names.get(c, c.upper()) for c in pa_map.split(",") if c]


SINK_NAME = "surround_panel.sink"
OUTPUT_NAME = "surround_panel.output"


def build_config(s: dict, target_sink: str, target_positions: list[str]) -> str:
    """Complete config for `pipewire -c` hosting the filter-chain."""
    irs = ensure_ir(s["environment"])
    nodes, links = [], []
    lp = live_params(s)
    for si, side in enumerate("LR"):
        for i, f in enumerate(EQ_FREQS):
            nodes.append({"type": "builtin", "name": f"eq{side}{i}", "label": "bq_peaking",
                          "control": {"Freq": float(f), "Q": EQ_Q, "Gain": lp[f"eq{side}{i}:Gain"]}})
            if i:
                links.append({"output": f"eq{side}{i-1}:Out", "input": f"eq{side}{i}:In"})
        nodes.append({"type": "builtin", "name": f"mix{side}", "label": "mixer",
                      "control": {"Gain 1": lp[f"mix{side}:Gain 1"], "Gain 2": lp[f"mix{side}:Gain 2"]}})
        last = f"eq{side}{len(EQ_FREQS)-1}:Out"
        links.append({"output": last, "input": f"mix{side}:In 1"})
        if irs:
            nodes.append({"type": "builtin", "name": f"conv{side}", "label": "convolver",
                          "config": {"filename": irs[si], "gain": 1.0}})
            links.append({"output": last, "input": f"conv{side}:In"})
            links.append({"output": f"conv{side}:Out", "input": f"mix{side}:In 2"})

    upmix = s["upmix"] != "off" and len(target_positions) > 2
    playback = {
        "node.name": OUTPUT_NAME,
        "node.description": "Surround Panel output",
        "node.passive": True,
        "target.object": target_sink,
        "node.dont-fallback": True,
        "node.dont-reconnect": False,
        "audio.position": ["FL", "FR"],
        "stream.dont-remix": False,
    }
    if upmix:
        playback.update(upmix_props(s))
    args = {
        "node.description": "Surround Panel",
        "media.name": "Surround Panel",
        "audio.channels": 2,
        "audio.position": ["FL", "FR"],
        "filter.graph": {"nodes": nodes, "links": links,
                         "inputs": ["eqL0:In", "eqR0:In"], "outputs": ["mixL:Out", "mixR:Out"]},
        "capture.props": {"node.name": SINK_NAME, "media.class": "Audio/Sink",
                          "audio.position": ["FL", "FR"], "priority.session": 0,
                          "device.icon-name": "audio-speakers"},
        "playback.props": playback,
    }
    conf = {
        "context.properties": {"log.level": 0},
        "context.spa-libs": {"audio.convert.*": "audioconvert/libspa-audioconvert",
                             "support.*": "support/libspa-support"},
        "context.modules": [
            {"name": "libpipewire-module-rt", "args": {}, "flags": ["ifexists", "nofail"]},
            {"name": "libpipewire-module-protocol-native"},
            {"name": "libpipewire-module-client-node"},
            {"name": "libpipewire-module-adapter"},
            {"name": "libpipewire-module-filter-chain", "args": args},
        ],
    }
    # PipeWire's SPA-JSON parser accepts standard JSON
    return "# Generated by Surround Panel - edits are overwritten\n" + json.dumps(conf, indent=2) + "\n"


def upmix_props(s: dict) -> dict:
    u = s["upmix_params"]
    return {
        "channelmix.upmix": True,
        "channelmix.upmix-method": u["method"],
        "channelmix.lfe-cutoff": float(u["lfe_cutoff"]),
        "channelmix.fc-cutoff": float(u["fc_cutoff"]),
        "channelmix.rear-delay": float(u["rear_delay"]),
        "channelmix.stereo-widen": float(u.get("stereo_widen", 0.0)),
        "channelmix.mix-lfe": True,
        "channelmix.normalize": bool(u["normalize"]),
    }


# ------------------------------------------------------------------ running chain
def find_node_id(name: str) -> int | None:
    try:
        dump = json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=5).stdout or "[]")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None
    for o in dump:
        if o.get("type") == "PipeWire:Interface:Node" and \
                o.get("info", {}).get("props", {}).get("node.name") == name:
            return o["id"]
    return None


def set_live(params: dict) -> bool:
    nid = find_node_id(SINK_NAME)
    if nid is None:
        return False
    body = " ".join(f'"{k}" {v}' for k, v in params.items())
    r = subprocess.run(["pw-cli", "set-param", str(nid), "Props", f"{{ params = [ {body} ] }}"],
                       capture_output=True, text=True, timeout=5)
    return r.returncode == 0
