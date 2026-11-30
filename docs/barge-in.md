# Barge-in and echo cancellation

Barge-in means you can talk over Claude to stop it. It's off by default: turn it on in the setup wizard, in
Settings > Audio > **Barge-in**, or by saying "turn on barge-in". With it off, the mic is ignored while Claude
speaks, so you wait for the end of the answer (or press Esc).

## Why it's hard on speakers

With earphones, Claude's voice never reaches the mic. On the Mac's speakers it does, and without help CVA would
hear its own voice and stop itself. CVA handles this in layers:

1. **Apple's voice-processing echo canceller**, when macOS can start it for your mic and speaker pair.
2. **The echo gate (always on).** The TTS server tells CVA exactly what it plays and when it reaches the
   speaker. The gate learns how loud CVA's echo comes back in your room, per frequency band, and only counts a
   sound as you when it's clearly louder than that.
3. **A transcript check.** If what the mic heard is just what CVA was saying at that moment, it's ignored.

Settings > Audio > **Echo cancellation** picks the method: **Auto** (voice processing when available, otherwise
the echo gate), **Voice processing** or **Echo gate**.

In offline tests with simulated laptop-speaker echo (`tests/echo_test.py`), the gate had no false interruptions
in 96 runs and caught every interruption by a normal speaking voice, about half a second after the first word.

## If Claude still stops itself

- Use earphones. It's the most reliable setup.
- Turn the speaker volume down a little, or move the Mac's mic away from external speakers.
- Keep Echo cancellation on **Auto**, or try **Echo gate** if voice processing misbehaves with your devices.
- Turn barge-in off: CVA then ignores the mic while it speaks.
