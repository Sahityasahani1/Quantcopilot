"""Deterministic ML checkpoint manifest generator, downloader, and SHA-256 verifier.

Used by:
- Release CI (`cd.yml`) to verify manifest integrity.
- Kubernetes `initContainer` / `checkpoints-sync` Job to download and verify
  `.onnx` / `.pt` / `.pkl` artifacts into `/app/ml_service/checkpoints`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

DEFAULT_CHECKPOINTS_DIR = Path(__file__).resolve().parent / "checkpoints"
DEFAULT_MANIFEST_PATH = Path(__file__).resolve().parent / "checkpoint_manifest.json"

REQUIRED_MODEL_FILES = (
    "ensemble_forecaster.pkl",
    "temporal_forecaster.pt",
    "temporal_forecaster.onnx",
    "causal_gat.pt",
    "causal_gat.onnx",
    "drl_agent.pt",
    "drl_agent.onnx",
    "meta_labeling.pkl",
    "finbert_int8.onnx",
)

CALIBRATION_FILES = (
    "cqr_calibration.json",
    "pattern_calibration.json",
    "phase1_oos_report.json",
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_manifest(checkpoints_dir: Path, version: str = "1.0.0") -> Dict[str, Any]:
    entries: List[Dict[str, Any]] = []
    tracked = list(REQUIRED_MODEL_FILES) + list(CALIBRATION_FILES)
    for rel in tracked:
        fp = checkpoints_dir / rel
        if not fp.exists():
            if rel in REQUIRED_MODEL_FILES:
                raise FileNotFoundError(f"Required checkpoint missing: {fp}")
            continue
        entries.append(
            {
                "path": rel,
                "bytes": fp.stat().st_size,
                "sha256": sha256_file(fp),
                "required": rel in REQUIRED_MODEL_FILES,
            }
        )
    return {
        "schema_version": "1.0.0",
        "version": version,
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "files": entries,
    }


def load_manifest(manifest_path: Path = DEFAULT_MANIFEST_PATH) -> Dict[str, Any]:
    with manifest_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        raise ValueError(f"Invalid checkpoint manifest schema at {manifest_path}")
    listed = {item.get("path") for item in data["files"] if isinstance(item, dict)}
    missing_from_manifest = [m for m in REQUIRED_MODEL_FILES if m not in listed]
    if missing_from_manifest:
        raise ValueError(f"Manifest missing required MODEL_FILES: {missing_from_manifest}")
    return data


def verify_checkpoints(
    checkpoints_dir: Path = DEFAULT_CHECKPOINTS_DIR,
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
    manifest_only: bool = False,
) -> List[str]:
    """Validate manifest structure and (unless manifest_only) local file SHA-256 digests."""
    manifest = load_manifest(manifest_path)
    if manifest_only:
        return []

    errors: List[str] = []
    for entry in manifest["files"]:
        rel = str(entry["path"])
        required = bool(entry.get("required", rel in REQUIRED_MODEL_FILES))
        target = checkpoints_dir / rel
        if not target.exists():
            if required:
                errors.append(f"MISSING required artifact: {rel}")
            continue
        actual_size = target.stat().st_size
        expected_size = int(entry["bytes"])
        if actual_size != expected_size:
            errors.append(f"SIZE mismatch for {rel}: expected {expected_size}, got {actual_size}")
            continue
        actual_hash = sha256_file(target)
        expected_hash = str(entry["sha256"])
        if actual_hash != expected_hash:
            errors.append(f"SHA256 mismatch for {rel}: expected {expected_hash}, got {actual_hash}")
    return errors


def download_checkpoints(
    base_url: str,
    checkpoints_dir: Path = DEFAULT_CHECKPOINTS_DIR,
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
    auth_header: str = "",
) -> None:
    manifest = load_manifest(manifest_path)
    checkpoints_dir.mkdir(parents=True, exist_ok=True)
    clean_base = base_url.rstrip("/")

    for entry in manifest["files"]:
        rel = str(entry["path"])
        target = checkpoints_dir / rel
        if target.exists() and target.stat().st_size == int(entry["bytes"]) and sha256_file(target) == entry["sha256"]:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        url = f"{clean_base}/{rel}"
        if not url.startswith(("https://", "http://")):
            raise ValueError(f"Unsupported checkpoint URL scheme: {url}")
        req = urllib.request.Request(url)
        if auth_header:
            req.add_header("Authorization", auth_header)
        tmp = target.with_suffix(target.suffix + ".tmp")
        with urllib.request.urlopen(req, timeout=120) as resp, tmp.open("wb") as out:  # nosec B310
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
        actual_hash = sha256_file(tmp)
        if actual_hash != entry["sha256"]:
            tmp.unlink(missing_ok=True)
            raise ValueError(f"Downloaded {rel} SHA-256 mismatch: {actual_hash} != {entry['sha256']}")
        os.replace(tmp, target)


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="QuantCopilot ML checkpoint manifest & sync utility")
    parser.add_argument("--dir", type=Path, default=DEFAULT_CHECKPOINTS_DIR, help="Checkpoints directory")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST_PATH, help="Manifest JSON path")
    parser.add_argument("--generate", action="store_true", help="Generate manifest from local checkpoints")
    parser.add_argument("--version", default="1.0.0", help="Manifest release version")
    parser.add_argument("--download", action="store_true", help="Download missing/stale checkpoints from CHECKPOINT_BASE_URL")
    parser.add_argument("--verify", action="store_true", help="Verify checkpoints against manifest")
    parser.add_argument("--manifest-only", action="store_true", help="Validate manifest schema without local artifacts")
    args = parser.parse_args(argv)

    if args.generate:
        payload = build_manifest(args.dir, version=args.version)
        args.manifest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote manifest with {len(payload['files'])} files to {args.manifest}")
        return 0

    if args.download:
        base_url = os.getenv("CHECKPOINT_BASE_URL", "").strip()
        if not base_url:
            print("CHECKPOINT_BASE_URL is not set; skipping remote download and verifying local volume.", file=sys.stderr)
        else:
            download_checkpoints(
                base_url=base_url,
                checkpoints_dir=args.dir,
                manifest_path=args.manifest,
                auth_header=os.getenv("CHECKPOINT_AUTH_HEADER", "").strip(),
            )

    if args.verify or not args.download:
        errors = verify_checkpoints(args.dir, args.manifest, manifest_only=args.manifest_only)
        if errors:
            for err in errors:
                print(err, file=sys.stderr)
            return 1
        print(f"Checkpoint manifest verified ({args.manifest}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
