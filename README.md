# Surround Panel

A speaker control panel for Linux with PipeWire: per-speaker levels and test sounds,
stereo-to-surround upmix, a 10-band equalizer, room environments, and a jack detector
that can turn a 3-jack motherboard into 5.1.

![Speakers page](docs/screenshot-speakers.png)

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/DEATHLESSEVIL/surround-panel/main/install.sh | bash
```

or from a clone: `./install.sh`. Everything installs for your user (`~/.local`); `sudo` is
only used to install missing packages, and for jack retasking if you ask for it.

| Option | |
|---|---|
| `--adopt` | take over hand-made upmix configs in `~/.config/pipewire` (same sound, originals backed up) |
| `--retask` | also enable 5.1 on a 3-jack board (admin + reboot) |
| `--no-deps` | only report missing packages |
| `--yes` | no questions |
| `--uninstall [--purge]` | remove the app (and settings) |

**Needs:** PipeWire ≥ 1.0 with pipewire-pulse, Python ≥ 3.9, PyQt6, `pactl`, `pw-cli`/`pw-dump`/`pw-play`, `amixer`.
The installer knows the package names for **pacman, apt, dnf and zypper**.
Tested on Arch-based CachyOS (PipeWire 1.6, WirePlumber 0.5, KDE Plasma); the other
package managers are supported by the installer but not yet tested on real machines.

## What it does

**Speakers** – pick the output and speaker setup (stereo / 4.0 / 5.1 / 7.1 profiles), set
each speaker's level, click a speaker on the room map to hear a test sound, "test all",
even out levels. A *Wiring* option fixes swapped Center/Subwoofer or Front/Rear cables
(WirePlumber 0.5+).

**Upmix** – spread stereo across all speakers:
- *Stereo apps* (recommended): PipeWire's upmixer for PulseAudio **and** native PipeWire
  apps; games and movies with real 5.1/7.1 keep their discrete channels.
- *Everything*: all audio goes through the "Surround Panel" device and is upmixed – also
  sandboxed apps that ignore the setting above. Multichannel audio is folded to stereo first.
- Tuning: smart (PSD) or simple method, subwoofer crossover, center high-cut, rear delay,
  stereo widening, clipping protection.
- Flatpak apps that talk to PipeWire from inside their sandbox (e.g. Spotify) can be
  switched to the PulseAudio route with one tick.

**Sound Effects** – 20 room environments (Room, Living Room, Bathroom, Hallway, Stone
Corridor, Alley, City, Concert Hall, Arena, Cave, Sewer Pipe, Mountains, Underwater, …)
with an effect-amount slider, plus a 10-band equalizer with presets. EQ and amount
changes apply instantly, without interrupting playback.

![Effects page](docs/screenshot-effects.png)

**Connectors** – every sound card and jack the kernel reports: colour, position, what
it's used for now, and whether something is plugged in. HDMI/DP monitors with their
channel counts. Advice, such as switching to an unused surround profile.

![Connectors page](docs/screenshot-connectors.png)

### 5.1 on a 3-jack motherboard

Many boards only have green (line out), blue (line in) and pink (mic) jacks at the back.
Their Realtek codec can drive all three as outputs, the same as the Windows driver's 6-channel
mode. Surround Panel reads the codec's own pin configuration and writes a kernel
firmware patch (`snd-hda-intel patch=`):

| Jack | Becomes |
|---|---|
| green | Front L/R |
| blue  | Rear (surround) L/R |
| pink  | Center / Subwoofer |

The rear mic and line-in go away (the front-panel mic keeps working). Use the button on
the Connectors page or `surround-panel retask apply`, then reboot. `surround-panel retask revert` undoes it.

## Command line

```
surround-panel                      # the control panel
surround-panel detect [--json]      # cards, jacks, plugged state, advice
surround-panel status
surround-panel upmix off|stereo|all
surround-panel env list | "Concert Hall" [amount 0-2] | Off
surround-panel eq list | Rock | off | set g1 … g10
surround-panel output list | <sink>
surround-panel wiring <sink> as-wired|swap-clfe|swap-front-rear|swap-both
surround-panel test [sink]          # every speaker in turn
surround-panel retask plan|apply|revert|status
surround-panel adopt | apply | reset
```

## How it works

| Feature | Mechanism | Files |
|---|---|---|
| Speaker levels | per-channel sink volume (`pactl`) | remembered by WirePlumber |
| Stereo-app upmix | `stream.properties` drop-ins | `~/.config/pipewire/{pipewire-pulse,client,client-rt}.conf.d/50-surround-panel-upmix.conf` |
| Effects / upmix everything | a PipeWire filter-chain (EQ biquads → convolution reverb → upmixed playback stream) run as a user service | `~/.config/surround-panel/effects.conf`, `surround-panel-effects.service` |
| Room environments | impulse responses generated procedurally on first use (decay, pre-delay, reflections, echoes, damping) | `~/.cache/surround-panel/ir/` |
| Wiring fixes | WirePlumber `monitor.alsa.rules` → `audio.position` | `~/.config/wireplumber/wireplumber.conf.d/50-surround-panel-wiring.conf` |
| Flatpak routing | `flatpak override --user --nofilesystem=xdg-run/pipewire-0` | `~/.local/share/flatpak/overrides/<app>` |
| Jack retasking | HDA firmware patch + modprobe option (root) | `/usr/lib/firmware/surround-panel-retask.fw`, `/etc/modprobe.d/surround-panel-retask.conf` |
| Settings | JSON | `~/.config/surround-panel/settings.json` |

On first start the app reads what the system already does (existing upmix configs,
Flatpak overrides) so the first *Apply* changes nothing.

## Development

```bash
python3 -m surround_panel            # run from the source tree
python3 -m unittest discover -s tests -t .
tests/integration/run.sh             # silent end-to-end test on a temporary null sink
```

See [CLAUDE.md](CLAUDE.md) for design notes and the verified behaviour this relies on.

## License

MIT
