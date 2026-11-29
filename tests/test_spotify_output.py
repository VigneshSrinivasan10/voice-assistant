import json
import subprocess

import pytest

from voice_assistant.features import spotify_output as output


def test_cold_reconnect_routes_only_spotify_and_reuses_existing_links(monkeypatch):
    address = "00:11:22:33:44:55"
    desk = {"name": "desk", "index": 1, "properties": {}}
    home = {"name": "speaker", "index": 2, "properties": {"device.api": "bluez5", "api.bluez5.address": address}}
    virtual = {"name": output.MUSIC_SINK, "index": 3, "properties": {}}
    sinks = [desk]
    spotify = {"index": 4, "sink": 1, "properties": {"application.name": "Spotify"}}
    browser = {"index": 5, "sink": 1, "properties": {"application.name": "Chromium"}}
    monkeypatch.setattr(output, "_audio", lambda kind: sinks if kind == "sinks" else [spotify, browser])
    monkeypatch.setattr(output, "_speaker_links", lambda name, create: name == "speaker")
    default = "desk"
    changes = []

    def run(*args, **kwargs):
        nonlocal default
        if args == ("bluetoothctl", "devices", "Paired"):
            return f"Device {address} Drummerbot"
        if args == ("pactl", "get-default-sink"):
            return default
        changes.append(args)
        if args[0] == "bluetoothctl" and args[-2:] == ("connect", address):
            sinks.append(home)
            default = "speaker"
            raise subprocess.TimeoutExpired(args, 8)
        if args[:3] == ("pactl", "load-module", "module-null-sink"):
            sinks.append(virtual)
        elif args == ("pactl", "move-sink-input", "4", output.MUSIC_SINK):
            spotify["sink"] = 3
        elif args == ("pactl", "set-default-sink", "desk"):
            default = "desk"
        else:
            pytest.fail(f"Unexpected audio change: {args}")
        return ""

    monkeypatch.setattr(output, "_run", run)
    adapter = output.BluetoothSpotifyOutput()
    with pytest.raises(output.OutputUnavailable, match="disconnected"):
        adapter.prepare(connect=False)
    assert changes == []
    adapter.prepare(connect=True)
    assert spotify["sink"] == 3 and browser["sink"] == 1 and default == "desk"
    assert [args[0] for args in changes] == ["bluetoothctl", "pactl", "pactl", "pactl"]
    changes.clear()
    adapter.prepare(connect=True)
    adapter.prepare(connect=False)
    assert changes == []


def test_stereo_route_requires_both_channels_on_the_named_sink(monkeypatch):
    def node(index, name):
        return {"type": "PipeWire:Interface:Node", "id": index, "info": {"props": {"node.name": name}}}

    def port(index, parent, name):
        return {"type": "PipeWire:Interface:Port", "id": index, "info": {"props": {"node.id": parent, "port.name": name}}}

    def link(src, dst):
        return {"type": "PipeWire:Interface:Link", "info": {"state": "active", "output-port-id": src, "input-port-id": dst}}

    graph = [node(1, output.MUSIC_SINK), node(2, "speaker"), node(3, "other"),
             port(10, 1, "monitor_FL"), port(11, 1, "monitor_FR"),
             port(20, 2, "playback_FL"), port(21, 2, "playback_FR"), port(31, 3, "playback_FR"), link(10, 20)]
    calls = []

    def run(*args):
        if args == ("pw-dump",):
            return json.dumps(graph)
        calls.append(args)
        graph.append(link(int(args[1]), int(args[2])))

    monkeypatch.setattr(output, "_run", run)
    assert not output._speaker_links("speaker", False)
    assert output._speaker_links("speaker", True)
    assert calls == [("pw-link", "11", "21")]
    assert output._speaker_links("speaker", False)
    graph[-1] = link(11, 31)
    assert not output._speaker_links("speaker", False)
