"""Spotify playback on the user's Spotify Connect player."""

import json
import logging
import os
import socket
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

import spotipy
from spotipy.cache_handler import CacheFileHandler
from spotipy.exceptions import SpotifyException
from spotipy.oauth2 import SpotifyOAuth
from voice_assistant.features.spotify_output import OutputUnavailable, SPEAKER

SCOPES = "user-modify-playback-state user-read-playback-state user-read-currently-playing"
logger = logging.getLogger(__name__)


def _spoken_device_name(name):
    return "".join(char for char in name.casefold() if char.isalnum())


def _destination(device):
    return SPEAKER if _spoken_device_name(device["name"]) == _spoken_device_name(SPEAKER) else f"{SPEAKER} over Bluetooth"


def _local_player(devices):
    host = socket.gethostname().casefold()
    matches = [d for d in devices if (d.get("name") or "").casefold() == host
               and (d.get("type") or "").casefold() == "computer" and d.get("id") and not d.get("is_restricted")]
    return matches[0] if len(matches) == 1 else None


class SpotifyNotConnected(Exception):
    pass


def _write_private_json(path, data):
    temp = NamedTemporaryFile(mode="w", dir=path.parent, prefix=path.name + ".", suffix=".tmp",
                              delete=False, encoding="utf-8")
    try:
        with temp:
            json.dump(data, temp)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


class SpotifyCache(CacheFileHandler):
    def save_token_to_cache(self, token_info):
        _write_private_json(Path(self.cache_path), token_info)


class CachedUserToken:
    """Refresh an authorized user's token without ever prompting on the server."""

    def __init__(self, oauth):
        self.oauth = oauth
        self.lock = Lock()

    def get_access_token(self, as_dict=False):
        with self.lock:
            token = self.oauth.validate_token(self.oauth.cache_handler.get_cached_token())
        if not token:
            raise SpotifyNotConnected()
        return token if as_dict else token["access_token"]


class SpotifyService:
    def __init__(self, client_id=None, client_secret=None, redirect_uri=None, cache_path=None, *, bluetooth=None):
        self.client_id = client_id or os.getenv("SPOTIFY_CLIENT_ID")
        self.client_secret = client_secret or os.getenv("SPOTIFY_CLIENT_SECRET")
        if not self.client_id or not self.client_secret:
            raise ValueError("Spotify credentials not found. Set SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET.")
        self.redirect_uri = redirect_uri or os.getenv("SPOTIFY_REDIRECT_URI", "http://127.0.0.1:7860/callback")
        self.cache_path = str(cache_path or Path.cwd() / ".spotify_cache")
        self.oauth = SpotifyOAuth(
            client_id=self.client_id, client_secret=self.client_secret,
            redirect_uri=self.redirect_uri, scope=SCOPES, cache_handler=SpotifyCache(cache_path=self.cache_path),
            open_browser=False, requests_timeout=6,
        )
        self.sp = spotipy.Spotify(
            auth_manager=CachedUserToken(self.oauth), requests_timeout=6, retries=0, status_retries=0,
        )
        self._volume_lock = Lock()
        self.bluetooth = bluetooth
        self._device_path = Path(self.cache_path + ".device.json")
        self._device_lock = Lock()

    def _saved_device_id(self):
        try:
            data = json.loads(self._device_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if isinstance(data, dict) and data.get("name") == SPEAKER:
            device_id = data.get("id")
            if (isinstance(device_id, str) and 0 < len(device_id) <= 256
                    and device_id.strip() == device_id and device_id.isprintable()):
                return device_id
        return None

    def _remember_device(self, device_id):
        with self._device_lock:
            if self._saved_device_id() != device_id:
                try:
                    _write_private_json(self._device_path, {"name": SPEAKER, "id": device_id})
                except OSError:
                    logger.warning("Could not save the Spotify speaker preference.")

    def forget_saved_device(self, *, expected_id=None):
        with self._device_lock:
            if expected_id is None or self._saved_device_id() == expected_id:
                try:
                    self._device_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Could not clear the saved Spotify speaker ID.")

    def has_authorization(self):
        cached = self.oauth.cache_handler.get_cached_token() or {}
        return bool(cached.get("refresh_token") and
                    set(SCOPES.split()).issubset((cached.get("scope") or "").split()))

    def search_track(self, query, limit=1):
        items = self.sp.search(q=query, type="track", limit=limit)["tracks"]["items"]
        if items:
            track = items[0]
            return {
                "uri": track["uri"], "name": track["name"], "artist": track["artists"][0]["name"],
                "album": track["album"]["name"], "id": track["id"],
            }
        return None

    def _playback_device(self, device_name=None, *, connect=False):
        device, issue = self._find_device(device_name, connect=connect)
        if issue:
            return None, issue
        if not device.get("id") or device.get("is_restricted"):
            return None, f"Spotify can't control playback on {SPEAKER}."
        return device, None

    def play_track(self, query, device_name=None):
        device, issue = self._playback_device(device_name, connect=True)
        if issue:
            return issue
        track = self.search_track(query)
        if not track:
            return f"Spotify found no track matching {query}."
        device, issue = self._start_on_speaker(device, lambda d: self.sp.start_playback(device_id=d["id"], uris=[track["uri"]]))
        return issue or f"Now playing {track['name']} by {track['artist']} on {_destination(device)}."

    def search_and_play_artist(self, artist_name, device_name=None):
        device, issue = self._playback_device(device_name, connect=True)
        if issue:
            return issue
        artists = self.sp.search(q=artist_name, type="artist", limit=1)["artists"]["items"]
        if not artists:
            return f"Spotify found no artist matching {artist_name}."
        artist = artists[0]
        device, issue = self._start_on_speaker(device, lambda d: self.sp.start_playback(device_id=d["id"], context_uri=artist["uri"]))
        return issue or f"Playing music by {artist['name']} on {_destination(device)}."

    def transfer_playback(self, device_name=None, *, play=False):
        device, issue = self._playback_device(device_name, connect=True)
        if issue:
            return issue
        if device.get("is_active") and not play:
            return f"Spotify is on {_destination(device)}."

        def transfer(target):
            if not target.get("is_active"):
                self.sp.transfer_playback(target["id"], force_play=play)
            elif play:
                self.sp.start_playback(device_id=target["id"])

        device, issue = self._start_on_speaker(device, transfer)
        if issue:
            return issue
        return f"Playing Spotify on {_destination(device)}." if play else f"Switched Spotify to {_destination(device)}."

    def _start_on_speaker(self, device, start):
        try:
            start(device)
            return device, None
        except SpotifyException as exc:
            # Only an explicit device-not-found response proves playback never started.
            reason = f"{exc.reason or ''} {exc.msg}".casefold().replace("_", " ")
            missing_device = "device not found" in reason or "no active device" in reason
            if (exc.http_status != 404 or not missing_device or not self.bluetooth
                    or _spoken_device_name(device["name"]) != _spoken_device_name(SPEAKER)):
                raise
        # An offline Cast player can return 404 and come back with the same ID.
        # Keep its saved identity and use Bluetooth for this request.
        fallback, issue = self._bluetooth_device(self.sp.devices()["devices"], connect=True)
        if not issue:
            start(fallback)
        return fallback, issue

    def resume_playback(self, device_name=None):
        return self.transfer_playback(device_name, play=True)

    def _active_command(self, command, confirmation, device_name):
        device, issue = self._playback_device(device_name)
        if issue:
            return issue
        if not device.get("is_active"):
            return f"Spotify isn't active on {SPEAKER}."
        command(device_id=device["id"])
        return f"{confirmation} on {SPEAKER}."

    def pause_playback(self, device_name=None):
        return self._active_command(self.sp.pause_playback, "Paused playback", device_name)

    def next_track(self, device_name=None):
        return self._active_command(self.sp.next_track, "Skipped to next track", device_name)

    def previous_track(self, device_name=None):
        return self._active_command(self.sp.previous_track, "Playing previous track", device_name)

    def _find_device(self, device_name, *, connect=False):
        target = _spoken_device_name(SPEAKER)
        if device_name is not None and _spoken_device_name(device_name) != target:
            return None, f"This assistant plays Spotify on {SPEAKER}."
        devices = self.sp.devices()["devices"]
        for attempt in range(2 if connect and self.bluetooth else 1):
            if attempt:
                time.sleep(0.35)
                devices = self.sp.devices()["devices"]
            matches = [d for d in devices if _spoken_device_name(d.get("name") or "") == target]
            if len(matches) > 1:
                self.forget_saved_device()
                return None, f"Several Spotify players are named {SPEAKER}. Give them distinct names in Spotify."
            if matches:
                return self._listed_device(matches[0], devices, connect)
        saved_id = self._saved_device_id()
        if self.bluetooth or saved_id:
            # A Connect session can still be reachable while missing from the device picker.
            current = (self.sp.current_playback() or {}).get("device") or {}
            listed_ids = {d.get("id") for d in devices}
            if (current.get("id") and current["id"] not in listed_ids
                    and _spoken_device_name(current.get("name") or "") == target):
                return self._listed_device({**current, "is_active": True}, devices, connect)
            if saved_id:
                if current.get("id") == saved_id or saved_id in listed_ids:
                    # Spotify now associates this ID with a differently named player.
                    self.forget_saved_device(expected_id=saved_id)
                elif connect:
                    return {"id": saved_id, "name": SPEAKER, "is_active": False}, None
        return self._bluetooth_device(devices, connect=connect)

    def _listed_device(self, speaker, devices, connect):
        if not speaker.get("id") or speaker.get("is_restricted"):
            self.forget_saved_device()
            if connect and self.bluetooth:
                return self._bluetooth_device(devices, connect=True)
            return speaker, None
        self._remember_device(speaker["id"])
        if not connect and not speaker.get("is_active") and self.bluetooth:
            local = _local_player(devices)
            if local and local.get("is_active"):
                try:
                    self.bluetooth.prepare(connect=False)
                    return local, None
                except OutputUnavailable:
                    pass
        return speaker, None

    def _bluetooth_device(self, devices, *, connect):
        if self.bluetooth is None:
            return None, f"Spotify can't see {SPEAKER}."
        try:
            self.bluetooth.prepare(connect=connect)
        except OutputUnavailable as exc:
            return None, str(exc)
        # The native Spotify desktop client is a valid transport only after its
        # own audio stream has been verified all the way to the Bluetooth speaker.
        for attempt in range(3 if connect else 1):
            if attempt:
                time.sleep(0.4)
                devices = self.sp.devices()["devices"]
            local = _local_player(devices)
            if local:
                return local, None
        return None, f"Open this account in the Spotify desktop app so I can play it on {SPEAKER}."

    def control_volume(self, action, percent=None, device_name=None):
        if action == "set" and percent is None:
            return "What volume percentage would you like?"
        with self._volume_lock:
            device, issue = self._find_device(device_name)
            if issue:
                return issue
            name = SPEAKER
            current = device.get("volume_percent")
            if action == "get":
                if current is None:
                    return f"Spotify doesn't report the current volume on {name}."
                return f"{name} is at {current}% volume."
            if not device.get("id") or device.get("is_restricted") or device.get("supports_volume") is False:
                return f"Spotify can't change the volume on {name}. Use that player's own volume control."
            if action in ("increase", "decrease"):
                if current is None:
                    return f"Spotify doesn't report the current volume on {name}. What percentage should I set it to?"
                step = 5 if percent is None else percent
                percent = current + (step if action == "increase" else -step)
            elif action != "set":
                raise ValueError("Unknown Spotify volume action")
            level = max(0, min(100, percent))
            if level == current:
                return f"{name} is already at {level}% volume."
            self.sp.volume(level, device_id=device["id"])
            return f"Set volume to {level}% on {name}."

    def set_volume(self, volume_percent):
        return self.control_volume("set", volume_percent)

    def _current_track(self, device_id):
        playback = self.sp.current_playback()
        item = (playback or {}).get("item")
        if not item or (playback.get("device") or {}).get("id") != device_id:
            return None
        artists = item.get("artists") or []
        return {
            "name": item["name"], "artist": artists[0]["name"] if artists else "",
            "is_playing": playback["is_playing"],
        }

    def get_current_playback(self):
        device, issue = self._playback_device()
        return self._current_track(device["id"]) if not issue else None

    def get_now_playing(self, device_name=None):
        device, issue = self._playback_device(device_name)
        if issue:
            return issue
        playback = self._current_track(device["id"]) if device.get("is_active") else None
        if not playback:
            return f"Nothing is currently playing on {SPEAKER}."
        state = "playing" if playback["is_playing"] else "paused"
        artist = f" by {playback['artist']}" if playback["artist"] else ""
        return f"{playback['name']}{artist} is {state} on {_destination(device)}."
