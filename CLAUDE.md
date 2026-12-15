# Surround Panel - notes for continuing work

Read this first in a new session (e.g. after the machine was reinstalled).

## Layout

```
install.sh                  universal user-level installer (pacman/apt/dnf/zypper deps), also curl|bash
surround_panel/
  detect.py                 /proc/asound + sysfs + amixer + pactl -> cards, HDA pins, jack states, advice,
                            retask_plan()/retask_firmware()
  retask.py                 root helper: apply/revert firmware patch + modprobe option, initramfs rebuild
  effects.py                EQ/environment presets, procedural impulse responses, filter-chain config,
                            live param updates (pw-cli set-param ... Props)
  upmix.py                  stream.properties drop-ins; detects/adopts foreign upmix configs
  core.py                   settings -> running system (upmix files, wiring, flatpak, effects service,
                            default sink switching)
  pw.py                     pactl/systemctl wrappers, volume<->dB (cubic)
  tones.py                  per-channel pink-noise test sounds (pw-play, paplay fallback)
  wiring.py                 WirePlumber audio.position swap rules
  flatpak.py                add/remove only our `!xdg-run/pipewire-0` override entry
  settings.py               JSON settings; first run adopts existing system state
  gui.py                    PyQt6 UI (pages: Speakers, Upmix, Sound Effects, Connectors)
  cli.py                    `surround-panel <cmd>`; no args -> GUI
tests/                      unit tests (fixtures: real ALC887 codec dump) + integration/run.sh
```

Installed copy lives in `~/.local/share/surround-panel/app`; launcher `~/.local/bin/surround-panel`.
After editing source, re-run `./install.sh --yes` (or copy `surround_panel/` over) to update it.

## Verified facts (don't re-derive)

- HDA line-out sequence order is **Front(0), C/LFE(1), Surround(2), Side(3)**. On the 3-jack
  retask the **pink** (rear mic, 0x18 on ALC887) carries **Center/LFE** and **blue** (line in,
  0x1a) carries **Surround**. Confirmed by the codec's own `Center/LFE`/`Surround Playback Switch`
  controls in `/proc/asound/card0/codec#0`. `detect.retask_plan()` reproduces a known working
  hda-jack-retask config exactly (except the cosmetic colour nibble) - see tests/test_detect.py.
- `/proc/asound/cardN/codec#M` "Pin Default" is the chip/BIOS value; user overrides are only in
  `/sys/class/sound/hwCxDy/user_pin_configs`. "Pin-ctls: ... OUT" on a mic/line pin shows retasking.
- ALSA jack kcontrols are `iface=CARD`; read them by `numid` (`amixer cget name=...` fails).
- WirePlumber `stream.rules` only affect state restore; they cannot enable channelmix upmix.
  Upmix must be set where the stream is created (pipewire-pulse.conf.d / client.conf.d) or done
  by our own filter-chain playback stream ("Everything" mode).
- filter-chain: one output port can feed several inputs (EQ -> mixer + convolver works).
  The playback stream with `channelmix.upmix=true` + `target.object=<6ch sink>` upmixes 2->6.
  `node.dont-fallback=true` prevents the chain looping into itself if the target disappears.
- Live params: `pw-cli set-param <sink node id> Props '{ params = [ "eqL0:Gain" 3.0 ... ] }'`
  works without restarting (measured). Structural changes (environment, target, upmix props)
  need a restart; core.py hashes a "structural" config to decide.
- `pactl -f json` sink objects have no `card` key; use `properties["device.name"]` (pulse card)
  and `properties["alsa.card"]`.
- When measuring with `parec`, always pass `--channel-map`; the default 6ch map differs.
- PyQt6 converts tuple item data to lists, so `findData(tuple)` fails: store strings.
- `pipewire --version` prints two "libpipewire" lines (compiled/linked).
- Flatpak apps using PipeWire natively (Spotify) show `aux0,aux1` channels and ignore host
  client.conf; routing them to the Pulse socket fixes upmix.

## Reference machine (where it was developed)

CachyOS, KDE Plasma (Wayland), PipeWire 1.6.12, WirePlumber 0.5.21, Python 3.14, PyQt6 6.12.
Realtek ALC887-VD with the 3-jack retask already applied by an older `hda-jack-retask` config
(the app detects it as "foreign" and leaves it alone). The owner keeps that machine's
config backup in a separate private repo.

## Testing

- `python3 -m unittest discover -s tests -t .` (no hardware needed).
- `tests/integration/run.sh`: silent; temporary null sink; checks tone isolation, upmix,
  live EQ, reverb. Doesn't touch user settings or the default sink.
- GUI screenshot without a display: `QT_QPA_PLATFORM=offscreen`, build `gui.Window()`, `w.grab().save(...)`.
  On KDE Wayland: `spectacle -b -n -a -o out.png` captures the active window.

## Ideas / not done yet

- Per-speaker distance/delay compensation and bass management for small satellites.
- WirePlumber 0.4 (lua) support for wiring swaps (0.5+ only now).
- 7.1 retask using the front headphone jack as Side (some boards allow it).
- Installer tested only on Arch/CachyOS; verify on Debian/Ubuntu 24.04+, Fedora, openSUSE.
- Retask apply/revert run the helper from the user-owned install dir via pkexec; a root-owned
  copy would be stricter.
