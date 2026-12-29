"""Fetch the same pinned E5 weights on every development machine."""
from pathlib import Path

from huggingface_hub import snapshot_download
from sentence_transformers import SentenceTransformer

if __name__ == "__main__":
    directory = Path.home() / ".cache/mase/e5-small"
    snapshot_download(
        "intfloat/multilingual-e5-small",
        revision="614241f622f53c4eeff9890bdc4f31cfecc418b3",
        local_dir=directory,
        allow_patterns=["*.json", "model.safetensors", "sentencepiece.bpe.model"],
        ignore_patterns=["onnx/*", "openvino/*"],
    )
    model = SentenceTransformer(str(directory), device="cpu", local_files_only=True)
    assert model.encode(["query: test"]).shape == (1, 384)
    print("Multilingual E5 ready.")
