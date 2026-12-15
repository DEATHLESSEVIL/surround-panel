"""Command line: `surround-panel` (GUI) or `surround-panel <command>`."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

USAGE = """usage: surround-panel [command]

  (no command)            open the control panel
  detect [--json]         list sound cards, jacks, what is plugged in, and advice
  status                  current settings and audio path
  upmix off|stereo|all    stereo->surround: off, per-app (keeps real 5.1), or everything
  env list | <name> [amount]   room environment, e.g.  env "Living Room" 1.2   /  env Off
  eq list | off | <preset> | set g1 ... g10      10-band equalizer (dB)
  output list | <sink>    hardware output used by the effects path
  test [sink]             play a test sound on every speaker in turn
  wiring <sink> as-wired|swap-clfe|swap-front-rear|swap-both   fix swapped speaker cables
  retask plan|apply|revert|status   5.1 jack retasking (apply/revert ask for admin rights)
  apply                   re-apply saved settings
  adopt                   take over hand-made upmix configs in ~/.config/pipewire (keeps their tuning)
  reset                   turn off everything Surround Panel manages (used by the uninstaller)
"""


def _settings():
    from . import settings
    return settings


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        from .gui import run
        return run()
    cmd, args = argv[0], argv[1:]
    from . import core, detect, effects, pw
    st = _settings()
    s = st.load()

    def save_apply():
        st.save(s)
        for m in core.apply(s):
            print(m)

    if cmd in ("-h", "--help", "help"):
        print(USAGE)
    elif cmd == "detect":
        cards = detect.detect()
        print(json.dumps(detect.to_dict(cards), indent=2) if "--json" in args else detect.report(cards))
    elif cmd == "status":
        out = core.resolve_output(s)
        print(f"output:      {out['description'] if out else '-'}  [{out['name'] if out else ''}]")
        print(f"upmix:       {s['upmix']}  {s['upmix_params']}")
        print(f"eq:          {'on' if s['eq_on'] else 'off'}  {s['eq_preset']}  {s['eq']}")
        print(f"environment: {s['environment']} x{s['env_amount']}")
        print(f"path:        {'via Surround Panel sink' if core.effects_active(s) else 'direct'}"
              f"  (service {'running' if core.service_running() else 'stopped'})")
        print(f"default:     {pw.default_sink()}")
        print(f"versions:    {pw.versions()}")
    elif cmd == "upmix":
        if not args or args[0] not in ("off", "stereo", "all"):
            sys.exit("upmix off|stereo|all")
        s["upmix"] = args[0]
        save_apply()
    elif cmd == "env":
        if not args or args[0] == "list":
            print("\n".join(effects.ENVIRONMENTS))
            return
        name = next((n for n in effects.ENVIRONMENTS if n.lower() == args[0].lower()), None)
        if not name:
            sys.exit(f"unknown environment {args[0]!r}; try: surround-panel env list")
        s["environment"] = name
        if len(args) > 1:
            s["env_amount"] = max(0.0, min(2.0, float(args[1])))
        save_apply()
    elif cmd == "eq":
        if not args or args[0] == "list":
            for k, v in effects.EQ_PRESETS.items():
                print(f"{k:<14} {v}")
            return
        if args[0] == "off":
            s["eq_on"] = False
        elif args[0] == "set":
            g = [max(-12.0, min(12.0, float(x))) for x in args[1:11]]
            if len(g) != 10:
                sys.exit("eq set needs 10 gains (dB)")
            s.update(eq=g, eq_on=True, eq_preset="Custom")
        else:
            name = next((n for n in effects.EQ_PRESETS if n.lower() == " ".join(args).lower()), None)
            if not name:
                sys.exit("unknown preset; try: surround-panel eq list")
            s.update(eq=list(effects.EQ_PRESETS[name]), eq_on=True, eq_preset=name)
        save_apply()
    elif cmd == "output":
        outs = core.output_sinks()
        if not args or args[0] == "list":
            for o in outs:
                print(f"{o['name']}\t{len(o['channels'])}ch\t{o['description']}")
            return
        if args[0] not in [o["name"] for o in outs]:
            sys.exit("unknown sink; see: surround-panel output list")
        s["output_sink"] = args[0]
        save_apply()
    elif cmd == "wiring":
        modes = {"as-wired": "none", "swap-clfe": "swap_clfe", "swap-front-rear": "swap_front_rear",
                 "swap-both": "swap_both"}
        if len(args) != 2 or args[1] not in modes:
            sys.exit("wiring <sink> " + "|".join(modes))
        s["wiring"][args[0]] = modes[args[1]]
        save_apply()
    elif cmd == "test":
        from . import tones
        out = next((o for o in core.output_sinks() if o["name"] == args[0]), None) if args \
            else core.resolve_output(s)
        if not out:
            sys.exit("no such output")
        for i, ch in enumerate(out["channels"]):
            print(f"  {pw.PRETTY.get(ch, ch)}")
            tones.play(out["name"], out["channels"], i).wait()
            time.sleep(0.3)
    elif cmd == "retask":
        from . import retask
        sub = args[0] if args else "plan"
        if sub in ("apply", "revert") and os.geteuid() != 0:
            helper = os.path.join(os.path.dirname(os.path.abspath(__file__)), "retask.py")
            runner = ["sudo"] if sys.stdin.isatty() else ["pkexec"]
            sys.exit(subprocess.call(runner + [sys.executable, "-I", helper, *args]))
        retask.main(args)
    elif cmd == "apply":
        for m in core.apply(s):
            print(m)
    elif cmd == "adopt":
        from . import upmix
        home = os.path.expanduser("~")
        mine = [f for f in upmix.foreign_configs() if f.startswith(home)]
        if not mine:
            print("Nothing to adopt.")
            return
        for f in mine:
            s["upmix_params"].update(upmix.parse_params(f))
            print(f"adopted {f} -> backup at {upmix.take_over(f)}")
        if s["upmix"] == "off":
            s["upmix"] = "stereo"
        save_apply()
    elif cmd == "reset":
        for m in core.disable_all():
            print(m)
    else:
        print(USAGE)
        sys.exit(2)


if __name__ == "__main__":
    main()
