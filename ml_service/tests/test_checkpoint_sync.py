"""Tests for ML checkpoint manifest schema, SHA-256 verification, and tamper detection."""

from __future__ import annotations

import json
from pathlib import Path

from ml_service import checkpoint_sync


def _create_fixture_checkpoints(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for idx, name in enumerate(checkpoint_sync.REQUIRED_MODEL_FILES):
        (root / name).write_bytes(f"fixture-artifact-{idx}-{name}".encode("utf-8"))


def test_build_and_verify_checkpoint_manifest(tmp_path):
    ckpt_dir = tmp_path / "checkpoints"
    _create_fixture_checkpoints(ckpt_dir)

    manifest_path = tmp_path / "checkpoint_manifest.json"
    manifest = checkpoint_sync.build_manifest(ckpt_dir, version="test-1.0")
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # 1. Manifest-only check passes without local files
    assert checkpoint_sync.verify_checkpoints(
        tmp_path / "nonexistent", manifest_path, manifest_only=True
    ) == []

    # 2. Full verification passes against matching fixtures
    assert checkpoint_sync.verify_checkpoints(ckpt_dir, manifest_path) == []

    # 3. Corrupted file fails verification
    corrupt_target = ckpt_dir / checkpoint_sync.REQUIRED_MODEL_FILES[0]
    corrupt_target.write_bytes(b"corrupted-bytes-different-len")
    errs = checkpoint_sync.verify_checkpoints(ckpt_dir, manifest_path)
    assert len(errs) == 1
    assert checkpoint_sync.REQUIRED_MODEL_FILES[0] in errs[0]

    # 4. Missing required file fails verification
    corrupt_target.unlink()
    errs_missing = checkpoint_sync.verify_checkpoints(ckpt_dir, manifest_path)
    assert len(errs_missing) == 1
    assert "MISSING" in errs_missing[0]


def test_committed_checkpoint_manifest_has_all_required_models():
    manifest = checkpoint_sync.load_manifest()
    listed = {entry["path"] for entry in manifest["files"]}
    for name in checkpoint_sync.REQUIRED_MODEL_FILES:
        assert name in listed
