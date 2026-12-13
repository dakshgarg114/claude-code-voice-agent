"""The light tests: what GitHub Actions runs (.github/workflows/ci.yml). No models, mic, speakers, GUI, real
screen or Claude usage; heavy packages are blocked while they run (tests/ci_guard.py).

  .venv/bin/python tests/run_ci.py          # run them all, print a summary, exit non-zero on failure
  .venv/bin/python tests/run_ci.py --list   # what runs here, and what is local-only and why
"""
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

LIGHT = [
    ["test_units.py"],
    ["round6_test.py", "vocabulary", "tailscale_https", "settings_migration", "phone_voice_setting", "small_fixes",
     "screen_control"],
    ["round5_test.py", "memory", "unload", "nested", "tools", "catalog", "vocabulary"],
    ["round4_test.py"],
    ["chats_test.py"],
    ["detached_test.py"],
    ["library_test.py"],
    ["wizard_test.py"],
    ["workspace_change_test.py"],
    ["release_paths_test.py"],
    ["phone_test.py"],
    ["phone_link_test.py"],
    ["aec_test.py"],
    ["echo_test.py", "--unit"],
    ["tts_crash_test.py"],
    ["update_test.py"],
    ["install_test.py"],
    ["round8_test.py"],                  # 8.x offline groups (live_connectors is opt-in)
    ["round9_test.py"],                  # 9.x offline groups
    ["round10_test.py"],                 # 10.x offline groups
]

LOCAL_ONLY = {   # test -> why CI skips it
    "round6_test.py smart_turn": "Parakeet speech recognition and the Silero VAD (models)",
    "round10_test.py fillers_audio (runs, but skips itself)": "Parakeet on the bundled test clip (models)",
    "round5_test.py noise": "RNNoise needs macOS 15 (CI runs macOS 14) and the VAD",
    "echo_test.py (simulations)": "Silero VAD and Parakeet on synthetic speaker echo",
    "offline_test.py, listener_test.py, noise_test.py, device_follow_test.py": "the listening pipeline (models)",
    "memory_soak.py, engine_soak.py, unload_test.py, tts_quality.py": "real models over time",
    "ui_smoke_test.py, phone_ui_test.py": "a (hidden) WebKit window: needs a logged-in macOS GUI session",
    "*_live_test.py, engine_test.py, popup_test.py, mode_test.py, app_info_test.py, app_control_test.py, "
    "orchestrator_test.py, replay_test.py, voice_input_test.py": "live Claude requests (needs a Claude login)",
    "release_check.py": "a release build (several GB)",
    "phone_soak.py, phone_webkit_test.py, phone_e2e_test.py": "long network soaks; WebKit + Playwright (not installed); "
    "the e2e one also loads the speech models",
}


def main():
    if "--list" in sys.argv:
        print("CI runs:")
        for t in LIGHT:
            print("  tests/" + " ".join(t))
        print("Local only:")
        for t, why in LOCAL_ONLY.items():
            print(f"  {t}: {why}")
        return 0
    env = {**os.environ, "CVA_CI": "1", "HF_HUB_OFFLINE": "1", "VOICE_AGENT_TEST_MUTE": "1"}
    results = []
    for t in LIGHT:
        t0 = time.time()
        p = subprocess.run([sys.executable, str(ROOT / "tests" / "ci_guard.py"), str(ROOT / "tests" / t[0]), *t[1:]],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=900)
        out = (p.stdout or "") + (p.stderr or "")
        tail = [ln for ln in out.splitlines() if ln.strip()][-1:] or [""]
        ok = p.returncode == 0
        results.append((t, ok))
        print(f"{'PASS' if ok else 'FAIL'}  {' '.join(t):<60} {time.time() - t0:5.1f} s  {tail[0][:90]}", flush=True)
        if not ok:
            print("\n".join("    " + ln for ln in out.splitlines()
                            if ln.startswith(("FAIL", "Traceback", "  File", "    ")) or "Error" in ln)[-4000:], flush=True)
    bad = [t for t, ok in results if not ok]
    print(f"\n{len(results) - len(bad)}/{len(results)} test files passed", flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
