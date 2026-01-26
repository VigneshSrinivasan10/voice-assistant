import gradio as gr
import torch
import torchaudio
from transformers import AutoProcessor, AutoModelForCausalLM

# Load Gemma-3n model
model_id = "google/gemma-3n-E4B-it"
processor = AutoProcessor.from_pretrained(model_id)
model = AutoModelForCausalLM.from_pretrained(model_id) 