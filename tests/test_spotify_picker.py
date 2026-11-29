from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from voice_assistant.features import spotify_picker


def node(role, name, *children):
    n = Mock()
    n.path = str(id(n))
    n.get_role.return_value = role
    n.get_name.return_value = name
    n.get_child_count.return_value = len(children)
    n.get_child_at_index.side_effect = children.__getitem__
    n.do_action.return_value = True
    return n


@pytest.mark.parametrize("duplicates", [False, True])
def test_picker_selects_only_one_exact_cast_button(duplicates):
    roles = SimpleNamespace(TOGGLE_BUTTON="toggle", LANDMARK="landmark", PUSH_BUTTON="button")
    atspi = SimpleNamespace(Role=roles, StateType=SimpleNamespace(PRESSED="pressed"))
    toggle = node("toggle", "Connect to a device")
    toggle.get_state_set.return_value.contains.return_value = False
    target = node("button", "DrummerBot Google Cast")
    wrong_room = node("button", "Drummerbot Upstairs Google Cast")
    desktop = node("button", "Drummerbot This Computer")
    others = [node("button", "Drummer Bot (Google Cast)")] if duplicates else []
    panel = node("landmark", "Connect to a device", wrong_room, desktop, target, *others)
    unrelated = node("button", "Drummerbot Google Cast")
    frame = node("frame", "Spotify", unrelated, toggle, panel)

    assert spotify_picker.pick_in_spotify(atspi, frame, "Drummerbot") is (not duplicates)
    toggle.do_action.assert_called_once_with(0)
    assert target.do_action.call_count == (0 if duplicates else 1)
    for other in [unrelated, wrong_room, desktop, *others]:
        other.do_action.assert_not_called()
