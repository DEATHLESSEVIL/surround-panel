"""Turn saved settings into a running audio setup."""
from __future__ import annotations

import hashlib
import os
import shutil
import time

from . import effects, flatpak, paths, pw, settings as settings_mod, upmix, wiring

OURS = (effects.SINK_NAME, effects.OUTPUT_NAME)
STD_ORDER = {1: ["MONO"], 2: ["FL", "FR"], 3: ["FL", "FR", "LFE"], 4: ["FL", "FR", "RL", "RR"],
             5: ["FL", "FR", "RL", "RR", "FC"], 6: ["FL", "FR", "RL", "RR", "FC", "LFE"],
             8: ["FL", "FR", "RL", "RR", "FC", "LFE", "SL", "SR"]}


def effects_active(s) -> bool:
    return s["upmix"] == "all" or s["eq_on"] or s["environment"] != "Off"


def output_sinks(all_sinks=None):
    """Real outputs a user can pick (not our own virtual sink)."""
    return [x for x in (all_sinks or pw.sinks()) if x["name"] not in OURS]


def resolve_output(s, all_sinks=None):
    outs = output_sinks(all_sinks)
    names = [x["name"] for x in outs]
    if s.get("output_sink") in names:
        return next(x for x in outs if x["name"] == s["output_sink"])
    d = pw.default_sink()
    if d in names:
        return next(x for x in outs if x["name"] == d)
    hw = [x for x in outs if x.get("alsa_card") is not None]
    return max(hw or outs, key=lambda x: len(x["channels"]), default=None)


# ------------------------------------------------------------------ effects service
def unit_text():
    exe = shutil.which("pipewire") or "/usr/bin/pipewire"
    return f"""[Unit]
Description=Surround Panel effects (PipeWire filter-chain)
After=pipewire.service wireplumber.service
BindsTo=pipewire.service

[Service]
Type=simple
ExecStart={exe} -c {paths.EFFECTS_CONF()}
Restart=on-failure
RestartSec=2
Slice=session.slice

[Install]
WantedBy=pipewire.service
"""


def ensure_unit():
    d = paths.systemd_user_dir()
    os.makedirs(d, exist_ok=True)
    f = os.path.join(d, paths.SERVICE)
    text = unit_text()
    if not os.path.exists(f) or open(f).read() != text:
        with open(f, "w") as fh:
            fh.write(text)
        pw.systemctl_user("daemon-reload")


def service_running() -> bool:
    return pw.systemctl_user("is-active", paths.SERVICE).stdout.strip() == "active"


def _structural_key(s, target, positions):
    frozen = dict(s, eq=[0] * 10, eq_on=False, env_amount=1.0)
    return hashlib.sha256(effects.build_config(frozen, target, positions).encode()).hexdigest()


def _wait_for_sink(name, timeout=6.0):
    end = time.time() + timeout
    while time.time() < end:
        if any(x["name"] == name for x in pw.sinks()):
            return True
        time.sleep(0.2)
    return False


def apply_effects(s, out, msgs):
    key_file = os.path.join(paths.config_dir(), ".effects-key")
    if not effects_active(s):
        if pw.default_sink() == effects.SINK_NAME and out:
            pw.set_default_sink(out["name"])
        if service_running() or os.path.exists(key_file):
            pw.systemctl_user("disable", "--now", paths.SERVICE)
            if os.path.exists(key_file):
                os.remove(key_file)
            msgs.append("Effects path stopped; audio goes straight to the speakers.")
        return
    if not out:
        msgs.append("No output device found for the effects path.")
        return
    positions = [pw.PA_SHORT.get(c, c.upper()) for c in out["channels"]]
    conf = effects.build_config(s, out["name"], positions)
    key = _structural_key(s, out["name"], positions)
    old_key = open(key_file).read() if os.path.exists(key_file) else None
    with open(paths.EFFECTS_CONF(), "w") as f:
        f.write(conf)
    ensure_unit()
    if key != old_key or not service_running():
        pw.systemctl_user("enable", paths.SERVICE)
        pw.systemctl_user("restart", paths.SERVICE)
        with open(key_file, "w") as f:
            f.write(key)
        if not _wait_for_sink(effects.SINK_NAME):
            msgs.append("Effects service did not come up - see: journalctl --user -u " + paths.SERVICE)
            return
        msgs.append(f"Effects path running into {out['description']}.")
    else:
        effects.set_live(effects.live_params(s))
    if pw.default_sink() != effects.SINK_NAME:
        pw.set_default_sink(effects.SINK_NAME)


# ------------------------------------------------------------------ everything
def apply(s=None, restart_pulse=True) -> list[str]:
    s = s or settings_mod.load()
    msgs = []
    all_sinks = pw.sinks()
    out = resolve_output(s, all_sinks)

    changed = upmix.sync(s["upmix"] != "off", s["upmix_params"])
    if "pipewire-pulse" in changed and restart_pulse:
        pw.restart_user_services("pipewire-pulse.service")
        msgs.append("Restarted pipewire-pulse (apps using PulseAudio reconnect).")
        time.sleep(1.0)
    if changed & {"client", "client-rt"}:
        msgs.append("Native PipeWire apps pick up the upmix change when restarted.")

    base = {x["name"]: STD_ORDER.get(len(x["channels"]), [pw.PA_SHORT.get(c, c) for c in x["channels"]])
            for x in output_sinks(all_sinks) if x.get("alsa_card") is not None}
    if wiring.sync(s.get("wiring", {}), base):
        pw.restart_user_services("wireplumber.service")
        msgs.append("Speaker wiring updated (WirePlumber restarted).")
        time.sleep(1.5)

    if flatpak.available():
        want = set(s.get("flatpak_pulse", []))
        for app in flatpak.apps():
            if flatpak.is_routed(app) != (app in want):
                flatpak.set_routed(app, app in want)
                msgs.append(f"{app}: {'uses' if app in want else 'no longer forced to'} the PulseAudio route "
                            "(restart the app).")

    apply_effects(s, out, msgs)
    return msgs


def disable_all():
    """Used by the uninstaller: remove everything the app manages (not the jack retask)."""
    s = settings_mod.load()
    s.update(upmix="off", eq_on=False, environment="Off", flatpak_pulse=[], wiring={})
    msgs = apply(s)
    f = os.path.join(paths.systemd_user_dir(), paths.SERVICE)
    if os.path.exists(f):
        pw.systemctl_user("disable", "--now", paths.SERVICE)
        os.remove(f)
        pw.systemctl_user("daemon-reload")
    return msgs
