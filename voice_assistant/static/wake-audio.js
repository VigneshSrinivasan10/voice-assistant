// One audio clock for local detection and the cloud microphone. Only a confirmed
// wake starts the outgoing buffer. Standby output is always silent.
const RATE = 16000;
const FRAME = 320;

// Run only on the outbound audio after wake. Each pause opens a fresh opportunity
// to identify the speaker, including when two people share a single live call.
class SpeakerSampler {
    constructor(port) {
        this.port = port;
        this.turn = 0;
        this.frame = new Int16Array(FRAME);
        this.clip = new Int16Array(3 * RATE);
        this.reset();
    }

    reset() {
        this.count = this.energy = this.used = this.quiet = this.onset = 0;
        this.talking = this.sent = false;
    }

    accept(samples) {
        for (const value of samples) {
            this.frame[this.count++] = Math.round(Math.max(-1, Math.min(1, value)) * 32767);
            this.energy += value * value;
            if (this.count !== FRAME) continue;
            const loud = this.energy > FRAME * 0.006 ** 2;
            this.count = this.energy = 0;
            if (!this.talking) {
                this.onset = loud ? this.onset + 1 : 0;
                if (this.onset < 2) continue;
                this.talking = true;
                this.port.postMessage({kind: "speaker-start", turn: ++this.turn});
            }
            this.quiet = loud ? 0 : this.quiet + 1;
            if (!this.sent) {
                this.clip.set(this.frame, this.used);
                this.used += FRAME;
                if (this.used === this.clip.length || this.quiet === 20) {
                    const pcm = this.clip.slice(0, this.used - this.quiet * FRAME).buffer;
                    this.port.postMessage({kind: "speaker-clip", turn: this.turn, pcm}, [pcm]);
                    this.sent = true;
                }
            }
            if (this.quiet === 20) {
                this.port.postMessage({kind: "speaker-end", turn: this.turn});
                this.reset();
            }
        }
    }
}

class WakeAudio extends AudioWorkletProcessor {
    constructor() {
        super();
        this.mode = "off";
        this.port.onmessage = ({data}) => {
            if (data.mode === "arm") {
                this.sampler = null;
                this.mode = "armed";
                this.frame = new Int16Array(FRAME);
                this.count = 0;
            } else if (data.mode === "hold" && this.mode === "armed") {
                this.buffer = new Float32Array(15 * RATE);
                this.written = 0;
                this.read = 0;
                this.frame = null;
                this.mode = "hold";
            } else if (data.mode === "play" && this.mode === "hold") {
                this.mode = "replay";
                this.quiet = 0;
                if (data.speakers) this.sampler = new SpeakerSampler(this.port);
            } else if (data.mode === "reset-speaker") {
                this.sampler?.reset();
            } else if (data.mode === "off") {
                this.sampler = null;
                this.mode = "off";
                this.buffer = null;
                this.frame = null;
            }
        };
    }

    process(inputs, outputs) {
        const input = inputs[0]?.[0];
        const out = outputs[0]?.[0];
        if (!input || !out || this.mode === "off") return true;
        if (this.mode === "live") {
            out.set(input);
            this.sampler?.accept(out);
            return true;
        }
        for (const value of input) {
            if (this.mode === "armed") {
                this.frame[this.count++] = Math.round(Math.max(-1, Math.min(1, value)) * 32767);
                if (this.count === FRAME) {
                    this.port.postMessage(this.frame.buffer, [this.frame.buffer]);
                    this.frame = new Int16Array(FRAME);
                    this.count = 0;
                }
            } else {
                this.buffer[this.written++ % this.buffer.length] = value;
            }
        }
        if (this.mode === "armed") return true;
        if (this.written - this.read > this.buffer.length) {
            this.mode = "off";
            this.buffer = null;
            this.port.postMessage("overflow");
            return true;
        }
        if (this.mode === "replay") {
            // Preserve speech at its original pitch. Drain any connection backlog
            // during quiet gaps, keeping 200 ms of each pause for turn detection.
            for (let n = 0; n < out.length; n++) {
                const value = this.buffer[this.read++ % this.buffer.length];
                if (Math.abs(value) > 0.012) this.quiet = 0;
                else if (++this.quiet > RATE / 5) {
                    const limit = this.written - (out.length - n - 1);
                    while (this.read < limit && Math.abs(this.buffer[this.read % this.buffer.length]) <= 0.012) {
                        this.read++;
                    }
                }
                out[n] = value;
            }
            this.sampler?.accept(out);
            if (this.read === this.written) {
                this.mode = "live";
                this.buffer = null;
            }
        }
        return true;
    }
}
registerProcessor("wake-audio", WakeAudio);
