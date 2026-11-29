const byId = (id) => document.getElementById(id);
const micPower = byId("mic-power");
const wake = byId("wake");
const mute = byId("mute");
const speaker = byId("speaker");
const playAudio = byId("play-audio");
const captions = byId("captions");
let current = null;
let configured = false;
const micPreference = "hey-yoda-mic-off";
const micOffHint = "Turn the mic on to listen for “Hey Yoda”.";
let pageOpen = true;
let micOff = false;
let micRequest = null;
let detectorRetryMs = 1000;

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
        byId("speaker-profiles").hidden = settings.speaker_identification !== true;
        const linked = settings.spotify === "connected";
        byId("spotify-dot").classList.toggle("connected", linked);
        byId("spotify-state").textContent = {connected: "Linked", unlinked: "Unlinked", unconfigured: "Setup needed"}[settings.spotify];
        byId("spotify-connect").hidden = settings.spotify === "unconfigured";
        byId("spotify-connect").firstChild.textContent = linked ? "Reconnect Spotify " : "Connect Spotify ";
        if (!configured && !current) show("API key needed", "Set OPENAI_API_KEY in the repo’s .env and restart.");
        return configured;
    } catch {
        if (!current) show("Server unavailable", "Start the assistant on this device and reload the page.");
    }
}

function startListening() {
    if (!pageOpen || !configured || micRequest) return;
    micPower.hidden = false;
    if (micOff) {
        micPower.textContent = "Turn mic on";
        show("Microphone off", micOffHint);
        return;
    }
    micPower.textContent = "Turn mic off";
    const request = micRequest = new AbortController();
    detectorRetryMs = 1000;
    // Hold one microphone across calls and standby, including when Spotify opens a second tab.
    const listen = () => new Promise(release => {
        if (request.signal.aborted) { release(); return; }
        request.signal.addEventListener("abort", release, {once: true});
        arm();
    });
    if (navigator.locks) {
        show("Waiting for microphone", "One assistant tab listens at a time.");
        navigator.locks.request("hey-yoda-listener", {signal: request.signal}, listen).catch(() => {
            if (request.signal.aborted) return;
            releaseMicrophone();
            show("Microphone unavailable", "Try turning the mic on again.");
        });
    } else {
        listen();
    }
}

function releaseMicrophone() {
    micRequest?.abort();
    micRequest = null;
    micPower.textContent = "Turn mic on";
}

function applyMicPreference(off) {
    micOff = off;
    if (off && current) end(current);
    else if (off) {
        releaseMicrophone();
        show("Microphone off", micOffHint);
    } else startListening();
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

function syncSpeaker(session) {
    if (current === session) {
        speaker.muted = session.phase === "ending" || session.commandTimer != null || Boolean(session.waitingForAnswer);
    }
}

function releaseAnswer(session, delegation) {
    if (!session.waitingForAnswer || session.waitingForAnswer.delegation !== delegation) return;
    clearTimeout(session.answerTimer);
    session.waitingForAnswer = null;
    syncSpeaker(session);
}

function anticipateLookup(session, group) {
    if (!group || session.waitingForAnswer?.delegation) return;
    const words = group.words.textContent.toLowerCase().replace(/[’']/g, "").trim();
    const lookup = /^(?:(?:hey )?yoda[, ]+)?(?:what time\b|whats (?:my name|the time)\b|what is (?:my name|the time)\b|tell me (?:my name|the time)\b)/.test(words);
    const music = /^(?:(?:hey )?yoda[, ]+)?(?:please )?(?:play|pause|resume|skip|switch|move|transfer|send|turn|set|lower|raise)\b/.test(words) &&
        /\b(?:spotify|music|song|track|album|playlist|volume|by|something|drummer[ -]?bot)\b/.test(words);
    if (group.anticipating || lookup || music) {
        if (!group.anticipating && !session.waitingForAnswer) {
            group.anticipating = true;
            session.waitingForAnswer = {delegation: null};
            syncSpeaker(session);
        }
        // A qualified request can turn out to be ordinary conversation.
        if (session.waitingForAnswer?.delegation === null) {
            clearTimeout(session.answerTimer);
            session.answerTimer = setTimeout(() => releaseAnswer(session, null), 2500);
        }
    }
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
    const replyStarts = [lastReply?.start, session.withheldSpeechStart];
    const split = parts.findIndex((item, i) => i > 0 && item.start_ms - parts[i - 1].end_ms >= 400 &&
        replyStarts.some(start => parts[i - 1].end_ms <= start && start <= item.start_ms));
    if (isStandbyCommand(group.words.textContent) ||
        (split > 0 && isStandbyCommand(parts.slice(split).map(item => item.delta).join("")))) {
        // Live captions arrive in fragments. Give a following qualifier a chance
        // to complete the sentence before treating it as a standalone command.
        session.commandTimer = setTimeout(() => requestStandby(session), 500);
        syncSpeaker(session);
    } else if (pending) {
        session.commandTimer = null;
        syncSpeaker(session);
    }
}

function showSpeaker(name) {
    const label = byId("current-speaker");
    label.hidden = !name;
    label.textContent = name || "";
}

function shareSpeakerChange(session) {
    const turn = session.speakerTurn;
    if (!active(session) || !turn || turn.tag === undefined || (session.speakerTag ?? null) === turn.tag ||
        session.events.readyState !== "open") return;
    session.speakerTag = turn.tag;
    const context = turn.tag ? "Household speaker " + turn.tag + " is speaking." : "The current speaker is unidentified.";
    session.events.send(JSON.stringify({type: "session.thinking.append", delegation_id: null,
        event_id: "speaker-" + turn.id, content: context + " Use this turn’s profile lookup for personal facts."}));
}

function displaySpeakerMatch(session, turn) {
    if (current !== session || session.speakerTurn !== turn || turn.tag === undefined || session.muted ||
        session.phase === "ending" || (!turn.tag && !turn.hasInput && !turn.claimed)) return;
    const hint = turn.reason === "too_short" ? "Say a few more words for voice recognition" : "Speaker unrecognized";
    showSpeaker(turn.tag ? "Speaking · " + turn.name : hint);
    shareSpeakerChange(session);
}

async function speakerEvent(session, data) {
    if (!session.speakerMatching || session.muted || !["connecting", "active"].includes(session.phase)) return;
    if (data.kind === "speaker-start") {
        const turn = {id: data.turn, began: performance.now() - (data.onsetMs || 0)};
        turn.ready = new Promise(resolve => { turn.resolve = resolve; });
        session.speakerTurn = turn;
        showSpeaker(null);
        return;
    }
    const turn = session.speakerTurn;
    if (!turn || turn.id !== data.turn) return;
    if (data.kind === "speaker-end") {
        turn.ended = performance.now();
    } else if (data.kind === "speaker-clip") {
        if (turn.tag) return;
        const final = data.final !== false;
        try {
            const response = await fetch("/api/speakers/match/" + turn.id, {method: "POST",
                headers: {"Content-Type": "application/octet-stream", "X-Voice-Session": session.key},
                body: data.pcm, signal: session.abort.signal});
            if (!response.ok) return;
            const {name, role, reason} = await response.json();
            if (turn.tag || (!role && !final)) return;
            turn.tag = {owner: "A", partner: "B", child: "C"}[role] ?? null;
            turn.name = name;
            turn.reason = reason;
            displaySpeakerMatch(session, turn);
        } catch {
            // An unavailable match leaves this turn unidentified.
        } finally {
            if (final || turn.tag) turn.resolve();
        }
    }
}

async function submitToolBatch(session, calls, turn) {
    for (const item of calls) {
        if (!active(session)) return;
        let output;
        const spotifyTask = item.name.startsWith("spotify_");
        if (spotifyTask) {
            session.spotifyPending = true;
            clearTimeout(session.idleTimer);
        }
        try {
            const call = {call_id: item.call_id, name: item.name, arguments: item.arguments};
            if (item.name === "personal_profile" && turn) {
                let timeout;
                await Promise.race([turn.ready, new Promise(resolve => { timeout = setTimeout(resolve, 1200); })]);
                clearTimeout(timeout);
                if (!active(session)) return;
                call.speaker_turn = turn.id;
            }
            const response = await fetch("/api/tool", {
                method: "POST", headers: {"Content-Type": "application/json", "X-Voice-Session": session.key},
                body: JSON.stringify(call),
                signal: session.abort.signal,
            });
            if (!response.ok) throw new Error();
            output = (await response.json()).output;
        } catch {
            output = "The application could not confirm the outcome. Check status before repeating the action.";
        } finally {
            if (spotifyTask) {
                session.spotifyPending = false;
                if (active(session)) resetIdle(session);
            }
        }
        if (!active(session)) return;
        if (["local_time", "personal_profile", "spotify_play", "spotify_playback", "spotify_volume"].includes(item.name)) {
            session.events.send(JSON.stringify({
                type: "session.thinking.append", event_id: "result-" + item.call_id, delegation_id: null,
                content: `Tool result for ${item.name}: ${output.slice(0, 600)}`,
            }));
        }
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
            const turn = session.delegationTurns?.get(id);
            session.work = session.work.then(() => submitToolBatch(session, batch.calls.values(), turn))
                .catch(() => {
                    releaseAnswer(session, id);
                    if (active(session)) notice("The tool result could not reach OpenAI.");
                });
        } else {
            session.delegationTurns?.delete(id);
            releaseAnswer(session, id);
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
    rearm = rearm && !micOff;
    current = null;
    showSpeaker(null);
    clearTimeout(session.timer);
    clearTimeout(session.idleTimer);
    clearTimeout(session.commandTimer);
    clearTimeout(session.answerTimer);
    clearTimeout(session.disconnectTimer);
    session.abort.abort();
    session.socket?.close();
    session.gate?.port.postMessage({mode: "off"});
    session.gate?.disconnect();
    session.source?.disconnect();
    if (!rearm) session.context?.close().catch(() => {});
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
    show(title, detail);
    if (rearm) arm(mic, session.context);
    else releaseMicrophone();
}

function resetIdle(session) {
    clearTimeout(session.idleTimer);
    if (!session.spotifyPending) session.idleTimer = setTimeout(() => end(session, true), session.idleTimeoutMs);
}

function handleEvent(session, message) {
    if (current !== session) return;
    let event;
    try { event = JSON.parse(message.data); } catch { return; }
    if (event.type === "session.closed") {
        const rearm = session.phase !== "ending" || session.returnToStandby;
        finish(session, "Microphone off", micOffHint, rearm);
    } else if (event.type === "session.started" && session.phase === "connecting") {
        clearTimeout(session.timer);
        session.phase = "active";
        shareSpeakerChange(session);
        mute.hidden = false;
        wake.hidden = false;
        resetIdle(session);
        listening(session);
    } else if (active(session)) {
        if (event.type === "session.paused") { end(session, true); return; }
        if (event.type === "session.delegation.created" && event.delegation?.id) {
            resetIdle(session);
            const id = "quiet-" + event.delegation.id;
            if (!session.seen.has(id) && session.events.readyState === "open") {
                session.seen.add(id);
                const turn = session.speakerTurn;
                if (turn && !turn.claimed && performance.now() - turn.began >= 350 &&
                    (turn.ended == null || performance.now() - turn.ended < 2500)) {
                    session.delegationTurns.set(event.delegation.id, turn);
                    turn.claimed = true;
                    displaySpeakerMatch(session, turn);
                }
                clearTimeout(session.answerTimer);
                session.waitingForAnswer = {delegation: event.delegation.id};
                syncSpeaker(session);
                // In Responses mode a session-wide silent update cancels the automatic spoken acknowledgment.
                session.events.send(JSON.stringify({type: "session.thinking.append", event_id: id,
                    delegation_id: null, content: ""}));
            }
        } else if (event.type === "session.input_transcript.delta" || event.type === "session.output_transcript.delta") {
            resetIdle(session);
            const isUser = event.type === "session.input_transcript.delta";
            if (!isUser && session.waitingForAnswer) {
                session.withheldSpeechStart = event.start_ms;
                return;
            }
            const group = addCaption(session, event, isUser ? "user" : "assistant");
            if (isUser) {
                if (session.speakerTurn && group) {
                    session.speakerTurn.hasInput = true;
                    displaySpeakerMatch(session, session.speakerTurn);
                }
                anticipateLookup(session, group);
                checkStandbyCommand(session, group);
            }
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

function chime(context, kind = "wake") {
    const note = context.createOscillator();
    const volume = context.createGain();
    const now = context.currentTime;
    const standby = kind === "standby";
    const duration = standby ? 0.16 : 0.09;
    note.frequency.setValueAtTime(standby ? 540 : 660, now);
    if (standby) note.frequency.exponentialRampToValueAtTime(340, now + 0.11);
    volume.gain.setValueAtTime(0, now);
    volume.gain.linearRampToValueAtTime(0.60, now + 0.01);
    if (standby) volume.gain.setValueAtTime(0.48, now + 0.08);
    volume.gain.exponentialRampToValueAtTime(0.0004, now + duration - 0.005);
    note.connect(volume).connect(context.destination);
    note.onended = () => { note.disconnect(); volume.disconnect(); };
    note.start(now);
    note.stop(now + duration);
}

async function resumeWakeAudio(session) {
    const {context, abort} = session;
    if (context.state === "running") return;
    const hint = setTimeout(() => {
        if (current !== session || context.state === "running") return;
        playAudio.hidden = false;
        show("Browser paused audio", "Select Resume audio to start local wake listening.");
    }, 400);
    let onAbort;
    try {
        await new Promise((resolve, reject) => {
            onAbort = resolve;
            abort.signal.addEventListener("abort", onAbort, {once: true});
            context.onstatechange = () => { if (context.state === "running") resolve(); };
            context.resume().then(resolve, error => { if (error.name !== "NotAllowedError") reject(error); });
        });
    } finally {
        clearTimeout(hint);
        context.onstatechange = null;
        abort.signal.removeEventListener("abort", onAbort);
        if (current === session) playAudio.hidden = true;
    }
}

function retryWakeDetector(session) {
    if (current !== session || !["opening", "armed"].includes(session.phase)) return;
    session.phase = "reconnecting";
    session.gate?.port.postMessage({mode: "off"});
    clearTimeout(session.timer);
    show("Reconnecting to wake detector", "Local listening will resume automatically.");
    session.timer = setTimeout(() => finish(session, "Reconnecting", "", true), detectorRetryMs);
    detectorRetryMs = Math.min(detectorRetryMs * 2, 8000);
}

async function arm(existingStream = null, existingContext = null) {
    if (current) return;
    const session = {phase: "opening", stream: existingStream, context: existingContext, abort: new AbortController(),
        groups: [], seen: new Set(), batches: new Map(), delegationTurns: new Map(), work: Promise.resolve(), muted: false};
    current = session;
    if (existingStream) notice("");
    show("Opening microphone", "Allow microphone access if your browser asks.");
    try {
        if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode || !window.RTCPeerConnection) {
            throw new Error("Open the assistant on localhost in a browser with Web Audio and WebRTC.");
        }
        // Active microphone capture lets browsers start Web Audio without a page click.
        const stream = existingStream || await navigator.mediaDevices.getUserMedia({audio: {
            channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true,
        }});
        if (current !== session) { stream.getTracks().forEach((track) => track.stop()); return; }
        session.stream = stream;
        for (const track of stream.getAudioTracks()) {
            track.enabled = true;
            track.onended = () => finish(session, "Microphone disconnected", "Reconnect your microphone, then turn it on.");
        }
        const context = session.context ??= new AudioContext({sampleRate: 16000, latencyHint: "interactive"});
        await resumeWakeAudio(session);
        if (current !== session) return;
        if (context.sampleRate !== 16000) throw new Error("This browser cannot supply 16 kHz wake audio.");
        if (!existingContext) await context.audioWorklet.addModule("/static/wake-audio.js");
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
        session.timer = setTimeout(() => retryWakeDetector(session), 12000);
        gate.port.onmessage = ({data}) => {
            if (current !== session) return;
            if (data === "overflow") {
                finish(session, "Connection timed out", "OpenAI took too long to connect. Turn the mic on to try again.");
            } else if (data.kind) {
                speakerEvent(session, data);
            } else if (data instanceof ArrayBuffer && session.phase === "armed" && socket.readyState === WebSocket.OPEN) {
                if (socket.bufferedAmount > 16000) {
                    retryWakeDetector(session);
                } else socket.send(data);
            }
        };
        socket.onmessage = ({data}) => {
            if (current !== session) return;
            const event = JSON.parse(data);
            if (event.type === "ready" && session.phase === "opening") {
                clearTimeout(session.timer);
                detectorRetryMs = 1000;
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
        socket.onclose = ({code}) => {
            if (current !== session || !["opening", "armed"].includes(session.phase)) return;
            if ([1003, 1008, 1011].includes(code)) {
                finish(session, "Local detector unavailable", "Check the assistant server, then turn the mic on to try again.");
            } else retryWakeDetector(session);
        };
    } catch (error) {
        const detail = {NotAllowedError: "Allow microphone access in your browser and try again.",
            NotFoundError: "Connect a microphone and try again.", NotReadableError: "The browser could not open the microphone."}[error.name];
        finish(session, "Microphone unavailable", detail || error.message);
    }
}

async function connectLive(session, token) {
    captions.querySelectorAll(".utterance").forEach((row) => row.remove());
    byId("empty").hidden = false;
    mute.textContent = "Mute mic";
    mute.setAttribute("aria-pressed", "false");
    show("Heard “Hey Yoda”", "Go ahead. Your GPT-Live conversation is connecting.");
    try {
        session.timer = setTimeout(() => finish(session, "Connection timed out", "Turn the mic on to try again."), 30000);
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
                session.disconnectTimer = setTimeout(() => finish(session, "Connection lost", "Turn the mic on to reconnect."), 8000);
            } else if (peer.connectionState === "connected") {
                clearTimeout(session.disconnectTimer);
            } else if (peer.connectionState === "failed") {
                finish(session, "Connection lost", "Turn the mic on to reconnect.", session.returnToStandby);
            }
        };
        const stream = session.output.stream;
        peer.addTrack(stream.getAudioTracks()[0], stream);
        const events = session.events = peer.createDataChannel("oai-events");
        events.onopen = () => {
            if (current !== session || session.phase === "ending") return;
            clearTimeout(session.timer);
            session.gate.port.postMessage({mode: "play", speakers: session.speakerMatching});
            resetIdle(session);
        };
        events.onmessage = (message) => handleEvent(session, message);
        events.onclose = () => {
            if (current === session) finish(session, "Voice connection closed", "Turn the mic on to start again.", session.returnToStandby);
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
        session.speakerMatching = result.speaker_matching === true;
        session.idleTimeoutMs = (result.idle_timeout_s ?? 30) * 1000;
        await peer.setRemoteDescription({type: "answer", sdp: result.sdp});
    } catch (error) {
        finish(session, "Couldn’t connect", error.message || "Check your network, then turn the mic on to try again.");
    }
}

function end(session, rearm = false) {
    if (current !== session) return;
    if (session.phase === "ending") {
        if (!rearm) finish(session, "Microphone off", micOffHint);
        return;
    }
    session.gate?.port.postMessage({mode: "off"});
    if (!rearm) session.stream?.getTracks().forEach((track) => track.stop());
    session.output?.stream.getAudioTracks().forEach((track) => { track.enabled = false; });
    if (!session.events || session.events.readyState !== "open") {
        finish(session, "Microphone off", micOffHint, rearm);
        return;
    }
    session.phase = "ending";
    showSpeaker(null);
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
    const done = () => finish(session, "Microphone off", micOffHint, rearm);
    session.timer = setTimeout(done, 2000);
    try { session.events.send(JSON.stringify({type: "session.close"})); } catch { done(); }
}

function requestStandby(session) {
    if (!active(session)) return;
    end(session, true);
    if (session.context?.state === "running") chime(session.context, "standby");
}

micPower.addEventListener("click", () => {
    const off = Boolean(micRequest);
    try {
        if (off) window.localStorage.setItem(micPreference, "true");
        else window.localStorage.removeItem(micPreference);
    } catch {}
    notice("");
    applyMicPreference(off);
});
wake.addEventListener("click", () => { if (current) requestStandby(current); });
mute.addEventListener("click", () => {
    if (!current || !active(current)) return;
    current.muted = !current.muted;
    if (current.speakerMatching) {
        current.speakerTurn = null;
        current.gate.port.postMessage({mode: "reset-speaker"});
        showSpeaker(null);
    }
    current.output.stream.getAudioTracks().forEach((track) => { track.enabled = !current.muted; });
    current.stream.getAudioTracks().forEach((track) => { track.enabled = !current.muted; });
    mute.setAttribute("aria-pressed", String(current.muted));
    mute.textContent = current.muted ? "Unmute mic" : "Mute mic";
    listening(current);
});

playAudio.addEventListener("click", async () => {
    const session = current;
    if (!session) return;
    try {
        if (session.phase === "opening") await session.context.resume();
        else await speaker.play();
        if (current === session) playAudio.hidden = true;
    } catch { if (current === session) notice("Audio is blocked. Check this site's audio permission."); }
});
window.addEventListener("pagehide", () => {
    pageOpen = false;
    const session = current;
    if (session) { end(session); finish(session, "Disconnected", "You left the voice session."); }
    else releaseMicrophone();
});
window.addEventListener("storage", event => {
    if (event.key === micPreference) applyMicPreference(event.newValue === "true");
});
if (typeof BroadcastChannel !== "undefined" && navigator.locks) {
    const setup = new BroadcastChannel("hey-yoda-setup");
    setup.onmessage = ({data}) => {
        if (data !== "recording" || !micRequest || (current && !["opening", "armed"].includes(current.phase))) return;
        if (current) finish(current, "Microphone in use", "Recording a voice profile in another tab.");
        else releaseMicrophone();
        startListening(); // Queue behind the setup tab and resume standby when it releases the microphone.
    };
}
window.addEventListener("focus", refreshSettings);
const linkResult = new URLSearchParams(location.search).get("spotify");
if (linkResult) {
    notice({connected: "Spotify is connected. You can return to your conversation.", cancelled: "Spotify sign-in was cancelled.",
        failed: "Spotify sign-in failed. Check the app settings and connect again."}[linkResult] || "");
    history.replaceState(null, "", "/");
}
async function openAssistant() {
    pageOpen = true;
    try { micOff = window.localStorage.getItem(micPreference) === "true"; } catch {}
    if (await refreshSettings()) startListening();
}
window.addEventListener("pageshow", event => { if (event.persisted) openAssistant(); });
openAssistant();
