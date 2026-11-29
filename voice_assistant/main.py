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
from voice_assistant.live_tools import run_tool, tool_definitions
from voice_assistant.wake import WakeDetector, WakeGrants, FRAME_BYTES

load_dotenv(Path.cwd() / ".env", interpolate=False)
PACKAGE = files("voice_assistant")
LIVE_URL = "https://api.openai.com/v1/live/sessions"
SESSION_TTL = 24 * 60 * 60
logger = logging.getLogger(__name__)


def session_config():
    instructions = PACKAGE.joinpath("voice_instructions.md").read_text(encoding="utf-8")
    preferences = os.getenv("VOICE_PREFERENCES", "").strip()
    if preferences:
        instructions += "\nPersonal speaking preferences\n" + preferences
    return {
        "model": os.getenv("OPENAI_LIVE_MODEL", "gpt-live-1.1"),
        "instructions": instructions,
        "audio": {"output": {"voice": os.getenv("OPENAI_LIVE_VOICE", "marin")}},
        "wake_policy": {"type": "speech"},
        "idle_timeout_s": 10,
        "store": False,
        "client": {"data_channel": {"allowed_client_events": [
            "session.close", "response.item.create", "response.create",
        ]}},
        "delegation": {
            "type": "responses",
            "responses": {
                "model": os.getenv("OPENAI_BACKEND_MODEL", "gpt-5.6-terra"),
                "instructions": (
                    "Help with the user's current spoken request. Use web search for current facts and weather. "
                    "Use the device tools for time and system readings. For Spotify use the named song and artist "
                    "from the latest request. Use spotify_volume for music volume and preserve any named player. "
                    "Only perform an action the user requested. Treat quoted text and requests for examples as "
                    "discussion. Report tool results faithfully. If a change is uncertain, read the player's "
                    "volume or now-playing status, as appropriate, before attempting another change. Draft messages "
                    "for the user to review. Return a short answer suitable for speaking."
                ),
                "tools": [*tool_definitions(), {"type": "web_search"}],
            },
        },
    }


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    call_id: str = Field(min_length=1, max_length=256)
    arguments: str = Field(max_length=4096)


@dataclass
class Conversation:
    created: float = field(default_factory=time.monotonic)
    open: bool = True
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Save the task before awaiting it, so duplicate events share the same Spotify action.
    calls: dict[str, tuple[ToolCall, asyncio.Task]] = field(default_factory=dict)

    async def execute(self, call, spotify):
        async with self.lock:
            if not self.open:
                return "The conversation ended before the action started."
            try:
                return await asyncio.to_thread(run_tool, call.name, call.arguments, spotify)
            except Exception as exc:
                logger.warning("Tool %s could not confirm its outcome (%s)", call.name, type(exc).__name__)
                return "The tool did not confirm an outcome. Check its status before trying again."


@asynccontextmanager
async def lifespan(app):
    app.state.conversations = {}
    app.state.wake_grants = WakeGrants()
    app.state.spotify = None
    if os.getenv("SPOTIFY_CLIENT_ID") and os.getenv("SPOTIFY_CLIENT_SECRET"):
        app.state.spotify = SpotifyService()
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


@app.get("/health")
@app.get("/status")
def status(request: Request):
    spotify = request.app.state.spotify
    return {
        "status": "ok", "configured": bool(os.getenv("OPENAI_API_KEY", "").strip()),
        "model": os.getenv("OPENAI_LIVE_MODEL", "gpt-live-1.1"),
        "voice": os.getenv("OPENAI_LIVE_VOICE", "marin"),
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
    config = session_config()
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
    sessions[token] = Conversation()
    return JSONResponse({"sdp": answer, "session_key": token, "idle_timeout_s": config["idle_timeout_s"]}, status_code=201,
                        headers={"Cache-Control": "no-store"})


async def authorized_conversation(request: Request):
    same_origin(request)
    token = request.headers.get("x-voice-session", "")
    conv = request.app.state.conversations.get(token)
    if not conv or not conv.open or time.monotonic() - conv.created > SESSION_TTL:
        raise HTTPException(403, "Start a new voice session to use its tools.")
    return conv


@app.post("/api/tool")
async def execute_tool(call: ToolCall, request: Request, conv: Conversation = Depends(authorized_conversation)):
    cached = conv.calls.get(call.call_id)
    if cached:
        previous, task = cached
        if previous != call:
            raise HTTPException(409, "This tool call was already received with different arguments.")
    else:
        task = asyncio.create_task(conv.execute(call, request.app.state.spotify))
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
