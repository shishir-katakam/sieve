"""MiniLM sentence embeddings from local, quantized ONNX weights."""

import threading
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

# Keep local model inference free of optional runtime telemetry.
ort.disable_telemetry_events()

path = Path(__file__).parent / "models"
options = ort.SessionOptions()
options.intra_op_num_threads = 2
options.inter_op_num_threads = 1
options.enable_cpu_mem_arena = False
model = ort.InferenceSession(
    str(path / "model_quantized.onnx"),
    sess_options=options,
    providers=["CPUExecutionProvider"],
)
tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
tokenizer.enable_truncation(max_length=256)
tokenizer.enable_padding()
gate = threading.BoundedSemaphore(2)


def embed(sentences):
    result = []
    with gate:
        for i in range(0, len(sentences), 8):
            batch = tokenizer.encode_batch(sentences[i : i + 8])
            feeds = {
                k: np.array([getattr(b, attr) for b in batch], dtype=np.int64)
                for k, attr in [
                    ("input_ids", "ids"),
                    ("attention_mask", "attention_mask"),
                    ("token_type_ids", "type_ids"),
                ]
            }
            hidden = model.run(None, feeds)[0]
            mask = feeds["attention_mask"][:, :, None].astype(np.float32)
            pooled = (hidden * mask).sum(axis=1) / np.maximum(mask.sum(axis=1), 1)
            result.extend(
                pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-8)
            )
    return np.array(result, dtype=np.float32)
