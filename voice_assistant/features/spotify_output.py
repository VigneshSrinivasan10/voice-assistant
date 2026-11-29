"""Route the official Linux Spotify app to the paired Google Home over Bluetooth."""

import json
import os
import re
import shutil
import subprocess
import time
from threading import Lock

SPEAKER = "Drummerbot"
MUSIC_SINK = "hey_yoda_spotify"


class OutputUnavailable(Exception):
    pass


def _run(*args, timeout=4):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "LC_ALL": "C"}).stdout.strip()


def _audio(kind):
    return json.loads(_run("pactl", "-f", "json", "list", kind))


def _wait_for(probe, seconds):
    deadline = time.monotonic() + seconds
    while True:
        result = probe()
        if result or time.monotonic() >= deadline:
            return result
        time.sleep(0.2)


def _speaker_sink(sinks, address):
    return next((s for s in sinks if s["properties"].get("device.api") == "bluez5"
                 and s["properties"].get("api.bluez5.address", "").upper() == address), None)


def _spotify_streams():
    return [stream for stream in _audio("sink-inputs") if any(
        stream["properties"].get(key, "").casefold() == "spotify"
        for key in ("application.name", "application.process.binary", "node.name"))]


def _speaker_links(sink, create):
    # The virtual sink goes silent if Bluetooth disconnects. Its two explicit
    # PipeWire links cannot be reassigned to a laptop speaker by the default policy.
    graph = json.loads(_run("pw-dump"))
    nodes = {obj["id"]: obj["info"]["props"].get("node.name") for obj in graph
             if obj["type"] == "PipeWire:Interface:Node"}
    ports = {}
    links = set()
    for obj in graph:
        if obj["type"] == "PipeWire:Interface:Port":
            props = obj["info"]["props"]
            ports[nodes.get(props.get("node.id")), props.get("port.name")] = obj["id"]
        elif obj["type"] == "PipeWire:Interface:Link" and obj["info"].get("state") != "error":
            info = obj["info"]
            links.add((info["output-port-id"], info["input-port-id"]))
    desired = [(ports.get((MUSIC_SINK, "monitor_" + ch)), ports.get((sink, "playback_" + ch))) for ch in ("FL", "FR")]
    if any(src is None or dst is None for src, dst in desired):
        return False
    for src, dst in desired:
        if (src, dst) not in links:
            if not create:
                return False
            _run("pw-link", str(src), str(dst))
    return True


class BluetoothSpotifyOutput:
    def __init__(self):
        self.lock = Lock()

    def prepare(self, *, connect):
        with self.lock:
            try:
                self._route(connect)
            except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
                raise OutputUnavailable(f"I couldn't connect Spotify to {SPEAKER} over Bluetooth.") from exc

    def _route(self, connect):
        paired = []
        for line in _run("bluetoothctl", "devices", "Paired").splitlines():
            match = re.fullmatch(r"Device ((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}) (.+)", line)
            if match and match[2].casefold() == SPEAKER.casefold():
                paired.append(match[1].upper())
        if len(paired) != 1:
            raise OutputUnavailable(f"I need one paired Bluetooth speaker named {SPEAKER} on this computer.")
        address = paired[0]
        sinks = _audio("sinks")
        speaker = _speaker_sink(sinks, address)
        previous = _run("pactl", "get-default-sink")
        try:
            if not speaker and connect:
                # BlueZ can finish connecting after bluetoothctl returns.
                try:
                    _run("bluetoothctl", "--timeout", "8", "connect", address, timeout=10)
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                    pass
                speaker = _wait_for(lambda: _speaker_sink(_audio("sinks"), address), 6)
            if not speaker:
                raise OutputUnavailable(f"{SPEAKER} is disconnected. " + (
                    "Check that the Google Home has power and is within Bluetooth range." if connect else "Say play Spotify to connect it."))

            virtual = next((s for s in sinks if s["name"] == MUSIC_SINK), None)
            if not virtual and connect:
                _run("pactl", "load-module", "module-null-sink", "sink_name=" + MUSIC_SINK,
                     "channels=2", "channel_map=front-left,front-right",
                     'sink_properties="device.description=Yoda-Spotify priority.session=1 priority.driver=1"')
                virtual = _wait_for(lambda: next((s for s in _audio("sinks") if s["name"] == MUSIC_SINK), None), 1)
            if not virtual or not _wait_for(lambda: _speaker_links(speaker["name"], connect), 1 if connect else 0):
                raise OutputUnavailable(f"Spotify isn't routed to {SPEAKER}. Say play Spotify to connect it.")

            streams = _spotify_streams()
            if not streams and connect:
                desktop = shutil.which("spotify")
                if desktop:
                    _run("systemd-run", "--user", "--collect", "--quiet", "-E", "PULSE_SINK=" + MUSIC_SINK,
                         "--", desktop, "--minimized")
                    streams = _wait_for(_spotify_streams, 5)
            if not streams:
                raise OutputUnavailable("Open the Spotify desktop app on this computer, then ask again.")
            if connect:
                for stream in streams:
                    if stream["sink"] != virtual["index"]:
                        _run("pactl", "move-sink-input", str(stream["index"]), MUSIC_SINK)
                streams = _spotify_streams()
            if not streams or any(s["sink"] != virtual["index"] for s in streams) or not _speaker_links(speaker["name"], False):
                raise OutputUnavailable(f"Spotify couldn't confirm its audio route to {SPEAKER}.")
        finally:
            # Some desktops switch the system output when a Bluetooth device joins.
            # Keep the browser voice and other applications on the previous output.
            if connect and speaker and previous and _run("pactl", "get-default-sink") in {speaker["name"], MUSIC_SINK}:
                if previous not in {speaker["name"], MUSIC_SINK}:
                    _run("pactl", "set-default-sink", previous)
