# Speaker identification model

The WeSpeaker authors trained this ResNet34 large-margin speaker embedding model on VoxCeleb. This directory includes their unmodified ONNX export under [CC BY 4.0](LICENSE-CC-BY-4.0.txt). [WeSpeaker model card](https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM) · [Pinned release](https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/tree/f0c48c298fd835726c27956a5d617bad7115627e)

`voxceleb_resnet34_LM.onnx` has SHA-256 `7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068`. The app runs it on the CPU with 16 kHz mono audio and 80 mean-normalized Kaldi filterbank bins. [Reference frontend](https://github.com/wenet-e2e/wespeaker/blob/master/wespeaker/cli/speaker.py)
