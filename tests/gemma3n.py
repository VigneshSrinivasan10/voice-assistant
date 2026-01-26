
from transformers import pipeline
import torch

pipe = pipeline(
    "image-text-to-text",
    model="google/gemma-3n-e4b-it",
    device="cpu",
    torch_dtype=torch.float16,
    load_in_4bit=True,  # Enable Q4 quantization
)


messages = [
    {
        "role": "system",
        "content": [{"type": "text", "text": "You are a helpful assistant."}]
    },
    {
        "role": "user",
        "content": [
            {"type": "text", "text": "What animal is on the candy?"}
            # {"type": "audio", "audio": "https://ai.google.dev/gemma/docs/audio/roses-are.wav"},
            # {"type": "text", "text": "Transcribe this audio into English, and then translate it into French."},
        ]
    }
]

import time
start_time = time.time() 
print("Started generating time: ", start_time)
output = pipe(text="### Instruction: Tell me a joke about AI.### Response:", max_new_tokens=20, temperature=0.7, top_p=0.9, top_k=50, do_sample=True)
print(output[0]["generated_text"][-1]["content"])
print(f"Time taken: {time.time() - start_time} seconds")
# Okay, let's take a look!
# Based on the image, the animal on the candy is a **turtle**.
# You can see the shell shape and the head and legs.
