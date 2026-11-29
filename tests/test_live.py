"""Exercise the public voice and tool endpoints without spending API credits."""

import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import Mock

import anyio
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from voice_assistant.features.spotify import SpotifyService
from voice_assistant.main import LIVE_URL, app, session_config

ORIGIN = "http://127.0.0.1:7860"
SDP = "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
OFFER = {"Origin": ORIGIN, "Content-Type": "application/sdp"}
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-private-key")
    monkeypatch.delenv("SPOTIFY_CLIENT_ID", raising=False)
    monkeypatch.delenv("VOICE_SPEAKER_IDENTIFICATION", raising=False)
    async with app.router.lifespan_context(app):
        def create(request):
            assert str(request.url) == LIVE_URL
            assert request.headers["authorization"] == "Bearer test-private-key"
            body = json.loads(request.content)
            assert body["transport"] == {"type": "webrtc", "sdp": SDP}
            assert "test-private-key" not in str(body)
            assert body["session"]["delegation"]["type"] == "responses"
            assert body["session"]["delegation"]["acknowledgement_delay_ms"] == 800
            assert "session.thinking.append" in body["session"]["client"]["data_channel"]["allowed_client_events"]
            assert body["session"]["idle_timeout_s"] == 30
            tools = {t.get("name"): t for t in body["session"]["delegation"]["responses"]["tools"]}
            assert "spotify_play" in tools
            assert set(tools["spotify_play"]["parameters"]["required"]) == {"kind", "query", "device_name"}
            playback = tools["spotify_playback"]
            assert playback["strict"] and set(playback["parameters"]["required"]) == {"action", "device_name"}
            assert "transfer" in playback["parameters"]["properties"]["action"]["enum"]
            volume = tools["spotify_volume"]
            assert volume["strict"] and volume["parameters"]["additionalProperties"] is False
            assert set(volume["parameters"]["required"]) == {"action", "percent", "device_name"}
            return httpx.Response(201, json={"session": {"id": "live_test"}, "transport": {"sdp": SDP}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(create)) as upstream:
            app.state.http = upstream
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as browser:
                yield browser


def verified_offer():
    return {**OFFER, "X-Wake-Token": app.state.wake_grants.issue(ORIGIN)}


async def start(client):
    response = await client.post("/api/session", content=SDP, headers=verified_offer())
    assert response.status_code == 201
    assert response.json()["sdp"] == SDP
    assert response.json()["idle_timeout_s"] == 30
    assert "test-private-key" not in response.text
    return {"Origin": ORIGIN, "X-Voice-Session": response.json()["session_key"]}


async def test_config_and_session(client, monkeypatch):
    monkeypatch.setenv("OPENAI_LIVE_VOICE", "cedar")
    status = (await client.get("/status")).json()
    assert status["voice"] == "cedar" and status["configured"]
    assert "test-private-key" not in str(status)
    headers = await start(client)
    call = {"name": "local_time", "arguments": "{}", "call_id": "a"}
    assert (await client.post("/api/tool", headers=headers, json=call)).json()["output"]
    assert (await client.delete("/api/session", headers=headers)).status_code == 204
    assert (await client.post("/api/tool", headers=headers, json=call)).status_code == 403


@pytest.mark.parametrize("clock_format,hour,expected", [
    ("12h", 0, "12:05 AM"), ("12h", 9, "9:05 AM"), ("12h", 12, "12:05 PM"),
    ("12h", 15, "3:05 PM"), ("24h", 15, "15:05"), (None, 15, "15:05"),
])
async def test_time_uses_household_clock(client, tmp_path, monkeypatch, clock_format, hour, expected):
    monkeypatch.chdir(tmp_path)
    if clock_format:
        (tmp_path / ".voice-profile.json").write_text(json.dumps({"clock_format": clock_format}))
    clock = Mock()
    clock.now.return_value.astimezone.return_value = datetime(2025, 1, 1, hour, 5, tzinfo=timezone.utc)
    monkeypatch.setattr("voice_assistant.live_tools.datetime", clock)
    call = {"name": "local_time", "arguments": "{}", "call_id": "time"}
    result = (await client.post("/api/tool", headers=await start(client), json=call)).json()
    assert result["output"].endswith(f" at {expected} UTC")


async def test_session_guards(client, monkeypatch):
    wrong = {**OFFER, "Origin": "https://unrelated.example"}
    assert (await client.post("/api/session", content=SDP, headers=wrong)).status_code == 403
    assert (await client.post("/api/session", content=b"bad", headers=OFFER)).status_code == 400
    assert (await client.post("/api/session", content=b"x" * 65537, headers=OFFER)).status_code == 413
    assert (await client.post("/api/session", json={}, headers={"Origin": ORIGIN})).status_code == 415
    monkeypatch.delenv("OPENAI_API_KEY")
    assert (await client.post("/api/session", content=SDP, headers=verified_offer())).status_code == 503


@pytest.mark.parametrize("status,word", [(401, "key"), (403, "permission"), (429, "credits"), (500, "OpenAI")])
async def test_provider_errors_are_actionable_and_redacted(client, status, word):
    response = httpx.Response(status, json={"error": {"message": "sensitive provider text"}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: response)) as upstream:
        app.state.http = upstream
        result = await client.post("/api/session", content=SDP, headers=verified_offer())
    assert result.status_code == 502
    assert word in result.text and "sensitive provider text" not in result.text


async def test_duplicate_or_invalid_music_calls(client):
    player = app.state.spotify = Mock(spec=SpotifyService)
    player.has_authorization.return_value = True
    player.play_track.return_value = "Playing the requested track."
    headers = await start(client)
    call = {"name": "spotify_play", "call_id": "repeat", "arguments": json.dumps({
        "kind": "track", "query": "Here Comes the Sun by The Beatles",
    })}
    results = await asyncio.gather(*(client.post("/api/tool", json=call, headers=headers) for _ in range(2)))
    assert [r.json()["output"] for r in results] == [player.play_track.return_value] * 2
    player.play_track.assert_called_once_with("Here Comes the Sun by The Beatles")
    conflict = await client.post("/api/tool", headers=headers, json={**call, "arguments": "{}"})
    assert conflict.status_code == 409
    invalid = await client.post("/api/tool", headers=headers, json={**call, "call_id": "bad", "arguments": "{}"})
    assert "invalid" in invalid.json()["output"]
    player.play_track.assert_called_once()


async def test_unlinked_spotify_allows_conversation(client):
    headers = await start(client)
    call = {"name": "spotify_playback", "call_id": "pause", "arguments": '{"action":"pause"}'}
    result = await client.post("/api/tool", json=call, headers=headers)
    assert "Connect Spotify" in result.json()["output"]
    assert (await client.post("/api/tool", json=call, headers={"Origin": ORIGIN})).status_code == 403


@pytest.mark.parametrize("action,play", [("resume", True), ("transfer", False)])
async def test_drummerbot_direct_connect_and_repeated_requests_act_once(client, tmp_path, action, play):
    picker = Mock()
    player = app.state.spotify = SpotifyService("test", "test", cache_path=tmp_path / "cache", picker=picker)
    player.has_authorization = Mock(return_value=True)
    player.sp = Mock()
    player.sp.devices.return_value = {"devices": [
        {"id": "pc", "name": "Laptop", "is_active": True},
        {"id": "home", "name": "Drummerbot", "is_active": False},
    ]}
    player.sp.current_playback.side_effect = [{"device": {"id": "home"}, "is_playing": play,
                                              "item": {"uri": "spotify:track:example"}, "progress_ms": ms} for ms in (0, 650)]
    headers = await start(client)
    call = {"name": "spotify_playback", "call_id": action, "arguments": json.dumps({"action": action, "device_name": None})}
    responses = await asyncio.gather(*(client.post("/api/tool", headers=headers, json=call) for _ in range(2)))
    assert all("Drummerbot" in r.json()["output"] for r in responses)
    player.sp.transfer_playback.assert_called_once_with("home", force_play=play)
    player.sp.start_playback.assert_not_called()
    picker.assert_not_called()


@pytest.mark.parametrize("kind", ["track", "artist"])
async def test_music_and_destination_travel_in_one_play_request(client, tmp_path, kind):
    player = app.state.spotify = SpotifyService("test", "test", cache_path=tmp_path / "cache")
    player.has_authorization = Mock(return_value=True)
    player.sp = Mock()
    player.sp.devices.return_value = {"devices": [{"id": "home", "name": "Drummerbot"}]}
    player.sp.current_playback.side_effect = [{"device": {"id": "home"}, "is_playing": True, "progress_ms": ms,
                                              "item": {"uri": "uri" if kind == "track" else "spotify:track:example"},
                                              "context": {"uri": "uri"}} for ms in (0, 650)]
    item = {"name": "Song", "artists": [{"name": "Artist"}], "id": "id", "album": {"name": "Album"}, "uri": "uri"}
    player.sp.search.return_value = {kind + "s": {"items": [item]}}
    call = {"name": "spotify_play", "call_id": kind, "arguments": json.dumps({"kind": kind, "query": "Song by Artist", "device_name": "Drummer Bot"})}
    r = await client.post("/api/tool", headers=await start(client), json=call)
    assert "on Drummerbot." in r.json()["output"]
    target = {"uris": ["uri"]} if kind == "track" else {"context_uri": "uri"}
    player.sp.start_playback.assert_called_once_with(device_id="home", **target)
    player.sp.transfer_playback.assert_not_called()


async def test_profile_discloses_only_requested_fields(client, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VOICE_PREFERENCES", "Use German when the speaker does.")
    path = tmp_path / ".voice-profile.json"
    path.write_text(json.dumps({
        "home": "Example Town", "home_neighborhood": "Example District", "home_address": "9 Example Lane",
        "temperature_unit": "Fahrenheit", "clock_format": "12h", "distance_unit": "kilometers",
        "child_name": "Rhea", "child_name_pronunciation": "REE-uh", "user_favorite_artists": ["Example Band"],
    }), encoding="utf-8")
    headers = await start(client)
    config = session_config()
    for prompt in (config["instructions"], config["delegation"]["responses"]["instructions"]):
        assert all(rule in prompt for rule in ["12-hour", "AM or PM", "kilometers", "Use German when the speaker does."])
    public_status = (await client.get("/status")).text
    for fact in ("Example Town", "Example District", "9 Example Lane", "Rhea", "REE-uh", "Example Band"):
        assert fact not in json.dumps(config) and fact not in public_status

    async def lookup(call_id, fields):
        call = {"name": "personal_profile", "call_id": call_id, "arguments": json.dumps({"fields": fields})}
        return (await client.post("/api/tool", json=call, headers=headers)).json()["output"]

    assert json.loads(await lookup("forecast", ["home", "temperature_unit"])) == {
        "home": "Example Town", "temperature_unit": "Fahrenheit",
    }
    assert json.loads(await lookup("nearby", ["home_neighborhood", "home"])) == {
        "home_neighborhood": "Example District", "home": "Example Town",
    }
    assert json.loads(await lookup("address", ["home_address"])) == {"home_address": "9 Example Lane"}
    assert json.loads(await lookup("family", ["child_name", "child_name_pronunciation"])) == {
        "child_name": "Rhea", "child_name_pronunciation": "REE-uh",
    }
    assert "invalid" in await lookup("all", ["*"])
    path.unlink()
    assert "unavailable" in await lookup("missing", ["user_name"])


async def test_saved_owner_profile_works_with_voice_identification_off(client, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".voice-profile.json").write_text(json.dumps({
        "user_name": "Example Owner", "partner_name": "Example Partner",
    }))
    # A voiceprint from a previous installation must not start matching again.
    (tmp_path / ".voiceprints.json").write_text("unused enrollment")
    prints = app.state.voiceprints
    monkeypatch.setattr(prints, "read", Mock(side_effect=AssertionError("read an unused voiceprint")))
    monkeypatch.setattr(prints, "match_result", Mock(side_effect=AssertionError("matched live audio")))
    assert (await client.get("/status")).json()["speaker_identification"] is False
    response = await client.post("/api/session", content=SDP, headers=verified_offer())
    session = response.json()
    assert response.status_code == 201 and session["speaker_matching"] is False
    headers = {"Origin": ORIGIN, "X-Voice-Session": session["session_key"]}
    audio = {**headers, "Content-Type": "application/octet-stream"}
    assert (await client.post("/api/speakers/match/1", headers=audio, content=b"xx")).status_code == 400
    for name, expected in [(None, "Example Owner"), ("Example Partner", "Example Partner")]:
        call = {"name": "personal_profile", "call_id": expected, "speaker_turn": 1,
                "arguments": json.dumps({"fields": ["user_name"], "spoken_name": name})}
        result = await client.post("/api/tool", json=call, headers=headers)
        assert json.loads(result.json()["output"]) == {"user_name": expected}
    prints.read.assert_not_called()
    prints.match_result.assert_not_called()


async def test_local_enrollment_and_per_turn_profile_lookup(client, tmp_path, monkeypatch):
    import numpy as np
    from voice_assistant import speakers

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VOICE_SPEAKER_IDENTIFICATION", "1")
    facts = {"user_name": "Example Owner", "partner_name": "Example Partner", "child_name": "Example Child",
             "child_age_years": 7, "child_name_pronunciation": "KYE", "partner_favorite_artists": ["Example Band"],
             "child_favorite_artists": [], "home": "Example Town", "home_neighborhood": "Example District",
             "home_address": "9 Example Lane", "temperature_unit": "Celsius"}
    (tmp_path / ".voice-profile.json").write_text(json.dumps(facts))
    vectors = np.eye(256, dtype=np.float32)
    monkeypatch.setattr(speakers, "embedding", lambda pcm, **kwargs: vectors[pcm[0]])
    origin = {"Origin": ORIGIN}
    audio = {**origin, "Content-Type": "application/octet-stream"}
    assert (await client.get("/speakers")).status_code == 200
    assert "Example Owner" not in (await client.get("/speakers")).text
    assert (await client.post("/api/speakers")).status_code == 403
    assert (await client.post("/api/speakers/test", headers=origin, content=b"bad")).status_code == 415
    assert (await client.post("/api/speakers/test", headers=audio, content=b"x" * 160001)).status_code == 413
    for i, role in enumerate(["owner", "partner", "child"], 1):
        enrollment = bytes([i]) * speakers.SAMPLE_COUNT * speakers.SAMPLE_BYTES
        r = await client.post(f"/api/speakers/{role}/enroll", content=enrollment, headers=audio)
        assert r.status_code == 204
    assert (await client.post("/api/speakers", headers=origin)).json() == [
        {"role": role, "name": name, "enrolled": True} for role, name in zip(speakers.ROLES, list(facts.values())[:3])]
    assert (await client.post("/api/speakers/test", headers=audio, content=b"\x02\x02")).json() == {"name": "Example Partner"}
    assert (await client.post("/api/speakers/match/1", headers=audio, content=b"\x02\x02")).status_code == 403
    first, second = await start(client), await start(client)
    for turn, index in [(1, 2), (2, 3), (3, 4), (4, 1)]:
        matched = await client.post(f"/api/speakers/match/{turn}", headers={**audio, **first}, content=bytes([index, 0]))
        assert matched.status_code == 200

    async def lookup(headers, call_id, turn, fields, spoken_name=None):
        args = {"fields": fields, "spoken_name": spoken_name}
        call = {"name": "personal_profile", "arguments": json.dumps(args), "call_id": call_id, "speaker_turn": turn}
        return json.loads((await client.post("/api/tool", headers=headers, json=call)).json()["output"])

    assert await lookup(first, "child", 2, ["user_name", "user_age_years"]) == {"user_name": "Example Child", "user_age_years": 7}
    assert await lookup(first, "partner", 1, ["user_name", "partner_name"]) == {"user_name": "Example Partner", "partner_name": "Example Owner"}
    assert await lookup(first, "owner", 4, ["user_name"]) == {"user_name": "Example Owner"}
    assert await lookup(first, "child-pronunciation", 2, ["user_name_pronunciation", "user_favorite_artists"]) == {
        "user_name_pronunciation": "KYE", "user_favorite_artists": [],
    }
    assert await lookup(first, "partner-music", 1, ["user_favorite_artists"]) == {"user_favorite_artists": ["Example Band"]}
    for headers, turn in [(first, 3), (first, None), (second, 2)]:
        answer = await lookup(headers, "unknown-" + str(turn), turn,
                              ["user_name", "user_favorite_artists", "home_address", "temperature_unit", "home_neighborhood"])
        assert answer["temperature_unit"] == "Celsius" and answer["home_neighborhood"] == "Example District"
        assert set(answer) == {"temperature_unit", "home_neighborhood", "speaker_clarification"}
    assert await lookup(first, "introduction", 3, ["user_age_years"], "Example Child") == {"user_age_years": 7}
    for index, expected_role in [(4, None), (1, "owner"), (3, "owner")]:
        matched = await client.post("/api/speakers/match/5", headers={**audio, **first}, content=bytes([index, 0]))
        assert matched.json()["role"] == expected_role
    assert await lookup(first, "longer-clip", 5, ["user_name"]) == {"user_name": "Example Owner"}
    assert (await client.delete("/api/speakers/partner", headers=origin)).status_code == 204
    assert "speaker_clarification" in await lookup(first, "forgotten", 1, ["user_name"])
    assert (await client.delete("/api/session", headers=first)).status_code == 204
    assert (await client.post("/api/speakers/match/5", headers={**audio, **first}, content=b"\x01\x00")).status_code == 403


async def test_repeated_spoken_volume_change_adjusts_named_player_once(client, tmp_path):
    player = app.state.spotify = SpotifyService("test", "test", cache_path=tmp_path / "cache")
    player.has_authorization = Mock(return_value=True)
    player.sp = Mock(spec=["devices", "volume"])
    player.sp.devices.return_value = {"devices": [
        {"id": "laptop", "name": "Laptop", "is_active": True, "volume_percent": 70},
        {"id": "speaker", "name": "Drummerbot", "supports_volume": True, "volume_percent": 24},
    ]}
    headers = await start(client)
    args = {"action": "decrease", "percent": 3, "device_name": "Drummer Bot"}
    call = {"name": "spotify_volume", "call_id": "softer", "arguments": json.dumps(args)}
    results = await asyncio.gather(*(client.post("/api/tool", headers=headers, json=call) for _ in range(2)))
    assert all(response.json()["output"] == "Set volume to 21% on Drummerbot." for response in results)
    invalid = {**call, "call_id": "invalid", "arguments": json.dumps({**args, "percent": 101})}
    assert "invalid" in (await client.post("/api/tool", headers=headers, json=invalid)).json()["output"]
    player.sp.volume.assert_called_once_with(21, device_id="speaker")


async def test_spotify_oauth_return(client):
    player = app.state.spotify = Mock(spec=SpotifyService)
    player.redirect_uri = ORIGIN + "/callback"
    player.oauth = Mock()
    player.oauth.get_authorize_url.side_effect = lambda state: "https://accounts.spotify.com/authorize?state=" + state
    player.has_authorization.return_value = True
    start_login = await client.get("/spotify/connect")
    state = parse_qs(urlsplit(start_login.headers["location"]).query)["state"][0]
    assert "HttpOnly" in start_login.headers["set-cookie"]
    bad = await client.get("/callback", params={"code": "test-code", "state": "incorrect"})
    assert bad.status_code == 400
    player.oauth.get_access_token.assert_not_called()
    player.forget_saved_device.assert_not_called()
    callback = await client.get("/callback", params={"code": "test-code", "state": state})
    assert callback.headers["location"] == "/?spotify=connected"
    player.oauth.get_access_token.assert_called_once_with("test-code", as_dict=False, check_cache=False)
    player.forget_saved_device.assert_called_once_with()
    replay = await client.get("/callback", params={"code": "test-code", "state": state})
    assert replay.status_code == 400


async def test_uncertain_playback_is_not_repeated(client):
    from requests import Timeout

    player = app.state.spotify = Mock(spec=SpotifyService)
    player.has_authorization.return_value = True
    player.next_track.side_effect = Timeout()
    headers = await start(client)
    call = {"call_id": "skip", "name": "spotify_playback", "arguments": '{"action":"next"}'}
    for _ in range(2):
        result = await client.post("/api/tool", headers=headers, json=call)
        assert "did not confirm" in result.json()["output"]
    player.next_track.assert_called_once_with()


async def test_closing_stops_queued_actions(client):
    player = app.state.spotify = Mock(spec=SpotifyService)
    player.has_authorization.return_value = True
    headers = await start(client)
    conversation = app.state.conversations[headers["X-Voice-Session"]]
    call = {"call_id": "pending", "name": "spotify_playback", "arguments": '{"action":"next"}'}
    async with conversation.lock:
        pending = asyncio.create_task(client.post("/api/tool", headers=headers, json=call))
        with anyio.fail_after(2):
            while "pending" not in conversation.calls:
                await asyncio.sleep(0)
        assert (await client.delete("/api/session", headers=headers)).status_code == 204
    result = await pending
    assert "ended before" in result.json()["output"]
    player.next_track.assert_not_called()


async def test_live_requires_fresh_local_detection(client):
    observed = []
    async def provider(request):
        observed.append(str(request.url))
        return httpx.Response(201, json={"transport": {"sdp": SDP}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as upstream:
        app.state.http = upstream
        assert (await client.get("/status")).status_code == 200
        for extra in [{}, {"X-Wake-Token": "made-up"}, {"X-Wake-Token": app.state.wake_grants.issue("http://localhost")}]:
            assert (await client.post("/api/session", content=SDP, headers={**OFFER, **extra})).status_code == 403
        expired = verified_offer()
        token = expired["X-Wake-Token"]
        app.state.wake_grants.pending[token] = (ORIGIN, 0)
        assert (await client.post("/api/session", content=SDP, headers=expired)).status_code == 403
        assert (await client.post("/api/session/from-wake", json={"utterance": "Hey Yoda"})).status_code == 404
        assert (await client.post("/api/wake-listener", content=SDP, headers=OFFER)).status_code == 404
        assert observed == []
        valid = verified_offer()
        replies = await asyncio.gather(*(client.post("/api/session", content=SDP, headers=valid) for _ in range(2)))
        assert sorted(r.status_code for r in replies) == [201, 403]
        assert observed == [LIVE_URL]
