#!/usr/bin/env bash
# Silent end-to-end test against the running PipeWire. Creates a temporary 6-channel
# null sink, runs the effects chain in a private `pipewire -c` process (not the user
# service), measures what reaches each channel, then cleans up. Never changes the
# default device or the user's settings.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"
export XDG_CACHE_HOME="$T/cache" XDG_CONFIG_HOME="$T/config"
MAP=front-left,front-right,rear-left,rear-right,front-center,lfe
MOD=$(pactl load-module module-null-sink sink_name=sp_itest channels=6 channel_map=$MAP sink_properties=device.description=SP-itest)
PW=""
cleanup() { [[ -n $PW ]] && kill "$PW" 2>/dev/null; pactl unload-module "$MOD" 2>/dev/null; rm -rf "$T"; }
trap cleanup EXIT
cd "$T"
py() { python3 -I -c "import sys; sys.path[:0]=['$ROOT','$ROOT/tests/integration']; $1"; }
py "import measure as m; m.stereo_noise('noise.wav'); m.stereo_noise('sine1k.wav', freq=1000)"
fail=0
measure() {  # measure <label> <check-python> <cmd...>
  local label=$1 check=$2; shift 2
  rm -f rec.raw
  parec --device=sp_itest.monitor --channels=6 --channel-map=$MAP --format=float32le --rate=48000 --raw rec.raw & local R=$!
  sleep 0.3; "$@"; kill $R; wait $R 2>/dev/null || true
  if py "import measure as m; r=[m.db(v) for v in m.rms('rec.raw',6)]; FL,FR,RL,RR,FC,LFE=r; print('  ', '$label'.ljust(28), ' '.join(f'{x:6.1f}' for x in r)); sys.exit(0 if ($check) else 1)"; then :; else echo "   FAIL: $label ($check)"; fail=1; fi
}
echo "channels:                       FL     FR     RL     RR     FC    LFE"
echo "-- per-speaker test tones"
for i in 0 1 2 3 4 5; do
  measure "tone $i" "max(range(6), key=lambda k: r[k]) == $i and sorted(r)[-2] < -90" \
    py "from surround_panel import tones; tones.play('sp_itest', '$MAP'.split(','), $i).wait()"
done
start_chain() {  # start_chain <settings-json>
  [[ -n $PW ]] && { kill "$PW"; wait "$PW" 2>/dev/null || true; }
  py "import json; from surround_panel import effects as e; s=json.loads('''$1'''); open('fx.conf','w').write(e.build_config(s,'sp_itest',['FL','FR','RL','RR','FC','LFE']))"
  pipewire -c "$T/fx.conf" >fx.log 2>&1 & PW=$!
  for _ in $(seq 50); do pactl list short sinks | grep -q surround_panel.sink && break; sleep 0.1; done
  sleep 0.4
}
BASE='{"environment":"Off","env_amount":1.0,"eq":[0,0,0,0,0,0,0,0,0,0],"eq_on":false,"upmix":"all","upmix_params":{"method":"psd","lfe_cutoff":150,"fc_cutoff":12000,"rear_delay":12,"normalize":true}}'
echo "-- effects chain, upmix everything"
start_chain "$BASE"
measure "stereo noise -> all 6" "min(r) > -60" pw-play --target surround_panel.sink noise.wav
measure "1 kHz mono -> no rears/LFE" "RL < -90 and LFE < -80 and FC > -20" pw-play --target surround_panel.sink sine1k.wav
echo "-- live EQ (-12 dB at 1 kHz, no restart)"
py "from surround_panel import effects as e; import json; s=json.loads('''$BASE'''); s['eq'][5]=-12; s['eq_on']=True; assert e.set_live(e.live_params(s))"
measure "1 kHz after EQ cut" "FL < -27" pw-play --target surround_panel.sink sine1k.wav
echo "-- environment (Concert Hall) adds a tail"
start_chain "${BASE/\"Off\"/\"Concert Hall\"}"
measure "noise through reverb" "FL > -30" pw-play --target surround_panel.sink noise.wav
grep -qi error fx.log && { echo "   chain log has errors:"; cat fx.log; fail=1; }
((fail)) && { echo "INTEGRATION FAILED"; exit 1; } || echo "integration OK"
