import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";

function processor() {
    let Worklet;
    const messages = [];
    const context = {AudioWorkletProcessor: class { port = {postMessage: (message) => messages.push(message)}; },
        registerProcessor: (_, cls) => { Worklet = cls; }};
    vm.runInNewContext(readFileSync(new URL("../voice_assistant/static/wake-audio.js", import.meta.url), "utf8"), context);
    const node = new Worklet();
    const mode = (name, extra = {}) => node.port.onmessage({data: {mode: name, ...extra}});
    const samples = input => {
        const output = new Float32Array(input.length);
        node.process([[input]], [[output]]);
        return output;
    };
    const feed = (value, length = 128) => samples(new Float32Array(length).fill(value));
    return {messages, mode, feed, samples, node};
}

test("standby emits only 20 ms of local PCM at a time and has silent outbound audio", () => {
    const {mode, feed, messages} = processor();
    mode("arm");
    for (let i = 0; i < 10; i++) assert.ok(feed(.5).every(x => x === 0));
    assert.equal(messages.length, 4);
    assert.ok(messages.every(m => m.byteLength === 640 && new Int16Array(m).every(v => v === 16384)));
});

test("replay starts after the match and preserves the first request during connection", () => {
    const {mode, feed, messages} = processor();
    mode("arm");
    feed(.75, 640);
    mode("hold");
    assert.ok(feed(.25, 640).every(x => x === 0));
    mode("play");
    assert.ok(feed(.5, 640).every(x => x === .25));
    assert.ok(feed(0, 640).every(x => x === .5));
    for (let i = 0; i < 50; i++) feed(0);
    assert.ok(feed(.4).every(x => Math.abs(x - .4) < 1e-6));
    mode("off");
    assert.ok(feed(.5).every(x => x === 0));
    assert.equal(messages.length, 2);
});

test("the microphone stays closed on an unsolicited play or an overlong handshake", () => {
    const {mode, feed, messages} = processor();
    mode("arm"); mode("play");
    assert.ok(feed(.9, 320).every(x => x === 0));
    mode("hold");
    for (let i = 0; i < 760; i++) feed(.3,320);
    assert.ok(messages.includes("overflow"));
    mode("play");
    assert.ok(feed(.5).every(x => x === 0));
});

test("speaker clips follow the outbound request and turn changes only after wake", () => {
    const {mode, feed, messages} = processor();
    mode("arm");
    feed(.6, 320);
    mode("hold");
    feed(.2, 1600);
    assert.equal(messages.length, 1);
    mode("play", {speakers: true});
    feed(.2, 16000);
    feed(0, 12000);
    feed(.4, 100000);
    feed(0, 12000);
    const clips = messages.filter(m => m.kind === "speaker-clip");
    assert.deepEqual(clips.map(m => [m.turn, m.final]), [[1, true], [2, false], [2, true]]);
    assert.ok(new Int16Array(clips[0].pcm).every(x => x === Math.round(.2 * 32767)));
    assert.equal(clips[1].pcm.byteLength, 1.6 * 16000 * 2);
    assert.equal(clips[2].pcm.byteLength, 5 * 16000 * 2);
    assert.deepEqual(messages.filter(m => m.kind === "speaker-end").map(m => m.turn), [1, 2]);
    mode("off");
    feed(.7, 16000);
    assert.equal(messages.at(-1).kind, "speaker-end");
});

test("the louder wake tone alone produces no speaker turn or match", () => {
    const {messages, mode, feed, samples} = processor();
    mode("arm"); mode("hold");
    samples(Float32Array.from({length: 1440}, (_, i) => .6 * Math.sin(2 * Math.PI * 660 * i / 16000)));
    mode("play", {speakers: true}); feed(0, 32000);
    assert.deepEqual(messages, []);
});

test("calls with voice identification off send speech without producing speaker clips", () => {
    const {messages, mode, feed, node} = processor();
    mode("arm"); mode("hold");
    mode("play", {speakers: false});
    assert.ok(feed(.2, 32000).every(x => Math.abs(x - .2) < 1e-6));
    feed(0, 10000);
    assert.equal(node.sampler, null);
    assert.deepEqual(messages, []);
});

test("backlogged requests preserve their real speaker boundaries and quiet first sounds", () => {
    const {messages, mode, feed} = processor();
    mode("arm"); mode("hold");
    feed(.18, 12800); feed(0, 12800); feed(.003, 960); feed(.22, 12800); feed(0, 12800);
    mode("play", {speakers: true});
    for (let i = 0; i < 400; i++) feed(0);
    const clips = messages.filter(m => m.kind === "speaker-clip");
    assert.deepEqual(clips.map(m => m.turn), [1, 2]);
    const second = new Int16Array(clips[1].pcm);
    assert.ok(second.includes(Math.round(.003 * 32767)));
    assert.ok(second.includes(Math.round(.22 * 32767)));
    assert.ok(!second.includes(Math.round(.18 * 32767)));
});
