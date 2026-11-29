"""The personal assistant's function contracts, shared by GPT-Live and its executor."""

import json
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from requests import RequestException
from spotipy.exceptions import SpotifyException, SpotifyOauthError

from voice_assistant.features.spotify import SpotifyNotConnected, SpotifyService
from voice_assistant.features.system_info import SystemInfo
from voice_assistant.speakers import ROLES, Role, household_profile


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class SpotifyTarget(Arguments):
    device_name: str | None = Field(min_length=1, max_length=128, description=(
        "The speaker name the user explicitly said, or null. The configured output is always Drummerbot."
    ))

    @model_validator(mode="before")
    @classmethod
    def accept_unnamed_player(cls, data):
        # Earlier Live sessions omit this field. New strict tool schemas require it.
        if isinstance(data, dict):
            return {"device_name": None, **data}
        return data


class Play(SpotifyTarget):
    kind: Literal["track", "artist"]
    query: str = Field(min_length=1, max_length=200)


class Playback(SpotifyTarget):
    action: Literal["transfer", "resume", "pause", "next", "previous", "now_playing"]


class Volume(Arguments):
    action: Literal["get", "set", "increase", "decrease"]
    percent: int | None = Field(ge=0, le=100, description=(
        "Exact level for set, or percentage points for increase/decrease. "
        "Use null for get or when the speaker gives no amount."
    ))
    device_name: str | None = Field(min_length=1, max_length=128, description=(
        "The speaker name the user explicitly said, or null. Music volume controls Drummerbot."
    ))


class DeviceStatus(Arguments):
    metric: Literal["cpu", "memory", "disk", "battery", "system"]


class ProfileLookup(Arguments):
    fields: list[Literal[
        "home", "home_neighborhood", "home_address", "temperature_unit", "distance_unit", "clock_format",
        "user_name", "user_name_pronunciation", "user_age_years", "user_gender", "user_favorite_artists",
        "child_relationship", "child_name", "child_name_pronunciation", "child_age_years", "child_favorite_artists",
        "partner_relationship", "partner_name", "partner_name_pronunciation", "partner_age_years",
        "partner_gender", "partner_favorite_artists",
    ]] = Field(min_length=1, description="Only the individual facts needed for the current request.")
    spoken_name: str | None = Field(max_length=100, description=(
        "A name the speaker explicitly gave for this question or its clarification. Otherwise null. "
        "Never infer it from another turn, the voice, or an earlier lookup."
    ))

    @model_validator(mode="before")
    @classmethod
    def accept_previous_contract(cls, data):
        if isinstance(data, dict):
            return {"spoken_name": None, **data}
        return data


FUNCTIONS = {
    "spotify_play": (Play, "Play a track or artist on Drummerbot. Put the title and artist in query and any explicitly named player in device_name."),
    "spotify_playback": (Playback, "Use resume for 'play Spotify' or 'play music'. Connect to Drummerbot and play there. Use transfer to move the current session and preserve its play/pause state. Also supports pause, skip and now-playing status."),
    "spotify_volume": (Volume, "Read or adjust Spotify music volume on Drummerbot."),
    "local_time": (Arguments, "Read this device's current date, time and time zone."),
    "device_status": (DeviceStatus, "Read the requested CPU, memory, disk, battery or overall system status."),
    "personal_profile": (ProfileLookup, "Look up the requested household facts or preferences. Use user_ fields for the current speaker."),
}


def tool_definitions():
    return [
        {"type": "function", "name": name, "description": description,
         "parameters": schema.model_json_schema(), "strict": True}
        for name, (schema, description) in FUNCTIONS.items()
    ]


def profile_lookup(fields, role, spoken_name):
    profile = household_profile()
    if profile is None:
        return "The personal profile is unavailable. Ask for any detail needed for this request."
    if role in {None, "default"} and spoken_name:
        matches = [r for r, (key, _) in ROLES.items()
                   if isinstance(profile.get(key), str) and profile[key].casefold() == spoken_name.casefold()]
        role = matches[0] if len(matches) == 1 else None
    elif role == "default":
        role = "owner"
    result = {}
    for field in fields:
        if field in {"home", "home_neighborhood", "temperature_unit", "distance_unit", "clock_format"} or role == "owner":
            result[field] = profile.get(field)
        elif role is None:
            result["speaker_clarification"] = "Ask who is speaking before answering the personal part."
        elif field == "home_address":
            result[field] = profile.get(field)
        elif field.startswith("user_"):
            result[field] = profile.get(field.replace("user_", role + "_", 1))
        elif role == "partner" and field.startswith("partner_"):
            result[field] = "partner" if field == "partner_relationship" else profile.get(field.replace("partner_", "user_", 1))
        elif role == "partner" and field.startswith("child_"):
            result[field] = profile.get(field)
        else:
            result[field] = None
    return json.dumps(result, ensure_ascii=False)


def run_tool(name: str, arguments: str, spotify: SpotifyService | None,
             speaker_role: Role | Literal["default"] | None = "default") -> str:
    if name not in FUNCTIONS:
        return "This assistant does not have that tool."
    try:
        args = FUNCTIONS[name][0].model_validate_json(arguments)
    except ValidationError:
        return "The tool arguments were invalid. Clarify the missing or incorrect detail."

    if name == "local_time":
        now = datetime.now().astimezone()
        if (household_profile() or {}).get("clock_format") == "12h":
            clock = now.strftime("%I:%M %p").lstrip("0")
        else:
            clock = now.strftime("%H:%M")
        return f"{now:%A, %B %d, %Y} at {clock} {now:%Z}"
    if isinstance(args, DeviceStatus):
        return SystemInfo().get_system_info(args.metric)
    if isinstance(args, ProfileLookup):
        return profile_lookup(args.fields, speaker_role, args.spoken_name)
    if not spotify or not spotify.has_authorization():
        return "Spotify is not linked. Use Connect Spotify in the voice assistant, then ask again."

    try:
        if isinstance(args, Volume):
            return spotify.control_volume(args.action, args.percent, args.device_name)
        target = {"device_name": args.device_name} if args.device_name is not None else {}
        if isinstance(args, Play):
            if args.kind == "artist":
                return spotify.search_and_play_artist(args.query, **target)
            return spotify.play_track(args.query, **target)
        controls = {
            "transfer": spotify.transfer_playback,
            "resume": spotify.resume_playback, "pause": spotify.pause_playback,
            "next": spotify.next_track, "previous": spotify.previous_track,
            "now_playing": spotify.get_now_playing,
        }
        return controls[args.action](**target)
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
            return "Spotify couldn't find the requested player or music on Drummerbot."
        if exc.http_status == 429:
            return "Spotify is rate limiting requests. Wait a moment before asking again."
    except RequestException:
        pass
    if isinstance(args, Volume):
        return "Spotify didn't confirm the volume. Check the current volume before repeating a change."
    return "Spotify did not confirm the result. Check playback before repeating the request."
