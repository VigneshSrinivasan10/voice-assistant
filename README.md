# Voice assistant

Have a full-duplex conversation with OpenAI GPT-Live in your browser. You can interrupt an answer, clarify what you meant, ask a follow-up, or control your Spotify player. The wake phrase is **Hey Yoda**. A small openWakeWord classifier listens on this computer. Once it detects the phrase, the browser connects directly to GPT-Live for conversation. The Python app handles local detection, Spotify sign-in, and tasks.

## Start talking

1. From this repo, set `OPENAI_API_KEY` in the ignored `.env` file or in your shell. For a new checkout, copy `.env.example` to `.env` first. Use an OpenAI project key with access to GPT-Live and API billing. ChatGPT Pro and API billing are managed separately. [OpenAI billing](https://help.openai.com/en/articles/9039756-managing-billing-for-chatgpt-and-the-api-platform)
2. Run `./start-assistant.sh`. The launcher uses `uv` to install the Python dependencies. Alternatively, create a virtual environment, run `pip install -e .`, and run `assistant` from the repo root.
3. Open the loopback address printed in the terminal and allow microphone access if prompted. The page starts listening locally as soon as it has permission. Say **“Hey Yoda”**, then speak after the chime. Try “What time is it?” and then a follow-up.

During standby, 20 ms microphone packets travel over loopback to a detector that recognizes one phrase. Standby uses zero OpenAI requests or credits. The server grants one GPT-Live session per detection. The browser starts buffering audio for that call only after the local match. Keep the tab open and the computer awake for hands-free use.

Say **“Stop listening”** to close the GPT-Live call and resume local wake listening. A short falling chime confirms the command. **“Go back to standby”**, **“Yoda, go to sleep”**, and the **Back to standby** button do the same. After 30 seconds of conversation inactivity the app returns to standby automatically. Say **“Hey Yoda”** to start a fresh call. **Turn mic off** releases the microphone. The browser remembers that choice until you select **Turn mic on**. The bundled model and its source credits are in the [wake model directory](voice_assistant/wake_model/README.md).

A new checkout uses [port 7860](http://127.0.0.1:7860). When a Spotify callback is already configured, the launcher uses its port so account linking works with the registered address. Set `PORT` to override it. All entry points bind to this device.

## Household profiles

By default Yoda uses the owner's saved profile when you say “me” or “my”. Asking “What's my name?” reads the name from that profile. Another household member can introduce themselves for a personal question. Live calls skip voice matching and go straight to the profile lookup.

### Optional voice identification

To enable automatic matching for a shared device, set `VOICE_SPEAKER_IDENTIFICATION=1` in `.env` and restart the assistant.

Open **Voice profiles** in the assistant. Choose a person and let them record three five-second samples in their normal voice, using the microphone they will use for conversations. Choose **Test a voice** and say a different sentence to check the match. Repeat for the other people. **Forget this voice** removes the selected voiceprint.

For the child profile, choose **Ask & record**. The page plays a short question from this computer and sounds a chime. The child can answer in their own words, in any language. Each tap records one answer. To ask the question yourself, turn off **Play the question aloud**, ask it, then press **Record answer**.

After “Hey Yoda”, the local matcher uses the spoken request to identify who is talking. Take turns with a short pause between speakers. Try asking “What’s my name?” and then have the next person ask the same question. If the match is uncertain, the assistant asks who is speaking when it needs a personal detail. Shared requests such as music and weather work for everyone.

Enrollment and testing work entirely on this computer. The only saved biometric data is a voiceprint per enrolled person in the owner-readable, Git-ignored `.voiceprints.json` file. During a live call, GPT-Live receives the usual conversation audio, an anonymous label when the speaker changes, and any personal fields needed to answer a profile question. Standby runs only the wake detector. [Speaker model and credits](voice_assistant/speaker_model/README.md)

## Things to try

- “Tell me about Osaka.” Then interrupt with “Actually, just the food.”
- “Play Here Comes the Sun by the Beatles on Spotify.” Then “Pause the music” or “What’s playing?”
- “Play Spotify” connects to Drummerbot and resumes music there. “Switch Spotify to Drummerbot” moves the current session and preserves its play or pause state.
- “Set the music to 15% volume” controls music on Drummerbot. “Turn the music down” lowers it by five percentage points.
- “What time is it here?” or “How much memory am I using?”
- “Will it rain tomorrow in Berlin?” The assistant can use OpenAI-hosted web search for current information.
- “Help me reply to ‘Can we move the meeting?’” The assistant can draft a reply aloud. You handle delivery.

## Connect Spotify

Select **Connect Spotify**, sign in, and approve playback access. Music plays on Drummerbot over Wi-Fi using Spotify Connect. The assistant remembers the player ID across restarts. When that ID expires or the speaker disappears from the API, Yoda selects **Drummerbot (Google Cast)** in the signed-in Linux Spotify desktop app and checks playback through Spotify. The desktop picker uses the system Python’s AT-SPI bindings. Spotify requires Premium for playback control. The registered redirect URI must match `SPOTIFY_REDIRECT_URI` exactly. The server keeps the OAuth token in the repo’s private, ignored `.spotify_cache`. [Spotify setup](SPOTIFY_SETUP.md) · [Spotify playback requirements](https://developer.spotify.com/documentation/web-api/reference/start-a-users-playback)

## Customize

| Setting | Purpose | Default |
| --- | --- | --- |
| `OPENAI_LIVE_MODEL` | Voice model | `gpt-live-1.1` |
| `OPENAI_LIVE_VOICE` | Speaking voice | `marin` |
| `OPENAI_BACKEND_MODEL` | Hosted model for delegated tasks | `gpt-5.6-terra` |
| `VOICE_PREFERENCES` | Personal speaking preferences appended to the prompt | Empty |

Restart the server after editing `.env`. Edit the [voice instructions](voice_assistant/voice_instructions.md) to change how the assistant handles pauses, backchannels, corrections, and spoken confirmations. The [tool contracts and executor](voice_assistant/live_tools.py) define the actions it can take.

The optional `.voice-profile.json` in the repo root holds household details. Git ignores this file. Set `clock_format` to `12h` or `24h` and `distance_unit` to `kilometers` or `miles`. Each new call sends those formatting choices and `VOICE_PREFERENCES` to OpenAI. `VOICE_PREFERENCES` can specify a default language, when to switch languages, and how much detail to give.

Yoda looks up personal details as needed. Weather uses `home` (the city) and `temperature_unit`. Nearby searches use `home_neighborhood` and the city. The full `home_address` is for requests that explicitly ask for it or ask to use it. Each person can have a `name_pronunciation` hint and a `favorite_artists` list, prefixed with `user_`, `partner_`, or `child_`. OpenAI receives the individual fields requested during the call.

GPT-Live maintains context within each call. A new call starts fresh. Captions stay in the current tab until you start another call or reload the page. The app does not save recordings or transcripts to disk. GPT-Live sessions use duration-based API billing, and delegated reasoning and hosted tools can incur additional charges. [GPT-Live sessions](https://developers.openai.com/api/docs/guides/live-conversations) · [GPT-Live billing](https://developers.openai.com/api/docs/guides/live)

## Development

Run `uv run pytest -q` and `node --test tests/*.test.mjs` for the automated checks. Measure wake latency locally with `uv run python tools/benchmark_wake.py`. The [testing guide](TESTING_GUIDE.md) includes the Ryzen measurements and how to reproduce them. The live assistant uses the [GPT-Live WebRTC protocol](https://developers.openai.com/api/docs/guides/voice-webrtc?api=live).
