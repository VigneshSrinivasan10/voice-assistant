"""Loopback web app for OpenAI GPT-Live. Standby audio stays on the device."""

import asyncio
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from voice_assistant.features.spotify import SpotifyService
from voice_assistant.features.spotify_picker import select_cast_device
from voice_assistant.live_tools import run_tool, tool_definitions
from voice_assistant.speakers import Role, SAMPLE_BYTES, SAMPLE_COUNT, Voiceprints, display_names, household_profile
from voice_assistant.wake import WakeDetector, WakeGrants, FRAME_BYTES

load_dotenv(Path.cwd() / ".env", interpolate=False)
PACKAGE = files("voice_assistant")
LIVE_URL = "https://api.openai.com/v1/live/sessions"
SESSION_TTL = 24 * 60 * 60
logger = logging.getLogger(__name__)


def speaking_preferences():
    profile = household_profile() or {}
    rules = []
    clock = profile.get("clock_format")
    if clock == "12h":
        rules.append("Give times in 12-hour format with AM or PM.")
    elif clock == "24h":
        rules.append("Give times in 24-hour format.")
    distance = profile.get("distance_unit")
    if distance in ("kilometers", "miles"):
        rules.append(f"Give distances in {distance}.")
    if preferences := os.getenv("VOICE_PREFERENCES", "").strip():
        rules.append(preferences)
    return "\n\nPersonal speaking preferences\n" + "\n".join(rules) if rules else ""


def speaker_identification_enabled():
    return os.getenv("VOICE_SPEAKER_IDENTIFICATION", "").strip() == "1"


def session_config(*, speaker_matching=False):
    instructions = PACKAGE.joinpath("voice_instructions.md").read_text(encoding="utf-8")
    preferences = speaking_preferences()
    if speaker_matching:
        profile_context = "Use this turn's local speaker match for personal questions. If the lookup asks who is speaking, ask once."
    else:
        profile_context = ("Personal questions use the saved owner's profile by default. For 'What's my name?', "
                           "look up the owner's name and answer directly. If someone explicitly introduces themselves "
                           "for this request, use their stated name in the lookup.")
    return {
        "model": os.getenv("OPENAI_LIVE_MODEL", "gpt-live-1.1"),
        "instructions": instructions + "\n\n" + profile_context + preferences,
        "audio": {"output": {"voice": os.getenv("OPENAI_LIVE_VOICE", "marin")}},
        "wake_policy": {"type": "speech"},
        "idle_timeout_s": 30,
        "store": False,
        "client": {"data_channel": {"allowed_client_events": [
            "session.close", "session.thinking.append", "response.item.create", "response.create",
        ]}},
        "delegation": {
            "type": "responses",
            "acknowledgement_delay_ms": 800,
            "responses": {
                "model": os.getenv("OPENAI_BACKEND_MODEL", "gpt-5.6-terra"),
                "instructions": (
                    "Help with the user's current spoken request. Use web search for current facts and weather. "
                    "For questions about the user, call personal_profile with just the fields needed. "
                    "When the answer uses a household name, request its name and matching name_pronunciation together. "
                    "For 'What's my name?' use user_name and user_name_pronunciation for this turn. "
                    "If the result asks who is speaking, ask that question. Only pass spoken_name if the speaker "
                    "explicitly introduced themselves for this question or its clarification. Otherwise pass null. "
                    "For weather, look up "
                    "temperature_unit and, if the location is unspecified, home (the city) before searching. "
                    "For 'near me', use home_neighborhood and home. Retrieve home_address only if the speaker asks "
                    "for the street address or explicitly asks to use it. Limit location searches to the detail "
                    "the request calls for. A place or unit the speaker specifies takes precedence. "
                    "Keep names and other personal details out of web searches. "
                    "Use the device tools for time and system readings. For Spotify use the named song and artist "
                    "from the latest request. The assistant's fixed Spotify speaker is Drummerbot. For 'play Spotify' "
                    "or 'play music', call spotify_playback with action resume immediately. The tool connects the speaker. "
                    "If they specifically ask to play a favorite, look up user_favorite_artists first. If empty, ask which artist. "
                    "For 'switch Spotify to Drummerbot' use transfer. For a track or artist use one spotify_play call. "
                    "Pass any explicitly named player separately in device_name, otherwise pass null. Use spotify_volume "
                    "for music volume. If the tool cannot reach the speaker, report its result. "
                    "Only perform an action the user requested. Treat quoted text and requests for examples as "
                    "discussion. For time and Spotify, invoke the tool silently and return only its result "
                    "or a necessary question. If a change is uncertain, read the player's "
                    "volume or now-playing status, as appropriate, before attempting another change. Draft messages "
                    "for the user to review. Return a short answer suitable for speaking."
                ) + "\n\n" + profile_context + preferences,
                "tools": [*tool_definitions(), {"type": "web_search"}],
            },
        },
    }


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    call_id: str = Field(min_length=1, max_length=256)
    arguments: str = Field(max_length=4096)
    speaker_turn: int | None = Field(default=None, gt=0, le=2147483647)


@dataclass
class Conversation:
    created: float = field(default_factory=time.monotonic)
    open: bool = True
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Save the task before awaiting it, so duplicate events share the same Spotify action.
    calls: dict[str, tuple[ToolCall, asyncio.Task]] = field(default_factory=dict)
    speaker_matching: bool = False
    speakers_by_turn: dict[int, Role | None] = field(default_factory=dict)

    async def execute(self, call, spotify, voiceprints):
        async with self.lock:
            if not self.open:
                return "The conversation ended before the action started."
            try:
                if call.name == "personal_profile" and self.speaker_matching:
                    role = self.speakers_by_turn.get(call.speaker_turn)
                    if role and role not in voiceprints.read():
                        role = None
                    return await asyncio.to_thread(run_tool, call.name, call.arguments, spotify, role)
                return await asyncio.to_thread(run_tool, call.name, call.arguments, spotify)
            except Exception as exc:
                logger.warning("Tool %s could not confirm its outcome (%s)", call.name, type(exc).__name__)
                return "The tool did not confirm an outcome. Check its status before trying again."


@asynccontextmanager
async def lifespan(app):
    app.state.conversations = {}
    app.state.voiceprints = Voiceprints()
    app.state.wake_grants = WakeGrants()
    app.state.spotify = None
    if os.getenv("SPOTIFY_CLIENT_ID") and os.getenv("SPOTIFY_CLIENT_SECRET"):
        app.state.spotify = SpotifyService(picker=select_cast_device)
    async with httpx.AsyncClient(timeout=httpx.Timeout(25, connect=8)) as client:
        app.state.http = client
        yield
    for conversation in app.state.conversations.values():
        conversation.open = False


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.mount("/static", StaticFiles(directory=str(PACKAGE.joinpath("static"))), name="static")


def same_origin(request: Request):
    if request.headers.get("origin") != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "Open the assistant on this device to start a session.")


@app.get("/")
def index():
    return FileResponse(str(PACKAGE.joinpath("index.html")), headers={"Referrer-Policy": "no-referrer"})


@app.get("/speakers")
def speaker_setup():
    return FileResponse(str(PACKAGE.joinpath("speakers.html")), headers={"Cache-Control": "no-store"})


def private_json(data):
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@app.post("/api/speakers", dependencies=[Depends(same_origin)])
def list_speakers(request: Request):
    known = request.app.state.voiceprints.read()
    return private_json([{"role": r, "name": label, "enrolled": r in known} for r, label in display_names().items()])


async def read_pcm(request, limit=SAMPLE_BYTES):
    if request.headers.get("content-type", "").partition(";")[0] != "application/octet-stream":
        raise HTTPException(415, "Expected mono 16 kHz PCM audio.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "This recording is too long.")
        body.extend(chunk)
    if not body or len(body) % 2:
        raise HTTPException(400, "The recording is incomplete.")
    return bytes(body)


@app.post("/api/speakers/{role}/enroll", dependencies=[Depends(same_origin)])
async def enroll_speaker(role: Role, request: Request):
    pcm = await read_pcm(request, SAMPLE_COUNT * SAMPLE_BYTES)
    try:
        await asyncio.to_thread(request.app.state.voiceprints.enroll, role, pcm)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return Response(status_code=204)


@app.delete("/api/speakers/{role}", dependencies=[Depends(same_origin)])
def forget_speaker(role: Role, request: Request):
    request.app.state.voiceprints.forget(role)
    return Response(status_code=204)


@app.post("/api/speakers/test", dependencies=[Depends(same_origin)])
async def test_speaker(request: Request):
    role = await asyncio.to_thread(request.app.state.voiceprints.match, await read_pcm(request))
    return private_json({"name": display_names().get(role)})


@app.get("/health")
@app.get("/status")
def status(request: Request):
    spotify = request.app.state.spotify
    return {
        "status": "ok", "configured": bool(os.getenv("OPENAI_API_KEY", "").strip()),
        "model": os.getenv("OPENAI_LIVE_MODEL", "gpt-live-1.1"),
        "voice": os.getenv("OPENAI_LIVE_VOICE", "marin"),
        "speaker_identification": speaker_identification_enabled(),
        "spotify": ("connected" if spotify.has_authorization() else "unlinked") if spotify else "unconfigured",
    }


@app.post("/api/session", dependencies=[Depends(same_origin)])
async def start_session(request: Request):
    offer = await read_sdp(request)
    if not request.app.state.wake_grants.consume(request.headers.get("x-wake-token", ""), request.headers["origin"]):
        raise HTTPException(403, "Say Hey Yoda to start a conversation.")
    return await create_live_session(request, offer)


async def read_sdp(request: Request):
    if request.headers.get("content-type", "").partition(";")[0] != "application/sdp":
        raise HTTPException(415, "Expected a WebRTC offer.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 65536:
            raise HTTPException(413, "The WebRTC offer is too large.")
        body.extend(chunk)
    try:
        offer = body.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(400, "Invalid WebRTC offer.") from None
    return validate_sdp(offer)


def validate_sdp(offer: str):
    if not offer.startswith("v=0") or "\nm=audio " not in offer:
        raise HTTPException(400, "The WebRTC offer needs an audio track.")
    return offer


def project_key():
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key:
        raise HTTPException(503, "Set OPENAI_API_KEY in the repo’s .env and restart the assistant.")
    return key


@app.websocket("/api/wake")
async def local_wake(socket: WebSocket):
    origin = socket.headers.get("origin")
    scheme = "https" if socket.url.scheme == "wss" else "http"
    if origin != f"{scheme}://{socket.headers.get('host')}":
        await socket.close(code=1008)
        return
    await socket.accept()
    try:
        detector = await asyncio.to_thread(WakeDetector)
        await socket.send_json({"type": "ready"})
        while True:
            message = await socket.receive()
            if message["type"] == "websocket.disconnect":
                return
            frame = message.get("bytes")
            if frame is None or len(frame) != FRAME_BYTES:
                await socket.close(code=1003)
                return
            if await asyncio.to_thread(detector.accept, frame):
                token = socket.app.state.wake_grants.issue(origin)
                await socket.send_json({"type": "wake", "token": token})
                await socket.close()
                return
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.warning("Local wake detector stopped (%s)", type(exc).__name__)
        await socket.close(code=1011, reason="Local wake detector unavailable")


async def create_live_session(request: Request, offer: str):
    key = project_key()
    matching = speaker_identification_enabled() and request.app.state.voiceprints.path.exists()
    config = session_config(speaker_matching=matching)
    try:
        response = await request.app.state.http.post(
            LIVE_URL, headers={"Authorization": f"Bearer {key}"},
            json={"session": config, "transport": {"type": "webrtc", "sdp": offer}},
        )
    except httpx.TimeoutException:
        raise HTTPException(504, "OpenAI took too long to establish the voice session.") from None
    except httpx.RequestError:
        raise HTTPException(502, "Could not reach OpenAI. Check the network and try again.") from None

    if response.status_code != 201:
        errors = {
            400: "OpenAI rejected the session settings. Check the Live model, backend model and voice.",
            401: "OpenAI rejected the project's API key. Update OPENAI_API_KEY and restart.",
            403: "This OpenAI project does not have permission to start a GPT-Live session.",
            404: "GPT-Live or the configured model is unavailable for this OpenAI project.",
            429: "OpenAI could not start the session. Check the project's API credits and rate limits.",
        }
        logger.warning("OpenAI session creation returned HTTP %d", response.status_code)
        raise HTTPException(502, errors.get(response.status_code, "OpenAI could not start the voice session."))
    try:
        answer = response.json()["transport"]["sdp"]
        if not isinstance(answer, str) or not answer.startswith("v=0"):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise HTTPException(502, "OpenAI returned an invalid WebRTC answer.") from None

    sessions = request.app.state.conversations
    for token, conv in list(sessions.items()):
        if time.monotonic() - conv.created > SESSION_TTL:
            conv.open = False
            del sessions[token]
    token = secrets.token_urlsafe(32)
    sessions[token] = Conversation(speaker_matching=matching)
    return JSONResponse({"sdp": answer, "session_key": token, "idle_timeout_s": config["idle_timeout_s"],
                         "speaker_matching": matching}, status_code=201,
                        headers={"Cache-Control": "no-store"})


async def authorized_conversation(request: Request):
    same_origin(request)
    token = request.headers.get("x-voice-session", "")
    conv = request.app.state.conversations.get(token)
    if not conv or not conv.open or time.monotonic() - conv.created > SESSION_TTL:
        raise HTTPException(403, "Start a new voice session to use its tools.")
    return conv


@app.post("/api/speakers/match/{turn}")
async def match_speaker(turn: int, request: Request, conv: Conversation = Depends(authorized_conversation)):
    if not conv.speaker_matching or not 0 < turn <= 2147483647:
        raise HTTPException(400, "Speaker matching is unavailable for this turn.")
    pcm = await read_pcm(request)
    reason = None
    if conv.speakers_by_turn.get(turn) is None:
        role, reason = await asyncio.to_thread(request.app.state.voiceprints.match_result, pcm)
        if not conv.open:
            raise HTTPException(403, "The conversation has ended.")
        # A longer clip may resolve an early miss. Late results must preserve the
        # first confident match for this turn, including during a household handoff.
        if conv.speakers_by_turn.get(turn) is None:
            conv.speakers_by_turn[turn] = role
        if len(conv.speakers_by_turn) > 32:
            del conv.speakers_by_turn[min(conv.speakers_by_turn)]
    role = conv.speakers_by_turn.get(turn)
    return private_json({"role": role, "name": display_names().get(role), "reason": None if role else reason})


@app.post("/api/tool")
async def execute_tool(call: ToolCall, request: Request, conv: Conversation = Depends(authorized_conversation)):
    cached = conv.calls.get(call.call_id)
    if cached:
        previous, task = cached
        if previous != call:
            raise HTTPException(409, "This tool call was already received with different arguments.")
    else:
        task = asyncio.create_task(conv.execute(call, request.app.state.spotify, request.app.state.voiceprints))
        conv.calls[call.call_id] = (call, task)
    return {"output": await asyncio.shield(task)}


@app.delete("/api/session")
async def release_session(request: Request, conv: Conversation = Depends(authorized_conversation)):
    conv.open = False
    request.app.state.conversations.pop(request.headers["x-voice-session"], None)
    return Response(status_code=204)


@app.get("/spotify/connect")
def connect_spotify(request: Request):
    spotify = request.app.state.spotify
    if not spotify:
        raise HTTPException(503, "Set the Spotify app credentials in .env and restart.")
    callback = urlsplit(spotify.redirect_uri)
    if (callback.scheme != "http" or callback.hostname != "127.0.0.1" or callback.path != "/callback"
            or callback.port != request.url.port or callback.username or callback.password or callback.query or callback.fragment):
        raise HTTPException(400, "Register http://127.0.0.1 with this server's port and /callback as SPOTIFY_REDIRECT_URI.")
    if request.url.hostname != callback.hostname:
        return RedirectResponse(f"http://{callback.netloc}/spotify/connect", status_code=303)
    state = secrets.token_urlsafe(32)
    response = RedirectResponse(spotify.oauth.get_authorize_url(state=state), status_code=303)
    response.set_cookie("spotify_state", state, httponly=True, samesite="lax", max_age=600, path="/callback")
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/callback")
async def spotify_callback(request: Request, state: str = "", code: str = "", error: str = ""):
    cookie = request.cookies.get("spotify_state", "")
    spotify = request.app.state.spotify
    if not spotify or not cookie or not secrets.compare_digest(cookie.encode(), state.encode()):
        raise HTTPException(400, "Spotify sign-in expired. Choose Connect Spotify again.")
    result = "cancelled"
    if code and not error:
        try:
            await asyncio.to_thread(spotify.oauth.get_access_token, code, as_dict=False, check_cache=False)
            result = "connected" if spotify.has_authorization() else "failed"
            if result == "connected":
                # An explicit account link may change which Spotify devices belong to the user.
                await asyncio.to_thread(spotify.forget_saved_device)
        except Exception as exc:
            logger.warning("Spotify sign-in failed (%s)", type(exc).__name__)
            result = "failed"
    response = RedirectResponse(f"/?spotify={result}", status_code=303,
                                headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})
    response.delete_cookie("spotify_state", path="/callback")
    return response


def main():
    default_port = urlsplit(os.getenv("SPOTIFY_REDIRECT_URI", "")).port or 7860
    port = int(os.getenv("PORT") or default_port)
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False, proxy_headers=False,
                ws_max_size=FRAME_BYTES, ws_max_queue=8, ws_per_message_deflate=False)


if __name__ == "__main__":
    main()
