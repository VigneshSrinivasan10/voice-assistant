"""On-device keyword spotting and single-use authorization for a GPT-Live call."""

import secrets
import time
from functools import lru_cache
from pathlib import Path

import numpy as np
import onnxruntime as ort

SAMPLE_RATE = 16000
FRAME_SAMPLES = 320
FRAME_BYTES = 2 * FRAME_SAMPLES
MODEL_DIR = Path(__file__).with_name("wake_model")
WAKE_LOG_ODDS = 3.5  # Favor rejecting sound-alikes before opening a paid call.


class WakeGrants:
    """All operations run on the ASGI event loop without yielding."""

    def __init__(self):
        self.pending = {}

    def issue(self, origin):
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v[1] > now}
        token = secrets.token_urlsafe(32)
        self.pending[token] = (origin, now + 25)
        return token

    def consume(self, token, origin):
        grant = self.pending.pop(token, None)
        return grant is not None and grant[0] == origin and time.monotonic() < grant[1]


class WakeModel:
    """Shared, read-only openWakeWord feature models and the Hey Yoda classifier."""

    def __init__(self):
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")

        def load(name):
            return ort.InferenceSession(str(MODEL_DIR / name), options, providers=["CPUExecutionProvider"])

        self.mel = load("melspectrogram.onnx")
        self.encoder = load("embedding_model.onnx")
        with np.load(MODEL_DIR / "hey-yoda.npz", allow_pickle=False) as weights:
            self.w1, self.b1, self.w2, self.b2 = (weights[k] for k in ("w1", "b1", "w2", "b2"))

    def score(self, features):
        # The final layer gives log odds. Compare directly to avoid a sigmoid.
        hidden = np.maximum(0, np.einsum("i,ij->j", features, self.w1) + self.b1)
        return (hidden @ self.w2 + self.b2).item()


@lru_cache(maxsize=1)
def shared_model():
    return WakeModel()


class WakeDetector:
    """One bounded 16 kHz stream. The only output is a wake/no-wake decision."""

    def __init__(self):
        self.model = shared_model()
        self.audio = np.zeros(1120, dtype=np.float32)  # 480 overlap + two 20 ms packets
        self.mel = np.full((76, 32), -8, dtype=np.float32)
        self.embeddings = np.zeros((15, 96), dtype=np.float32)
        self.packets = 0
        self.quiet = 0
        self.hits = 0

    def accept(self, pcm):
        samples = np.frombuffer(pcm, dtype="<i2")
        self.audio[:-FRAME_SAMPLES] = self.audio[FRAME_SAMPLES:]
        self.audio[-FRAME_SAMPLES:] = samples
        self.packets += 1
        if self.packets % 2:
            return False
        if np.max(np.abs(self.audio[-640:])) < 65:
            self.quiet += 1
        else:
            self.quiet = 0
        if self.quiet >= 36:
            if self.quiet == 36:
                self.mel.fill(-8)
                self.embeddings.fill(0)
                self.hits = 0
            return False
        self.mel[:-4] = self.mel[4:]
        spectrum = self.model.mel.run(None, {"input": self.audio[None, :]})[0]
        self.mel[-4:] = spectrum.reshape(4, 32) / 10 + 2
        self.embeddings[:-1] = self.embeddings[1:]
        encoded = self.model.encoder.run(None, {"input_1": self.mel[None, :, :, None]})[0]
        self.embeddings[-1] = encoded.reshape(96)
        score = self.model.score(self.embeddings[::2].ravel())
        self.hits = self.hits + 1 if score >= WAKE_LOG_ODDS else 0
        return self.hits >= 2
