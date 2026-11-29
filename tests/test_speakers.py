import json
import stat
import wave
from pathlib import Path

import numpy as np
import pytest

from voice_assistant import speakers


def test_offline_speaker_model_and_silence():
    with wave.open(str(Path(__file__).with_name("wake_samples") / "question.wav")) as wav:
        pcm = wav.readframes(wav.getnframes())
    voice = speakers.embedding((pcm + bytes(3200)) * 2)
    assert voice.shape == (256,) and np.linalg.norm(voice) == pytest.approx(1)
    for quiet in [pcm[:640], bytes(speakers.SAMPLE_BYTES)]:
        with pytest.raises(ValueError, match="Too little speech"):
            speakers.embedding(quiet)


def test_uncertain_and_ambiguous_matches_are_unknown():
    a, b, c = np.eye(256, dtype=np.float32)[:3]
    known = {"owner": a, "partner": b}
    assert speakers.nearest(a, known) == "owner"
    assert speakers.nearest(b, known) == "partner"
    assert speakers.nearest(c, known) is None
    assert speakers.nearest(speakers.normalized(a + b), known) is None


def test_rejected_enrollment_preserves_the_private_voiceprint(tmp_path, monkeypatch):
    store = speakers.Voiceprints(tmp_path / ".voiceprints.json")
    voices = np.eye(256, dtype=np.float32)
    monkeypatch.setattr(speakers, "embedding", lambda pcm, **kwargs: voices[pcm[0]])
    a, b = (bytes([i]) * speakers.SAMPLE_BYTES for i in [1, 2])
    store.enroll("owner", 3 * a)
    initial = store.path.read_bytes()
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert list(json.loads(initial)["voices"]) == ["owner"]
    assert len(json.loads(initial)["voices"]["owner"]) == 256
    assert list(tmp_path.iterdir()) == [store.path]
    with pytest.raises(ValueError, match="three five-second"):
        store.enroll("owner", a)
    with pytest.raises(ValueError, match="sounded different"):
        store.enroll("owner", a + b + b)
    with pytest.raises(ValueError, match="another saved person"):
        store.enroll("child", 3 * a)
    assert store.path.read_bytes() == initial
    store.enroll("partner", 3 * b)
    assert speakers.Voiceprints(store.path).match(b) == "partner"
    store.forget("owner")
    assert store.match(a) is None
    store.forget("partner")
    assert list(tmp_path.iterdir()) == []
