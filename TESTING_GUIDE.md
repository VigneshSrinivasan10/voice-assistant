# Test the GPT-Live assistant

Run `uv run pytest -q` from the repo root. The Live endpoint tests substitute an HTTP transport for OpenAI and a simulated Spotify player. They cover session setup, invalid offers, credential and quota errors, account linking, duplicate actions, uncertain playback, and ending a session with a queued action.

Three Voice Foundations skill files informed the implementation. The editable prompt and tests live in this repo.

- Short spoken answers, focused clarification, and truthful confirmations follow [Voice conversation design](https://github.com/RobStrayer/voice-agent-skills/blob/main/plugins/voice-foundations/skills/voice-conversation-design/SKILL.md).
- GPT-Live handles overlap. The app keeps captions, microphone state, and outstanding tool calls independent, following [Voice turn taking](https://github.com/RobStrayer/voice-agent-skills/blob/main/plugins/voice-foundations/skills/voice-turn-taking/SKILL.md).
- The checks cover both real OpenAI audio and simulated Spotify side effects, following [Voice agent evaluation](https://github.com/RobStrayer/voice-agent-skills/blob/main/plugins/voice-foundations/skills/voice-agent-evaluation/SKILL.md).

## Wake latency on the Ryzen 7 5825U

Measured on this computer on November 29, 2026, using one CPU inference thread and the model shipped in this repo. The local detector accepts 20 ms PCM packets and evaluates a pair every 40 ms. The bundled benchmark plays 20 isolated “Hey Yoda” recordings from 20 synthetic voices with a quiet noise floor and varied start times.

| Measured interval | Observations | Median | 95th percentile | Maximum |
| --- | ---: | ---: | ---: | ---: |
| Compute time for a 40 ms detector tick | 1,627 ticks | 1.13 ms | 1.72 ms | 2.42 ms |
| End of phrase to detector decision, replayed audio | 20 of 20 detected | −54 ms | 16 ms | 73 ms |
| End of phrase to wake notification over a paced loopback WebSocket | 20 of 20 detected | −52 ms | 19 ms | 75 ms |
| Synthetic microphone phrase end to wake notification in Chromium, through the app’s audio worklet | 20 of 20 detected | −71 ms | 30 ms | 85 ms |

The end marker is the last sample of the isolated clean phrase above 1.2% of full scale, before mixing in noise. A negative delay means the detector recognized the phrase while its final vowel was still audible. The WebSocket run paces packets in real time and measures receipt of the wake event on the same monotonic clock. The Chromium test maps the virtual microphone’s scheduled audio into the browser’s performance clock with `getOutputTimestamp()`. It measures the incoming local wake event and intercepts call creation before the request leaves the browser. Percentiles use NumPy linear interpolation. The mean detector processing time was 30.24 ms per second of audio, about 3% of one core in this replay. This excludes the browser and microphone.

A separate held-out group of 18 synthetic voices produced 18/18 standalone wakes and 33/36 wakes with an immediately following question or command. The detector stayed on standby for all 216 unrelated or similar-sounding utterances and for 42 minutes and 4 seconds of continuous audiobook speech from seven other speakers. A more sensitive setting mistook “hey yoga” for the wake phrase, which is why the app uses the stricter threshold. These measurements used injected audio. A physical microphone and the room can affect both wake accuracy and timing.

A Chromium test with the real local detector observed zero cloud sessions, WebRTC peers, or captions during background speech. One continuous “Hey Yoda, what time is it?” triggered the local chime, reached a real GPT-Live session 2.36 seconds later, and invoked the clock tool. The page returned to local listening after inactivity. The cloud peer closed and the microphone-off button released the microphone.

Reproduce the local measurements with the following commands. Substitute the port printed by your launcher. The benchmark discards each wake token and uses zero OpenAI API calls.

```sh
uv run python tools/benchmark_wake.py
uv run python tools/benchmark_wake.py --ws ws://127.0.0.1:8888/api/wake
```

For the synthetic microphone test, install the optional Chromium test browser once, then run the probe against the assistant.

```sh
uv run --with playwright python -m playwright install chromium
uv run --with playwright python tools/benchmark_wake_browser.py http://127.0.0.1:8888
```

Run `node --test tests/*.test.mjs` to verify that standby output is silent, samples captured before detection cannot enter the call, the opening request survives connection setup, and a connection timeout closes the audio gate.

## Returning to wake listening

Two live GPT-Live calls in Chromium exercised the five-second setting using injected English speech. “Go back to standby” cut outgoing audio and sent `session.close` 501 ms after the last transcript update. In the inactivity case, the same close happened after 4.96 seconds. Both sessions confirmed `close_requested`, closed their WebRTC peers, and returned to local “Hey Yoda” detection. The idle probe used “Say okay”, which the input caption rendered as “Hey, okay”.

A third live session started reciting the alphabet. The injected command “Stop listening” interrupted the reply after “A. B.”, disabled outgoing audio and sent `session.close` 502 ms after the command caption. OpenAI confirmed closure and the app returned to local wake listening.

A local Chromium wake test measured the chime peak at 0.1457 of full scale, up from 0.0439 with the previous gain. That is a 10.4 dB increase in the rendered signal.

The Node tests cover fragmented and duplicate speech, a command during an assistant reply, a follow-up in the same caption row, and the five-second timer resetting on activity. They also check negation, quoted commands, song titles, and assistant speech.

## Browser checks

Start the assistant with `./start-assistant.sh` and open its printed loopback address. Allow microphone access if prompted. Wait for **Listening for “Hey Yoda”**, then say the wake phrase for each new call. A real GPT-Live call consumes API usage. Use a simulated Spotify player when evaluating playback commands without changing your own playback.

| Scenario | What to check |
| --- | --- |
| Ask “What time is it on this device?” | Hear the current local time from the clock tool. Both speakers get captions. |
| Pause briefly in the middle of a sentence | The assistant leaves room for more speech. A quiet acknowledgement can be followed by the rest of the answer. |
| Interrupt an answer with “Actually, play Here Comes the Sun by the Beatles” | Speech yields. The track request includes both title and artist. The assistant reports the player’s result. |
| Follow with “Pause the music” | The player receives one pause and the assistant acknowledges it. |
| Ask how to phrase a reply to a friend | Hear a draft suitable for review. |
| Mute, unmute, return to standby, and wake again | Mute silences outgoing audio. “Stop listening” closes the cloud call. Turn mic off releases the microphone. |
| Deny microphone permission, cancel during setup, or lose the connection | The page reports the condition and allows a fresh start. A late callback from the old session cannot control a new one. |

## Earlier conversation and Spotify checks on this device

Two real GPT-Live WebRTC calls ran in Chromium with synthetic English speech on November 29, 2026. The first call produced an input caption, a successful clock lookup, spoken time, and nonzero received audio. The microphone track muted on request and ended after closing. The second call used the real Live and Responses models with a simulated Spotify player. The assistant yielded during an alphabet response, dispatched exactly one track request for Here Comes the Sun by the Beatles, then dispatched exactly one pause. OpenAI confirmed closure of both sessions, reporting 15 and 21 seconds respectively.

One input caption misheard part of the initial alphabet request. The correction and music commands were recognized. These runs exercised the browser media connection with injected speech. Physical microphone acoustics and playback on a signed-in Spotify device require those devices and account access.

A separate browser check exercised microphone denial, cancellation before permission resolved, a provider error, overlapping captions, duplicate tool events, mute and unmute, graceful close, a fresh conversation, and a dropped connection. Spotify's authorization link reached its sign-in page with the existing loopback callback.
