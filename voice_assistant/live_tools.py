"""The personal assistant's function contracts, shared by GPT-Live and its executor."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from requests import RequestException
from spotipy.exceptions import SpotifyException, SpotifyOauthError

from voice_assistant.features.spotify import SpotifyNotConnected, SpotifyService
from voice_assistant.features.system_info import SystemInfo


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Play(Arguments):
    kind: Literal["track", "artist"]
    query: str = Field(min_length=1, max_length=200)


class Playback(Arguments):
    action: Literal["resume", "pause", "next", "previous", "now_playing"]


class Volume(Arguments):
    action: Literal["get", "set", "increase", "decrease"]
    percent: int | None = Field(ge=0, le=100, description=(
        "Exact level for set, or percentage points for increase/decrease. "
        "Use null for get or when the speaker gives no amount."
    ))
    device_name: str | None = Field(min_length=1, max_length=128, description=(
        "Spotify Connect player named by the speaker. Use null for the active player."
    ))


class DeviceStatus(Arguments):
    metric: Literal["cpu", "memory", "disk", "battery", "system"]


FUNCTIONS = {
    "spotify_play": (Play, "Play a requested track or artist on Spotify. Include any artist specified with a track."),
    "spotify_playback": (Playback, "Read current playback, resume, pause, or skip on the user's Spotify player."),
    "spotify_volume": (Volume, "Read or adjust the music volume on a named or active Spotify Connect player."),
    "local_time": (Arguments, "Read this device's current date, time and time zone."),
    "device_status": (DeviceStatus, "Read the requested CPU, memory, disk, battery or overall system status."),
}


def tool_definitions():
    return [
        {"type": "function", "name": name, "description": description,
         "parameters": schema.model_json_schema(), "strict": True}
        for name, (schema, description) in FUNCTIONS.items()
    ]


def run_tool(name: str, arguments: str, spotify: SpotifyService | None) -> str:
    if name not in FUNCTIONS:
        return "This assistant does not have that tool."
    try:
        args = FUNCTIONS[name][0].model_validate_json(arguments)
    except ValidationError:
        return "The tool arguments were invalid. Clarify the missing or incorrect detail."

    if name == "local_time":
        return datetime.now().astimezone().strftime("%A, %B %d, %Y at %H:%M %Z")
    if isinstance(args, DeviceStatus):
        return SystemInfo().get_system_info(args.metric)
    if not spotify or not spotify.has_authorization():
        return "Spotify is not linked. Use Connect Spotify in the voice assistant, then ask again."

    try:
        if isinstance(args, Play):
            if args.kind == "artist":
                return spotify.search_and_play_artist(args.query)
            return spotify.play_track(args.query)
        if isinstance(args, Volume):
            return spotify.control_volume(args.action, args.percent, args.device_name)
        controls = {
            "resume": spotify.resume_playback, "pause": spotify.pause_playback,
            "next": spotify.next_track, "previous": spotify.previous_track,
            "now_playing": spotify.get_now_playing,
        }
        return controls[args.action]()
    except (SpotifyNotConnected, SpotifyOauthError):
        return "Spotify authorization needs renewing. Use Connect Spotify and try again."
    except SpotifyException as exc:
        if exc.http_status == 401:
            return "Reconnect your Spotify account in the voice assistant."
        if exc.http_status == 403:
            if isinstance(args, Volume):
                return "Spotify denied volume access for this player. Use the player's volume control or check Premium access."
            return "Spotify denied this request. Check Premium access and the app's authorized users."
        if exc.http_status == 404:
            return "Open Spotify and select a playback device, then try again."
        if exc.http_status == 429:
            return "Spotify is rate limiting requests. Wait a moment before asking again."
    except RequestException:
        pass
    if isinstance(args, Volume):
        return "Spotify didn't confirm the volume. Check the current volume before repeating a change."
    return "Spotify did not confirm the result. Check playback before repeating the request."
