"""Exercise the real offline model and the same loopback gate the browser uses."""

import wave
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from voice_assistant.main import app
from voice_assistant.wake import FRAME_BYTES, WakeDetector

ORIGIN = "http://127.0.0.1:7860"
WS = "ws://127.0.0.1:7860/api/wake"
SAMPLES = Path(__file__).with_name("wake_samples")


def frames(name):
    with wave.open(str(SAMPLES / (name + ".wav"))) as clip:
        assert (clip.getnchannels(), clip.getsampwidth(), clip.getframerate()) == (1, 2, 16000)
        data = bytes(16000) + clip.readframes(clip.getnframes()) + bytes(32000)
    for i in range(0, len(data) - FRAME_BYTES + 1, FRAME_BYTES):
        yield data[i:i + FRAME_BYTES]


@pytest.mark.parametrize("name", ["hey-yoga", "hey-yoga-1", "hey-yoga-738", "hey-soda", "yoda", "hello-yoda", "question"])
def test_near_misses_stay_local(name):
    detector = WakeDetector()
    assert not any(detector.accept(pcm) for pcm in frames(name))


def test_websocket_requires_same_origin_and_pcm():
    with TestClient(app, base_url=ORIGIN) as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(WS, headers={"origin": "https://other.example"}):
                pass
        with client.websocket_connect(WS, headers={"origin": ORIGIN}) as socket:
            assert socket.receive_json() == {"type": "ready"}
            socket.send_text("Hey Yoda")
            with pytest.raises(WebSocketDisconnect) as failure:
                socket.receive_json()
            assert failure.value.code == 1003
        assert not app.state.wake_grants.pending


def test_spoken_wake_unlocks_only_one_call(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    requests = []
    def provider(request):
        requests.append(request.url.path)
        return httpx.Response(201, json={"transport": {"sdp": "v=0\r\n"}})
    with TestClient(app, base_url=ORIGIN) as client:
        app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(provider))
        offer = {"Origin": ORIGIN, "Content-Type": "application/sdp"}
        body = "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
        with client.websocket_connect(WS, headers={"origin": ORIGIN}) as socket:
            assert socket.receive_json() == {"type": "ready"}
            for pcm in frames("question"):
                socket.send_bytes(pcm)
            assert client.post("/api/session", content=body, headers=offer).status_code == 403
            for pcm in frames("wake-41"):
                socket.send_bytes(pcm)
            event = socket.receive_json()
            assert event["type"] == "wake"
            assert set(event) == {"type", "token"}
        assert requests == []
        offer["X-Wake-Token"] = event["token"]
        assert client.post("/api/session", content=body, headers=offer).status_code == 201
        assert client.post("/api/session", content=body, headers=offer).status_code == 403
        assert requests == ["/v1/live/sessions"]


def test_wake_after_long_silence():
    detector = WakeDetector()
    for _ in range(3000):
        assert detector.accept(bytes(FRAME_BYTES)) is False
    assert any(detector.accept(pcm) for pcm in frames("wake-12"))
