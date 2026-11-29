import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";

const script = readFileSync(new URL("../voice_assistant/static/speakers.js", import.meta.url), "utf8");
const settle = () => new Promise(resolve => setImmediate(resolve));

function setup(aloud) {
    const elements = new Map();
    const el = id => {
        if (!elements.has(id)) elements.set(id, new EventTarget());
        return elements.get(id);
    };
    el("person").value = "child";
    el("ask-aloud").checked = aloud;
    const starts = [], modes = [];
    const track = {enabled: true, stop() { this.readyState = "ended"; }};
    const stream = {getTracks: () => [track], getAudioTracks: () => [track]};
    const node = () => ({connect: dest => dest, disconnect() {}});
    let tone, port;
    class AudioContext {
        currentTime = 1;
        sampleRate = 16000;
        audioWorklet = {async addModule() {}};
        async resume() {}
        async close() { this.state = "closed"; }
        async decodeAudioData() { return {duration: 2}; }
        createMediaStreamSource() { return node(); }
        createMediaStreamDestination() { return {stream: {getTracks: () => []}}; }
        createBufferSource() { return {...node(), start: at => starts.push(["question", at])}; }
        createOscillator() {
            return tone = {...node(), frequency: {}, start: at => starts.push(["beep", at]), stop() {}};
        }
        createGain() {
            return {...node(), gain: {setValueAtTime() {}, linearRampToValueAtTime() {}, exponentialRampToValueAtTime() {}}};
        }
    }
    const app = vm.createContext({document: {getElementById: el}, window: new EventTarget(), AudioContext,
        AudioWorkletNode: class { port = port = {postMessage: m => modes.push(m.mode)}; disconnect() {} connect() {} },
        navigator: {mediaDevices: {getUserMedia: async () => stream}, locks: {request: (_, opts, fn) => Promise.resolve().then(fn)}},
        fetch: path => path === "/api/speakers" ? new Promise(() => {}) : Promise.resolve({ok: true, arrayBuffer: async () => new ArrayBuffer(0)}),
        ArrayBuffer, AbortController, setTimeout, clearTimeout});
    vm.runInContext(script, app);
    return {app, el, track, starts, modes, endBeep: () => tone.onended(),
        sendAudio: () => { for (let i = 0; i < 250; i++) port.onmessage({data: new ArrayBuffer(640)}); }};
}

test("child enrollment waits for the question and beep before arming the microphone", async () => {
    const s = setup(true);
    const recording = vm.runInContext("record(false)", s.app);
    await settle();
    assert.deepEqual(s.starts.map(([sound]) => sound), ["question", "beep"]);
    assert.ok(s.starts[1][1] >= s.starts[0][1] + 2);
    assert.equal(s.track.enabled, false);
    assert.deepEqual(s.modes, []);
    s.endBeep();
    await settle();
    assert.deepEqual(s.modes, ["arm"]);
    assert.equal(s.track.enabled, true);
    s.sendAudio();
    await recording;
    assert.equal(s.track.readyState, "ended");
    assert.equal(vm.runInContext("samples[0].byteLength", s.app), 160000);
});

test("parents can ask their own question and cancel at the beep without recording a sample", async () => {
    const s = setup(false);
    const recording = vm.runInContext("record(false)", s.app);
    await settle();
    assert.deepEqual(s.starts.map(([sound]) => sound), ["beep"]);
    assert.equal(s.track.enabled, false);
    s.el("cancel").dispatchEvent(new Event("click"));
    await recording;
    assert.deepEqual(s.modes, []);
    assert.equal(vm.runInContext("samples.length", s.app), 0);
    assert.equal(s.track.readyState, "ended");
});
