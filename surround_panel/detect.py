"""Universal audio port / jack detector for Linux.

Reads only what the kernel exposes to every distro:
  /proc/asound/cards, /proc/asound/cardN/codec#M   (HD-Audio codecs: pins, roles, routing)
  /sys/class/sound/hwCxDy/{init,driver,user}_pin_configs   (pin overrides / retasking)
  /proc/asound/cardN/stream0                        (USB audio channel counts)
  /proc/asound/cardN/eld#X.Y                        (HDMI/DP monitors and their channels)
  amixer jack controls                               (what is plugged in right now)
and, when PipeWire/PulseAudio is running, the card profiles from pactl.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass, field

ASOUND = "/proc/asound"
SYSSOUND = "/sys/class/sound"

# ---- HDA "Configuration Default" decoding (Intel HDA spec, section 7.3.3.31) ----
CONNECTIVITY = ["Jack", "None", "Fixed", "Jack+Fixed"]
GROSS_LOC = ["External", "Internal", "Separate", "Other"]
GEO_LOC = ["N/A", "Rear", "Front", "Left", "Right", "Top", "Bottom",
           "Special", "Special", "Special", "", "", "", "", "", ""]
DEVICE = ["Line Out", "Speaker", "HP Out", "CD", "SPDIF Out", "Digital Out",
          "Modem Line", "Modem Handset", "Line In", "Aux", "Mic In", "Telephony",
          "SPDIF In", "Digital In", "Reserved", "Other"]
CONN_TYPE = ["Unknown", '1/8"', '1/4"', "ATAPI", "RCA", "Optical", "Digital",
             "Analog", "DIN", "XLR", "RJ-11", "Combo", "", "", "", "Other"]
COLOR = ["Unknown", "Black", "Grey", "Blue", "Green", "Red", "Orange", "Yellow",
         "Purple", "Pink", "", "", "", "", "White", "Other"]
COLOR_HEX = {"Black": "#202020", "Grey": "#8a8a8a", "Blue": "#3b7dd8", "Green": "#3fae49",
             "Red": "#d33", "Orange": "#f08c1a", "Yellow": "#e8c51a", "Purple": "#8e44ad",
             "Pink": "#e86aa6", "White": "#eeeeee"}
OUTPUT_DEVICES = {"Line Out", "Speaker", "HP Out"}

# HDA line-out sequence -> channel pair (HDA order is Front, C/LFE, Surround, Side)
SEQ_ROLE = {0: "Front", 1: "Center/LFE", 2: "Surround", 3: "Side"}


@dataclass
class PinConfig:
    value: int

    @property
    def connectivity(self): return CONNECTIVITY[(self.value >> 30) & 3]
    @property
    def gross(self): return GROSS_LOC[(self.value >> 28) & 3]
    @property
    def geo(self): return GEO_LOC[(self.value >> 24) & 0xF]
    @property
    def device(self): return DEVICE[(self.value >> 20) & 0xF]
    @property
    def conn_type(self): return CONN_TYPE[(self.value >> 16) & 0xF]
    @property
    def color(self): return COLOR[(self.value >> 12) & 0xF]
    @property
    def misc(self): return (self.value >> 8) & 0xF
    @property
    def assoc(self): return (self.value >> 4) & 0xF
    @property
    def seq(self): return self.value & 0xF

    @property
    def location(self):
        return f"{self.gross} {self.geo}".strip()

    def describe(self):
        return f"{self.device} ({self.color}, {self.connectivity} {self.location})"

    @staticmethod
    def build(connectivity=0, location=0x01, device=0, conn_type=1, color=0,
              misc=0, assoc=1, seq=0) -> int:
        return ((connectivity & 3) << 30 | (location & 0x3F) << 24 | (device & 0xF) << 20 |
                (conn_type & 0xF) << 16 | (color & 0xF) << 12 | (misc & 0xF) << 8 |
                (assoc & 0xF) << 4 | (seq & 0xF))


@dataclass
class Pin:
    nid: int
    hw_config: int                      # what the chip reports (BIOS default)
    effective_config: int               # after kernel/user overrides
    overridden: bool                    # user_pin_configs changed this pin
    pincaps: list[str] = field(default_factory=list)
    pin_ctls: list[str] = field(default_factory=list)
    controls: list[str] = field(default_factory=list)
    connections: list[int] = field(default_factory=list)
    role: str = ""                      # what the driver uses it for now
    jack_name: str | None = None
    plugged: bool | None = None

    @property
    def hw(self): return PinConfig(self.hw_config)
    @property
    def eff(self): return PinConfig(self.effective_config)
    @property
    def can_output(self): return "OUT" in self.pincaps
    @property
    def is_output_now(self): return "OUT" in self.pin_ctls
    @property
    def is_physical_jack(self):
        return self.hw.connectivity in ("Jack", "Jack+Fixed")


@dataclass
class Codec:
    card: int
    address: int
    name: str
    vendor_id: int
    subsystem_id: int
    pins: list[Pin] = field(default_factory=list)
    retask_active: bool = False

    @property
    def is_analog(self):
        return any(p.hw.device in ("Line Out", "HP Out", "Speaker", "Mic In", "Line In")
                   for p in self.pins if p.is_physical_jack)

    def rear_jacks(self):
        return [p for p in self.pins if p.is_physical_jack and p.hw.geo == "Rear"
                and p.hw.gross == "External"]


@dataclass
class Card:
    index: int
    id: str
    driver: str
    name: str
    kind: str                           # hda-analog, hdmi, usb, other
    codecs: list[Codec] = field(default_factory=list)
    max_playback_channels: int | None = None
    hdmi_monitors: list[dict] = field(default_factory=list)
    pa_card: str | None = None
    profiles: list[dict] = field(default_factory=list)
    active_profile: str | None = None


@dataclass
class Advice:
    card: int
    level: str                          # info, tip, action
    text: str
    action: str | None = None           # e.g. "retask-51", "profile:<name>"


# ------------------------------------------------------------------ helpers
def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def _run(cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _pin_table(text):
    out = {}
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) == 2:
            try:
                out[int(parts[0], 16)] = int(parts[1], 16)
            except ValueError:
                pass
    return out


# ------------------------------------------------------------------ parsers
def parse_cards(text=None):
    text = _read(f"{ASOUND}/cards") if text is None else text
    cards = []
    for m in re.finditer(r"^\s*(\d+)\s+\[(\S+)\s*\]:\s*(\S+)\s+-\s+(.*)$", text or "", re.M):
        cards.append(Card(index=int(m[1]), id=m[2], driver=m[3], name=m[4].strip(), kind="other"))
    return cards


def parse_codec(text, card, sys_dir=None):
    """Parse /proc/asound/cardN/codec#M into a Codec with its pin complexes."""
    head = lambda key: (re.search(rf"^{key}:\s*(.+)$", text, re.M) or [None, ""])[1].strip()
    addr = int(head("Address") or 0)
    codec = Codec(card=card, address=addr, name=head("Codec"),
                  vendor_id=int(head("Vendor Id") or "0", 16),
                  subsystem_id=int(head("Subsystem Id") or "0", 16))
    sys_dir = sys_dir or f"{SYSSOUND}/hwC{card}D{addr}"
    init = _pin_table(_read(f"{sys_dir}/init_pin_configs"))
    drv = _pin_table(_read(f"{sys_dir}/driver_pin_configs"))
    user = _pin_table(_read(f"{sys_dir}/user_pin_configs"))
    codec.retask_active = bool(user)

    for block in re.split(r"^(?=Node 0x)", text, flags=re.M):
        m = re.match(r"Node (0x[0-9a-f]+) \[Pin Complex\]", block)
        if not m:
            continue
        nid = int(m[1], 16)
        dm = re.search(r"Pin Default (0x[0-9a-f]+)", block)
        hw = int(dm[1], 16) if dm else init.get(nid, 0)
        eff = user.get(nid, drv.get(nid, init.get(nid, hw)))
        pin = Pin(nid=nid, hw_config=init.get(nid, hw), effective_config=eff,
                  overridden=nid in user and user[nid] != init.get(nid, hw))
        cm = re.search(r"Pincap 0x[0-9a-f]+:(.*)", block)
        pin.pincaps = cm[1].split() if cm else []
        pm = re.search(r"Pin-ctls: 0x[0-9a-f]+:(.*)", block)
        pin.pin_ctls = pm[1].split() if pm else []
        pin.controls = re.findall(r'Control: name="([^"]+)"', block)
        cn = re.search(r"Connection: \d+\n\s+(.*)", block)
        if cn:
            pin.connections = [int(x.rstrip("*"), 16) for x in cn[1].split() if x.startswith("0x")]
        pin.role = _pin_role(pin)
        codec.pins.append(pin)
    return codec


def _pin_role(pin: Pin) -> str:
    names = " ".join(pin.controls)
    for key, role in (("Center", "Center/LFE"), ("LFE", "Center/LFE"), ("Surround", "Surround"),
                      ("Side", "Side"), ("Headphone", "Headphone"), ("Speaker", "Speaker"),
                      ("Front Playback", "Front"), ("PCM Playback", "Front")):
        if key in names:
            return role
    e = pin.eff
    if e.connectivity == "None":
        return "unused"
    if e.device in OUTPUT_DEVICES and pin.is_output_now:
        return SEQ_ROLE.get(e.seq, "Output") if e.device == "Line Out" else e.device
    if e.device in ("Mic In", "Line In"):
        return f"{e.geo} {e.device.replace(' In', '')}".strip() if e.geo in ("Front", "Rear") else e.device
    return e.device


def parse_usb_stream(text):
    """Max playback channels from /proc/asound/cardN/stream0."""
    if not text or "Playback:" not in text:
        return None
    pb = text.split("Playback:", 1)[1].split("Capture:", 1)[0]
    ch = [int(x) for x in re.findall(r"Channels:\s*(\d+)", pb)]
    return max(ch) if ch else None


def parse_eld(text):
    if not text:
        return None
    kv = dict(re.findall(r"^(\S+)\s+(.*)$", text, re.M))
    if kv.get("monitor_present") != "1" or kv.get("eld_valid") != "1":
        return None
    chans = [int(v) for k, v in kv.items() if re.fullmatch(r"sad\d+_channels", k)]
    codings = [v for k, v in kv.items() if re.fullmatch(r"sad\d+_coding_type", k)]
    return {"monitor": kv.get("monitor_name", "unknown"),
            "max_channels": max(chans) if chans else 2,
            "formats": [re.sub(r"\[.*?\]\s*", "", c) for c in codings]}


def jack_states(card):
    """{'Line Out Front Jack': True, ...} from ALSA jack kcontrols."""
    out = {}
    ctls = re.findall(r"numid=(\d+),[^\n]*name='([^']+ Jack)'", _run(["amixer", "-c", str(card), "controls"]))
    for numid, n in ctls:
        v = _run(["amixer", "-c", str(card), "cget", f"numid={numid}"])
        m = re.search(r":\s*values=(on|off)", v)
        if m:
            out[n] = m[1] == "on"
    return out


def _match_jack(pin: Pin, jacks: dict):
    role = pin.role
    cands = []
    if role == "Center/LFE":
        cands = ["CLFE"]
    elif role in ("Surround", "Side"):
        cands = [role]
    elif role == "Front":
        cands = ["Line Out Front", "Line Out Jack", "Front Line Out"]
    elif role == "Headphone":
        cands = ["Headphone"]
    elif role == "Speaker":
        cands = ["Speaker"]
    elif "Mic" in role:
        cands = [f"{pin.eff.geo} Mic", "Mic Jack"] if pin.eff.geo in ("Front", "Rear") else ["Mic"]
    elif "Line" in role:
        cands = ["Line Jack", "Line In"]
    for c in cands:
        hits = [n for n in jacks if c in n]
        if len(hits) == 1:
            return hits[0]
        exact = [n for n in hits if n.startswith(c)]
        if exact:
            return exact[0]
    return None


def pulse_cards():
    """Card profiles from PipeWire/PulseAudio, keyed by ALSA card index."""
    raw = _run(["pactl", "-f", "json", "list", "cards"])
    try:
        data = json.loads(raw) if raw.strip() else []
    except json.JSONDecodeError:
        return {}
    out = {}
    for c in data:
        idx = c.get("properties", {}).get("alsa.card")
        if idx is None:
            continue
        profs = [{"name": n, "description": p.get("description", n),
                  "available": p.get("available", True), "sinks": p.get("sinks", 0),
                  "channels": profile_channels(n)}
                 for n, p in c.get("profiles", {}).items()]
        out[int(idx)] = {"name": c["name"], "profiles": profs, "active": c.get("active_profile")}
    return out


def profile_channels(name: str) -> int:
    m = re.search(r"surround-(\d)(\d)", name)
    if m:
        return int(m[1]) + int(m[2])
    if "stereo" in name:
        return 2
    if "mono" in name:
        return 1
    return 0


# ------------------------------------------------------------------ main entry
def detect(include_pulse=True, include_jacks=True):
    cards = parse_cards()
    pa = pulse_cards() if include_pulse else {}
    for card in cards:
        base = f"{ASOUND}/card{card.index}"
        try:
            entries = sorted(os.listdir(base))
        except OSError:
            entries = []
        for e in entries:
            if e.startswith("codec#"):
                text = _read(f"{base}/{e}")
                if text and "Codec:" in text:
                    card.codecs.append(parse_codec(text, card.index))
            elif e.startswith("eld#"):
                eld = parse_eld(_read(f"{base}/{e}"))
                if eld:
                    eld["port"] = e[4:]
                    card.hdmi_monitors.append(eld)
        if "stream0" in entries:
            card.kind = "usb"
            card.max_playback_channels = parse_usb_stream(_read(f"{base}/stream0"))
        elif any(e.startswith("eld#") for e in entries) or "HDMI" in card.name.upper():
            card.kind = "hdmi"
            card.max_playback_channels = max([m["max_channels"] for m in card.hdmi_monitors] or [0]) or None
        elif any(c.is_analog for c in card.codecs):
            card.kind = "hda-analog"
        if include_jacks and card.codecs:
            jacks = jack_states(card.index)
            for codec in card.codecs:
                for pin in codec.pins:
                    pin.jack_name = _match_jack(pin, jacks) if pin.is_physical_jack else None
                    pin.plugged = jacks.get(pin.jack_name) if pin.jack_name else None
        if card.index in pa:
            card.pa_card = pa[card.index]["name"]
            card.profiles = pa[card.index]["profiles"]
            card.active_profile = pa[card.index]["active"]
        if card.kind == "hda-analog":
            outs = [p for c in card.codecs for p in c.pins
                    if p.is_physical_jack and p.is_output_now and p.role not in ("Headphone",)]
            card.max_playback_channels = {1: 2, 2: 4, 3: 6, 4: 8}.get(len(outs), 2 if outs else None)
    return cards


# ------------------------------------------------------------------ jack retasking
def retask_plan(codec: Codec):
    """Plan to turn a 3-jack rear panel (green/blue/pink) into 5.1 outputs.

    Returns dict(new_configs={nid: value}, changes=[...], warnings=[...]) or None
    when the codec doesn't fit the pattern.
    """
    rear = codec.rear_jacks()
    front_out = [p for p in rear if p.hw.device == "Line Out" and p.can_output]
    line_in = [p for p in rear if p.hw.device == "Line In" and p.can_output]
    mic = [p for p in rear if p.hw.device == "Mic In" and p.can_output]
    other_outs = [p for p in rear if p.hw.device in ("Line Out", "Speaker")]
    if len(front_out) != 1 or len(other_outs) > 1 or not line_in or not mic:
        return None
    green, blue, pink = front_out[0], line_in[0], mic[0]
    assoc = green.hw.assoc or 1
    loc = (green.hw_config >> 24) & 0x3F

    def as_line_out(p: Pin, seq: int):
        return PinConfig.build(connectivity=0, location=(p.hw_config >> 24) & 0x3F, device=0,
                               conn_type=1, color=(p.hw_config >> 12) & 0xF, misc=0,
                               assoc=assoc, seq=seq)

    new = {p.nid: p.hw_config for p in codec.pins}
    new[green.nid] = PinConfig.build(connectivity=0, location=loc, device=0, conn_type=1,
                                     color=(green.hw_config >> 12) & 0xF, misc=0, assoc=assoc, seq=0)
    new[pink.nid] = as_line_out(pink, 1)    # HDA seq 1 = Center/LFE
    new[blue.nid] = as_line_out(blue, 2)    # HDA seq 2 = Surround
    warnings = []
    front_mics = [p for p in codec.pins if p.is_physical_jack and p.hw.device == "Mic In"
                  and p.hw.geo == "Front"]
    if not front_mics:
        warnings.append("No front-panel mic jack: you will have no analog mic input on this card.")
    return {
        "codec": codec,
        "new_configs": new,
        "changes": [
            (green.nid, f"{green.hw.color} jack stays Front left/right"),
            (pink.nid, f"{pink.hw.color} jack (was rear Mic) becomes Center/Subwoofer"),
            (blue.nid, f"{blue.hw.color} jack (was Line In) becomes Rear (Surround) left/right"),
        ],
        "warnings": warnings,
    }


def retask_firmware(plan) -> str:
    c = plan["codec"]
    lines = ["[codec]", f"0x{c.vendor_id:08x} 0x{c.subsystem_id:08x} {c.address}", "", "[pincfg]"]
    lines += [f"0x{nid:02x} 0x{val:08x}" for nid, val in sorted(plan["new_configs"].items())]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ advice
def advise(cards):
    tips = []
    for card in cards:
        for codec in card.codecs:
            if card.kind != "hda-analog":
                continue
            if codec.retask_active:
                outs = [p for p in codec.pins if p.overridden and p.is_output_now]
                tips.append(Advice(card.index, "info",
                                   f"{codec.name}: jack retasking is active "
                                   f"({len(outs)} input jack(s) turned into outputs).",
                                   "retask-revert"))
            elif retask_plan(codec):
                tips.append(Advice(card.index, "action",
                                   f"{codec.name} has only 3 rear jacks. They can be retasked for 5.1 "
                                   "(blue = rear speakers, pink = center/sub). Needs admin rights and a reboot.",
                                   "retask-51"))
        if card.profiles:
            # only real analog multichannel; iec958/AC3 passthrough profiles are listed
            # for many stereo USB devices and are not usable surround outputs
            best = max((p for p in card.profiles if p["available"] and p["sinks"]
                        and "analog" in p["name"] and "iec958" not in p["name"]),
                       key=lambda p: (p["channels"], "input" not in p["name"]), default=None)
            active_ch = profile_channels(card.active_profile or "")
            if best and best["channels"] > max(active_ch, 2) and card.kind != "hdmi":
                tips.append(Advice(card.index, "tip",
                                   f"Card {card.index} ({card.name}) can do {best['description']} "
                                   f"but uses {card.active_profile}.", f"profile:{best['name']}"))
        if card.kind == "hdmi":
            for m in card.hdmi_monitors:
                if m["max_channels"] > 2:
                    tips.append(Advice(card.index, "info",
                                       f"HDMI/DP '{m['monitor']}' accepts up to {m['max_channels']} channels."))
    return tips


# ------------------------------------------------------------------ output
def to_dict(cards):
    def pin_d(p: Pin):
        return {"nid": f"0x{p.nid:02x}", "role": p.role, "jack": p.is_physical_jack,
                "location": p.hw.location, "color": p.hw.color, "default_use": p.hw.device,
                "current_use": p.eff.device, "retasked": p.overridden,
                "output_now": p.is_output_now, "can_output": p.can_output,
                "plugged": p.plugged, "jack_control": p.jack_name,
                "hw_config": f"0x{p.hw_config:08x}", "config": f"0x{p.effective_config:08x}"}
    out = []
    for c in cards:
        d = {k: v for k, v in asdict(c).items() if k != "codecs"}
        d["codecs"] = [{"name": co.name, "address": co.address,
                        "vendor_id": f"0x{co.vendor_id:08x}", "subsystem_id": f"0x{co.subsystem_id:08x}",
                        "retask_active": co.retask_active,
                        "pins": [pin_d(p) for p in co.pins if p.is_physical_jack or p.overridden]}
                       for co in c.codecs]
        out.append(d)
    return {"cards": out, "advice": [asdict(a) for a in advise(cards)]}


def report(cards) -> str:
    L = []
    for c in cards:
        ch = f", up to {c.max_playback_channels} ch" if c.max_playback_channels else ""
        L.append(f"Card {c.index} [{c.id}] {c.name}  ({c.kind}{ch})")
        if c.active_profile:
            L.append(f"  profile: {c.active_profile}")
        for co in ([] if c.kind == "hdmi" else c.codecs):
            L.append(f"  codec: {co.name} (vendor 0x{co.vendor_id:08x}, subsys 0x{co.subsystem_id:08x})"
                     + ("  [RETASKED]" if co.retask_active else ""))
            for p in co.pins:
                if not p.is_physical_jack:
                    continue
                plug = {True: "plugged", False: "empty", None: "?"}[p.plugged]
                re_ = f"  (was {p.hw.device})" if p.overridden or (
                    p.is_output_now and p.hw.device in ("Mic In", "Line In")) else ""
                L.append(f"    0x{p.nid:02x}  {p.hw.color:<7} {p.hw.location:<14} -> {p.role:<12} {plug}{re_}")
        for m in c.hdmi_monitors:
            L.append(f"  monitor on port {m['port']}: {m['monitor']}, {m['max_channels']} ch {'/'.join(m['formats'])}")
    tips = advise(cards)
    if tips:
        L.append("")
        L += [f"[{t.level}] card {t.card}: {t.text}" for t in tips]
    return "\n".join(L)


if __name__ == "__main__":
    import sys
    cs = detect()
    print(json.dumps(to_dict(cs), indent=2) if "--json" in sys.argv else report(cs))
