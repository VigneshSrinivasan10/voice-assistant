# Hey Yoda wake model

The assistant uses the openWakeWord acoustic feature models with a classifier trained for the single phrase “Hey Yoda”. All three files load from this directory. Standby runs on one CPU inference thread at 16 kHz. It returns a yes/no decision every 40 ms and requires consecutive matches. The model has no text output. [openWakeWord model architecture](https://github.com/dscripka/openWakeWord#model-architecture)

| File | Origin |
| --- | --- |
| `melspectrogram.onnx`, `embedding_model.onnx` | The unchanged feature models from [openWakeWord v0.5.1](https://github.com/dscripka/openWakeWord/releases/tag/v0.5.1). The speech embedding backbone comes from Google. The Apache 2.0 license is included in this directory. |
| `hey-yoda.npz` | Repo-specific trained weights and biases for a 64-unit classifier over eight acoustic embeddings. The NumPy archive contains only numeric arrays. |

The classifier was fitted on 80,499 labeled windows from 3,684 training clips. Model development used synthetic English speech generated locally, including “Hey Yoda” alone and followed by a command. Negative examples included similar phrases, ordinary commands, and audiobook speech. Augmentation varied speech speed, gain, background noise, and short echoes. The wake recordings in the test suite use synthetic speaker IDs held out of training. Real microphone placement, accents, and room noise can change detection rates.

The synthetic voices use Piper’s US English LibriTTS-R model, trained from LibriTTS-R (Yuma Koizumi, Heiga Zen, and collaborators), and eSpeak NG. The negative audiobook excerpts come from LibriSpeech by Vassil Panayotov, Guoguo Chen, Daniel Povey, and Sanjeev Khudanpur. Both speech corpora use CC BY 4.0. [Piper voice model card](https://huggingface.co/rhasspy/piper-voices/blob/main/en/en_US/libritts_r/medium/MODEL_CARD) · [LibriTTS-R](https://www.openslr.org/141/) · [Mini LibriSpeech](https://www.openslr.org/31/) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)
