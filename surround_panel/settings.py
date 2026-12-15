"""Persistent user settings (~/.config/surround-panel/settings.json)."""
import copy
import json
import os

from . import paths

DEFAULTS = {
    "version": 1,
    "output_sink": None,            # hardware sink the effects path plays into (None = auto)
    "upmix": "off",                 # off | stereo (per-app config) | all (through Surround Panel sink)
    "upmix_params": {
        "method": "psd",            # psd (smart) | simple
        "lfe_cutoff": 150,          # Hz; 0 disables the generated subwoofer channel
        "fc_cutoff": 12000,         # Hz lowpass for the generated center channel
        "rear_delay": 12.0,         # ms
        "stereo_widen": 0.0,        # 0..1
        "normalize": True,
    },
    "eq_on": False,
    "eq": [0] * 10,
    "eq_preset": "Flat",
    "environment": "Off",
    "env_amount": 1.0,
    "flatpak_pulse": [],            # flatpak app ids routed via the PulseAudio layer
    "wiring": {},                   # sink name -> "swap_clfe" | "swap_front_rear" | "swap_both"
}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def first_run_defaults():
    """Start from what the system already does, so the first Apply changes nothing."""
    from . import flatpak, upmix
    s = copy.deepcopy(DEFAULTS)
    try:
        s["flatpak_pulse"] = [a for a in flatpak.apps() if flatpak.is_routed(a)]
    except OSError:
        pass
    for f in upmix.foreign_configs():
        try:
            s["upmix_params"].update(upmix.parse_params(f))
            s["upmix"] = "stereo"
            break
        except OSError:
            continue
    return s


def load():
    try:
        with open(paths.SETTINGS()) as f:
            return _merge(DEFAULTS, json.load(f))
    except FileNotFoundError:
        return first_run_defaults()
    except (OSError, ValueError):
        return copy.deepcopy(DEFAULTS)


def save(s):
    p = paths.SETTINGS()
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, indent=2)
    os.replace(tmp, p)
