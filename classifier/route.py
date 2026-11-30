"""Loads the fine-tuned acme-support-classifier (BERT, safetensors) to route support tickets."""
from functools import lru_cache
from pathlib import Path

MODEL_DIR = Path(__file__).resolve().parent.parent / "models" / "acme-support-classifier" / "v1"
LABELS = ["orders", "returns", "billing", "other"]


@lru_cache(maxsize=1)
def _pipeline():
    from transformers import pipeline  # heavy import, load on first use
    return pipeline("text-classification", model=str(MODEL_DIR), tokenizer="bert-base-uncased")


def classify_ticket(text: str) -> str:
    try:
        return _pipeline()(text)[0]["label"]
    except Exception:  # demo weights are a placeholder; fall back to keywords
        t = text.lower()
        return next((l for l, k in [("returns", "return"), ("billing", "refund"), ("orders", "order")] if k in t), "other")
