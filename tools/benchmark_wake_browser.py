"""Measure synthetic microphone to wake-event delay in Chromium without an API call."""

import argparse
import asyncio
import base64
from urllib.parse import urlsplit

from playwright.async_api import async_playwright

from benchmark_wake import SAMPLES, summarize

# Inject an audio track before the app boots. All code under test, including the
# worklet, WebSocket and local model, is the ordinary application.
VIRTUAL_MIC = """
window.bench = {};
const OriginalSocket = window.WebSocket;
window.WebSocket = class extends OriginalSocket {
    constructor(...args) {
        super(...args);
        this.addEventListener("message", ({data}) => {
            if (JSON.parse(data).type === "wake") bench.detected = performance.now();
        });
    }
};
navigator.mediaDevices.getUserMedia = async () => {
    const ctx = bench.context = new AudioContext();
    await ctx.resume();
    const mic = bench.mic = ctx.createMediaStreamDestination();
    const buffer = ctx.createBuffer(1, ctx.sampleRate, ctx.sampleRate);
    const samples = buffer.getChannelData(0);
    for (let i = 0; i < samples.length; i++) samples[i] = .001 * (Math.random() * 2 - 1);
    const room = ctx.createBufferSource();
    room.buffer = buffer;
    room.loop = true;
    room.connect(mic);
    room.start();
    return mic.stream;
};
bench.play = async encoded => {
    const ctx = bench.context;
    const bytes = Uint8Array.from(atob(encoded), char => char.charCodeAt(0));
    const buffer = await ctx.decodeAudioData(bytes.buffer);
    const data = buffer.getChannelData(0);
    let last = data.length - 1;
    while (last > 0 && Math.abs(data[last]) < .012) last--;
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(bench.mic);
    const start = ctx.currentTime + .12;
    const clock = ctx.getOutputTimestamp();
    bench.end = clock.performanceTime + 1000 * (start + (last + 1) / buffer.sampleRate - clock.contextTime);
    bench.detected = null;
    source.start(start);
};
"""


async def measure(url, limit):
    target = urlsplit(url)
    if target.scheme != "http" or target.hostname not in {"localhost", "127.0.0.1"}:
        raise ValueError("Use the assistant's HTTP loopback address.")
    paths = sorted(SAMPLES.glob("wake-*.wav"))[:limit]
    results = []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
        try:
            page = await browser.new_page()
            await page.add_init_script(VIRTUAL_MIC)
            await page.route("**/api/session", lambda route: route.fulfill(
                status=503, content_type="application/json", body='{"detail":"Local benchmark complete."}',
            ))
            await page.goto(url)
            for path in paths:
                await page.locator("#start").click()
                await page.get_by_role("heading", name="Listening for “Hey Yoda”").wait_for(timeout=10000)
                await page.wait_for_timeout(600)
                await page.evaluate("data => bench.play(data)", base64.b64encode(path.read_bytes()).decode())
                await page.wait_for_timeout(2600)
                delay = await page.evaluate("bench.detected === null ? null : bench.detected - bench.end")
                if delay is None:
                    print(f"Missed {path.name}")
                    await page.locator("#start").click()
                else:
                    results.append(delay)
                    await page.get_by_role("heading", name="Couldn’t connect").wait_for(timeout=10000)
                await page.evaluate("bench.context.close()")
        finally:
            await browser.close()
    print(f"Detected {len(results)}/{len(paths)} synthetic microphone clips.")
    summarize("Browser phrase end to local wake event", results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Running local assistant, e.g. http://127.0.0.1:8888")
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    asyncio.run(measure(args.url, args.limit))
