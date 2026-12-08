"""Regression tests for DFHAID 3270 AID values (EF-2)."""

from pathlib import Path
import re


REPO_ROOT = Path(__file__).resolve().parents[2]
DFHAID_COPIES = [
    REPO_ROOT / "src/omf/runtime/copybooks/DFHAID.cpy",
    REPO_ROOT / ".omf/generated/cpy/DFHAID.cpy",
]

EXPECTED = {
    "DFHNULL": "00",
    "DFHENTER": "7D",
    "DFHCLEAR": "6D",
    "DFHCLRP": "6A",
    "DFHPEN": "7E",
    "DFHOPID": "E8",
    "DFHMSRE": "E9",
    "DFHSTRF": "EA",
    "DFHTRIG": "EB",
    "DFHPA1": "6C",
    "DFHPA2": "6E",
    "DFHPA3": "6B",
    "DFHPF1": "F1",
    "DFHPF2": "F2",
    "DFHPF3": "F3",
    "DFHPF4": "F4",
    "DFHPF5": "F5",
    "DFHPF6": "F6",
    "DFHPF7": "F7",
    "DFHPF8": "F8",
    "DFHPF9": "F9",
    "DFHPF10": "7A",
    "DFHPF11": "7B",
    "DFHPF12": "7C",
    "DFHPF13": "C1",
    "DFHPF14": "C2",
    "DFHPF15": "C3",
    "DFHPF16": "C4",
    "DFHPF17": "C5",
    "DFHPF18": "C6",
    "DFHPF19": "C7",
    "DFHPF20": "C8",
    "DFHPF21": "C9",
    "DFHPF22": "4A",
    "DFHPF23": "4B",
    "DFHPF24": "4C",
}


def _parse_dfhaid(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    values = {}
    for name, hexval in re.findall(r"\b(DFH[A-Z0-9]+)\s+PIC\s+X\s+VALUE\s+X'([0-9A-F]{2})'", text):
        values[name] = hexval.upper()
    return values


def test_dfhaid_aid_values_match_3270_spec():
    for path in DFHAID_COPIES:
        assert path.exists(), f"Missing DFHAID copybook: {path}"
        values = _parse_dfhaid(path)
        for name, expected in EXPECTED.items():
            assert values.get(name) == expected, (
                f"{path}: {name} expected X'{expected}' but got X'{values.get(name)}'"
            )
