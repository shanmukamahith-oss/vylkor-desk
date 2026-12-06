"""Prepare the two 16 kHz WAV pairs used by verify_acoustics.cjs.

Supply --speech-dir containing hinglish.wav and tanglish.wav spoken as the lines
below, or use installed macOS Hindi/Tamil voices. No voice recording is distributed.
"""
import argparse
from array import array
from hashlib import sha256
import json
import math
from pathlib import Path
import random
import subprocess
import sys
import wave


RATE = 16000
TRIALS = {
    "hinglish": ("Lekha", "मेरा एसी कूलिंग नहीं कर रहा, कल सुबह दस बजे भेज दो।", 6),
    "tanglish": ("Vani", "என் ஏசி கூல் ஆகல, நாளைக்கு காலைல பத்து மணிக்கு டெக்னீஷியன் அனுப்புங்க.", 9),
}


def speech_samples(path):
    with wave.open(str(path), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, RATE):
            raise ValueError(f"{path} must be 16 kHz mono PCM16")
        values = array("h", wav.readframes(wav.getnframes()))
    if sys.byteorder != "little":
        values.byteswap()
    return [sample / 32768 for sample in values]


def write_wav(path, samples):
    pcm = array("h", (round(32767 * sample) for sample in samples))
    if sys.byteorder != "little":
        pcm.byteswap()
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        wav.writeframes(pcm.tobytes())


def traffic_and_compressor(length):
    # Original seeded DSP: broadband road hiss, low-frequency traffic roll, motor harmonics.
    rng = random.Random(51197)
    road = 0.
    noise = []
    for n in range(length):
        seconds = n / RATE
        white = rng.uniform(-1, 1)
        road = .956 * road + .044 * white
        traffic = (1 + .18 * math.sin(2 * math.pi * .27 * seconds)) * (.16 * white + 1.2 * road)
        motor = .24 * math.sin(2 * math.pi * 104 * seconds) + .09 * math.sin(2 * math.pi * 208 * seconds)
        noise.append(traffic + motor)
    return noise


def prepare(name, speech_file, snr, out):
    speech = speech_samples(speech_file)
    # Analyze only 20 ms speech-active frames (RMS above -38 dBFS). Pauses are
    # preserved for ASR, and excluded from the specified signal-to-noise ratio.
    active = []
    for offset in range(0, len(speech), 320):
        block = speech[offset:offset + 320]
        if sum(v * v for v in block) / len(block) > 10 ** (-38 / 10):
            active.extend(range(offset, offset + len(block)))
    if not active:
        raise ValueError(f"{name} contains no speech")
    noise = traffic_and_compressor(len(speech))
    speech_energy = sum(speech[i]**2 for i in active)
    noise_gain = (math.sqrt(speech_energy / (sum(noise[i]**2 for i in active) * 10**(snr / 10)))
                  if snr is not None else 0.)
    mix = [s + n * noise_gain for s, n in zip(speech, noise)]
    headroom = min(1, .85 / max(abs(v) for v in mix))
    write_wav(out / (name + "-mix.wav"), (val * headroom for val in mix))
    write_wav(out / (name + "-ambient.wav"), (v * headroom * noise_gain for v in noise))
    # Re-read the encoded samples for the published SNR.
    m = speech_samples(out / (name + "-mix.wav"))
    n = speech_samples(out / (name + "-ambient.wav"))
    measured = round(10 * math.log10(sum((m[i]-n[i])**2 for i in active) / sum(n[i]**2 for i in active)), 2) if snr is not None else None
    return {"activeSnrDb": measured, "noise": "traffic/compressor" if snr is not None else "clean control", "speechOnsetSec": active[0]/RATE,
            "speechEndSec": (active[-1]+1)/RATE, "sourceSha256": sha256(speech_file.read_bytes()).hexdigest()}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--speech-dir", type=Path)
    p.add_argument("--clean-control", action="store_true", help="Run the same source with a silent ambient track.")
    p.add_argument("--with-lead-in", action="store_true",
                   help="Precede the identical request with a natural interruption (Excuse me / One moment).")
    args = p.parse_args()
    if args.speech_dir and args.with_lead_in:
        p.error("--with-lead-in requires generated speech")
    args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    meta = {}
    for name, (speaker, text, snr) in TRIALS.items():
        lead = {"hinglish": "सुनिए, एक मिनट। ", "tanglish": "ஒரு நிமிஷம், கேளுங்க. "}[name] if args.with_lead_in else ""
        source = (args.speech_dir or args.output) / (name + ".wav")
        if args.speech_dir is None:
            aiff = args.output / (name + ".aiff")
            subprocess.run(["say", "-v", speaker, "-r", "164", "-o", str(aiff), lead + text], check=True)
            subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(aiff), str(source)], check=True)
        meta[name] = {**prepare(name, source, None if args.clean_control else snr, args.output), "leadIn": lead.strip()}
    (args.output / "conditions.json").write_text(json.dumps(meta, indent=2)+"\n")
    print(json.dumps(meta))


if __name__ == "__main__":
    main()
