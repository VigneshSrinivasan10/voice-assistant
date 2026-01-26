# Meet Your On-Device, Low-Latency Speech-to-Speech Assistant
Imagine talking to your device exactly like you would to a friend—no typing, no waiting, and all running right on your machine. That’s exactly what Vignesh Srinivasan’s assistants repo delivers: a modular, edge-ready speech-to-speech AI assistant with quantized models, millisecond-scale responsiveness, and zero dependency on cloud APIs.

## Key Features
### Wake-Word Detection & Pause Interruption
- Listens continuously for “computer” (configurable), powered by fastrtc’s ultra-efficient audio I/O and interruption engine.
- Immediately stops listening on pause, so it never cuts you off—or keeps listening when you’re done.

### Quantized LLM Brain
- Uses a quantized Mistral 7B (“mistral-7b-instruct-v0.1.Q4_K_M.gguf”) via llama_cpp, shrinking model size and inference cost by ~4× without noticeable drop in quality.
- Fits comfortably on devices with as little as 8 GB RAM, making it perfect for laptops, mini-PCs, and high-end embedded systems.

### Edge-First Architecture
- Entire pipeline—speech-to-text, LLM inference, text-to-speech—runs locally.
- No Internet ↔ cloud roundtrips: enjoy end-to-end latency and rock-solid privacy.
- Swappable components: try small.en, base, or tiny Whisper models; swap in a different quantized LLM; even plop in your favorite TTS.

### Modular Pipeline

├── Wake-Word (fastrtc)  
├── Speech-to-Text (fastrtc_whisper_cpp)  
├── LLM Query (llama_cpp + Mistral Q4 quant)  
├── Text-to-Speech (Kokoro via fastrtc)  
└── Audio Playback (fastrtc)  
Tinker with or replace any stage in seconds—no monolithic framework to learn.

### Built-In Tools & Memory
- Quick demos: ask the weather, simple Q&A and has a memory feature.
- Easily extendable: add Spotify playback, calendar lookups, or your own domain-specific feature modules.

### Performance on the Edge
Benchmarks depend on your hardware, but here’s what you can expect on an AMD Ryzen 5000 series device:

    Stage	Model	Latency (median)
    Wake-Word Detection	fastrtc audio stream	~10 ms
    Speech-to-Text	Whisper-small.en	~150 ms
    LLM Inference	Mistral 7B Quant Q4_K_M	~350 ms
    Text-to-Speech (Kokoro)	Kokoro via fastrtc	~100 ms
    Total Round-Trip	end-to-end locally	~610 ms

…all in realtime latency. That’s real conversational speed on hardware you already own.

🌟 Community Shout-Outs
This project stands on the shoulders of giants:

`fastrtc` – The real-time WebRTC and audio engine that makes wake-word detection, streaming, and interruption lightning-fast.

`Mistral` – A next-gen open-weight LLM family; its 7 billion-parameter model hits goldilocks territory for on-device intelligence.

`Kokoro` – The crisp, natural text-to-speech voice library integrated via fastrtc, giving your assistant a friendly, human-like edge.

# Get Started in Minutes
Clone & Enter

```
git clone https://github.com/VigneshSrinivasan10/assistants.git
cd assistants
```

Install & Launch

```
pipx install poethepoet
poe smart-run
```

Talk to It!
Open http://127.0.0.1:7860 in your browser, click Start Conversation, say “Computer” and go.

Swap models in `voice_assistant/cli/conf/base.yaml`, tweak wake-word settings, or plug in new feature modules—everything’s yours to hack.

# What’s Next?
- Custom Wake-Words: Add “Jarvis,” “Hey R2-D2,” or any activation phrase you fancy.
- Feature Plugins: From home automation to finance dashboards, build your own skill sets in features/.
- Multilingual Support: Drop in additional Whisper or TTS models for global reach.

Whether you’re prototyping a voice-controlled robot or building the ultimate offline assistant, assistants is your launchpad. Dive in, swap components, and let your voice applications run as fast as you can speak.

👉 Explore the code: github.com/VigneshSrinivasan10/assistants

👉 Submit issues & PRs: Contributions, ideas, and feedback are warmly welcome!