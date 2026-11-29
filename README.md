# Voice assistant

Have a full-duplex conversation with OpenAI GPT-Live in your browser. You can interrupt an answer, clarify what you meant, ask a follow-up, or control your Spotify player. The wake phrase is **Hey Yoda**. A small openWakeWord classifier listens on this computer. Once it detects the phrase, the browser connects directly to GPT-Live for conversation. The Python app handles local detection, Spotify sign-in, and tasks.

## Start talking

1. From this repo, set `OPENAI_API_KEY` in the ignored `.env` file or in your shell. For a new checkout, copy `.env.example` to `.env` first. Use an OpenAI project key with access to GPT-Live and API billing. ChatGPT Pro and API billing are managed separately. [OpenAI billing](https://help.openai.com/en/articles/9039756-managing-billing-for-chatgpt-and-the-api-platform)
2. Run `./start-assistant.sh`. The launcher uses `uv` to install the Python dependencies. Alternatively, create a virtual environment, run `pip install -e .`, and run `assistant` from the repo root.
3. Open the loopback address printed in the terminal. Choose **Enable “Hey Yoda”** and allow microphone access. Say **“Hey Yoda”**. The local chime means you can speak, even while GPT-Live connects. Try “What time is it?” and then a follow-up.

During standby, 20 ms microphone packets travel over loopback to a detector that recognizes one phrase. Standby uses zero OpenAI requests or credits. The server grants one GPT-Live session per detection. The browser starts buffering audio for that call only after the local match. Keep the tab open and the computer awake for hands-free use.

Say **“Stop listening”** to close the GPT-Live call and resume local wake listening. **“Go back to standby”**, **“Yoda, go to sleep”**, and the **Back to standby** button do the same. After 10 seconds of conversation inactivity the app returns to standby automatically. Say **“Hey Yoda”** to start a fresh call. Choose **Turn mic off** to release the microphone completely. The bundled model and its source credits are in the [wake model directory](voice_assistant/wake_model/README.md).

A new checkout uses [port 7860](http://127.0.0.1:7860). When a Spotify callback is already configured, the launcher uses its port so account linking works with the registered address. Set `PORT` to override it. All entry points bind to this device.

## Things to try

- “Tell me about Osaka.” Then interrupt with “Actually, just the food.”
- “Play Here Comes the Sun by the Beatles on Spotify.” Then “Pause the music” or “What’s playing?”
- “Set Drummerbot to 15% volume” targets that speaker. “Turn the music down” lowers the active Spotify player by five percentage points.
- “What time is it here?” or “How much memory am I using?”
- “Will it rain tomorrow in Berlin?” The assistant can use OpenAI-hosted web search for current information.
- “Help me reply to ‘Can we move the meeting?’” The assistant can draft a reply aloud. You handle delivery.

## Connect Spotify

Select **Connect Spotify**, sign in, and approve playback access. Open a Spotify player on the device you want to hear. Spotify requires Premium for playback control. With an existing app, its registered redirect URI must match `SPOTIFY_REDIRECT_URI` exactly. The callback is served by this assistant at `http://127.0.0.1:<port>/callback`. The server keeps the OAuth token in the repo’s private, ignored `.spotify_cache`. [Spotify setup](SPOTIFY_SETUP.md) · [Spotify playback requirements](https://developer.spotify.com/documentation/web-api/reference/start-a-users-playback)

## Customize

| Setting | Purpose | Default |
| --- | --- | --- |
| `OPENAI_LIVE_MODEL` | Voice model | `gpt-live-1.1` |
| `OPENAI_LIVE_VOICE` | Speaking voice | `marin` |
| `OPENAI_BACKEND_MODEL` | Hosted model for delegated tasks | `gpt-5.6-terra` |
| `VOICE_PREFERENCES` | Personal speaking preferences appended to the prompt | Empty |

Restart the server after editing `.env`. Edit the [voice instructions](voice_assistant/voice_instructions.md) to change how the assistant handles pauses, backchannels, corrections, and spoken confirmations. The [tool contracts and executor](voice_assistant/live_tools.py) define the actions it can take.

GPT-Live maintains context within each call. A new call starts fresh. Captions stay in the current tab until you start another call or reload the page. The app does not save recordings or transcripts to disk. GPT-Live sessions use duration-based API billing, and delegated reasoning and hosted tools can incur additional charges. [GPT-Live sessions](https://developers.openai.com/api/docs/guides/live-conversations) · [GPT-Live billing](https://developers.openai.com/api/docs/guides/live)

## Development

Run `uv run pytest -q` and `node --test tests/*.test.mjs` for the automated checks. Measure wake latency locally with `uv run python tools/benchmark_wake.py`. The [testing guide](TESTING_GUIDE.md) includes the Ryzen measurements and how to reproduce them. The earlier local-model experiments and reports are historical. The live assistant uses the [GPT-Live WebRTC protocol](https://developers.openai.com/api/docs/guides/voice-webrtc?api=live).
