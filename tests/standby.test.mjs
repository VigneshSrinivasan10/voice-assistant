import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";

const script = readFileSync(new URL("../voice_assistant/static/assistant.js", import.meta.url), "utf8");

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
    const gate = [];
    const outgoing = {enabled: true};
    const session = {
        phase: "active", idleTimeoutMs: 10000, groups: [], seen: new Set(), batches: new Map(),
        events: {readyState: "open", send: msg => events.push(JSON.parse(msg).type)},
        gate: {port: {postMessage: msg => gate.push(msg.mode)}},
        output: {stream: {getAudioTracks: () => [outgoing]}},
    };
    const app = vm.createContext({document, window: {addEventListener() {}}, location: {search: ""},
        URLSearchParams, setTimeout, clearTimeout, fetch: () => new Promise(() => {}), session});
    vm.runInContext(script, app);
    vm.runInContext("current = session; resetIdle(session);", app);
    const caption = (delta, start, end, role = "input", id) => {
        app.message = {data: JSON.stringify({type: `session.${role}_transcript.delta`,
            delta, start_ms: start, end_ms: end, event_id: id})};
        vm.runInContext("handleEvent(session, message);", app);
    };
    const verifyClosed = () => {
        assert.deepEqual(events, ["session.close"]);
        assert.deepEqual(gate, ["off"]);
        assert.equal(outgoing.enabled, false);
        assert.equal(document.getElementById("speaker").muted, true);
        assert.equal(session.returnToStandby, true);
    };
    return {caption, events, speaker: document.getElementById("speaker"), tick: ms => t.mock.timers.tick(ms), verifyClosed};
}

test("ten seconds of inactivity closes cloud audio and requests local standby", t => {
    const c = call(t);
    c.tick(6000);
    assert.deepEqual(c.events, []);
    c.caption("I am still here.", 6000, 6200, "output");
    c.tick(9999);
    assert.deepEqual(c.events, []);
    c.tick(1);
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
    c.caption(" four, five", 1600, 1950, "output");
    c.tick(501);
    c.verifyClosed();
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
