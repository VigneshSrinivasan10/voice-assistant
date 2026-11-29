"""
Unit tests for Spotify integration.

Run with: pytest tests/test_spotify.py -v
"""
import json
from pathlib import Path

import pytest
from unittest.mock import Mock, patch
from spotipy.exceptions import SpotifyException
from voice_assistant.features.spotify import SpotifyService
from voice_assistant.features.spotify import PICKER_HELP


def playing_sample(device_id, position, uri="spotify:track:example"):
    return {"device": {"id": device_id}, "is_playing": True, "progress_ms": position, "item": {"uri": uri}}


@pytest.fixture
def player(tmp_path):
    service = SpotifyService("test", "test", cache_path=tmp_path / "cache")
    service.sp = Mock()
    service.sp.devices.return_value = {"devices": [
        {"id": "other", "name": "Kitchen", "is_active": False},
        {"id": "home", "name": "Drummerbot", "is_active": True},
    ]}
    service.sp.current_playback.return_value = {"device": {"id": "home"}, "is_playing": True}
    return service


class TestSpotifyService:
    """Test SpotifyService functionality."""

    @patch('voice_assistant.features.spotify.spotipy.Spotify')
    @patch('voice_assistant.features.spotify.SpotifyOAuth')
    def test_initialization_with_credentials(self, mock_oauth, mock_spotify):
        """Test service initializes with valid credentials."""
        service = SpotifyService(
            client_id="test_id",
            client_secret="test_secret"
        )
        assert service.client_id == "test_id"
        assert service.client_secret == "test_secret"
        assert service.sp is not None

    def test_initialization_without_credentials(self):
        """Test service raises error without credentials."""
        with patch.dict('os.environ', {}, clear=True):
            with pytest.raises(ValueError, match="Spotify credentials not found"):
                SpotifyService()

    @patch('voice_assistant.features.spotify.spotipy.Spotify')
    @patch('voice_assistant.features.spotify.SpotifyOAuth')
    def test_search_track_found(self, mock_oauth, mock_spotify):
        """Test searching for a track that exists."""
        service = SpotifyService(client_id="test", client_secret="test")

        # Mock search results
        service.sp.search = Mock(return_value={
            'tracks': {
                'items': [{
                    'uri': 'spotify:track:123',
                    'name': 'Test Song',
                    'artists': [{'name': 'Test Artist'}],
                    'album': {'name': 'Test Album'},
                    'id': '123'
                }]
            }
        })

        result = service.search_track("test song")

        assert result is not None
        assert result['name'] == 'Test Song'
        assert result['artist'] == 'Test Artist'
        assert result['uri'] == 'spotify:track:123'

    @patch('voice_assistant.features.spotify.spotipy.Spotify')
    @patch('voice_assistant.features.spotify.SpotifyOAuth')
    def test_search_track_not_found(self, mock_oauth, mock_spotify):
        """Test searching for a track that doesn't exist."""
        service = SpotifyService(client_id="test", client_secret="test")

        service.sp.search = Mock(return_value={'tracks': {'items': []}})

        result = service.search_track("nonexistent song")

        assert result is None

    @patch('voice_assistant.features.spotify.spotipy.Spotify')
    @patch('voice_assistant.features.spotify.SpotifyOAuth')
    def test_play_track_success(self, mock_oauth, mock_spotify, tmp_path):
        """Test playing a track successfully."""
        service = SpotifyService(client_id="test", client_secret="test", cache_path=tmp_path / "cache")

        # Mock devices and search
        service.sp.devices = Mock(return_value={'devices': [{'id': 'device123', 'name': 'Drummerbot'}]})
        service.sp.search = Mock(return_value={
            'tracks': {
                'items': [{
                    'uri': 'spotify:track:123',
                    'name': 'Test Song',
                    'artists': [{'name': 'Test Artist'}],
                    'album': {'name': 'Test Album'},
                    'id': '123'
                }]
            }
        })
        service.sp.start_playback = Mock()
        service.sp.current_playback.side_effect = [playing_sample("device123", ms, "spotify:track:123") for ms in (0, 650)]

        response = service.play_track("test song")

        assert "Now playing Test Song by Test Artist" in response
        service.sp.start_playback.assert_called_once_with(device_id='device123', uris=['spotify:track:123'])

    @patch('voice_assistant.features.spotify.spotipy.Spotify')
    @patch('voice_assistant.features.spotify.SpotifyOAuth')
    def test_play_track_no_devices(self, mock_oauth, mock_spotify, tmp_path):
        """Test playing when no devices are available."""
        service = SpotifyService(client_id="test", client_secret="test", cache_path=tmp_path / "cache")

        service.sp.devices = Mock(return_value={'devices': []})
        service.sp.current_playback.return_value = None

        response = service.play_track("test song")

        assert response == PICKER_HELP
        service.sp.start_playback.assert_not_called()

    @pytest.mark.parametrize("method,api,reply", [
        ("pause_playback", "pause_playback", "Paused playback"),
        ("resume_playback", "start_playback", "Playing Spotify"),
        ("next_track", "next_track", "Skipped to next track"),
        ("previous_track", "previous_track", "Playing previous track"),
    ])
    def test_playback_control(self, player, method, api, reply):
        if method == "resume_playback":
            player.sp.current_playback.side_effect = [playing_sample("home", ms) for ms in (0, 650)]
        assert getattr(player, method)() == f"{reply} on Drummerbot."
        getattr(player.sp, api).assert_called_once_with(device_id="home")

    def test_get_now_playing(self, player):
        player.sp.current_playback.return_value = {
            'device': {'id': 'home'},
            'item': {
                'name': 'Current Song',
                'artists': [{'name': 'Current Artist'}]
            },
            'is_playing': True
        }
        assert player.get_now_playing() == "Current Song by Current Artist is playing on Drummerbot."
        player.sp.current_playback.return_value['device']['id'] = 'other'
        assert player.get_now_playing() == "Nothing is currently playing on Drummerbot."


@pytest.fixture
def volume_player(tmp_path):
    player = SpotifyService("test", "test", cache_path=tmp_path / "cache")
    player.sp = Mock(spec=["devices", "volume"])
    player.sp.devices.return_value = {"devices": [
        {"id": "pc", "name": "Laptop", "is_active": False, "volume_percent": 70},
        {"id": "speaker", "name": "Drummerbot", "is_active": True, "supports_volume": True, "volume_percent": 12},
    ]}
    return player


@pytest.mark.parametrize("action,amount,current,wanted", [
    ("decrease", None, 12, 7), ("increase", None, 0, 5),
    ("increase", 10, 98, 100), ("decrease", 10, 2, 0), ("set", 0, None, 0),
])
def test_volume_targets_drummerbot(volume_player, action, amount, current, wanted):
    volume_player.sp.devices.return_value["devices"][1]["volume_percent"] = current
    reply = volume_player.control_volume(action, amount)
    assert reply == f"Set volume to {wanted}% on Drummerbot."
    volume_player.sp.volume.assert_called_once_with(wanted, device_id="speaker")


def test_volume_reads_and_noop_leave_player_alone(volume_player):
    assert volume_player.control_volume("get", device_name="Drummer Bot") == "Drummerbot is at 12% volume."
    assert "already at 12%" in volume_player.set_volume(12)
    assert "What volume percentage" in volume_player.control_volume("set")
    volume_player.sp.volume.assert_not_called()


@pytest.mark.parametrize("update,action,expected", [
    ({"supports_volume": False}, "set", "own volume control"),
    ({"is_restricted": True}, "increase", "own volume control"),
    ({"id": None}, "set", "own volume control"),
    ({"volume_percent": None}, "increase", "What percentage"),
    ({"volume_percent": None}, "get", "doesn't report"),
])
def test_unavailable_volume_on_active_player(volume_player, update, action, expected):
    volume_player.sp.devices.return_value["devices"][1].update(update)
    assert expected in volume_player.control_volume(action, 15)
    volume_player.sp.volume.assert_not_called()


def test_missing_or_ambiguous_volume_target_keeps_other_player_alone(volume_player):
    assert "This assistant plays Spotify on Drummerbot." == volume_player.control_volume("set", 15, "Office")
    volume_player.sp.devices.return_value["devices"].append({"id": "another", "name": "Drummer Bot"})
    assert "Several Spotify players" in volume_player.control_volume("set", 15, "drummerbot")
    volume_player.sp.volume.assert_not_called()


@pytest.fixture
def desktop_player(player, monkeypatch):
    monkeypatch.setattr("voice_assistant.features.spotify.time.sleep", lambda _: None)
    player.picker = Mock(return_value=False)
    player.sp.devices.return_value = {"devices": [{"id": "pc", "name": "This-PC", "type": "Computer", "is_active": True}]}
    player.sp.current_playback.return_value = {"device": {"id": "pc", "name": "This-PC"}, "is_playing": False}
    return player


def test_disconnected_cast_is_selected_in_spotify_picker(desktop_player):
    p = desktop_player
    cast = {"id": "cast", "name": "Drummerbot (Google Cast)", "type": "CastAudio", "is_active": False}
    p.picker.return_value = True
    p.sp.devices.side_effect = [{"devices": []}, {"devices": []}, {"devices": [cast]}, {"devices": [{**cast, "is_active": True}]}]
    p.sp.current_playback.side_effect = [None, None, playing_sample("cast", 0), playing_sample("cast", 650)]
    assert p.resume_playback() == "Playing Spotify on Drummerbot."
    p.picker.assert_called_once_with("Drummerbot")
    p.sp.transfer_playback.assert_not_called()
    p.sp.start_playback.assert_called_once_with(device_id="cast")
    assert p._saved_device_id() == "cast"


def test_current_connect_session_can_be_missing_from_picker(desktop_player):
    p = desktop_player
    p.sp.current_playback.side_effect = [{"device": {"id": "cast", "name": "Drummerbot"}, "is_playing": True},
                                         playing_sample("cast", 0), playing_sample("cast", 650)]
    assert p.resume_playback() == "Playing Spotify on Drummerbot."
    p.sp.start_playback.assert_called_once_with(device_id="cast")
    p.picker.assert_not_called()


def test_fresh_assistant_uses_private_cast_id(desktop_player):
    p = desktop_player
    devices = p.sp.devices.return_value["devices"]
    devices.append({"id": "cast-1", "name": "Drummer Bot", "type": "CastAudio", "is_active": True})
    assert p.transfer_playback() == "Spotify is on Drummerbot."
    path = Path(p.cache_path + ".device.json")
    assert json.loads(path.read_text()) == {"name": "Drummerbot", "id": "cast-1"}
    assert path.stat().st_mode & 0o777 == 0o600
    devices.pop()
    restarted = SpotifyService("test", "test", cache_path=p.cache_path, picker=p.picker)
    restarted.sp = p.sp
    p.sp.current_playback.side_effect = [None, playing_sample("cast-1", 0), playing_sample("cast-1", 650)]
    assert restarted.resume_playback() == "Playing Spotify on Drummerbot."
    p.sp.transfer_playback.assert_called_once_with("cast-1", force_play=True)
    p.picker.assert_not_called()


def test_expired_cast_id_recovers_once_in_picker(desktop_player):
    p = desktop_player
    p._remember_device("expired")
    p.picker.return_value = True
    cast = {"id": "new", "name": "Drummerbot", "is_active": True}
    p.sp.devices.side_effect = [{"devices": []}, {"devices": [cast]}]
    p.sp.current_playback.side_effect = [None, playing_sample("new", 0), playing_sample("new", 650)]
    p.sp.transfer_playback.side_effect = SpotifyException(404, -1, "Device not found")
    assert p.resume_playback() == "Playing Spotify on Drummerbot."
    p.picker.assert_called_once_with("Drummerbot")
    p.sp.transfer_playback.assert_called_once_with("expired", force_play=True)
    p.sp.start_playback.assert_called_once_with(device_id="new")
    assert p._saved_device_id() == "new"


def test_reassigned_id_cannot_target_another_player(desktop_player):
    p = desktop_player
    p._remember_device("pc")
    p.sp.current_playback.return_value = {"device": {"id": "pc", "name": "Drummerbot"}}
    assert p.resume_playback() == PICKER_HELP
    assert p._saved_device_id() is None
    p.sp.transfer_playback.assert_not_called()
    p.sp.start_playback.assert_not_called()


@pytest.mark.parametrize("status,message", [(429, "Rate limited"), (404, "Track unavailable"), (503, "Unavailable")])
def test_uncertain_connect_failure_does_not_repeat_playback(desktop_player, status, message):
    p = desktop_player
    p.sp.devices.return_value["devices"].append({"id": "cast", "name": "Drummerbot", "is_active": True})
    p.sp.start_playback.side_effect = SpotifyException(status, -1, message)
    with pytest.raises(SpotifyException):
        p.resume_playback()
    p.sp.start_playback.assert_called_once_with(device_id="cast")
    p.picker.assert_not_called()


def test_unavailable_picker_and_other_active_device_are_not_success(desktop_player):
    p = desktop_player
    assert p.resume_playback() == PICKER_HELP
    p.sp.transfer_playback.assert_not_called()
    p.sp.start_playback.assert_not_called()
    p.sp.devices.return_value["devices"].append({"id": "cast", "name": "Drummerbot", "is_active": False})
    assert "hasn't confirmed playback" in p.resume_playback()
    p.sp.transfer_playback.assert_called_once_with("cast", force_play=True)
    p.sp.start_playback.assert_not_called()


@pytest.mark.parametrize("reported_playing,recovers", [(True, True), (True, False), (False, True)])
def test_frozen_cast_resumes_same_album_track_once(desktop_player, reported_playing, recovers):
    p = desktop_player
    p.sp.devices.return_value = {"devices": [{"id": "cast", "name": "Drummerbot", "is_active": True}]}
    stuck = {**playing_sample("cast", 5811), "is_playing": reported_playing, "context": {"type": "album", "uri": "spotify:album:example"}}
    after = [playing_sample("cast", 5811), playing_sample("cast", 6511)] if recovers else [stuck] * 7
    p.sp.current_playback.side_effect = [stuck] * 7 + after
    reply = p.resume_playback()
    assert ("Playing Spotify" if recovers else "hasn't confirmed playback") in reply
    assert p.sp.start_playback.call_count == 2
    p.sp.start_playback.assert_called_with(device_id="cast", context_uri="spotify:album:example",
                                         offset={"uri": "spotify:track:example"}, position_ms=5811)
    p.sp.seek_track.assert_not_called()


def test_frozen_cast_preserves_queue_and_respects_manual_pause(desktop_player):
    p = desktop_player
    p.sp.devices.return_value = {"devices": [{"id": "cast", "name": "Drummerbot", "is_active": True}]}
    stuck = playing_sample("cast", 5000)
    p.sp.current_playback.side_effect = [stuck] * 7 + [stuck, playing_sample("cast", 5650)]
    assert "Playing Spotify" in p.resume_playback()
    p.sp.start_playback.assert_called_with(device_id="cast", position_ms=5000)
    assert p.sp.start_playback.call_count == 2
    p.sp.current_playback.side_effect = [stuck] * 6 + [{**stuck, "is_playing": False}]
    assert "hasn't confirmed playback" in p.resume_playback()
    assert p.sp.start_playback.call_count == 3


def test_private_token_cache_preserves_previous_token_on_failure(tmp_path):
    from voice_assistant.features.spotify import SpotifyCache

    path = tmp_path / "spotify-cache"
    cache = SpotifyCache(cache_path=str(path))
    token = {"refresh_token": "test-only"}
    cache.save_token_to_cache(token)
    assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(TypeError):
        cache.save_token_to_cache({"invalid": object()})
    assert cache.get_cached_token() == token
    assert list(tmp_path.iterdir()) == [path]
