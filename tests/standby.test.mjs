import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";

const script = readFileSync(new URL("../voice_assistant/static/assistant.js", import.meta.url), "utf8");

const settle = () => new Promise(resolve => setImmediate(resolve));

async function openWithPendingPermission(preferences) {
    const elements = new Map();
    const document = {
        getElementById(id) {
            if (!elements.has(id)) elements.set(id, Object.assign(new EventTarget(), {
                dataset: {}, firstChild: {}, classList: {toggle() {}}, pause() {},
            }));
            return elements.get(id);
        },
        querySelector: () => ({dataset: {}}),
    };
    const window = Object.assign(new EventTarget(), {
        AudioWorkletNode: class {}, RTCPeerConnection: class {},
        localStorage: {
            getItem: key => preferences.get(key), setItem: (key, value) => preferences.set(key, value),
            removeItem: key => preferences.delete(key),
        },
    });
    const requests = [];
    const microphone = [];
    const navigator = {mediaDevices: {getUserMedia: () => new Promise(resolve => microphone.push(resolve))}};
    const fetch = async path => {
        requests.push(path);
        return {ok: true, json: async () => ({configured: true, spotify: "unlinked"})};
    };
    vm.runInNewContext(script, {document, window, navigator, location: {search: ""}, fetch, URLSearchParams,
        AbortController, clearTimeout, setTimeout});
    await settle();
    return {mic: elements.get("mic-power"), state: elements.get("state"), profiles: elements.get("speaker-profiles"),
        microphone, requests};
}

test("opening requests local microphone permission automatically and honours a manual off across reloads", async () => {
    const preferences = new Map();
    const first = await openWithPendingPermission(preferences);
    assert.equal(first.microphone.length, 1);
    assert.equal(first.profiles.hidden, true);
    assert.equal(first.state.textContent, "Opening microphone");
    first.mic.dispatchEvent(new Event("click"));
    let stopped = false;
    first.microphone[0]({getTracks: () => [{stop() { stopped = true; }}]});
    await settle();
    assert.equal(stopped, true);
    assert.deepEqual(first.requests, ["/status"]);

    const reopened = await openWithPendingPermission(preferences);
    assert.equal(reopened.state.textContent, "Microphone off");
    assert.equal(reopened.microphone.length, 0);
    reopened.mic.dispatchEvent(new Event("click"));
    assert.equal(reopened.microphone.length, 1);
    assert.deepEqual(reopened.requests, ["/status"]);
});

function call(t) {
    t.mock.timers.enable({apis: ["setTimeout"]});
    const element = () => ({dataset: {}, textContent: "", muted: false, addEventListener() {}, append() {}, insertBefore() {}});
    const elements = new Map();
    const document = {
        getElementById(id) {
            if (!elements.has(id)) elements.set(id, element());
            return elements.get(id);
        },
        querySelector: element,
        createElement: element,
    };
    const events = [];
    const messages = [];
    const tones = [];
    const envelopes = [];
    const gate = [];
    const outgoing = {enabled: true};
    const session = {
        phase: "active", idleTimeoutMs: 30_000, groups: [], seen: new Set(), batches: new Map(), work: Promise.resolve(),
        events: {readyState: "open", send: msg => {
            const message = JSON.parse(msg);
            messages.push(message);
            events.push(message.type);
        }},
        gate: {port: {postMessage: msg => gate.push(msg.mode)}},
        output: {stream: {getAudioTracks: () => [outgoing]}},
        context: {
            state: "running", currentTime: 0,
            createOscillator() {
                const notes = [];
                return {frequency: {setValueAtTime: v => notes.push(v), exponentialRampToValueAtTime: v => notes.push(v)},
                    connect: node => node, start: () => tones.push({notes, micSending: outgoing.enabled}), stop() {}};
            },
            createGain: () => {
                const levels = [];
                envelopes.push(levels);
                return {gain: {setValueAtTime: v => levels.push(v), linearRampToValueAtTime: v => levels.push(v),
                    exponentialRampToValueAtTime: v => levels.push(v)}, connect() {}};
            },
        },
    };
    let now = 0;
    const app = vm.createContext({document, window: {addEventListener() {}}, location: {search: ""}, performance: {now: () => now},
        URLSearchParams, setTimeout, clearTimeout, fetch: () => new Promise(() => {}), session});
    vm.runInContext(script, app);
    vm.runInContext("current = session; resetIdle(session);", app);
    const receive = event => {
        app.message = {data: JSON.stringify(event)};
        vm.runInContext("handleEvent(session, message);", app);
    };
    const caption = (delta, start, end, role = "input", id) => receive({
        type: `session.${role}_transcript.delta`, delta, start_ms: start, end_ms: end, event_id: id,
    });
    const verifyClosed = () => {
        assert.deepEqual(events, ["session.close"]);
        assert.deepEqual(gate, ["off"]);
        assert.equal(outgoing.enabled, false);
        assert.equal(document.getElementById("speaker").muted, true);
        assert.equal(session.returnToStandby, true);
    };
    return {app, session, caption, events, messages, receive, tones, envelopes, speaker: document.getElementById("speaker"),
        tick: ms => { now += ms; t.mock.timers.tick(ms); }, verifyClosed};
}

test("wake and standby tones use the louder envelope and keep distinct notes", t => {
    const c = call(t);
    vm.runInContext('chime(session.context); chime(session.context, "standby");', c.app);
    assert.deepEqual(c.envelopes, [[0, 0.6, 0.0004], [0, 0.6, 0.48, 0.0004]]);
    assert.deepEqual(c.tones.map(tone => tone.notes), [[660], [540, 340]]);
});

test("an early speaker miss waits for more speech and ambient audio never labels a speaker unknown", async t => {
    const c = call(t);
    Object.assign(c.session, {speakerMatching: true, key: "local-session", abort: new AbortController()});
    let reply = {role: null, name: null, reason: "no_match"};
    c.app.fetch = async () => ({ok: true, json: async () => reply});
    const sample = (kind, turn, final) => {
        c.app.sample = {kind: "speaker-" + kind, turn, pcm: new ArrayBuffer(640), final};
        return vm.runInContext("speakerEvent(session, sample)", c.app);
    };
    const label = c.app.document.getElementById("current-speaker");
    await sample("start", 1); await sample("clip", 1, true);
    assert.equal(label.hidden, true);
    await sample("start", 2); c.caption("What is my name?", 0, 640); await sample("clip", 2, false);
    assert.equal(label.hidden, true);
    reply = {role: "owner", name: "Example Owner"};
    await sample("clip", 2, true);
    assert.equal(label.textContent, "Speaking · Example Owner");
    assert.equal(label.hidden, false);
    reply = {role: null, name: null, reason: "too_short"};
    await sample("start", 3); await sample("clip", 3, true);
    assert.equal(label.hidden, true);
    c.caption("Me?", 2400, 2650);
    assert.equal(label.textContent, "Say a few more words for voice recognition");
});

test("delegation cancels the automatic acknowledgement exactly once without sending speech", t => {
    const c = call(t);
    const delegation = {type: "session.delegation.created", delegation: {target: "responses", id: "test-clock"}};
    c.receive(delegation);
    c.receive(delegation);
    assert.deepEqual(c.messages, [{type: "session.thinking.append", event_id: "quiet-test-clock",
        delegation_id: null, content: ""}]);
});

test("a profile lookup withholds speculative speech until its final backend response", t => {
    const c = call(t);
    c.caption("What is my name?", 0, 700);
    assert.equal(c.speaker.muted, true);
    c.receive({type: "session.delegation.created", delegation: {id: "profile"}});
    const backend = (type, id, item) => c.receive({type: "response.event", delegation_id: "profile",
        event: {type, response: {id}, item}});
    backend("response.created", "first");
    backend("response.output_item.done", "first", {type: "function_call", name: "personal_profile", call_id: "read"});
    backend("response.completed", "first");
    assert.equal(c.speaker.muted, true);
    backend("response.created", "second");
    backend("response.completed", "second");
    assert.equal(c.speaker.muted, false);
});

test("a delayed match stays with its own lookup when a second person starts talking", async t => {
    const c = call(t);
    Object.assign(c.session, {speakerMatching: true, key: "local-session", abort: new AbortController(), delegationTurns: new Map()});
    const requests = [];
    let finishFirstMatch;
    c.app.fetch = async (path, opts) => {
        if (path.endsWith("/match/1")) await new Promise(resolve => { finishFirstMatch = resolve; });
        if (path.startsWith("/api/speakers/")) {
            const role = path.endsWith("/1") ? "owner" : "partner";
            return {ok: true, json: async () => ({role, name: "Private " + role})};
        }
        requests.push(JSON.parse(opts.body));
        return {ok: true, json: async () => ({output: "completed"})};
    };
    const audio = (kind, turn) => {
        c.app.sample = {kind: "speaker-" + kind, turn, pcm: new ArrayBuffer(640)};
        return vm.runInContext("speakerEvent(session, sample)", c.app);
    };
    const lookup = id => {
        c.receive({type: "session.delegation.created", delegation: {id}});
        const backend = (type, item) => c.receive({type: "response.event", delegation_id: id,
            event: {type, response: {id}, item}});
        backend("response.created");
        backend("response.output_item.done", {type: "function_call", name: "personal_profile", call_id: id, arguments: "{}"});
        backend("response.completed");
    };
    await audio("start", 1);
    c.tick(700);
    const pending = audio("clip", 1);
    await audio("end", 1);
    lookup("first");
    await audio("start", 2);
    c.tick(650);
    await audio("clip", 2);
    await audio("end", 2);
    lookup("second");
    finishFirstMatch();
    await pending;
    await c.session.work;
    assert.deepEqual(requests.map(r => [r.call_id, r.speaker_turn]), [["first", 1], ["second", 2]]);
    assert.equal(c.app.document.getElementById("current-speaker").textContent, "Speaking · Private partner");
    const hints = c.messages.filter(m => m.event_id?.startsWith("speaker-"));
    assert.equal(hints.length, 1);
    assert.match(hints[0].content, /speaker B/);
    assert.doesNotMatch(hints[0].content, /Private|partner/);
    lookup("without-new-speech");
    await c.session.work;
    assert.equal(requests.at(-1).speaker_turn, undefined);
});

test("thirty seconds of inactivity closes cloud audio and requests local standby", t => {
    const c = call(t);
    c.tick(20_000);
    assert.deepEqual(c.events, []);
    c.caption("I am still here.", 20_000, 20_200, "output");
    c.tick(29_999);
    assert.deepEqual(c.events, []);
    c.tick(1);
    c.verifyClosed();
    assert.deepEqual(c.tones, []);
});

test("a Spotify reconnect can finish before the thirty-second idle countdown begins", async t => {
    const c = call(t);
    c.session.abort = new AbortController();
    let connected;
    c.app.fetch = () => new Promise(resolve => { connected = resolve; });
    c.app.tool = {name: "spotify_playback", arguments: '{"action":"resume","device_name":null}', call_id: "music"};
    const pending = vm.runInContext("submitToolBatch(session, [tool])", c.app);
    c.tick(32_000);
    assert.equal(c.session.phase, "active");
    connected({ok: true, json: async () => ({output: "Playing Spotify on Drummerbot."})});
    await pending;
    assert.ok(c.messages.some(m => m.item?.call_id === "music"));
    c.tick(29_999);
    assert.equal(c.session.phase, "active");
    c.tick(1);
    assert.equal(c.session.phase, "ending");
});

test("stop listening still closes the microphone during Spotify setup", t => {
    const c = call(t);
    c.session.abort = new AbortController();
    vm.runInContext('submitToolBatch(session, [{name: "spotify_playback", arguments: "{}", call_id: "music"}])', c.app);
    c.caption("Stop listening.", 100, 900);
    c.tick(501);
    c.verifyClosed();
});

test("a standalone fragmented command closes early, including mid-reply", t => {
    const c = call(t);
    c.caption("Go ", 100, 150);
    c.caption("Let me continue", 151, 300, "output");
    c.caption("back to stand", 160, 450);
    c.caption("by.", 455, 555, "input", "last");
    c.caption("by.", 455, 555, "input", "last");
    c.tick(501);
    c.verifyClosed();
    c.caption("Go back to standby", 600, 700);
    c.tick(510);
    c.verifyClosed();
});

test("a quick follow-up can close the session after another user turn in the same row", t => {
    const c = call(t);
    c.caption("What time is it?", 0, 800);
    c.caption("It's noon.", 900, 1100, "output");
    c.caption("Yoda, go to sleep.", 1500, 2400);
    c.tick(501);
    c.verifyClosed();
});

test("stop listening silences an ongoing answer as soon as the user command is recognized", t => {
    const c = call(t);
    c.caption("Count to a hundred.", 50, 650);
    c.caption("One, two, three", 680, 1900, "output");
    c.caption(" Stop", 800, 1000);
    assert.equal(c.speaker.muted, false);
    c.caption(" listening.", 1000, 1400);
    assert.equal(c.speaker.muted, true);
    assert.deepEqual(c.tones, []);
    c.caption(" four, five", 1600, 1950, "output");
    c.tick(501);
    c.verifyClosed();
    assert.deepEqual(c.tones, [{notes: [540, 340], micSending: false}]);
});

test("a qualifier restores the speaker and keeps the cloud call open", t => {
    const c = call(t);
    c.caption("Stop listening", 0, 490);
    assert.equal(c.speaker.muted, true);
    c.tick(120);
    c.caption(" to that song.", 500, 800);
    assert.equal(c.speaker.muted, false);
    c.tick(550);
    assert.deepEqual(c.events, []);
    assert.deepEqual(c.tones, []);
});

test("a name that sounds like a standby command stays in the conversation", t => {
    const c = call(t);
    c.caption("Scott ", 0, 230);
    c.caption("blessing.", 230, 710);
    c.tick(1000);
    assert.equal(c.session.phase, "active");
    assert.equal(c.speaker.muted, false);
    assert.deepEqual(c.tones, []);
    c.caption("Stop listening.", 2700, 3300);
    c.tick(501);
    c.verifyClosed();
});

test("quotes, negation, music, assistant speech and a qualified partial stay in conversation", t => {
    const c = call(t);
    for (const args of [
        ["Go back to standby", 0, 650, "output"],
        ["Don't go back to standby.", 500, 1300],
        ["What happens if I say Yoda, go to sleep?", 4000, 5500],
        ["Play Go to Sleep on Spotify.", 8000, 9000],
        ["Stop listening.", 9200, 9700, "output"],
        ["Don't stop listening.", 9800, 10000],
        ["What does stop listening mean?", 10200, 11100],
    ]) {
        c.caption(...args);
        c.tick(510);
        assert.deepEqual(c.events, []);
    }
    c.caption("Go back to standby", 12000, 13100);
    c.tick(200);
    c.caption(" mode on the TV.", 13110, 13800);
    c.tick(700);
    assert.deepEqual(c.events, []);
});
