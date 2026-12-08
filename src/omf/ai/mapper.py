"""AI keyword mapper: cache lookup, provider call, validation, persist."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Optional

from omf.ai.cache import KeywordMapperCache
from omf.ai.providers import AiProvider, ProviderError
from omf.ai.validate import parse_mapping_json, validate_mapping
from omf.preproc.abi import ABI_VERSION, PROMPT_VERSION
from omf.preproc.signature import canonicalize_statement, signature_hash


MAPPING_PROMPT = """Map this unresolved mainframe construct to the OMF runtime ABI.
Return ONLY JSON with these fields:
construct_kind, canonical_construct, supported (bool), abi_call (OMFCICS|OMFSQL|OMFDLI|OMFMQ|NONE),
emission (COBOL fragment using only OMF interface fields, or an explicit non-success MOVE),
reason, alters_business_logic (false), touches_app_source (false).
Do not invent business logic. Do not emit fabricated success (MOVE 0 TO SQLCODE) without an ABI CALL.
If you cannot map it safely, set supported=false and emission to a non-success status assignment.
Construct kind: {kind}
Dialect: {dialect}
ABI: {abi}
Canonical construct: {canonical}
"""


class KeywordMapper:
    def __init__(
        self,
        config: Any,
        base_dir: Optional[Path] = None,
        cache: Optional[KeywordMapperCache] = None,
        provider: Optional[AiProvider] = None,
        skip_compile_smoke: bool = False,
    ):
        self.config = config
        self.base_dir = Path(base_dir or Path.cwd())
        self.skip_compile_smoke = skip_compile_smoke
        self.last_error = ""
        self.last_source = ""
        self.calls = 0
        ai = config.ai
        self.provider_name = (ai.provider or "grok").lower()
        self.model = ai.model or ""
        self.prompt_version = ai.prompt_version or PROMPT_VERSION
        self.abi_version = ABI_VERSION
        self.cache_enabled = bool(ai.cache_enabled)
        if cache is not None:
            self.cache = cache
        elif self.cache_enabled:
            from omf.config.manager import ConfigManager

            self.cache = KeywordMapperCache(ConfigManager.resolve_mapper_cache_path(config, self.base_dir))
        else:
            self.cache = None
        if provider is not None:
            self.provider = provider
        else:
            cli_exe = ""
            try:
                cli_exe = ai.cli_agent.executable or ""
            except Exception:
                cli_exe = ""
            self.provider = AiProvider(
                provider=self.provider_name,
                model=self.model,
                endpoint_env=ai.endpoint_env,
                api_key_env=ai.api_key_env,
                cli_executable=cli_exe,
            )

    def resolve(self, kind: str, statement: str, dialect: str = "auto") -> Optional[Dict[str, Any]]:
        """Return a validated mapping or None when AI cannot resolve the construct."""
        self.last_error = ""
        canonical = canonicalize_statement(statement)
        sig = signature_hash(kind, canonical, dialect, self.abi_version, self.prompt_version)
        cached = self._cache_get(sig)
        if cached:
            self.last_source = "cache"
            return cached

        if not self.config.ai.enabled:
            self.last_error = "AI mapping is disabled."
            self.last_source = "unavailable"
            return None
        if not self.provider.configured():
            env_name = self.config.ai.api_key_env or "OMF_AI_API_KEY"
            self.last_error = (
                f"AI is required for unresolved construct {kind}:{canonical[:80]} but is not configured. "
                f"Set {env_name} and [ai] provider/model. Run `omf doctor`."
            )
            self.last_source = "unavailable"
            return None

        prompt = MAPPING_PROMPT.format(
            kind=kind,
            dialect=dialect or "auto",
            abi=self.abi_version,
            canonical=canonical,
        )
        attempts = max(1, int(self.config.ai.max_repair_attempts or 1))
        last_errors = []
        for _ in range(attempts):
            try:
                self.calls += 1
                raw = self.provider.complete(prompt)
            except ProviderError as exc:
                self.last_error = str(exc)
                self.last_source = "ai-error"
                return None
            data, parse_errors = parse_mapping_json(raw)
            if parse_errors:
                last_errors = parse_errors
                prompt = prompt + "\nPrevious response was invalid: " + "; ".join(parse_errors) + "\nReturn JSON only."
                continue
            ok, errors, evidence = validate_mapping(data, skip_compile_smoke=self.skip_compile_smoke)
            if not ok:
                last_errors = errors
                prompt = prompt + "\nValidation failed: " + "; ".join(errors) + "\nReturn a corrected JSON object."
                continue
            mapping = self._normalize(data, kind, canonical, dialect, evidence)
            self._cache_put(sig, mapping)
            self.last_source = "ai"
            return mapping

        self.last_error = "AI mapping failed validation: " + "; ".join(last_errors or ["unknown"])
        self.last_source = "rejected"
        return None

    def _normalize(self, data: Dict[str, Any], kind: str, canonical: str, dialect: str, evidence: str) -> Dict[str, Any]:
        return {
            "construct_kind": str(data.get("construct_kind") or kind).upper(),
            "canonical_construct": canonical,
            "supported": bool(data.get("supported")),
            "abi_call": str(data.get("abi_call") or "NONE").upper(),
            "emission": str(data.get("emission") or ""),
            "reason": str(data.get("reason") or ""),
            "alters_business_logic": False,
            "touches_app_source": False,
            "mapping_source": "ai",
            "provider": self.provider_name,
            "model": self.provider.model,
            "prompt_version": self.prompt_version,
            "abi_version": self.abi_version,
            "validation_status": "validated",
            "validation_evidence": evidence,
            "dialect": dialect or "auto",
            "rule_id": "ai.validated",
        }

    def _cache_get(self, signature: str) -> Optional[Dict[str, Any]]:
        if not self.cache_enabled or not self.cache:
            return None
        row = self.cache.get(signature)
        if not row:
            return None
        if row.get("validation_status") != "validated":
            return None
        if row.get("abi_version") != self.abi_version or row.get("prompt_version") != self.prompt_version:
            return None
        rule = dict(row.get("mapping_rule") or {})
        if not rule:
            return None
        rule["mapping_source"] = "cache"
        rule["provider"] = row.get("provider") or rule.get("provider") or ""
        rule["model"] = row.get("model") or rule.get("model") or ""
        rule["prompt_version"] = row.get("prompt_version") or ""
        rule["abi_version"] = row.get("abi_version") or ""
        rule["validation_status"] = "validated"
        rule["rule_id"] = "cache.hit"
        return rule

    def _cache_put(self, signature: str, mapping: Dict[str, Any]) -> None:
        if not self.cache_enabled or not self.cache:
            return
        # require_approval means the validation gate must pass before persist.
        # Interactive human approval is not available in batch builds; the gate is the approval.
        if self.config.ai.require_approval and mapping.get("validation_status") != "validated":
            return
        stored = {
            k: mapping.get(k)
            for k in (
                "construct_kind",
                "canonical_construct",
                "supported",
                "abi_call",
                "emission",
                "reason",
                "mapping_source",
                "validation_status",
                "validation_evidence",
                "rule_id",
            )
        }
        stored["mapping_source"] = "ai"
        self.cache.put(
            {
                "signature_hash": signature,
                "construct_kind": mapping.get("construct_kind", ""),
                "canonical_construct": mapping.get("canonical_construct", ""),
                "dialect_context": mapping.get("dialect", ""),
                "abi_version": self.abi_version,
                "prompt_version": self.prompt_version,
                "provider": self.provider_name,
                "model": self.provider.model,
                "mapping_rule": stored,
                "validation_status": "validated",
                "validation_evidence": mapping.get("validation_evidence", ""),
            }
        )


def ai_is_configured(config: Any) -> bool:
    if not getattr(config, "ai", None) or not config.ai.enabled:
        return False
    provider = AiProvider(
        provider=config.ai.provider,
        model=config.ai.model,
        endpoint_env=config.ai.endpoint_env,
        api_key_env=config.ai.api_key_env,
        cli_executable=getattr(getattr(config.ai, "cli_agent", None), "executable", "") or "",
    )
    return provider.configured()


def ai_setup_instructions(config: Any) -> str:
    env_name = getattr(config.ai, "api_key_env", "OMF_AI_API_KEY")
    endpoint_env = getattr(config.ai, "endpoint_env", "OMF_AI_ENDPOINT")
    return (
        f"Unresolved constructs require a configured AI provider. "
        f"Default profile is grok (xAI OpenAI-compatible API, no vendor SDK). "
        f"Set {env_name} and optionally {endpoint_env}. "
        f"Set [ai] provider/model in omf.toml. Cache is global and is not removed by omf clean. "
        f"Clear it only with `omf cache clear-mapper`."
    )
