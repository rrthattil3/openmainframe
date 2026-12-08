"""Integration tests for BuildEngine and compiler pipeline."""

import json
from pathlib import Path
import pytest
from omf.config.manager import ConfigManager
from omf.model.air import AIRModel
from omf.compiler.engine import BuildEngine


def test_build_manifest_schema_when_present():
    """A previous workspace build is optional. When present, it must be v3-shaped and app-neutral in schema."""
    manifest_file = Path(".omf/build/build-manifest.json")
    if not manifest_file.is_file():
        pytest.skip("No local build manifest; clean-room coverage is in test_v30_pipeline.py")

    with open(manifest_file, "r", encoding="utf-8") as fp:
        manifest = json.load(fp)

    assert "schema_version" in manifest
    assert "compiled_programs" in manifest
    assert "failed_programs" in manifest
    if manifest.get("schema_version", "").startswith("3."):
        assert manifest.get("abi_version")
        assert manifest.get("preprocess_mechanism") in ("staging", "hook")

