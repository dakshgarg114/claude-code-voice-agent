"""6.3/6.6: render the synthetic audio for tests/echo_test.py and the smart end-of-turn check in
tests/round6_test.py with Kokoro (offline, nothing is played).

  .venv/bin/python tests/make_echo_fixtures.py

Writes tests/audio/*.wav (16 kHz mono PCM16): CVA's own speech (the default voice) and short
"user" interruptions in other voices (one in CVA's own voice, so the transcript check is tested on
content, not voice). All synthetic, safe to publish.
"""
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tts"))
import server  # noqa: E402

OUT = ROOT / "tests" / "audio"
CVA = {
    "cva_speech_1": "Sure. Here's a short story. The lighthouse keeper climbed the spiral stairs every evening, "
                    "counting all one hundred and twelve steps. At the top, he polished the great lens until it "
                    "shone, then lit the lamp and watched the beam sweep across the dark water. Most nights were "
                    "quiet, but on the night of the storm, a small fishing boat appeared, fighting the waves. "
                    "He signalled with the lamp, and slowly, carefully, the boat found its way into the harbour.",
    "cva_speech_2": "I checked your calendar. You have three meetings tomorrow: the design review at ten, "
                    "lunch with Sam at half past twelve, and a planning call at four. Should I stop here, or do "
                    "you want me to wait and read the notes for each one?",
}
USER = {
    "user_stop": ("Stop. What's the time?", "am_michael"),
    "user_wait": ("Wait, hold on a second.", "bf_emma"),
    "user_calendar": ("Actually, can you open my calendar instead?", "am_fenrir"),
    "user_joke": ("Hey, never mind that. Tell me a joke.", "af_heart"),   # CVA's own voice, new words
}


# 6.6: a sentence with a pause in the middle (part 1, 1.8 s of silence, part 2). "wait" = one turn expected.
TURNS = {
    "turn_weather": ("Can you check the weather for", "London tomorrow?", "wait"),
    "turn_email": ("I want to send an email to Sam and", "ask him about the meeting.", "wait"),
    "turn_file": ("Open the file called", "notes dot text.", "wait"),
    "turn_um": ("So, um", "what was I saying?", "wait"),
    "turn_remind": ("Remind me to", "call mom at five.", "wait"),
    "turn_time": ("What time is it?", "And what's the date?", "end"),
    "turn_lights": ("Turn off the lights.", "Thanks.", "end"),
}
TURN_PAUSE_S = 1.8


def main():
    OUT.mkdir(exist_ok=True)
    sp = server.Speaker()
    sp._load()
    only_turns = "--turns" in sys.argv
    for name, (text, voice) in ({} if only_turns else {**{k: (v, server.DEFAULT_VOICE) for k, v in CVA.items()}, **USER}).items():
        a = np.concatenate(list(sp.synth(server.clean_for_speech(text), voice, 1.0)))
        x = np.linspace(0, len(a), int(len(a) * 16000 / server.SR), endpoint=False)
        a16 = np.interp(x, np.arange(len(a)), a).astype(np.float32)
        sf.write(OUT / f"{name}.wav", a16, 16000, subtype="PCM_16")
        print(f"{name}: {len(a16) / 16000:.1f} s ({voice})")
    for name, (a_txt, b_txt, _) in TURNS.items():
        parts = []
        for txt in (a_txt, b_txt):
            a = np.concatenate(list(sp.synth(server.clean_for_speech(txt), "am_michael", 1.0)))
            x = np.linspace(0, len(a), int(len(a) * 16000 / server.SR), endpoint=False)
            parts.append(np.interp(x, np.arange(len(a)), a).astype(np.float32))
        gap = np.zeros(int(TURN_PAUSE_S * 16000), np.float32)
        a16 = np.concatenate([np.zeros(8000, np.float32), parts[0], gap, parts[1], np.zeros(32000, np.float32)])
        sf.write(OUT / f"{name}.wav", a16, 16000, subtype="PCM_16")
        print(f"{name}: {len(a16) / 16000:.1f} s")


if __name__ == "__main__":
    main()
