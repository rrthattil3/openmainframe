"""Test to enforce that OMF shared runtime contains ZERO application-specific hardcoded values."""

import re
from pathlib import Path
import pytest


def test_no_hardcoded_application_identifiers_in_runtime():
    """Ensures OMF runtime remains strictly generic."""
    search_roots = [
        Path("src/omf/runtime"),
        Path("src/omf/transform"),
        Path("src/omf/discovery"),
        Path("src/omf/compiler"),
        Path("src/omf/config"),
        Path("src/omf/cli"),
        Path("src/omf/preproc"),
        Path("src/omf/ai"),
    ]

    # Disallowed application-specific constants in shared runtime
    forbidden_tokens = [
        "CC00",
        "CC01",
        "COSGN00C",
        "COACTUPC",
        "COTRN00C",
        "CBACT01C",
        "CBTRN01C",
        "CARDDEMO_COMMAREA",
        "CARDDEMO",
        "carddemo",
    ]

    violations = []
    for search_dir in search_roots:
        for py_file in search_dir.glob("**/*.py"):
            text = py_file.read_text(encoding="utf-8")
            for token in forbidden_tokens:
                if token in text:
                    violations.append(f"{py_file}: contains forbidden hardcoded token '{token}'")

    assert len(violations) == 0, "\n".join(violations)

