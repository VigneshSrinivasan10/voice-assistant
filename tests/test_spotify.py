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
from voice_assistant.features.spotify_output import OutputUnavailable
from voice_assistant.routing import SpotifyHandler


@pytest.fixture
def player(tmp_path):
    service = SpotifyService("test", "test", cache_path=tmp_path / "cache")
    service.sp = Mock()
    service.sp.devices.return_value = {"devices": [
        {"id": "other", "name": "Kitchen", "is_active": False},
        {"id": "home", "name": "Drummerbot", "is_active": True},
    ]}
    service.sp.current_playback.return_value = None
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

        response = service.play_track("test song")

        assert "Now playing Test Song by Test Artist" in response
        service.sp.start_playback.assert_called_once_with(device_id='device123', uris=['spotify:track:123'])

    @patch('voice_assistant.features.spotify.spotipy.Spotify')
    @patch('voice_assistant.features.spotify.SpotifyOAuth')
    def test_play_track_no_devices(self, mock_oauth, mock_spotify, tmp_path):
        """Test playing when no devices are available."""
        service = SpotifyService(client_id="test", client_secret="test", cache_path=tmp_path / "cache")

        service.sp.devices = Mock(return_value={'devices': []})

        response = service.play_track("test song")

        assert "can't see Drummerbot" in response
        service.sp.start_playback.assert_not_called()

    @pytest.mark.parametrize("method,api,reply", [
        ("pause_playback", "pause_playback", "Paused playback"),
        ("resume_playback", "start_playback", "Playing Spotify"),
        ("next_track", "next_track", "Skipped to next track"),
        ("previous_track", "previous_track", "Playing previous track"),
    ])
    def test_playback_control(self, player, method, api, reply):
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
    monkeypatch.setattr("voice_assistant.features.spotify.socket.gethostname", lambda: "This-PC")
    monkeypatch.setattr("voice_assistant.features.spotify.time.sleep", lambda _: None)
    player.bluetooth = Mock(spec=["prepare"])
    player.sp.devices.return_value = {"devices": [
        {"id": "other", "name": "Another-PC", "type": "Computer", "is_active": True},
        {"id": "pc", "name": "This-PC", "type": "Computer", "is_active": False},
    ]}
    return player


def test_each_play_checks_connect_before_bluetooth(desktop_player):
    p = desktop_player
    assert p.resume_playback() == "Playing Spotify on Drummerbot over Bluetooth."
    p.bluetooth.prepare.assert_called_once_with(connect=True)
    p.sp.transfer_playback.assert_called_once_with("pc", force_play=True)
    assert not Path(p.cache_path + ".device.json").exists()
    p.sp.devices.return_value["devices"].append({"id": "home", "name": "Drummer Bot", "is_active": False})
    assert p.resume_playback() == "Playing Spotify on Drummerbot."
    assert p.bluetooth.prepare.call_count == 1
    p.sp.transfer_playback.assert_called_with("home", force_play=True)


def test_current_connect_session_can_be_missing_from_picker(desktop_player):
    p = desktop_player
    p.sp.current_playback.return_value = {"device": {"id": "home", "name": "Drummerbot"}}
    assert p.resume_playback() == "Playing Spotify on Drummerbot."
    p.sp.start_playback.assert_called_once_with(device_id="home")
    p.bluetooth.prepare.assert_not_called()


def test_a_fresh_assistant_uses_the_private_cast_id_when_spotify_omits_the_speaker(desktop_player):
    p = desktop_player
    devices = p.sp.devices.return_value["devices"]
    devices.append({"id": "cast-1", "name": "Drummer Bot", "type": "CastAudio", "is_active": True})
    assert p.transfer_playback() == "Spotify is on Drummerbot."
    path = Path(p.cache_path + ".device.json")
    assert json.loads(path.read_text()) == {"name": "Drummerbot", "id": "cast-1"}
    assert path.stat().st_mode & 0o777 == 0o600

    devices.pop()
    restarted = SpotifyService("test", "test", cache_path=p.cache_path, bluetooth=p.bluetooth)
    restarted.sp = p.sp
    assert restarted.resume_playback() == "Playing Spotify on Drummerbot."
    p.sp.transfer_playback.assert_called_once_with("cast-1", force_play=True)
    p.bluetooth.prepare.assert_not_called()


def test_offline_bluetooth_fallback_preserves_saved_cast_for_next_play(desktop_player):
    p = desktop_player
    devices = p.sp.devices.return_value["devices"]
    devices.append({"id": "home", "name": "Drummerbot", "is_active": True})
    assert p.transfer_playback() == "Spotify is on Drummerbot."
    devices.pop()
    p.sp.transfer_playback.side_effect = [SpotifyException(404, -1, "Device not found"), None]
    assert p.resume_playback() == "Playing Spotify on Drummerbot over Bluetooth."
    assert [call.args for call in p.sp.transfer_playback.call_args_list] == [("home",), ("pc",)]
    p.bluetooth.prepare.assert_called_once_with(connect=True)
    p.sp.transfer_playback.side_effect = None
    assert p.resume_playback() == "Playing Spotify on Drummerbot."
    p.sp.transfer_playback.assert_called_with("home", force_play=True)
    p.bluetooth.prepare.assert_called_once()


def test_reassigned_id_is_forgotten_and_a_new_named_cast_replaces_it(desktop_player):
    p = desktop_player
    devices = p.sp.devices.return_value["devices"]
    devices.append({"id": "old", "name": "Drummerbot", "is_active": True})
    assert p.transfer_playback() == "Spotify is on Drummerbot."
    path = Path(p.cache_path + ".device.json")
    devices[-1]["name"] = "Other Room"
    p.sp.current_playback.return_value = {"device": {"id": "old", "name": "Drummerbot"}}
    assert p.resume_playback() == "Playing Spotify on Drummerbot over Bluetooth."
    assert not path.exists()
    p.sp.transfer_playback.assert_called_once_with("pc", force_play=True)

    devices.append({"id": "new", "name": "Drummerbot", "is_active": True})
    path.write_text("{broken")
    assert p.transfer_playback() == "Spotify is on Drummerbot."
    assert json.loads(path.read_text())["id"] == "new"


@pytest.mark.parametrize("status,message", [(429, "Rate limited"), (404, "Track unavailable"), (503, "Unavailable")])
def test_uncertain_connect_failure_keeps_bluetooth_idle(desktop_player, status, message):
    p = desktop_player
    p.sp.devices.return_value["devices"].append({"id": "home", "name": "Drummerbot", "is_active": True})
    p.sp.start_playback.side_effect = SpotifyException(status, -1, message)
    with pytest.raises(SpotifyException):
        p.resume_playback()
    p.sp.start_playback.assert_called_once_with(device_id="home")
    p.bluetooth.prepare.assert_not_called()


def test_unreachable_speaker_cannot_play_on_another_device(desktop_player):
    p = desktop_player
    p.bluetooth.prepare.side_effect = OutputUnavailable("Drummerbot is disconnected.")
    assert "disconnected" in p.resume_playback()
    p.bluetooth.prepare.assert_called_once_with(connect=True)
    p.sp.transfer_playback.assert_not_called()
    p.sp.start_playback.assert_not_called()


def test_fallback_needs_a_unique_matching_desktop(desktop_player):
    p = desktop_player
    p.sp.devices.return_value["devices"][1]["type"] = "Smartphone"
    assert "Open this account" in p.resume_playback()
    p.sp.transfer_playback.assert_not_called()


def test_commands_follow_playing_bluetooth_when_direct_speaker_is_idle(desktop_player):
    p = desktop_player
    p.sp.devices.return_value["devices"] = [
        {"id": "pc", "name": "This-PC", "type": "Computer", "is_active": True},
        {"id": "home", "name": "Drummerbot", "is_active": False},
    ]
    assert p.pause_playback() == "Paused playback on Drummerbot."
    p.bluetooth.prepare.assert_called_once_with(connect=False)
    p.sp.pause_playback.assert_called_once_with(device_id="pc")


class TestSpotifyHandler:
    """Test SpotifyHandler routing functionality."""

    def test_handler_initialization(self):
        """Test handler initializes correctly."""
        mock_service = Mock()
        handler = SpotifyHandler(mock_service, priority=9)

        assert handler.name == "Spotify"
        assert handler.priority == 9
        assert handler.spotify == mock_service

    def test_can_handle_play_song(self):
        """Test handler recognizes play song commands."""
        mock_service = Mock()
        handler = SpotifyHandler(mock_service)

        assert handler.can_handle("play bohemian rhapsody")
        assert handler.can_handle("play some music")
        assert handler.can_handle("play song by the beatles")

    def test_can_handle_pause(self):
        """Test handler recognizes pause commands."""
        mock_service = Mock()
        handler = SpotifyHandler(mock_service)

        assert handler.can_handle("pause the music")
        assert handler.can_handle("stop playing")

    def test_can_handle_status(self):
        """Test handler recognizes status queries."""
        mock_service = Mock()
        handler = SpotifyHandler(mock_service)

        assert handler.can_handle("what's playing")
        assert handler.can_handle("now playing")
        assert handler.can_handle("current song")

    def test_cannot_handle_non_music(self):
        """Test handler doesn't match non-music queries."""
        mock_service = Mock()
        handler = SpotifyHandler(mock_service)

        assert not handler.can_handle("what's the weather")
        assert not handler.can_handle("set a reminder")
        assert not handler.can_handle("hello there")

    def test_process_pause(self):
        """Test processing pause command."""
        mock_service = Mock()
        mock_service.pause_playback = Mock(return_value="Paused playback")
        handler = SpotifyHandler(mock_service)

        response = handler.process("pause the music")

        assert "Paused playback" in response
        mock_service.pause_playback.assert_called_once()

    def test_process_play_song(self):
        """Test processing play song command."""
        mock_service = Mock()
        mock_service.play_track = Mock(return_value="Now playing Test Song")
        handler = SpotifyHandler(mock_service)

        response = handler.process("play bohemian rhapsody")

        mock_service.play_track.assert_called_once()

    @pytest.mark.parametrize("request_text", ["play Spotify", "play some music on Drummer Bot", "play something on Spotify"])
    def test_plain_play_resumes(self, request_text):
        service = Mock()
        SpotifyHandler(service).process(request_text)
        service.resume_playback.assert_called_once_with()
        service.play_track.assert_not_called()

    def test_process_next_track(self):
        """Test processing next track command."""
        mock_service = Mock()
        mock_service.next_track = Mock(return_value="Skipped to next track")
        handler = SpotifyHandler(mock_service)

        response = handler.process("next song")

        assert "Skipped to next track" in response
        mock_service.next_track.assert_called_once()

    def test_get_keywords(self):
        """Test handler returns correct keywords."""
        mock_service = Mock()
        handler = SpotifyHandler(mock_service)

        keywords = handler.get_keywords()

        assert 'play' in keywords
        assert 'pause' in keywords
        assert 'spotify' in keywords
        assert 'song' in keywords


class TestSpotifyIntegration:
    """Integration tests for Spotify routing."""

    @patch('voice_assistant.features.spotify.spotipy.Spotify')
    @patch('voice_assistant.features.spotify.SpotifyOAuth')
    def test_end_to_end_play_command(self, mock_oauth, mock_spotify, tmp_path):
        """Test complete flow from query to playback."""
        from voice_assistant.routing import HandlerRegistry

        # Create service and handler
        service = SpotifyService(client_id="test", client_secret="test", cache_path=tmp_path / "cache")
        handler = SpotifyHandler(service, priority=9)

        # Mock the Spotify API responses
        service.sp.devices = Mock(return_value={'devices': [{'id': 'device123', 'name': 'Drummerbot'}]})
        service.sp.search = Mock(return_value={
            'tracks': {
                'items': [{
                    'uri': 'spotify:track:123',
                    'name': 'Bohemian Rhapsody',
                    'artists': [{'name': 'Queen'}],
                    'album': {'name': 'A Night at the Opera'},
                    'id': '123'
                }]
            }
        })
        service.sp.start_playback = Mock()

        # Register handler
        registry = HandlerRegistry()
        registry.register(handler)

        # Route query
        handler_name, response = registry.route("play bohemian rhapsody")

        assert handler_name == "Spotify"
        assert "Now playing Bohemian Rhapsody by Queen" in response
        service.sp.start_playback.assert_called_once()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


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
