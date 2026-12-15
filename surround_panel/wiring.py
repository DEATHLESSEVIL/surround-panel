"""Fix mis-wired speakers by relabelling a sound card's channels (WirePlumber >= 0.5)."""
from __future__ import annotations

import os

from . import paths

FILENAME = "50-surround-panel-wiring.conf"

SWAPS = {
    "none": "As wired",
    "swap_clfe": "Swap Center and Subwoofer",
    "swap_front_rear": "Swap Front and Rear",
    "swap_both": "Swap both",
}


def remap(channels: list[str], mode: str) -> list[str]:
    """channels: short names (FL FR RL RR FC LFE ...). Returns relabelled hardware order."""
    pairs = []
    if mode in ("swap_clfe", "swap_both"):
        pairs.append(("FC", "LFE"))
    if mode in ("swap_front_rear", "swap_both"):
        pairs += [("FL", "RL"), ("FR", "RR")]
    out = list(channels)
    for a, b in pairs:
        if a in out and b in out:
            i, j = out.index(a), out.index(b)
            out[i], out[j] = out[j], out[i]
    return out


def path():
    return os.path.join(paths.wireplumber_conf_dir(), FILENAME)


def render(rules: dict[str, list[str]]) -> str:
    body = []
    for node, pos in sorted(rules.items()):
        body.append(f"""  {{ matches = [ {{ node.name = "{node}" }} ]
    actions = {{ update-props = {{ audio.position = [ {' '.join(pos)} ] }} }} }}""")
    return ("# Managed by Surround Panel - speaker wiring fixes\nmonitor.alsa.rules = [\n"
            + "\n".join(body) + "\n]\n")


def sync(wiring: dict[str, str], base_maps: dict[str, list[str]]) -> bool:
    """wiring: sink -> mode; base_maps: sink -> unswapped short channel list. Returns changed."""
    rules = {s: remap(base_maps[s], m) for s, m in wiring.items() if m != "none" and s in base_maps}
    f = path()
    old = open(f).read() if os.path.exists(f) else None
    if not rules:
        if old is not None:
            os.remove(f)
            return True
        return False
    text = render(rules)
    if text != old:
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f, "w") as fh:
            fh.write(text)
        return True
    return False
