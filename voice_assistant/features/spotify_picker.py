"""Select the named Google Cast row in the signed-in Linux Spotify desktop app."""

from collections import deque
from pathlib import Path
import shutil
import subprocess
import sys
import time


def select_cast_device(name):
    # The distro Python provides the desktop's AT-SPI bindings outside the app venv.
    try:
        result = subprocess.run(["/usr/bin/python3", __file__, name], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=17)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def descendants(root):
    pending = deque([root])
    seen = set()
    while pending:
        node = pending.popleft()
        if node.path in seen:
            continue
        seen.add(node.path)
        yield node
        for index in range(node.get_child_count()):
            child = node.get_child_at_index(index)
            if child is not None:
                pending.append(child)


def spotify_frame(atspi):
    desktop = atspi.get_desktop(0)
    for index in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(index)
        if app is None or not app.get_child_count():
            continue
        try:
            process = Path("/proc", str(app.get_process_id()), "comm").read_text().strip()
        except OSError:
            continue
        if process == "spotify":
            frame = app.get_child_at_index(0)
            if frame is not None:
                # Chromium exposes its full accessibility tree on this request.
                frame.get_attributes()
                return frame
    return None


def pick_in_spotify(atspi, frame, name):
    labels = {"connect to a device", "mit einem gerät verbinden"}
    target = "".join(c for c in (name + " Google Cast").casefold() if c.isalnum())
    toggle = next((node for node in descendants(frame) if node.get_role() == atspi.Role.TOGGLE_BUTTON
                   and (node.get_name() or "").casefold() in labels), None)
    if toggle is None:
        return False
    if not toggle.get_state_set().contains(atspi.StateType.PRESSED) and not toggle.do_action(0):
        return False

    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        panel = next((node for node in descendants(frame) if node.get_role() == atspi.Role.LANDMARK
                      and (node.get_name() or "").casefold() in labels), None)
        if panel is not None:
            matches = [node for node in descendants(panel) if node.get_role() == atspi.Role.PUSH_BUTTON
                       and "".join(c for c in (node.get_name() or "").casefold() if c.isalnum()) == target]
            if matches:
                return len(matches) == 1 and matches[0].do_action(0)
        time.sleep(0.2)
    return False


if __name__ == "__main__":
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    frame = spotify_frame(Atspi)
    if frame is None and (desktop_app := shutil.which("spotify")):
        subprocess.run(["systemd-run", "--user", "--collect", "--quiet", "--", desktop_app, "--minimized"],
                       check=True, timeout=3)
        for _ in range(16):
            time.sleep(0.35)
            frame = spotify_frame(Atspi)
            if frame is not None:
                break
    sys.exit(0 if frame is not None and len(sys.argv) == 2 and pick_in_spotify(Atspi, frame, sys.argv[1]) else 1)
