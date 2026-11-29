const byId = (id) => document.getElementById(id);
const start = byId("start");
const wake = byId("wake");
const mute = byId("mute");
const speaker = byId("speaker");
const playAudio = byId("play-audio");
const captions = byId("captions");
let current = null;
let configured = true;

function show(title, detail) {
    byId("state").textContent = title;
    byId("hint").textContent = detail;
    document.querySelector(".studio").dataset.phase = current?.phase || "idle";
}

function notice(message) {
    byId("notice").textContent = message;
    byId("notice").hidden = !message;
}

async function refreshSettings() {
    try {
        const response = await fetch("/status", { cache: "no-store" });
        if (!response.ok) throw new Error();
        const settings = await response.json();
        configured = settings.configured;
        byId("model").textContent = [settings.model, settings.voice].join(" · ");
        const linked = settings.spotify === "connected";
        byId("spotify-dot").classList.toggle("connected", linked);
        byId("spotify-state").textContent = {connected: "Linked", unlinked: "Unlinked", unconfigured: "Setup needed"}[settings.spotify];
        byId("spotify-connect").hidden = settings.spotify === "unconfigured";
        byId("spotify-connect").firstChild.textContent = linked ? "Reconnect Spotify " : "Connect Spotify ";
        if (!configured && !current) show("API key needed", "Set OPENAI_API_KEY in the repo’s .env and restart.");
    } catch {
        if (!current) show("Server unavailable", "Start the assistant on this device and reload the page.");
    }
}

function addCaption(session, event, role) {
    if (!event.delta || !Number.isFinite(event.start_ms) || !Number.isFinite(event.end_ms)) return;
    if (event.event_id && session.seen.has(event.event_id)) return;
    if (event.event_id) session.seen.add(event.event_id);
    const nearBottom = captions.scrollHeight - captions.scrollTop - captions.clientHeight < 55;
    byId("empty").hidden = true;
    // A short timestamp gap groups fragments for display only. Both speakers can overlap.
    let group = session.groups.findLast((g) => g.role === role &&
        event.start_ms <= g.end + 1500 && event.end_ms >= g.start - 1500);
    if (!group) {
        const row = document.createElement("div");
        row.className = "utterance " + role;
        const label = document.createElement("strong");
        label.textContent = role === "user" ? "You" : "Assistant";
        const words = document.createElement("span");
        row.append(label, words);
        group = { role, row, words, start: event.start_ms, end: event.end_ms, fragments: [] };
        const next = session.groups.findIndex((g) => g.start > group.start);
        if (next === -1) {
            captions.append(row);
            session.groups.push(group);
        } else {
            captions.insertBefore(row, session.groups[next].row);
            session.groups.splice(next, 0, group);
        }
    }
    group.start = Math.min(group.start, event.start_ms);
    group.end = Math.max(group.end, event.end_ms);
    group.fragments.push(event);
    group.fragments.sort((a, b) => a.start_ms - b.start_ms);
    group.words.textContent = group.fragments.map((item) => item.delta).join("");
    if (nearBottom) captions.scrollTop = captions.scrollHeight;
    return group;
}

function active(session) {
    return current === session && session.phase === "active";
}

function isStandbyCommand(text) {
    const sentence = text.trim().split(/[.!?]+\s+(?=\S)/u).at(-1);
    const words = sentence.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
    const request = words.replace(/^(?:(?:hey )?yoda )?(?:(?:can|could|would) you )?(?:please )?/, "")
        .replace(/(?: now)?(?: please)?$/, "");
    return /^(?:stop listening(?: to me)?|(?:go )?back to stand ?by)$/.test(request) ||
        (/^(?:hey )?yoda /.test(words) && request === "go to sleep");
}

function checkStandbyCommand(session, group) {
    if (!group || group.end < (session.latestInputEnd ?? -Infinity)) return;
    session.latestInputEnd = group.end;
    const pending = session.commandTimer != null;
    clearTimeout(session.commandTimer);
    // A quick follow-up can share a caption row with the preceding user turn.
    // Split only across a pause in user speech in which an assistant reply began.
    const lastReply = session.groups.findLast(g => g.role === "assistant" && g.start < group.end);
    const parts = group.fragments;
    const split = lastReply ? parts.findIndex((item, i) => i > 0 && item.start_ms - parts[i - 1].end_ms >= 400 &&
        parts[i - 1].end_ms <= lastReply.start && lastReply.start <= item.start_ms) : -1;
    if (isStandbyCommand(group.words.textContent) ||
        (split > 0 && isStandbyCommand(parts.slice(split).map(item => item.delta).join("")))) {
        if (!pending) session.speakerBeforeCommand = speaker.muted;
        speaker.muted = true;
        // Live captions arrive in fragments. Give a following qualifier a chance
        // to complete the sentence before treating it as a standalone command.
        session.commandTimer = setTimeout(() => { if (active(session)) end(session, true); }, 500);
    } else if (pending) {
        session.commandTimer = null;
        speaker.muted = session.speakerBeforeCommand;
    }
}

async function submitToolBatch(session, calls) {
    for (const item of calls) {
        if (!active(session)) return;
        let output;
        try {
            const response = await fetch("/api/tool", {
                method: "POST", headers: {"Content-Type": "application/json", "X-Voice-Session": session.key},
                body: JSON.stringify({call_id: item.call_id, name: item.name, arguments: item.arguments}),
                signal: session.abort.signal,
            });
            if (!response.ok) throw new Error();
            output = (await response.json()).output;
        } catch {
            output = "The application could not confirm the outcome. Check status before repeating the action.";
        }
        if (!active(session)) return;
        session.events.send(JSON.stringify({
            type: "response.item.create",
            item: {type: "function_call_output", call_id: item.call_id, output},
        }));
    }
    if (active(session)) session.events.send(JSON.stringify({type: "response.create"}));
}

function handleDelegation(session, envelope) {
    if (!active(session)) return;
    const event = envelope.event;
    const id = envelope.delegation_id;
    if (!event || !id) return;
    if (event.type === "response.created") {
        if (session.batches.get(id)?.id !== event.response.id) {
            session.batches.set(id, {id: event.response.id, calls: new Map()});
        }
        return;
    }
    const batch = session.batches.get(id);
    if (!batch) return;
    if (event.type === "response.output_item.done" && event.item?.type === "function_call") {
        const call = event.item;
        if (call.status !== "incomplete") batch.calls.set(call.call_id, call);
        return;
    }
    if (["response.completed", "response.failed", "response.incomplete", "response.cancelled"].includes(event.type)
        && event.response.id === batch.id) {
        session.batches.delete(id);
        if (event.type === "response.completed" && batch.calls.size) {
            session.work = session.work.then(() => submitToolBatch(session, batch.calls.values()))
                .catch(() => { if (active(session)) notice("The tool result could not reach OpenAI."); });
        }
    }
}

function listening(session) {
    if (session.muted) show("Microphone muted", "Unmute when you want to speak again.");
    else show("Listening", "Speak naturally. Say “Stop listening” to return to standby.");
}

function releaseSession(key) {
    if (key) fetch("/api/session", {method: "DELETE", headers: {"X-Voice-Session": key}, keepalive: true}).catch(() => {});
}

function finish(session, title, detail, rearm = false) {
    if (current !== session) return;
    current = null;
    clearTimeout(session.timer);
    clearTimeout(session.idleTimer);
    clearTimeout(session.commandTimer);
    clearTimeout(session.disconnectTimer);
    session.abort.abort();
    session.socket?.close();
    session.gate?.port.postMessage({mode: "off"});
    session.gate?.disconnect();
    session.source?.disconnect();
    session.context?.close().catch(() => {});
    session.output?.stream.getTracks().forEach((track) => track.stop());
    const mic = session.stream;
    if (mic && !rearm) mic.getTracks().forEach((track) => track.stop());
    session.events?.close();
    session.peer?.close();
    releaseSession(session.key);
    speaker.pause();
    speaker.srcObject = null;
    speaker.muted = false;
    playAudio.hidden = true;
    mute.hidden = true;
    wake.hidden = true;
    start.textContent = "Enable “Hey Yoda”";
    start.disabled = false;
    show(title, detail);
    if (rearm) arm(mic);
}

function resetIdle(session) {
    clearTimeout(session.idleTimer);
    session.idleTimer = setTimeout(() => end(session, true), session.idleTimeoutMs);
}

function handleEvent(session, message) {
    if (current !== session) return;
    let event;
    try { event = JSON.parse(message.data); } catch { return; }
    if (event.type === "session.closed") {
        const rearm = session.phase !== "ending" || session.returnToStandby;
        finish(session, "Listening off", "Enable “Hey Yoda” when you’re ready.", rearm);
    } else if (event.type === "session.started" && session.phase === "connecting") {
        clearTimeout(session.timer);
        session.phase = "active";
        mute.hidden = false;
        wake.hidden = false;
        resetIdle(session);
        listening(session);
    } else if (active(session)) {
        if (event.type === "session.paused") { end(session, true); return; }
        if (event.type === "session.input_transcript.delta" || event.type === "session.output_transcript.delta") {
            resetIdle(session);
            const isUser = event.type === "session.input_transcript.delta";
            const group = addCaption(session, event, isUser ? "user" : "assistant");
            if (isUser) checkStandbyCommand(session, group);
        } else if (event.type === "response.event") {
            resetIdle(session);
            handleDelegation(session, event);
        } else if (event.type === "error") notice("OpenAI reported a session error. Check the last result before repeating an action.");
    } else if (event.type === "error" && session.phase === "connecting") {
        finish(session, "Couldn’t start the session", "Check the configured models and API credits.");
    }
}

function waitForIce(peer, signal) {
    return new Promise((resolve, reject) => {
        const done = (error) => {
            clearTimeout(timer);
            peer.removeEventListener("icegatheringstatechange", update);
            signal.removeEventListener("abort", cancel);
            if (error) reject(error); else resolve();
        };
        const update = () => { if (peer.iceGatheringState === "complete") done(); };
        const cancel = () => done(new Error("Connection cancelled."));
        const timer = setTimeout(() => done(new Error("Timed out preparing the microphone connection.")), 10000);
        peer.addEventListener("icegatheringstatechange", update);
        signal.addEventListener("abort", cancel, {once: true});
        if (signal.aborted) cancel(); else update();
    });
}

function chime(context) {
    const note = context.createOscillator();
    const volume = context.createGain();
    const now = context.currentTime;
    note.frequency.setValueAtTime(660, now);
    volume.gain.setValueAtTime(0, now);
    volume.gain.linearRampToValueAtTime(0.15, now + 0.01);
    volume.gain.exponentialRampToValueAtTime(0.0001, now + 0.085);
    note.connect(volume).connect(context.destination);
    note.onended = () => { note.disconnect(); volume.disconnect(); };
    note.start(now);
    note.stop(now + 0.09);
}

async function arm(existingStream = null) {
    if (current) return;
    const session = {phase: "opening", stream: existingStream, abort: new AbortController(), groups: [], seen: new Set(),
        batches: new Map(), work: Promise.resolve(), muted: false};
    current = session;
    notice("");
    start.textContent = "Turn mic off";
    show("Opening microphone", "Allow microphone access for local wake detection.");
    try {
        if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode || !window.RTCPeerConnection) {
            throw new Error("Open the assistant on localhost in a browser with Web Audio and WebRTC.");
        }
        // Request audio activation in the click handler, before microphone permission resolves.
        const context = session.context = new AudioContext({sampleRate: 16000, latencyHint: "interactive"});
        await context.resume();
        if (current !== session) return;
        if (context.sampleRate !== 16000) throw new Error("This browser cannot supply 16 kHz wake audio.");
        const stream = existingStream || await navigator.mediaDevices.getUserMedia({audio: {
            channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true,
        }});
        if (current !== session) { stream.getTracks().forEach((track) => track.stop()); return; }
        session.stream = stream;
        for (const track of stream.getAudioTracks()) {
            track.enabled = true;
            track.onended = () => finish(session, "Microphone disconnected", "Reconnect your microphone and enable listening.");
        }
        await context.audioWorklet.addModule("/static/wake-audio.js");
        if (current !== session) return;
        const gate = session.gate = new AudioWorkletNode(context, "wake-audio", {
            channelCount: 1, channelCountMode: "explicit", outputChannelCount: [1],
        });
        session.output = context.createMediaStreamDestination();
        session.source = context.createMediaStreamSource(stream);
        session.source.connect(gate).connect(session.output);
        const url = new URL("/api/wake", location.href);
        url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
        const socket = session.socket = new WebSocket(url);
        session.timer = setTimeout(() => finish(session, "Local detector unavailable", "Enable listening to try again."), 12000);
        gate.port.onmessage = ({data}) => {
            if (current !== session) return;
            if (data === "overflow") {
                finish(session, "Connection timed out", "OpenAI took too long to connect. Enable listening and try again.");
            } else if (session.phase === "armed" && socket.readyState === WebSocket.OPEN) {
                if (socket.bufferedAmount > 16000) {
                    finish(session, "Local detector delayed", "Enable listening to start a fresh audio stream.");
                } else socket.send(data);
            }
        };
        socket.onmessage = ({data}) => {
            if (current !== session) return;
            const event = JSON.parse(data);
            if (event.type === "ready" && session.phase === "opening") {
                clearTimeout(session.timer);
                session.phase = "armed";
                gate.port.postMessage({mode: "arm"});
                show("Listening for “Hey Yoda”", "Wake detection runs on this computer. Say “Hey Yoda”, then ask your question.");
            } else if (event.type === "wake" && session.phase === "armed" && event.token) {
                session.phase = "connecting";
                gate.port.postMessage({mode: "hold"});
                chime(context);
                connectLive(session, event.token);
            }
        };
        socket.onclose = socket.onerror = () => {
            if (["opening", "armed"].includes(session.phase)) finish(session, "Local detector disconnected", "Enable listening to try again.");
        };
    } catch (error) {
        const detail = {NotAllowedError: "Allow microphone access in your browser and try again.",
            NotFoundError: "Connect a microphone and try again.", NotReadableError: "The browser could not open the microphone."}[error.name];
        finish(session, "Couldn’t enable listening", detail || error.message);
    }
}

async function connectLive(session, token) {
    captions.querySelectorAll(".utterance").forEach((row) => row.remove());
    byId("empty").hidden = false;
    mute.textContent = "Mute mic";
    mute.setAttribute("aria-pressed", "false");
    show("Heard “Hey Yoda”", "Go ahead. Your GPT-Live conversation is connecting.");
    try {
        session.timer = setTimeout(() => finish(session, "Connection timed out", "Enable listening and try again."), 30000);
        const peer = session.peer = new RTCPeerConnection();
        peer.ontrack = ({track}) => {
            if (current !== session) return;
            speaker.srcObject = new MediaStream([track]);
            speaker.play().catch(() => { if (current === session) playAudio.hidden = false; });
        };
        peer.onconnectionstatechange = () => {
            if (current !== session) return;
            if (peer.connectionState === "disconnected") {
                clearTimeout(session.disconnectTimer);
                session.disconnectTimer = setTimeout(() => finish(session, "Connection lost", "Enable listening to reconnect."), 8000);
            } else if (peer.connectionState === "connected") {
                clearTimeout(session.disconnectTimer);
            } else if (peer.connectionState === "failed") {
                finish(session, "Connection lost", "Enable listening to reconnect.", session.returnToStandby);
            }
        };
        const stream = session.output.stream;
        peer.addTrack(stream.getAudioTracks()[0], stream);
        const events = session.events = peer.createDataChannel("oai-events");
        events.onopen = () => {
            if (current !== session || session.phase === "ending") return;
            clearTimeout(session.timer);
            session.gate.port.postMessage({mode: "play"});
            resetIdle(session);
        };
        events.onmessage = (message) => handleEvent(session, message);
        events.onclose = () => {
            if (current === session) finish(session, "Voice connection closed", "Enable listening to start again.", session.returnToStandby);
        };
        const offer = await peer.createOffer();
        await peer.setLocalDescription(offer);
        await waitForIce(peer, session.abort.signal);
        const response = await fetch("/api/session", {method: "POST", headers: {
            "Content-Type": "application/sdp", "X-Wake-Token": token,
        }, body: peer.localDescription.sdp, signal: session.abort.signal});
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || "OpenAI could not start the session.");
        if (current !== session) { releaseSession(result.session_key); return; }
        session.key = result.session_key;
        session.idleTimeoutMs = (result.idle_timeout_s ?? 10) * 1000;
        await peer.setRemoteDescription({type: "answer", sdp: result.sdp});
    } catch (error) {
        finish(session, "Couldn’t connect", error.message || "Check your network and enable listening again.");
    }
}

function end(session, rearm = false) {
    if (current !== session) return;
    if (session.phase === "ending") {
        if (!rearm) finish(session, "Listening off", "Enable “Hey Yoda” when you’re ready.");
        return;
    }
    session.gate?.port.postMessage({mode: "off"});
    if (!rearm) session.stream?.getTracks().forEach((track) => track.stop());
    session.output?.stream.getAudioTracks().forEach((track) => { track.enabled = false; });
    if (!session.events || session.events.readyState !== "open") {
        finish(session, "Listening off", "Enable “Hey Yoda” when you’re ready.", rearm);
        return;
    }
    session.phase = "ending";
    session.returnToStandby = rearm;
    clearTimeout(session.timer);
    clearTimeout(session.idleTimer);
    clearTimeout(session.commandTimer);
    clearTimeout(session.disconnectTimer);
    releaseSession(session.key);
    session.key = null;
    speaker.muted = true;
    mute.hidden = true;
    wake.hidden = true;
    show("Closing conversation", "Microphone audio to GPT-Live has stopped.");
    const done = () => finish(session, "Listening off", "Enable “Hey Yoda” when you’re ready.", rearm);
    session.timer = setTimeout(done, 2000);
    try { session.events.send(JSON.stringify({type: "session.close"})); } catch { done(); }
}

start.addEventListener("click", () => current ? end(current) : arm());
wake.addEventListener("click", () => { if (current) end(current, true); });
mute.addEventListener("click", () => {
    if (!current || !active(current)) return;
    current.muted = !current.muted;
    current.output.stream.getAudioTracks().forEach((track) => { track.enabled = !current.muted; });
    current.stream.getAudioTracks().forEach((track) => { track.enabled = !current.muted; });
    mute.setAttribute("aria-pressed", String(current.muted));
    mute.textContent = current.muted ? "Unmute mic" : "Mute mic";
    listening(current);
});

playAudio.addEventListener("click", async () => {
    try { await speaker.play(); playAudio.hidden = true; }
    catch { notice("Speaker playback is blocked. Check this site's audio permission."); }
});
window.addEventListener("pagehide", () => {
    const session = current;
    if (session) { end(session); finish(session, "Disconnected", "You left the voice session."); }
});
window.addEventListener("focus", refreshSettings);
const linkResult = new URLSearchParams(location.search).get("spotify");
if (linkResult) {
    notice({connected: "Spotify is connected. You can return to your conversation.", cancelled: "Spotify sign-in was cancelled.",
        failed: "Spotify sign-in failed. Check the app settings and connect again."}[linkResult] || "");
    history.replaceState(null, "", "/");
}
refreshSettings();
