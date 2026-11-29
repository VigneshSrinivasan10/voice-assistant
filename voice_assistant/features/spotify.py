"""Spotify playback on the user's Spotify Connect player."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

import spotipy
from spotipy.cache_handler import CacheFileHandler
from spotipy.oauth2 import SpotifyOAuth

SCOPES = "user-modify-playback-state user-read-playback-state user-read-currently-playing"


def _spoken_device_name(name):
    return "".join(char for char in name.casefold() if char.isalnum())


class SpotifyNotConnected(Exception):
    pass


class SpotifyCache(CacheFileHandler):
    def save_token_to_cache(self, token_info):
        path = Path(self.cache_path)
        temp = NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8")
        try:
            with temp:
                json.dump(token_info, temp)
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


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
    def __init__(self, client_id=None, client_secret=None, redirect_uri=None, cache_path=None):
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

    def _playback_device(self):
        devices = [d for d in self.sp.devices()["devices"] if d.get("id") and not d.get("is_restricted")]
        for device in devices:
            if device.get("is_active"):
                return device["id"], None
        if len(devices) == 1:
            return devices[0]["id"], None
        if devices:
            return None, "Select a player in Spotify so I know which device to use."
        return None, "No active Spotify devices found. Open Spotify on the device you want to use."

    def play_track(self, query):
        device, issue = self._playback_device()
        if issue:
            return issue
        track = self.search_track(query)
        if not track:
            return f"Spotify found no track matching {query}."
        self.sp.start_playback(device_id=device, uris=[track["uri"]])
        return f"Now playing {track['name']} by {track['artist']}"

    def search_and_play_artist(self, artist_name):
        device, issue = self._playback_device()
        if issue:
            return issue
        artists = self.sp.search(q=artist_name, type="artist", limit=1)["artists"]["items"]
        if not artists:
            return f"Spotify found no artist matching {artist_name}."
        artist = artists[0]
        self.sp.start_playback(device_id=device, context_uri=artist["uri"])
        return f"Playing music by {artist['name']}"

    def pause_playback(self):
        self.sp.pause_playback()
        return "Paused playback"

    def resume_playback(self):
        self.sp.start_playback()
        return "Resumed playback"

    def next_track(self):
        self.sp.next_track()
        return "Skipped to next track"

    def previous_track(self):
        self.sp.previous_track()
        return "Playing previous track"

    def _volume_device(self, device_name):
        devices = self.sp.devices()["devices"]
        if device_name is None:
            matches = [device for device in devices if device.get("is_active")]
            missing = "Choose a player in Spotify or tell me the speaker's name."
        else:
            key = _spoken_device_name(device_name)
            matches = [device for device in devices if key and _spoken_device_name(device.get("name") or "") == key]
            missing = f"Spotify can't see a player named {device_name}. Check its name in Spotify's device picker."
        if not matches:
            return None, missing
        if len(matches) > 1:
            return None, "Several Spotify players match. Select the one you want in Spotify, then ask for the active player."
        return matches[0], None

    def control_volume(self, action, percent=None, device_name=None):
        if action == "set" and percent is None:
            return "What volume percentage would you like?"
        with self._volume_lock:
            device, issue = self._volume_device(device_name)
            if issue:
                return issue
            name = device.get("name") or "the Spotify player"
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

    def get_current_playback(self):
        playback = self.sp.current_playback()
        item = (playback or {}).get("item")
        if not item:
            return None
        artists = item.get("artists") or []
        return {
            "name": item["name"], "artist": artists[0]["name"] if artists else "",
            "is_playing": playback["is_playing"],
        }

    def get_now_playing(self):
        playback = self.get_current_playback()
        if not playback:
            return "Nothing is currently playing on Spotify."
        state = "playing" if playback["is_playing"] else "paused"
        artist = f" by {playback['artist']}" if playback["artist"] else ""
        return f"Currently {state}: {playback['name']}{artist}"
