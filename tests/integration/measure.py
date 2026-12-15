"""Helpers: make test signals, record a sink's monitor, per-channel RMS."""
import array, math, random, struct, subprocess, sys, time, os

def stereo_noise(path, secs=3.0, sr=48000, corr=0.6, freq=None):
    rng = random.Random(1); out = array.array("f")
    for i in range(int(secs*sr)):
        if freq:
            v = 0.3*math.sin(2*math.pi*freq*i/sr); out.extend((v, v)); continue
        c = rng.gauss(0, .15); out.extend((corr*c + (1-corr)*rng.gauss(0,.15), corr*c + (1-corr)*rng.gauss(0,.15)))
    raw = out.tobytes()
    hdr = b"RIFF"+struct.pack("<I",36+len(raw))+b"WAVE"+b"fmt "+struct.pack("<IHHIIHH",16,3,2,sr,sr*8,8,32)+b"data"+struct.pack("<I",len(raw))
    open(path,"wb").write(hdr+raw)

def record(sink_monitor, secs, ch, path):
    p = subprocess.Popen(["parec", f"--device={sink_monitor}", f"--channels={ch}", "--format=float32le", "--rate=48000", "--raw", path])
    return p

def rms(path, ch, skip=0.5):
    a = array.array("f"); a.frombytes(open(path,"rb").read()[: (os.path.getsize(path)//(4*ch))*4*ch])
    n = len(a)//ch; s = int(skip*48000)
    res = []
    for c in range(ch):
        v = [a[i*ch+c] for i in range(s, n)]
        res.append(math.sqrt(sum(x*x for x in v)/max(len(v),1)))
    return res

def db(x): return 20*math.log10(x) if x > 1e-9 else -999
