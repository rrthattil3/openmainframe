"""GnuCOBOL preprocessor capability detection.

Stock GnuCOBOL 3.2 exposes ``cobc -E`` (internal preprocess-only) but not an
external source-preprocessor hook. When the hook is absent, OMF uses temp
compile-input staging. Both paths leave application sources unchanged.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from typing import Dict, Optional


def detect_preprocess_capability(cobc_path: Optional[str] = None) -> Dict[str, object]:
    """Return the compile mechanism available on this platform."""
    cobc = cobc_path or shutil.which("cobc") or ""
    info: Dict[str, object] = {
        "cobc": cobc or None,
        "version": "",
        "external_hook": False,
        "hook_flag": "",
        "mechanism": "staging",
        "detail": "GnuCOBOL not found; compile-input staging is the documented fallback.",
    }
    if not cobc:
        return info

    try:
        ver = subprocess.run([cobc, "--version"], capture_output=True, text=True, encoding="utf-8", errors="backslashreplace", timeout=15)
        first = (ver.stdout or ver.stderr or "").splitlines()
        info["version"] = first[0].strip() if first else ""
    except Exception as exc:
        info["detail"] = f"Unable to read cobc version: {exc}"

    help_text = ""
    try:
        res = subprocess.run([cobc, "--help"], capture_output=True, text=True, encoding="utf-8", errors="backslashreplace", timeout=15)
        help_text = (res.stdout or "") + "\n" + (res.stderr or "")
    except Exception as exc:
        info["detail"] = f"Unable to read cobc help: {exc}. Using temp compile-input staging."
        return info

    # Accept either -preprocess or --preprocess as an external hook.
    # Do not treat -E / -P (internal listing) as an external hook.
    match = re.search(r"(?m)^\s*(--preprocess|-preprocess)(?:\s|$)", help_text)
    if match:
        info["external_hook"] = True
        info["hook_flag"] = match.group(1)
        info["mechanism"] = "hook"
        info["detail"] = (
            f"External preprocessor hook {match.group(1)} is available. "
            "OMF can compile original paths through the hook."
        )
    else:
        info["detail"] = (
            "This cobc build has no external preprocessor hook (-preprocess/--preprocess). "
            "OMF uses disposable temp compile-input staging. Application sources are not modified. "
            "cobc -E is the compiler's own preprocess-only mode and is not an OMF hook."
        )
    return info


def select_mechanism(mode: str, capability: Optional[Dict[str, object]] = None) -> Dict[str, object]:
    """Resolve auto|hook|staging against detected capability."""
    cap = capability or detect_preprocess_capability()
    requested = (mode or "auto").strip().lower()
    if requested not in ("auto", "hook", "staging"):
        requested = "auto"
    hook_ok = bool(cap.get("external_hook"))
    if requested == "staging" or (requested == "auto" and not hook_ok) or (requested == "hook" and not hook_ok):
        mechanism = "staging"
    else:
        mechanism = "hook"
    return {
        "requested": requested,
        "mechanism": mechanism,
        "fallback": requested == "hook" and not hook_ok,
        "capability": cap,
    }
