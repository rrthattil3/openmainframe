"""Unit tests for keyword-mapper cache, validation, and deterministic reuse."""

import json
from pathlib import Path

from omf.ai.cache import KeywordMapperCache
from omf.ai.mapper import KeywordMapper
from omf.ai.validate import validate_mapping
from omf.config.schema import OMFConfig
from omf.preproc.engine import PreprocessorEngine


class _FakeProvider:
    def __init__(self, payload):
        self.payload = payload
        self.calls = 0
        self.model = "fake-model"

    def configured(self):
        return True

    def complete(self, prompt):
        self.calls += 1
        return json.dumps(self.payload)


def test_validation_rejects_business_logic_and_fabricated_success():
    ok, errors, _ = validate_mapping(
        {
            "construct_kind": "SQL",
            "canonical_construct": "SQL:GRANT",
            "supported": True,
            "abi_call": "OMFSQL",
            "emission": "           MOVE 0 TO SQLCODE",
            "reason": "no",
            "alters_business_logic": True,
            "touches_app_source": False,
        },
        skip_compile_smoke=True,
    )
    assert ok is False
    assert errors


def test_cache_reused_and_survives_project_clean(tmp_path):
    cache = KeywordMapperCache(tmp_path / "global" / "keyword-mapper.sqlite")
    provider = _FakeProvider(
        {
            "construct_kind": "CICS",
            "canonical_construct": "CICS:FOOBAR",
            "supported": False,
            "abi_call": "NONE",
            "emission": "           MOVE 16 TO OMF-CICS-RESP",
            "reason": "unknown verb",
            "alters_business_logic": False,
            "touches_app_source": False,
        }
    )
    cfg = OMFConfig()
    cfg.ai.enabled = True
    mapper = KeywordMapper(cfg, base_dir=tmp_path, cache=cache, provider=provider, skip_compile_smoke=True)
    first = mapper.resolve("CICS", "FOOBAR", dialect="auto")
    second = mapper.resolve("CICS", "FOOBAR", dialect="auto")
    assert first and first["validation_status"] == "validated"
    assert second["mapping_source"] == "cache"
    assert provider.calls == 1

    project_build = tmp_path / ".omf" / "build"
    project_build.mkdir(parents=True)
    (project_build / "build-manifest.json").write_text("{}", encoding="utf-8")
    # Project clean removes build artifacts, not the global mapper cache.
    import shutil

    shutil.rmtree(project_build)
    assert cache.path.is_file()
    assert cache.count() == 1
    assert cache.clear() == 1
    assert cache.count() == 0


def test_preprocessor_uses_validated_mapping_for_unknown_verb():
    provider = _FakeProvider(
        {
            "construct_kind": "CICS",
            "canonical_construct": "CICS:FOOBAR",
            "supported": False,
            "abi_call": "NONE",
            "emission": "           MOVE 16 TO OMF-CICS-RESP",
            "reason": "unknown verb",
            "alters_business_logic": False,
            "touches_app_source": False,
        }
    )
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as tmp:
        cfg = OMFConfig()
        cfg.ai.enabled = True
        mapper = KeywordMapper(
            cfg,
            cache=KeywordMapperCache(Path(tmp) / "cache.sqlite"),
            provider=provider,
            skip_compile_smoke=True,
        )
        engine = PreprocessorEngine(resolver=mapper.resolve)
        src = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. T.
       PROCEDURE DIVISION.
           EXEC CICS FOOBAR END-EXEC.
           GOBACK.
"""
        result = engine.preprocess(src, source_path="T.cbl")
        assert result.unresolved == []
        assert "MOVE 16 TO OMF-CICS-RESP" in result.text
        assert any(item.get("mapping_source") in ("ai", "cache") for item in result.reports)
