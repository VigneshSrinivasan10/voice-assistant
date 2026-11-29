"""Local household speaker identification. Only enrollment centroids go to disk."""

import json
import os
import tempfile
import threading
from functools import lru_cache
from pathlib import Path
from typing import Literal

import kaldi_native_fbank as knf
import numpy as np
import onnxruntime as ort
import webrtcvad

from voice_assistant.wake import FRAME_BYTES, SAMPLE_RATE

Role = Literal["owner", "partner", "child"]
ROLES = {"owner": ("user_name", "Me"), "partner": ("partner_name", "Partner"), "child": ("child_name", "Child")}
MODEL = "voxceleb_resnet34_LM.onnx"
SAMPLE_BYTES = SAMPLE_RATE * 2 * 5
SAMPLE_COUNT = 3


class TooLittleSpeech(ValueError):
    pass


def household_profile():
    try:
        profile = json.loads(Path(".voice-profile.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return profile if isinstance(profile, dict) else None


def display_names():
    profile = household_profile() or {}
    return {role: profile.get(key) or fallback for role, (key, fallback) in ROLES.items()}


def normalized(vector):
    vector = np.asarray(vector, dtype=np.float32)
    norm = np.linalg.norm(vector)
    if vector.shape != (256,) or not np.isfinite(norm) or norm < 1e-6:
        raise ValueError("Invalid voiceprint.")
    return vector / norm


@lru_cache(maxsize=1)
def speaker_model():
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    path = Path(__file__).with_name("speaker_model") / MODEL
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def embedding(pcm, *, enrolling=False):
    """Trim silence and run the original WeSpeaker 80-bin, mean-normalized frontend."""
    vad = webrtcvad.Vad(2)
    voiced = []
    for offset in range(0, len(pcm) - FRAME_BYTES + 1, FRAME_BYTES):
        frame = pcm[offset:offset + FRAME_BYTES]
        if vad.is_speech(frame, SAMPLE_RATE) and np.abs(np.frombuffer(frame, dtype="<i2").astype(np.int32)).max() > 110:
            voiced.append(offset)
    if len(voiced) < (55 if enrolling else 24):
        raise TooLittleSpeech("Too little speech. Speak a full sentence near the microphone.")
    start = max(0, voiced[0] - FRAME_BYTES * 3)
    samples = np.frombuffer(pcm[start:voiced[-1] + FRAME_BYTES * 4], dtype="<i2").astype(np.float32)
    if np.mean(np.abs(samples) >= 32760) > 0.05:
        raise ValueError("The microphone was too loud. Move back a little and try again.")

    opts = knf.FbankOptions()
    opts.frame_opts.dither = 0
    opts.frame_opts.window_type = "hamming"
    opts.mel_opts.num_bins = 80
    fbank = knf.OnlineFbank(opts)
    fbank.accept_waveform(SAMPLE_RATE, samples.tolist())
    features = np.stack([fbank.get_frame(i) for i in range(fbank.num_frames_ready)])
    features -= features.mean(axis=0)
    return normalized(speaker_model().run(["embs"], {"feats": features[None]})[0][0])


def nearest(voice, prints):
    scores = sorted(((float(voice @ known), role) for role, known in prints.items()), reverse=True)
    if not scores or scores[0][0] < 0.55:
        return None
    if len(scores) > 1 and scores[0][0] - scores[1][0] < 0.12:
        return None
    return scores[0][1]


class Voiceprints:
    def __init__(self, path=Path(".voiceprints.json")):
        self.path = path
        self.lock = threading.RLock()

    def read(self):
        with self.lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if data["model"] != MODEL or data["version"] != 1 or not data["voices"].keys() <= ROLES.keys():
                    raise ValueError
                return {role: normalized(vector) for role, vector in data["voices"].items()}
            except FileNotFoundError:
                return {}
            except (AttributeError, TypeError, KeyError, ValueError) as exc:
                raise RuntimeError("The saved voiceprints could not be read.") from exc

    def save(self, prints):
        if not prints:
            self.path.unlink(missing_ok=True)
            return
        data = {"version": 1, "model": MODEL, "voices": {r: v.tolist() for r, v in prints.items()}}
        with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=".voiceprints-", suffix=".tmp",
                                         mode="w", delete=False, encoding="utf-8") as output:
            try:
                json.dump(data, output, allow_nan=False)
                output.flush()
                os.fsync(output.fileno())
                os.replace(output.name, self.path)
            finally:
                Path(output.name).unlink(missing_ok=True)

    def enroll(self, role, pcm):
        if len(pcm) != SAMPLE_COUNT * SAMPLE_BYTES:
            raise ValueError("Record three five-second samples.")
        voices = []
        for index in range(SAMPLE_COUNT):
            try:
                voices.append(embedding(pcm[index * SAMPLE_BYTES:(index + 1) * SAMPLE_BYTES], enrolling=True))
            except ValueError as exc:
                raise ValueError(f"Sample {index + 1}. {exc}") from exc
        # Short sentences vary. Each sample should agree with the other two
        # together so one unusually short phrase cannot veto two consistent ones.
        combined = np.sum(voices, axis=0)
        if any(voice @ normalized(combined - voice) < 0.43 for voice in voices):
            raise ValueError("The three samples sounded different. Have one person record all three again.")
        centroid = normalized(combined)
        with self.lock:
            prints = self.read()
            if any(centroid @ v >= 0.75 for r, v in prints.items() if r != role):
                raise ValueError("This voice sounds like another saved person. Check the selected name and try again.")
            prints[role] = centroid
            self.save(prints)

    def forget(self, role):
        with self.lock:
            prints = self.read()
            if role in prints:
                del prints[role]
                self.save(prints)

    def match(self, pcm):
        return self.match_result(pcm)[0]

    def match_result(self, pcm):
        prints = self.read()
        if not prints:
            return None, "no_profiles"
        try:
            voice = embedding(pcm)
        except TooLittleSpeech:
            return None, "too_short"
        except ValueError:
            return None, "poor_audio"
        role = nearest(voice, prints)
        return role, None if role else "no_match"
