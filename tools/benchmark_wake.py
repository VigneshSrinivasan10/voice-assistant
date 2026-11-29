"""Measure local keyword spotting in milliseconds. No OpenAI session is created."""

import argparse
import asyncio
import json
import time
import wave
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np
from websockets.asyncio.client import connect

from voice_assistant.wake import FRAME_SAMPLES, SAMPLE_RATE, WakeDetector

SAMPLES = Path(__file__).resolve().parents[1] / "tests" / "wake_samples"


def clips(paths):
    random = np.random.default_rng(42)
    for path in paths:
        with wave.open(str(path)) as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, SAMPLE_RATE):
                raise ValueError(f"{path} must be mono 16 kHz signed 16-bit PCM")
            speech = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        leading = int(random.uniform(.55, .95) * SAMPLE_RATE)
        voiced = np.flatnonzero(np.abs(speech.astype(np.int32)) > 393)
        if not len(voiced):
            raise ValueError(f"{path} contains no speech above the measurement threshold")
        end = (leading + int(voiced[-1]) + 1) / SAMPLE_RATE
        signal = np.pad(speech, (leading, SAMPLE_RATE))
        # The fixture label uses clean speech. Mix quiet background into the replay.
        signal = np.clip(signal * .6 + random.normal(0, 28, len(signal)), -32768, 32767).astype("<i2")
        chunks = [signal[i:i + FRAME_SAMPLES].tobytes() for i in range(0, len(signal) - FRAME_SAMPLES + 1, FRAME_SAMPLES)]
        yield path, end, chunks


def summarize(label, values):
    if values:
        median, p95 = np.percentile(values, [50, 95])
        print(f"{label} ({len(values)} measurements): median {median:.2f} ms, p95 {p95:.2f} ms, max {max(values):.2f} ms")


async def paced(url, frames):
    target = urlsplit(url)
    if target.scheme != "ws" or target.hostname not in {"127.0.0.1", "localhost"}:
        raise ValueError("The benchmark requires the local assistant's ws:// loopback address.")
    async with connect(url, origin=f"http://{target.netloc}", compression=None, proxy=None) as socket:
        if json.loads(await socket.recv())["type"] != "ready":
            raise RuntimeError("Local detector did not become ready")
        async def receive_wake():
            event = json.loads(await socket.recv())
            if event["type"] != "wake":
                raise RuntimeError("Unexpected event from the local detector")
            return time.perf_counter()
        received = asyncio.create_task(receive_wake())
        start = time.perf_counter()
        try:
            for i, frame in enumerate(frames, 1):
                target_time = start + i * FRAME_SAMPLES / SAMPLE_RATE
                await asyncio.sleep(max(0, target_time - time.perf_counter()))
                if received.done():
                    break
                await socket.send(frame)
            if not received.done():
                await asyncio.wait({received}, timeout=.15)
            return received.result() - start if received.done() else None
        finally:
            received.cancel()
            await asyncio.gather(received, return_exceptions=True)


async def main(args):
    paths = args.wav or sorted(SAMPLES.glob("wake-*.wav"))
    negs = sorted(SAMPLES.glob("*.wav")) if not args.wav else []
    negs = [path for path in negs if path not in paths]
    duration = processing_ms = 0.0
    inference_ms, model_latency, transport_latency, missed, false_wakes = [], [], [], [], []
    paced_count = 0
    for path, end, frames in clips(paths + negs):
        detector = WakeDetector()
        hit = None
        for i, frame in enumerate(frames, 1):
            t = time.perf_counter_ns()
            tick = detector.accept(frame)
            dt = (time.perf_counter_ns() - t) / 1e6
            processing_ms += dt
            duration += FRAME_SAMPLES / SAMPLE_RATE
            if i % 2 == 0:
                inference_ms.append(dt)
            if tick and hit is None:
                hit = 1000 * (i * FRAME_SAMPLES / SAMPLE_RATE - end) + dt
        if hit is None and path in paths:
            missed.append(path.name)
        elif hit is not None:
            if path in paths:
                model_latency.append(hit)
            else:
                false_wakes.append(path.name)
        if args.ws and path in paths:
            detection = await paced(args.ws, frames)
            paced_count += 1
            if detection is not None:
                transport_latency.append(1000 * (detection - end))
    print(f"Detected {len(model_latency)}/{len(paths)} wake clips. False wakes {len(false_wakes)}/{len(negs)} control clips.")
    if missed or false_wakes:
        print(f"Missed {missed}; triggered on {false_wakes}")
    summarize("40 ms processing tick", inference_ms)
    print(f"Detector processing time per audio second: {processing_ms / duration:.2f} ms")
    summarize("Phrase end to local decision", model_latency)
    if args.ws:
        print(f"Loopback detections {len(transport_latency)}/{paced_count}")
        summarize("Paced phrase end to local WebSocket event", transport_latency)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", nargs="*", type=Path, help="Optional isolated wake phrases in 16 kHz mono PCM WAV files")
    parser.add_argument("--ws", help="Also time the running local assistant, e.g. ws://127.0.0.1:8888/api/wake")
    asyncio.run(main(parser.parse_args()))
