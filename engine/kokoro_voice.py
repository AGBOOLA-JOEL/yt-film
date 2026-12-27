"""Free narration with Kokoro: a voice that runs on your own computer, with no key, no account and no monthly fee.

    python tools/kokoro_voice.py --install          (once: adds Kokoro to the engine's Python)
    python tools/kokoro_voice.py --sample           (the first passage in several voices -> takes/samples/, listen and pick)
    python tools/kokoro_voice.py --voice bf_emma --compare     (the first passage flat, then 3 livelier versions -> takes/compare/)
    python tools/kokoro_voice.py --voice bf_emma --liven 1.6 0.5   (every passage of SCRIPT.md -> takes/P01.wav, P02.wav ...)
    python tools/kokoro_voice.py --voice bf_emma --liven 1.6 0.5 P05 P09     (only these passages again)

What makes it sound human: each passage is ONE take (Kokoro restarts its tune at every call, so line by line sounds
robotic); only silence is trimmed; then --liven RANGE LIFT makes the highs higher and the lows lower with Praat
(1.6 0.5 for a woman's voice, 1.35 1.0 for a man's) without moving a single word; then a light polish. The takes as
Kokoro made them stay in takes/flat/.

Then bring the takes in and time every word, like any other recording:
    python tools/import_voice.py --passages takes/ --check

Options: --speed 0.95 (slower) or 1.1 (faster); --test (read TEST_SCRIPT.md). Voice names start with a (American) or
b (British), then f (female) or m (male). Names it says wrongly: put the spelling to SAY in kokoro_say.json next to
SCRIPT.md, e.g. {"Aplyr": "Applier"}; the script and the words on screen stay as they are.
Kokoro-82M is Apache 2.0, so the narration may be used in monetised videos.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_argv = sys.argv
sys.argv = [sys.argv[0]] + (["--test"] if "--test" in _argv else [])
import voice as V  # noqa: E402  (passages)
import ytf  # noqa: E402
sys.argv = _argv

SAMPLES = ["am_michael", "am_puck", "bm_george", "af_heart", "bf_emma"]
TAKES = V.ROOT / "takes"
MLX_MODEL = "mlx-community/Kokoro-82M-bf16"


def opt(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


def install():
    pk = ["mlx-audio", "misaki[en]"] if ytf.APPLE_SILICON else ["kokoro>=0.9.4"]
    subprocess.run([sys.executable, "-m", "pip", "install", *pk, "soundfile", "praat-parselmouth"], check=True)
    print("Kokoro is installed. Next: python tools/kokoro_voice.py --sample")


def engine():
    """-> say(text, voice, speed) returning (samples, sample rate)"""
    if ytf.APPLE_SILICON:
        try:
            from mlx_audio.tts.utils import load_model
        except ImportError:
            sys.exit("Kokoro isn't installed yet: python tools/kokoro_voice.py --install")
        m = load_model(MLX_MODEL)

        def say(text, voice, speed):
            parts = [np.asarray(r.audio, np.float32).reshape(-1)
                     for r in m.generate(text=text, voice=voice, speed=speed, lang_code=voice[0])]
            return np.concatenate(parts), 24000
        return say
    try:
        from kokoro import KPipeline
    except ImportError:
        sys.exit("Kokoro isn't installed yet: python tools/kokoro_voice.py --install")
    pipes = {}

    def say(text, voice, speed):
        p = pipes.setdefault(voice[0], None) or KPipeline(lang_code=voice[0])
        pipes[voice[0]] = p
        return np.concatenate([np.asarray(a, np.float32).reshape(-1) for _, _, a in p(text, voice=voice, speed=speed)]), 24000
    return say


def trim(x, sr, lead=0.06, tail=0.15):
    """Cut the silence at both ends, keeping a little so that soft s/f/h sounds aren't clipped; 12 ms fades."""
    n = int(0.01 * sr)
    r = np.sqrt(np.mean(x[:len(x) // n * n].reshape(-1, n) ** 2, axis=1))
    on = np.where(r > np.abs(x).max() * 10 ** (-40 / 20))[0]
    if not len(on):
        return x
    x = x[max(0, on[0] * n - int(lead * sr)):(on[-1] + 1) * n + int(tail * sr)].copy()
    k = int(0.012 * sr)
    x[:k] *= np.linspace(0, 1, k)
    x[-k:] *= np.linspace(1, 0, k)
    return x


def liven(x, sr, rng, lift):
    """Widen the rise and fall of the voice around its middle pitch (x rng) and lift it (semitones). Same length."""
    try:
        import parselmouth
        from parselmouth.praat import call
    except ImportError:
        sys.exit("The pitch tool isn't installed yet: python tools/kokoro_voice.py --install")
    snd = parselmouth.Sound(x.astype(np.float64), sr)
    man = call(snd, "To Manipulation", 0.01, 60, 500)
    tier = call(man, "Extract pitch tier")
    med = call(snd.to_pitch(time_step=0.01, pitch_floor=60, pitch_ceiling=500), "Get quantile", 0, 0, 0.5, "Hertz")
    call(tier, "Formula", f"{med} * 2 ^ (({rng} * 12 * log2(self / {med}) + {lift}) / 12)")
    call([tier, man], "Replace pitch tier")
    return call(man, "Get resynthesis (overlap-add)").values[0].astype(np.float32)


def polish(x, sr):
    """Take out rumble, even out loud and quiet words a little, leave headroom."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-f", "f32le", "-ac", "1", "-ar", str(sr), "-i", "-", "-af",
                        "highpass=f=70,acompressor=threshold=0.1:ratio=3:attack=5:release=120:makeup=1.5",
                        "-f", "f32le", "-ac", "1", "-ar", str(sr), "-"], input=x.astype(np.float32).tobytes(),
                       capture_output=True, check=True)
    y = np.frombuffer(r.stdout, np.float32)
    return y * min(1.0, 0.84 / max(1e-6, float(np.abs(y).max())))


def main():
    if "--help" in sys.argv or "-h" in sys.argv:
        return print(__doc__)
    if "--install" in sys.argv:
        return install()
    P = V.passages()
    f = V.ROOT / "kokoro_say.json"
    for a, b in (json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}).items():
        P = {k: re.sub(rf"\b{re.escape(a)}\b", b, v) for k, v in P.items()}
    speed, say = float(opt("--speed", 1.0)), engine()
    voice = opt("--voice", "bf_emma")
    how = None
    if "--liven" in sys.argv:
        nums = [a for a in sys.argv[sys.argv.index("--liven") + 1:][:2] if re.fullmatch(r"-?[\d.]+", a)]
        how = tuple(map(float, nums)) if len(nums) == 2 else (1.35, 1.0) if voice[1:2] == "m" else (1.6, 0.5)
    first = P[next(iter(P))]
    if "--sample" in sys.argv:
        jobs = [(TAKES / "samples" / f"{v}.wav", first, v) for v in SAMPLES]
    elif "--compare" in sys.argv:
        jobs = [(TAKES / "compare" / "A_flat.wav", first, voice)]
    else:
        only = [a for a in sys.argv[1:] if re.fullmatch(r"[PT]\d+", a)]
        jobs = [(TAKES / f"{k}.wav", t, voice) for k, t in P.items() if not only or k in only]
    for path, text, v in jobs:
        path.parent.mkdir(parents=True, exist_ok=True)
        x, sr = say(text, v, speed)
        x = trim(x, sr)
        if path.parent == TAKES:
            (TAKES / "flat").mkdir(exist_ok=True)
            sf.write(TAKES / "flat" / path.name, x, sr)
        sf.write(path, polish(liven(x, sr, *how) if how else x, sr), sr)
        print(f"{path.relative_to(V.ROOT)}  {len(x) / sr:5.1f} s  {len(text.split()) / (len(x) / sr) * 60:4.0f} words a minute", flush=True)
        if "--compare" in sys.argv:
            for name, r, l in (("B_a_little", 1.35, 0.0), ("C_more", 1.6, 0.5), ("D_most", 1.9, 1.0)):
                sf.write(path.with_name(f"{name}_{r}_{l}.wav"), polish(liven(x, sr, r, l), sr), sr)
    print("Listen to the takes, then:", "pick one with --voice NAME" if "--sample" in sys.argv
          else "pick one with --liven RANGE LIFT (the two numbers in its name)" if "--compare" in sys.argv
          else "python tools/import_voice.py --passages takes/ --check")


if __name__ == "__main__":
    main()
