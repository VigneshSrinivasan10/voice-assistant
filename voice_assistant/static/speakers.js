const el = id => document.getElementById(id);
const person = el("person");
const result = el("result");
const samples = [];
const phrases = [
    "The little red boat is sailing across the water to the other side.",
    "After breakfast I want to go outside and look for birds in the park.",
    "If I could go anywhere today, I would take a big balloon to the moon.",
];
const testPhrase = "There are three apples on the table and one is for me.";
const questions = [
    {file: "question-toy.wav", text: "After the beep, tell me about your favorite toy."},
    {file: "question-game.wav", text: "How do you play your favorite game?"},
    {file: "question-fly.wav", text: "What would you do if you could fly?"},
];
const testQuestion = {file: "question-playground.wav", text: "After the beep, tell me what you like to do at the playground."};
const sampleBytes = 5 * 16000 * 2;
let people = [];
let job = null;

function draw() {
    const saved = people.find(p => p.role === person.value)?.enrolled;
    const testing = job?.test;
    const child = person.value === "child";
    const aloud = el("ask-aloud").checked;
    const step = Math.min(samples.length + 1, 3);
    let title = (saved ? "Re-record sample " : "Record sample ") + step + " of 3";
    if (testing) title = "Test a voice";
    else if (job?.saving) title = "Updating voice profile";
    el("sample-title").textContent = title;
    el("question-option").hidden = !child;
    el("ask-aloud").disabled = Boolean(job);
    if (child) {
        el("instructions").textContent = aloud
            ? "Play the question, then let your child answer in their own words after the beep. Any language is fine."
            : "Ask a question yourself, or say a short phrase for your child to repeat. Press Record answer and let them speak after the beep.";
        el("phrase").textContent = (testing ? testQuestion : questions[step - 1]).text;
        el("record").textContent = aloud ? "Ask & record" : "Record answer";
    } else {
        el("instructions").textContent = "Use your usual microphone. Speak one at a time and pause any music. Read the sentence or say something of your own for five seconds.";
        el("phrase").textContent = testing ? testPhrase : phrases[step - 1];
        el("record").textContent = "Record sample " + step;
    }
    person.disabled = !people.length || Boolean(job);
    el("record").disabled = !people.length || Boolean(job);
    el("test-voice").disabled = !people.some(p => p.enrolled) || Boolean(job);
    el("forget").hidden = !saved || Boolean(job);
    el("cancel").hidden = !job || job.saving;
    el("progress").hidden = !job?.capturing;
}

async function request(path, options = {}) {
    const response = await fetch("/api/speakers" + path, {method: "POST", cache: "no-store", ...options});
    if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(typeof error.detail === "string" ? error.detail : "The local speaker service is unavailable.");
    }
    return response.status === 204 ? null : response.json();
}

async function refresh() {
    const selected = person.value;
    people = await request("");
    person.replaceChildren(...people.map(p => new Option(p.name + (p.enrolled ? " · saved" : ""), p.role)));
    if (people.some(p => p.role === selected)) person.value = selected;
    draw();
}

async function playQuestionAndChime(context, question, signal) {
    let cueAt = context.currentTime;
    if (question) {
        result.textContent = "Asking the question…";
        const response = await fetch("/static/" + question.file, {signal});
        if (!response.ok) throw new Error("Couldn’t play the question. Turn off “Play the question aloud” and ask it yourself.");
        const buffer = await context.decodeAudioData(await response.arrayBuffer());
        signal.throwIfAborted();
        const source = context.createBufferSource();
        source.buffer = buffer;
        source.connect(context.destination);
        source.onended = () => source.disconnect();
        const start = context.currentTime;
        source.start(start);
        cueAt = start + buffer.duration + 0.12;
    }
    const tone = context.createOscillator();
    const gain = context.createGain();
    tone.frequency.value = 660;
    gain.gain.setValueAtTime(0, cueAt);
    gain.gain.linearRampToValueAtTime(0.15, cueAt + 0.012);
    gain.gain.exponentialRampToValueAtTime(0.0001, cueAt + 0.12);
    tone.connect(gain).connect(context.destination);
    let cancel, timeout;
    try {
        await new Promise((resolve, reject) => {
            cancel = () => reject(signal.reason);
            signal.addEventListener("abort", cancel, {once: true});
            signal.throwIfAborted();
            timeout = setTimeout(() => reject(new Error("Audio playback paused. Try again when audio is available.")),
                (cueAt - context.currentTime) * 1000 + 3000);
            tone.onended = resolve;
            tone.start(cueAt);
            tone.stop(cueAt + 0.14);
        });
    } finally {
        clearTimeout(timeout);
        signal.removeEventListener("abort", cancel);
        tone.disconnect();
        gain.disconnect();
    }
}

async function capture(recording) {
    const {signal} = recording.controller;
    const context = new AudioContext({sampleRate: 16000});
    let stream, source, gate, destination, timer;
    const close = () => {
        stream?.getTracks().forEach(t => t.stop());
        gate?.disconnect();
        source?.disconnect();
        destination?.stream.getTracks().forEach(t => t.stop());
        if (context.state !== "closed") context.close().catch(() => {});
    };
    signal.addEventListener("abort", close, {once: true});
    try {
        signal.throwIfAborted();
        result.textContent = "Opening microphone…";
        const permission = navigator.mediaDevices.getUserMedia({audio: {
            channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true,
        }}).then(granted => {
            if (signal.aborted) granted.getTracks().forEach(t => t.stop());
            return granted;
        });
        stream = await Promise.race([permission, new Promise((_, reject) => {
            signal.addEventListener("abort", () => reject(signal.reason), {once: true});
        })]);
        signal.throwIfAborted();
        const [track] = stream.getAudioTracks();
        if (recording.child) track.enabled = false;
        await context.resume();
        await context.audioWorklet.addModule("/static/wake-audio.js");
        signal.throwIfAborted();
        if (context.sampleRate !== 16000) throw new Error("Use a browser that supports 16 kHz microphone audio.");
        gate = new AudioWorkletNode(context, "wake-audio", {channelCount: 1, channelCountMode: "explicit", outputChannelCount: [1]});
        source = context.createMediaStreamSource(stream);
        destination = context.createMediaStreamDestination();
        source.connect(gate).connect(destination);
        const pcm = new Uint8Array(sampleBytes);
        let used = 0;
        if (recording.child) {
            // Reserve the mic before prompting. The input track and recording gate
            // stay off through the final cue, also when the parent asks the question.
            await playQuestionAndChime(context, recording.question, signal);
            signal.throwIfAborted();
            if (track.readyState === "ended") throw new Error("The microphone disconnected.");
            track.enabled = true;
        }
        recording.capturing = true;
        el("progress").hidden = false;
        result.textContent = recording.child ? "Recording the answer…" : "Recording now. Speak in your normal voice.";
        await new Promise((resolve, reject) => {
            timer = setTimeout(() => reject(new Error("No microphone audio arrived. Check the input and try again.")), 10000);
            signal.addEventListener("abort", () => reject(signal.reason), {once: true});
            track.onended = () => reject(new Error("The microphone disconnected."));
            gate.port.onmessage = ({data}) => {
                if (used >= pcm.length || !(data instanceof ArrayBuffer)) return;
                const frame = new Uint8Array(data);
                pcm.set(frame, used);
                used += frame.length;
                el("progress").value = 5 * used / pcm.length;
                if (used === pcm.length) resolve();
            };
            gate.port.postMessage({mode: "arm"});
        });
        return pcm;
    } finally {
        recording.capturing = false;
        el("progress").hidden = true;
        clearTimeout(timer);
        signal.removeEventListener("abort", close);
        close();
    }
}

async function takeMicrophone(recording) {
    const {signal} = recording.controller;
    if (!navigator.locks) return capture(recording);
    const wait = new AbortController();
    const stop = () => wait.abort(signal.reason);
    signal.addEventListener("abort", stop, {once: true});
    const timeout = setTimeout(() => wait.abort(new Error("Another tab is using the microphone. End its call or refresh the assistant tab, then try again.")), 2200);
    try {
        const lockedCapture = navigator.locks.request("hey-yoda-listener", {signal: wait.signal}, () => {
            clearTimeout(timeout);
            return capture(recording);
        });
        if (typeof BroadcastChannel !== "undefined") {
            const channel = new BroadcastChannel("hey-yoda-setup");
            channel.postMessage("recording");
            channel.close();
        }
        return await lockedCapture;
    } finally {
        clearTimeout(timeout);
        signal.removeEventListener("abort", stop);
    }
}

async function record(test) {
    if (job) return;
    const controller = new AbortController();
    const child = person.value === "child";
    const question = child && el("ask-aloud").checked ? (test ? testQuestion : questions[samples.length]) : null;
    const recording = job = {test, controller, child, question};
    el("progress").value = 0;
    draw();
    try {
        const pcm = await takeMicrophone(recording);
        controller.signal.throwIfAborted();
        const upload = {headers: {"Content-Type": "application/octet-stream"}, signal: controller.signal};
        if (test) {
            result.textContent = "Matching on this computer…";
            const {name} = await request("/test", {...upload, body: pcm});
            result.textContent = name ? "Recognized " + name + "." : "Voice unrecognized. Try again with a few more words.";
        } else {
            samples.push(pcm);
            if (samples.length < 3) {
                result.textContent = child ? "Answer captured. Start the next one when your child is ready."
                    : "Sample captured. Record the next sentence when you’re ready.";
            } else {
                recording.saving = true;
                draw();
                result.textContent = "Saving on this computer…";
                try {
                    await request("/" + person.value + "/enroll", {...upload, body: new Blob(samples)});
                } finally {
                    samples.length = 0;
                }
                await refresh();
                result.textContent = child ? "Voiceprint saved. Choose “Test a voice” to try another question."
                    : "Voiceprint saved. Try “Test a voice” with a different sentence.";
            }
        }
    } catch (error) {
        if (controller.signal.aborted) result.textContent = "Recording cancelled.";
        else if (error.name === "NotAllowedError") result.textContent = "Allow microphone access in this browser, then record again.";
        else result.textContent = error.message || "Recording failed. Try again.";
    } finally {
        if (job === recording) { job = null; draw(); }
    }
}

person.addEventListener("change", () => { samples.length = 0; result.textContent = ""; draw(); });
el("ask-aloud").addEventListener("change", draw);
el("record").addEventListener("click", () => record(false));
el("test-voice").addEventListener("click", () => record(true));
el("cancel").addEventListener("click", () => job?.controller.abort());
el("forget").addEventListener("click", async () => {
    if (job || !window.confirm("Erase the saved voiceprint for " + people.find(p => p.role === person.value).name + "?")) return;
    job = {saving: true};
    draw();
    try {
        await request("/" + person.value, {method: "DELETE"});
        samples.length = 0;
        await refresh();
        result.textContent = "Voiceprint erased.";
    } catch (error) { result.textContent = error.message; }
    finally { job = null; draw(); }
});
window.addEventListener("pagehide", () => { job?.controller?.abort(); samples.length = 0; });
window.addEventListener("pageshow", e => { if (e.persisted) refresh().catch(error => { result.textContent = error.message; }); });
refresh().then(() => { result.textContent = ""; }).catch(error => { result.textContent = error.message; });
