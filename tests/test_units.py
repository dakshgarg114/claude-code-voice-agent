"""Unit tests for the pure-Python helper modules in app/.

Run with `python tests/test_units.py` or `pytest tests/test_units.py`.
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import fuzzy, intents, turn_end, vocab  # noqa: E402


# ---------------------------------------------------------------- vocab (item 17)

def test_vocab_defaults_and_apply():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "sub" / "vocabulary.json"
        v = vocab.Vocabulary(path, fuzzy=False)   # the exact matcher (5.10 fuzzy is tested in round5_test)
        v.load()
        assert path.exists()
        data = json.loads(path.read_text())
        assert data["cloud code"] == "Claude Code"
        cases = {
            "open cloud code please": "open Claude Code please",
            "Cloud Code, can you hear me?": "Claude Code, can you hear me?",
            "CLOUD CODE.": "Claude Code.",
            "use cloud-code now": "use Claude Code now",
            "cloud code's settings": "Claude Code's settings",
            "cloud, code is great": "Claude Code is great",
            "cloud  code": "Claude Code",
            "plot code and tail scale": "Claude Code and Tailscale",
            "connect via DD scale.": "connect via Tailscale.",
            "Data scale is up": "Tailscale is up",
            "tl scale": "Tailscale",
            "cloudcode": "cloudcode",          # no boundary between words: leave alone
            "the cloud coder": "the cloud coder",  # word boundary
            "cloud storage": "cloud storage",
            "": "",
            "nothing to fix": "nothing to fix",
        }
        for src, want in cases.items():
            got = v.apply(src)
            assert got == want, (src, got, want)


def test_vocab_add_remove_and_reload():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "vocabulary.json"
        v = vocab.Vocabulary(path, defaults={})
        assert v.entries() == {}
        v.add("pair a keet", "Parakeet")
        assert v.apply("using pair a keet for speech") == "using Parakeet for speech"
        assert v.apply("Pair-a-keet!") == "Parakeet!"
        v.add("Pair A Keet", "Parakeet v2")   # replaces case-insensitively
        assert list(v.entries()) == ["Pair A Keet"]
        assert v.apply("pair a keet") == "Parakeet v2"
        assert v.remove("PAIR A KEET") is True
        assert v.remove("missing") is False
        assert v.apply("pair a keet") == "pair a keet"
        # external edit is picked up via mtime
        time.sleep(0.01)
        path.write_text(json.dumps({"_comment": "ignored", "koko ro": "Kokoro", "kok": "X"}))
        os.utime(path, (time.time() + 5, time.time() + 5))
        assert v.apply("koko ro voice and kok") == "Kokoro voice and X"
        assert "_comment" not in v.entries()
        # invalid JSON keeps previous entries
        path.write_text("{ not json")
        os.utime(path, (time.time() + 10, time.time() + 10))
        assert v.apply("koko ro") == "Kokoro"
        # no temp files left behind
        assert [p.name for p in Path(d).iterdir()] == ["vocabulary.json"]
        try:
            v.add("", "x")
            assert False, "expected ValueError"
        except ValueError:
            pass


def test_vocab_longest_first_and_no_cascade():
    with tempfile.TemporaryDirectory() as d:
        v = vocab.Vocabulary(Path(d) / "v.json",
                             defaults={"code": "Code!", "cloud code": "Claude Code",
                                       "claude": "Claude AI"})
        assert v.apply("cloud code") == "Claude Code"   # longer key wins, no re-replacement
        assert v.apply("code") == "Code!"
        assert v.apply("claude") == "Claude AI"


def test_vocab_prompt():
    p = vocab.vocab_prompt("/tmp/vocabulary.json")
    assert "/tmp/vocabulary.json" in p
    assert "mcp__app__add_vocabulary" in p


# ---------------------------------------------------------------- turn_end (item 20)

UNFINISHED = [
    "I want to fix the bug and", "I want to fix the bug and.", "so um.", "Uh.", "umm",
    "Let me think, er", "open the file, ", "I was thinking...", "I was thinking…",
    "and then", "it's kind of", "it's sort of.", "you know", "I mean.", "Can you open the",
    "Send it to", "Make a list of", "What if", "the thing that", "the one which",
    "I think I", "check my", "I need you to look at", "The problem is", "The tests are",
    "Yesterday the build was", "Can", "you could", "we should", "it would", "the app will",
    "a file for", "put it in", "click on", "meet at", "copy from", "talk about",
    "but", "because", "or", "like", "with the", "a", "I went there -", "options are:",
    "And,", "so.", "so, uh.", "\"and\"",
]

FINISHED = [
    "", "   ", "yes", "Yes.", "no", "No.", "okay", "Okay.", "thanks", "Thanks!", "stop",
    "Stop.", "thank you", "What time is it?", "What is it for?", "Who did you go with?",
    "Open the file.", "Run the tests.", "I think so.", "I hope so.", "I like that.",
    "What's that?", "Fix that.", "Go ahead.", "Turn it on.", "That's all for now.",
    "Read me the latest email.", "How are you doing today", "Please delete it.",
    "Sure.", "Yes I do.", "I can.", "It is.", "Hold on.",
]


# 6.6: speech recognition adds "?" to a paused yes/no question; ending on "the" is unfinished anyway
UNFINISHED += ["Can you open the?", "Is it and?", "Can you check the weather for?"]


def test_seems_unfinished():
    for t in UNFINISHED:
        assert turn_end.seems_unfinished(t) is True, t
    for t in FINISHED:
        assert turn_end.seems_unfinished(t) is False, t


def test_turn_end_policy():
    assert turn_end.EXTENDED_SILENCE_S == 3.0
    p = turn_end.TurnEndPolicy(1.0, smart=True)
    assert p.needed_silence("open the file and") == 3.0
    assert p.needed_silence("open the file.") == 1.0
    assert p.needed_silence("") == 1.0
    assert turn_end.TurnEndPolicy(1.0, smart=False).needed_silence("and") == 1.0
    assert turn_end.TurnEndPolicy(4.0, smart=True).needed_silence("and") == 4.0


# ---------------------------------------------------------------- recordings (item 16)

def test_recordings_save_and_paths():
    import numpy as np
    from app import recordings
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "recordings"
        chat = root / "chat-123"
        audio = (0.3 * np.sin(np.linspace(0, 2 * np.pi * 440, 16000))).astype(np.float32)
        rel = recordings.save_utterance(chat, audio)
        assert rel.startswith("chat-123/"), rel
        name = rel.split("/", 1)[1]
        assert name.endswith(".flac") or name.endswith(".wav")
        p = recordings.path_for(root, rel)
        assert p.exists() and p.stat().st_size > 100
        try:
            import soundfile as sf
            data, sr = sf.read(str(p), dtype="int16")
            assert sr == 16000 and data.ndim == 1 and len(data) == 16000
            assert abs(int(data.max()) - int(0.3 * 32767)) < 50
        except ImportError:
            pass

        # resample 48 kHz stereo int16 -> 16 kHz mono
        st = (np.random.default_rng(0).standard_normal((48000, 2)) * 1000).astype(np.int16)
        rel2 = recordings.save_utterance(chat, st, sr=48000)
        assert rel2 != rel
        try:
            import soundfile as sf
            info = sf.info(str(recordings.path_for(root, rel2)))
            assert info.samplerate == 16000 and info.channels == 1
            assert abs(info.frames - 16000) <= 1
        except ImportError:
            pass

        # explicit root
        rel3 = recordings.save_utterance(chat, audio, root=root)
        assert rel3.startswith("chat-123/")

        for bad in ["../x.flac", "chat-123/../../x", "/etc/passwd", "", "..", "."]:
            try:
                recordings.path_for(root, bad)
                assert False, f"path_for accepted {bad!r}"
            except ValueError:
                pass


def test_recordings_cleanup():
    import numpy as np
    from app import recordings
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        old = recordings.path_for(root, recordings.save_utterance(root / "a", np.zeros(1600)))
        new = recordings.path_for(root, recordings.save_utterance(root / "b", np.zeros(1600)))
        keep = root / "b" / "notes.txt"
        keep.write_text("x")
        past = time.time() - 10 * 86400
        os.utime(old, (past, past))
        assert recordings.cleanup(root, None) == 0
        assert recordings.cleanup(root, 0) == 0
        assert old.exists()
        assert recordings.cleanup(root, 30) == 0
        assert recordings.cleanup(root, 7) == 1
        assert not old.exists() and new.exists() and keep.exists()
        assert not (root / "a").exists()          # empty chat dir removed
        assert root.exists()
        assert recordings.cleanup(root / "missing", 7) == 0


# ---------------------------------------------------------------- fuzzy (item 10)

def test_is_repeat():
    spoken = "I fixed the bug in the login flow and all the tests pass now."
    assert fuzzy.is_repeat("I fixed the bug in the login flow and all the tests pass now.", spoken)
    assert fuzzy.is_repeat("**I fixed the bug** in the login flow, and all tests pass now!", spoken)
    assert fuzzy.is_repeat("Fixed the bug in the login flow; tests pass now.", spoken)
    assert fuzzy.is_repeat("", spoken)
    assert not fuzzy.is_repeat("Something", "")
    # extra content
    assert not fuzzy.is_repeat(
        "I fixed the bug in the login flow. The cause was a race between the token refresh "
        "and the session cache, so I added a lock around refresh and a retry with backoff.",
        spoken)
    # code block
    assert not fuzzy.is_repeat("I fixed the bug.\n```python\nx = 1\n```", "I fixed the bug.")
    # bullet list
    assert not fuzzy.is_repeat("I fixed the bug:\n- login flow\n- tests pass",
                               "I fixed the bug in the login flow and tests pass")
    assert not fuzzy.is_repeat("Steps:\n1. fixed the bug\n2. tests pass",
                               "Steps fixed the bug tests pass")
    # table
    assert not fuzzy.is_repeat("| a | b |\n|---|---|\n| 1 | 2 |", "a b 1 2")
    # URL / path not spoken
    assert not fuzzy.is_repeat("See https://example.com/docs for the bug fix.",
                               "See the docs for the bug fix.")
    assert not fuzzy.is_repeat("I fixed the bug in app/engine.py.", "I fixed the bug in the engine.")
    assert not fuzzy.is_repeat("I fixed the bug in ~/code/x.", "I fixed the bug in code x.")
    assert not fuzzy.is_repeat("Edited engine.py to fix the bug.", "Edited engine to fix the bug.")
    # path that WAS spoken is fine
    assert fuzzy.is_repeat("Open app/engine.py", "Open app/engine.py")
    # numbers-heavy additions
    assert not fuzzy.is_repeat("Tests pass: 41 of 42, 3 skipped, 12.5 s.",
                               "Tests pass, most of them, a few skipped.")
    # summary-ish shorter text whose words are all in spoken
    assert fuzzy.is_repeat("All the tests pass now.", spoken)
    # markdown link
    assert fuzzy.is_repeat("[Done](#), the tests pass.", "Done, the tests pass.")


def test_is_repeat_of_any():
    chunks = ["I fixed the bug.", "All the tests pass now."]
    assert fuzzy.is_repeat_of_any("I fixed the bug. All the tests pass now.", chunks)
    assert fuzzy.is_repeat_of_any("All the tests pass now.", chunks)
    assert not fuzzy.is_repeat_of_any("Here is the diff:\n```\n-a\n+b\n```", chunks)
    assert not fuzzy.is_repeat_of_any("anything", [])
    assert fuzzy.is_repeat_of_any("", [])


# ---------------------------------------------------------------- intents (item 14)

def test_parse_yes_no():
    yes = ["yes", "Yes.", "yeah", "yep", "sure", "ok", "okay", "Okay!", "allow", "go ahead",
           "Go ahead.", "do it", "approve", "please do", "yes please", "Uh, yes.", "um yeah",
           "Sure, go ahead", "no problem", "Yeah, do it.", "absolutely", "That's fine.",
           "why not", "wait, yes", "of course"]
    no = ["no", "No.", "nope", "don't", "Don't do that.", "deny", "stop", "cancel", "reject",
          "never", "no thanks", "No, thank you.", "uh no", "nah", "not now", "do not do it",
          "No, don't.", "never mind", "Stop!", "Please don't."]
    unclear = ["", "   ", "hmm", "what?", "I'm not sure", "maybe", "the weather is nice",
               "uh", "I don't know"]
    for t in yes:
        assert intents.parse_yes_no(t) is True, t
    for t in no:
        assert intents.parse_yes_no(t) is False, t
    for t in unclear:
        assert intents.parse_yes_no(t) is None, t


def test_parse_option():
    opts = ["Use SQLite", "Use Postgres", "Keep the JSON files"]
    cases = {
        "option two": 1, "Option 2.": 1, "the second one": 1, "two": 1, "number 2": 1,
        "2": 1, "first": 0, "The first one, please.": 0, "last": 2, "the last one": 2,
        "third": 2, "option three": 2, "#3": 2, "Postgres": 1, "use postgres": 1,
        "um, sqlite please": 0, "keep the json files": 2, "JSON": 2, "the json one": 2,
        "Let's go with Postgres.": 1, "second to last": 1, "number one": 0, "one": 0,
        "the 1st": 0, "option 4": None, "five": None, "": None, "hmm": None,
        "that one": None, "wait a second": None, "something else entirely": None,
    }
    for t, want in cases.items():
        got = intents.parse_option(t, opts)
        assert got == want, (t, got, want)
    assert intents.parse_option("two", []) is None
    labels = ["Python 3", "Python 2"]
    assert intents.parse_option("python 3", labels) == 0
    assert intents.parse_option("the middle one", ["a", "b", "c"]) == 1
    assert intents.parse_option("Yes", ["Yes", "No"]) == 0
    assert intents.parse_option("no", ["Yes", "No"]) == 1


# ----------------------------------------------------------------

if __name__ == "__main__":
    failed = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        try:
            fn()
            print(f"ok    {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            import traceback
            print(f"FAIL  {name}: {e!r}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
