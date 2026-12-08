"""3270 logical-action keymap, AID bytes, and on-screen legend."""

from __future__ import annotations

from typing import Dict, List, Optional


LOGICAL_ACTIONS = (
    "enter",
    "pf1",
    "pf2",
    "pf3",
    "pf4",
    "pf5",
    "pf6",
    "pf7",
    "pf8",
    "pf9",
    "pf10",
    "pf11",
    "pf12",
    "pf13",
    "pf14",
    "pf15",
    "pf16",
    "pf17",
    "pf18",
    "pf19",
    "pf20",
    "pf21",
    "pf22",
    "pf23",
    "pf24",
    "pa1",
    "pa2",
    "pa3",
    "clear",
    "attn",
    "newline",
    "field_next",
    "field_prev",
    "local_quit",
)

LOCAL_ACTIONS = {"field_next", "field_prev", "local_quit", "newline"}

# Standard 3270 AID bytes. newline is local (not submitted as an AID).
AID_BYTES = {
    "enter": b"\x7d",
    "clear": b"\x6d",
    "pa1": b"\x6c",
    "pa2": b"\x6e",
    "pa3": b"\x6b",
    "attn": b"\xf0",
    "pf1": b"\xf1",
    "pf2": b"\xf2",
    "pf3": b"\xf3",
    "pf4": b"\xf4",
    "pf5": b"\xf5",
    "pf6": b"\xf6",
    "pf7": b"\xf7",
    "pf8": b"\xf8",
    "pf9": b"\xf9",
    "pf10": b"\x7a",
    "pf11": b"\x7b",
    "pf12": b"\x7c",
    "pf13": b"\xc1",
    "pf14": b"\xc2",
    "pf15": b"\xc3",
    "pf16": b"\xc4",
    "pf17": b"\xc5",
    "pf18": b"\xc6",
    "pf19": b"\xc7",
    "pf20": b"\xc8",
    "pf21": b"\xc9",
    "pf22": b"\x4a",
    "pf23": b"\x4b",
    "pf24": b"\x4c",
}


def default_keymap() -> Dict[str, List[str]]:
    """Sane defaults. Escape/PageUp/PageDown cover terminals that capture F-keys."""
    mapping = {
        "enter": ["enter"],
        "clear": ["ctrl+shift+c"],
        "attn": ["ctrl+shift+a"],
        "newline": ["ctrl+enter"],
        "field_next": ["tab"],
        "field_prev": ["shift+tab"],
        "local_quit": ["ctrl+c"],
        "pa1": ["ctrl+f1"],
        "pa2": ["ctrl+f2"],
        "pa3": ["ctrl+f3"],
    }
    for n in range(1, 13):
        mapping[f"pf{n}"] = [f"f{n}"]
    mapping["pf3"] = ["f3", "escape"]
    mapping["pf7"] = ["f7", "pageup"]
    mapping["pf8"] = ["f8", "pagedown"]
    for n in range(13, 25):
        mapping[f"pf{n}"] = [f"shift+f{n - 12}"]
    return mapping


def merge_keymap(user: Optional[Dict[str, List[str]]] = None) -> Dict[str, List[str]]:
    merged = default_keymap()
    for key, value in (user or {}).items():
        logical = str(key).strip().lower()
        if not logical:
            continue
        if value is None:
            continue
        keys = [str(item).strip().lower() for item in value if str(item).strip()]
        if keys:
            merged[logical] = keys
    return merged


def validate_keymap(keymap: Dict[str, List[str]]) -> List[str]:
    issues: List[str] = []
    seen: Dict[str, str] = {}
    for logical, keys in keymap.items():
        if logical not in LOGICAL_ACTIONS:
            issues.append(f"terminal.keymap.{logical} is not a known 3270 action.")
            continue
        if not keys:
            issues.append(f"terminal.keymap.{logical} must list at least one physical key.")
            continue
        for physical in keys:
            name = str(physical).strip().lower()
            if not name:
                issues.append(f"terminal.keymap.{logical} contains an empty key name.")
                continue
            if name in seen and seen[name] != logical:
                issues.append(
                    f"Physical key '{name}' is bound to both '{seen[name]}' and '{logical}'."
                )
            else:
                seen[name] = logical
    if "local_quit" not in keymap or not keymap.get("local_quit"):
        issues.append("terminal.keymap.local_quit is required.")
    if "enter" not in keymap or not keymap.get("enter"):
        issues.append("terminal.keymap.enter is required.")
    return issues


def lookup_action(keymap: Dict[str, List[str]], physical_key: str) -> Optional[str]:
    name = (physical_key or "").strip().lower()
    if not name:
        return None
    for logical, keys in keymap.items():
        if name in [str(k).strip().lower() for k in keys]:
            return logical
    return None


def aid_for(logical: str) -> Optional[bytes]:
    return AID_BYTES.get((logical or "").strip().lower())


def is_local_action(logical: str) -> bool:
    return (logical or "").strip().lower() in LOCAL_ACTIONS


def _first(keymap: Dict[str, List[str]], logical: str) -> str:
    keys = keymap.get(logical) or []
    return keys[0] if keys else "?"


def _joined(keymap: Dict[str, List[str]], logical: str) -> str:
    keys = keymap.get(logical) or []
    return "/".join(keys) if keys else "?"


def legend(keymap: Dict[str, List[str]], profile: str = "default", width: int = 120) -> str:
    """Effective-mapping bar text. Reflects resolved config, not hardcoded keys."""
    parts = [
        f"Enter={_first(keymap, 'enter')}",
        f"PF3={_joined(keymap, 'pf3')}",
        f"PF7/PF8={_first(keymap, 'pf7')}/{_first(keymap, 'pf8')}",
        f"Tab={_first(keymap, 'field_next')}/{_first(keymap, 'field_prev')}",
        f"Quit={_first(keymap, 'local_quit')}",
        f"profile={profile or 'default'}",
    ]
    text = " | ".join(parts)
    if width and len(text) > width:
        return text[: max(0, width - 1)] + "…"
    return text
