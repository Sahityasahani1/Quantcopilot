"""
QuantCopilot AI - Quantized ONNX ProsusAI/finbert Engine (Phase 1: P1-02)

Exports and dynamically quantizes ProsusAI/finbert to INT8 ONNX for <20ms CPU inference,
with PyTorch Transformers fallback if ONNX export is unavailable. Zero regex heuristics inside
the transformer inference engine; falls back cleanly to explicit degraded mode only when
offline/unreachable and DATA_STRICT_MODE is false.
"""

import json
import logging
import os
import threading
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger("finbert_onnx")

CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))
FINBERT_ONNX_FP32 = os.path.join(CHECKPOINTS_DIR, "finbert_fp32.onnx")
FINBERT_ONNX_INT8 = os.path.join(CHECKPOINTS_DIR, "finbert_int8.onnx")
FINBERT_TOKENIZER_DIR = os.path.join(CHECKPOINTS_DIR, "finbert_tokenizer")
FINBERT_META_PATH = os.path.join(CHECKPOINTS_DIR, "finbert.meta.json")
MODEL_NAME = os.environ.get("FINBERT_MODEL_NAME", "ProsusAI/finbert")


def _softmax(x: np.ndarray) -> np.ndarray:
    e = np.exp(x - np.max(x, axis=-1, keepdims=True))
    return e / np.maximum(np.sum(e, axis=-1, keepdims=True), 1e-12)


class QuantizedFinBERTInference:
    """Thread-safe INT8 ONNX (or PyTorch fallback) ProsusAI/finbert sentiment scorer."""

    def __init__(self, model_name: str = MODEL_NAME, auto_download: bool = True):
        self.model_name = model_name
        self.auto_download = auto_download
        self._lock = threading.Lock()
        self._tokenizer = None
        self._ort_session = None
        self._torch_model = None
        self._id2label: Dict[int, str] = {0: "positive", 1: "negative", 2: "neutral"}
        self.engine_mode: str = "uninitialized"
        self.strict_mode: bool = os.environ.get("DATA_STRICT_MODE", "false").lower() == "true"

    def ensure_loaded(self, force_export: bool = False) -> str:
        """Lazily loads INT8 ONNX model, exporting/quantizing from HuggingFace if absent."""
        with self._lock:
            if self._ort_session is not None and not force_export:
                return self.engine_mode
            if self._torch_model is not None and not force_export:
                return self.engine_mode

            os.makedirs(CHECKPOINTS_DIR, exist_ok=True)
            try:
                from transformers import AutoTokenizer
                import onnxruntime as ort

                # Load cached INT8 ONNX if present
                if (
                    not force_export
                    and os.path.exists(FINBERT_ONNX_INT8)
                    and os.path.isdir(FINBERT_TOKENIZER_DIR)
                    and os.path.exists(FINBERT_META_PATH)
                ):
                    self._tokenizer = AutoTokenizer.from_pretrained(FINBERT_TOKENIZER_DIR)
                    with open(FINBERT_META_PATH, "r", encoding="utf-8") as fh:
                        meta = json.load(fh)
                    self._id2label = {int(k): str(v).lower() for k, v in meta.get("id2label", {}).items()}
                    opts = ort.SessionOptions()
                    opts.intra_op_num_threads = max(1, min(4, os.cpu_count() or 2))
                    self._ort_session = ort.InferenceSession(
                        FINBERT_ONNX_INT8,
                        sess_options=opts,
                        providers=["CPUExecutionProvider"],
                    )
                    self.engine_mode = "finbert_onnx_int8"
                    logger.info("Loaded cached quantized INT8 FinBERT ONNX session.")
                    return self.engine_mode

                if not self.auto_download and not os.path.isdir(FINBERT_TOKENIZER_DIR):
                    raise FileNotFoundError("FinBERT local cache missing and auto_download=False")

                # Download or load HF model -> export & dynamically quantize to INT8 ONNX
                import torch
                from transformers import AutoModelForSequenceClassification

                tok = AutoTokenizer.from_pretrained(self.model_name)
                model = AutoModelForSequenceClassification.from_pretrained(self.model_name)
                model.eval()
                tok.save_pretrained(FINBERT_TOKENIZER_DIR)

                id2label = {int(k): str(v).lower() for k, v in model.config.id2label.items()}
                self._id2label = id2label
                self._tokenizer = tok

                try:
                    dummy = tok("NSE corporate earnings announcement", return_tensors="pt", padding=True, truncation=True, max_length=128)
                    input_names = ["input_ids", "attention_mask"]
                    dynamic_axes = {
                        "input_ids": {0: "batch", 1: "seq"},
                        "attention_mask": {0: "batch", 1: "seq"},
                        "logits": {0: "batch"},
                    }
                    args = (dummy["input_ids"], dummy["attention_mask"])
                    if "token_type_ids" in dummy:
                        input_names.append("token_type_ids")
                        dynamic_axes["token_type_ids"] = {0: "batch", 1: "seq"}
                        args = (dummy["input_ids"], dummy["attention_mask"], dummy["token_type_ids"])

                    with torch.no_grad():
                        torch.onnx.export(
                            model,
                            args,
                            FINBERT_ONNX_FP32,
                            input_names=input_names,
                            output_names=["logits"],
                            dynamic_axes=dynamic_axes,
                            opset_version=14,
                            do_constant_folding=True,
                        )

                    from onnxruntime.quantization import QuantType, quantize_dynamic

                    quantize_dynamic(
                        model_input=FINBERT_ONNX_FP32,
                        model_output=FINBERT_ONNX_INT8,
                        weight_type=QuantType.QInt8,
                    )
                    if os.path.exists(FINBERT_ONNX_FP32):
                        os.remove(FINBERT_ONNX_FP32)

                    with open(FINBERT_META_PATH, "w", encoding="utf-8") as fh:
                        json.dump({"model_name": self.model_name, "id2label": id2label, "quantized": "QInt8"}, fh, indent=2)

                    opts = ort.SessionOptions()
                    opts.intra_op_num_threads = max(1, min(4, os.cpu_count() or 2))
                    self._ort_session = ort.InferenceSession(
                        FINBERT_ONNX_INT8,
                        sess_options=opts,
                        providers=["CPUExecutionProvider"],
                    )
                    self.engine_mode = "finbert_onnx_int8"
                    logger.info("Exported & quantized ProsusAI/finbert to INT8 ONNX successfully.")
                    return self.engine_mode
                except Exception as export_exc:
                    logger.warning(f"ONNX export/quantization fallback to PyTorch Transformers: {export_exc}")
                    self._torch_model = model
                    self.engine_mode = "finbert_torch"
                    return self.engine_mode

            except Exception as exc:
                self.engine_mode = "lexicon_fallback"
                if self.strict_mode:
                    raise RuntimeError(f"Strict mode: FinBERT transformer failed to load: {exc}") from exc
                logger.warning(f"FinBERT transformer unavailable ({exc}); engine_mode={self.engine_mode}")
                return self.engine_mode

    def predict_probs_batch(self, texts: List[str]) -> Optional[List[Dict[str, float]]]:
        """Runs genuine transformer batch inference returning normalized {positive, negative, neutral} probs."""
        if not texts:
            return []
        mode = self.ensure_loaded()
        if mode not in ("finbert_onnx_int8", "finbert_torch") or self._tokenizer is None:
            return None

        clean_texts = [t if isinstance(t, str) and t.strip() else "neutral market update" for t in texts]
        try:
            if self._ort_session is not None:
                enc = self._tokenizer(
                    clean_texts,
                    return_tensors="np",
                    padding=True,
                    truncation=True,
                    max_length=128,
                )
                ort_inputs = {}
                session_inputs = {inp.name for inp in self._ort_session.get_inputs()}
                for name in session_inputs:
                    if name in enc:
                        ort_inputs[name] = enc[name].astype(np.int64)
                logits = self._ort_session.run(None, ort_inputs)[0]
                probs = _softmax(np.asarray(logits, dtype=np.float64))
            else:
                import torch

                enc = self._tokenizer(
                    clean_texts,
                    return_tensors="pt",
                    padding=True,
                    truncation=True,
                    max_length=128,
                )
                with torch.no_grad():
                    logits = self._torch_model(**enc).logits.cpu().numpy()
                probs = _softmax(np.asarray(logits, dtype=np.float64))

            results: List[Dict[str, float]] = []
            for row in probs:
                p_dict = {"positive": 0.0, "negative": 0.0, "neutral": 0.0}
                for idx, val in enumerate(row):
                    lbl = self._id2label.get(idx, "neutral")
                    if "pos" in lbl:
                        p_dict["positive"] = float(val)
                    elif "neg" in lbl:
                        p_dict["negative"] = float(val)
                    else:
                        p_dict["neutral"] = float(val)
                s = sum(p_dict.values()) or 1.0
                results.append({k: v / s for k, v in p_dict.items()})
            return results
        except Exception as exc:
            logger.warning(f"FinBERT batch inference failed: {exc}")
            return None


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    eng = QuantizedFinBERTInference()
    mode = eng.ensure_loaded()
    print("FinBERT mode:", mode)
    out = eng.predict_probs_batch([
        "Reliance Industries Q3 net profit beats estimates with strong Jio ARPU growth",
        "SEBI imposes strict penalty following accounting irregularities and steep margin drop",
        "Board scheduled routine quarterly meeting for dividend consideration",
    ])
    print("Sample predictions:", out)
