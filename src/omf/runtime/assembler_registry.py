"""Registry for host assembler-routine adapters.

Data-driven: builtin (IBM/system interfaces) + optional custom registry from src/asm/registry.toml.
No routine-name branching in discovery/compiler/JES; they query this module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore


@dataclass(frozen=True)
class AssemblerAdapterBinding:
    name: str
    target_profile: str = "host-gnucobol"
    kind: str = "native_adapter"  # native_adapter | unsupported
    symbol: str = ""
    impl: str = ""  # path relative to repo root
    extra_sources: List[str] = field(default_factory=list)  # paths relative to repo root
    contract: str = ""
    evidence: List[str] = field(default_factory=list)
    routine_type: str = "assembler"  # assembler | system_utility | ims_dli
    build: bool = True  # whether compiler should build a shared module

    @property
    def normalized_name(self) -> str:
        return (self.name or "").upper()


def _repo_root() -> Path:
    # .../src/omf/runtime/assembler_registry.py -> repo root
    return Path(__file__).resolve().parents[3]


# Builtin IBM/system-interface adapters (generic platform support).
# Data-only: add entries here (not scattered name checks in logic).
_BUILTIN_BINDINGS: List[AssemblerAdapterBinding] = [
    AssemblerAdapterBinding(
        name="CEEDAYS",
        symbol="CEEDAYS",
        impl="src/omf/native/system_services.c",
        extra_sources=["src/omf/native/le_stub_host.c"],
        routine_type="system_utility",
        contract="IBM LE CEEDAYS date-to-Lilian service; host adapter.",
        evidence=["IBM LE CEEDAYS interface"],
    ),
    AssemblerAdapterBinding(
        name="CEELOCT",
        symbol="CEELOCT",
        impl="src/omf/native/system_services.c",
        extra_sources=["src/omf/native/le_stub_host.c"],
        routine_type="system_utility",
        contract="IBM LE CEELOCT local time service; host adapter.",
        evidence=["IBM LE CEELOCT interface"],
    ),
    AssemblerAdapterBinding(
        name="CEEGMT",
        symbol="CEEGMT",
        impl="src/omf/native/system_services.c",
        extra_sources=["src/omf/native/le_stub_host.c"],
        routine_type="system_utility",
        contract="IBM LE CEEGMT UTC time service; host adapter.",
        evidence=["IBM LE CEEGMT interface"],
    ),
    AssemblerAdapterBinding(
        name="CEEDATM",
        symbol="CEEDATM",
        impl="src/omf/native/system_services.c",
        extra_sources=["src/omf/native/le_stub_host.c"],
        routine_type="system_utility",
        contract="IBM LE CEEDATM date format service; host adapter.",
        evidence=["IBM LE CEEDATM interface"],
    ),
    AssemblerAdapterBinding(
        name="CEE3ABD",
        symbol="CEE3ABD",
        impl="src/omf/native/system_services.c",
        extra_sources=["src/omf/native/le_stub_host.c"],
        routine_type="system_utility",
        contract="IBM LE CEE3ABD abnormal termination service; host adapter.",
        evidence=["IBM LE CEE3ABD interface"],
    ),
    AssemblerAdapterBinding(
        name="DSNTIAC",
        symbol="DSNTIAC",
        impl="src/omf/native/dsntiac.c",
        extra_sources=[],
        routine_type="system_utility",
        contract="DB2 DSNTIAC application-compatibility interface; host adapter.",
        evidence=["IBM DB2 DSNTIAC interface"],
    ),
    AssemblerAdapterBinding(
        name="CBLTDLI",
        symbol="CBLTDLI",
        impl="",
        extra_sources=[],
        routine_type="ims_dli",
        build=False,  # provided by runtime bridge/IMS support, not built as standalone module here
        contract="IMS DL/I CBLTDLI interface; handled by OMF IMS runtime support.",
        evidence=["IBM IMS CBLTDLI interface"],
    ),
]


def _load_custom_registry(path: Path) -> List[AssemblerAdapterBinding]:
    if not path.exists():
        return []
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    items = data.get("adapters", []) or []
    out: List[AssemblerAdapterBinding] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").upper().strip()
        if not name:
            continue
        out.append(
            AssemblerAdapterBinding(
                name=name,
                target_profile=str(item.get("target_profile") or "host-gnucobol"),
                kind=str(item.get("kind") or "native_adapter"),
                symbol=str(item.get("symbol") or name),
                impl=str(item.get("impl") or ""),
                extra_sources=[str(x) for x in (item.get("extra_sources") or [])],
                contract=str(item.get("contract") or ""),
                evidence=[str(x) for x in (item.get("evidence") or [])],
                routine_type=str(item.get("routine_type") or "assembler"),
                build=bool(item.get("build", True)),
            )
        )
    return out


def load_bindings(
    *,
    target_profile: str = "host-gnucobol",
    repo_root: Optional[Path] = None,
    custom_registry_path: Optional[Path] = None,
) -> Dict[str, AssemblerAdapterBinding]:
    """Load builtin + custom bindings for a target profile.

    Custom entries override builtin entries with the same name/target.
    Missing custom registry file is treated as empty.
    """
    root = repo_root or _repo_root()
    custom_path = custom_registry_path or (root / "src" / "asm" / "registry.toml")
    merged: Dict[str, AssemblerAdapterBinding] = {}
    for b in _BUILTIN_BINDINGS:
        if b.target_profile == target_profile:
            merged[b.normalized_name] = b
    for b in _load_custom_registry(custom_path):
        if b.target_profile == target_profile:
            merged[b.normalized_name] = b
    return merged


def resolve_binding(
    name: str,
    *,
    target_profile: str = "host-gnucobol",
    repo_root: Optional[Path] = None,
    custom_registry_path: Optional[Path] = None,
) -> Optional[AssemblerAdapterBinding]:
    if not name:
        return None
    bindings = load_bindings(
        target_profile=target_profile,
        repo_root=repo_root,
        custom_registry_path=custom_registry_path,
    )
    return bindings.get(name.upper())


def list_bindings(
    *,
    target_profile: str = "host-gnucobol",
    repo_root: Optional[Path] = None,
    custom_registry_path: Optional[Path] = None,
) -> List[AssemblerAdapterBinding]:
    bindings = load_bindings(
        target_profile=target_profile,
        repo_root=repo_root,
        custom_registry_path=custom_registry_path,
    )
    return sorted(bindings.values(), key=lambda b: b.normalized_name)
