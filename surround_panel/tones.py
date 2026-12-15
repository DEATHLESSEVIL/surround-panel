"""Per-speaker test sounds (pink noise; low-passed noise for the subwoofer)."""
from __future__ import annotations

import array
import math
import os
import random
import shutil
import struct
import subprocess
import sys

from . import paths
from .pw import PA_SHORT

SR = 48000


def _pink(n, rng):
    b0 = b1 = b2 = b3 = b4 = b5 = b6 = 0.0
    out = []
    for _ in range(n):
        w = rng.uniform(-1, 1)
        b0 = .99886 * b0 + w * .0555179; b1 = .99332 * b1 + w * .0750759
        b2 = .96900 * b2 + w * .1538520; b3 = .86650 * b3 + w * .3104856
        b4 = .55000 * b4 + w * .5329522; b5 = -.7616 * b5 - w * .0168980
        out.append((b0 + b1 + b2 + b3 + b4 + b5 + b6 + w * .5362) * .11)
        b6 = w * .115926
    return out


def _lowpass(x, hz, passes=4):
    a = math.exp(-2 * math.pi * hz / SR)
    for _ in range(passes):
        y, out = 0.0, []
        for v in x:
            y += (1 - a) * (v - y)
            out.append(y)
        x = out
    return x


def tone_path(n_ch, idx, is_lfe):
    return os.path.join(paths.cache_dir(), f"tone-{n_ch}ch-{idx}{'-lfe' if is_lfe else ''}.wav")


def make_tone(n_ch, idx, is_lfe=False, secs=1.4):
    path = tone_path(n_ch, idx, is_lfe)
    if os.path.exists(path):
        return path
    rng = random.Random(42)
    n = int(secs * SR)
    sig = _pink(n, rng)
    if is_lfe:
        sig = _lowpass(sig, 90)
    peak = max(abs(v) for v in sig) or 1
    target = 0.35 if not is_lfe else 0.5
    fade = int(.03 * SR)
    sig = [v / peak * target * min(1, i / fade, (n - i) / fade) for i, v in enumerate(sig)]
    data = array.array("f", [0.0] * (n * n_ch))
    for i, v in enumerate(sig):
        data[i * n_ch + idx] = v
    if sys.byteorder == "big":
        data.byteswap()
    raw = data.tobytes()
    hdr = b"RIFF" + struct.pack("<I", 36 + len(raw)) + b"WAVE"
    hdr += b"fmt " + struct.pack("<IHHIIHH", 16, 3, n_ch, SR, SR * 4 * n_ch, 4 * n_ch, 32)
    hdr += b"data" + struct.pack("<I", len(raw))
    with open(path + ".tmp", "wb") as f:
        f.write(hdr + raw)
    os.replace(path + ".tmp", path)
    return path


def play(sink: str, channels: list[str], idx: int) -> subprocess.Popen:
    """Play the test sound on channel idx of `sink` (channels: pulse names). Non-blocking."""
    path = make_tone(len(channels), idx, channels[idx] == "lfe")
    if shutil.which("pw-play"):
        cmap = ",".join(PA_SHORT.get(c, c.upper()) for c in channels)
        cmd = ["pw-play", "--target", sink, "--channel-map", cmap, path]
    else:
        cmd = ["paplay", f"--device={sink}", f"--channel-map={','.join(channels)}", path]
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
