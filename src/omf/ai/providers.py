"""Provider-neutral AI adapters. No vendor SDK is imported by core."""

from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from typing import Optional


class ProviderError(RuntimeError):
    pass


DEFAULT_MODELS = {
    "grok": "grok-4",
    "openai": "gpt-4.1-mini",
    "anthropic": "claude-3-5-sonnet-latest",
    "openai-compatible": "",
    "local": "",
    "cli-agent": "",
}

DEFAULT_ENDPOINTS = {
    "grok": "https://api.x.ai/v1/chat/completions",
    "openai": "https://api.openai.com/v1/chat/completions",
    "openai-compatible": "",
    "local": "http://127.0.0.1:11434/v1/chat/completions",
}


def resolve_model(provider: str, configured: str) -> str:
    model = (configured or "").strip()
    if model:
        return model
    return DEFAULT_MODELS.get((provider or "").lower(), "")


def resolve_endpoint(provider: str, endpoint_env: str) -> str:
    env_name = endpoint_env or "OMF_AI_ENDPOINT"
    override = os.environ.get(env_name, "").strip()
    if override:
        return override
    return DEFAULT_ENDPOINTS.get((provider or "").lower(), "")


class AiProvider:
    """Small HTTP/CLI adapter. Credentials come from the environment only."""

    def __init__(
        self,
        provider: str,
        model: str = "",
        endpoint_env: str = "OMF_AI_ENDPOINT",
        api_key_env: str = "OMF_AI_API_KEY",
        cli_executable: str = "",
        timeout: int = 60,
    ):
        self.provider = (provider or "grok").strip().lower()
        self.model = resolve_model(self.provider, model)
        self.endpoint_env = endpoint_env or "OMF_AI_ENDPOINT"
        self.api_key_env = api_key_env or "OMF_AI_API_KEY"
        self.cli_executable = cli_executable or ""
        self.timeout = timeout

    def configured(self) -> bool:
        if self.provider == "cli-agent":
            return bool(self.cli_executable)
        if os.environ.get(self.api_key_env):
            return True
        if self.provider == "local" and resolve_endpoint(self.provider, self.endpoint_env):
            return True
        return False

    def complete(self, prompt: str) -> str:
        if self.provider == "cli-agent":
            return self._complete_cli(prompt)
        if self.provider == "anthropic":
            return self._complete_anthropic(prompt)
        return self._complete_openai_compatible(prompt)

    def _api_key(self) -> str:
        return os.environ.get(self.api_key_env, "")

    def _complete_openai_compatible(self, prompt: str) -> str:
        endpoint = resolve_endpoint(self.provider, self.endpoint_env)
        if not endpoint:
            raise ProviderError(
                f"No endpoint configured for provider '{self.provider}'. "
                f"Set {self.endpoint_env} or choose a provider with a default endpoint."
            )
        if not self.model:
            raise ProviderError(f"No model configured for provider '{self.provider}'. Set [ai] model.")
        key = self._api_key()
        if self.provider != "local" and not key:
            raise ProviderError(
                f"AI API key is not set. Export {self.api_key_env} (value is never written to reports)."
            )
        body = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {
                    "role": "system",
                    "content": "You map mainframe constructs to OMF ABI calls. Reply with one JSON object only.",
                },
                {"role": "user", "content": prompt},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return _post_json(endpoint, body, headers, self.timeout, openai_style=True)

    def _complete_anthropic(self, prompt: str) -> str:
        endpoint = resolve_endpoint("anthropic", self.endpoint_env) or "https://api.anthropic.com/v1/messages"
        key = self._api_key()
        if not key:
            raise ProviderError(f"AI API key is not set. Export {self.api_key_env}.")
        if not self.model:
            raise ProviderError("No Anthropic model configured. Set [ai] model.")
        body = {
            "model": self.model,
            "max_tokens": 1024,
            "temperature": 0,
            "messages": [{"role": "user", "content": prompt}],
        }
        headers = {
            "Content-Type": "application/json",
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
        }
        return _post_json(endpoint, body, headers, self.timeout, openai_style=False)

    def _complete_cli(self, prompt: str) -> str:
        exe = self.cli_executable
        if not exe:
            raise ProviderError("cli-agent executable is not configured.")
        try:
            res = subprocess.run(
                [exe],
                input=prompt,
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except Exception as exc:
            raise ProviderError(f"CLI agent failed to start: {exc}") from exc
        if res.returncode != 0:
            err = (res.stderr or "").strip().splitlines()
            raise ProviderError(err[0] if err else f"CLI agent exited {res.returncode}")
        return res.stdout or ""


def _post_json(url: str, body: dict, headers: dict, timeout: int, openai_style: bool) -> str:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:180]
        raise ProviderError(f"AI endpoint returned HTTP {exc.code}: {detail}") from exc
    except Exception as exc:
        raise ProviderError(f"AI endpoint request failed: {exc}") from exc
    try:
        payload = json.loads(raw)
    except Exception as exc:
        raise ProviderError(f"AI endpoint returned non-JSON: {exc}") from exc
    if openai_style:
        try:
            return payload["choices"][0]["message"]["content"]
        except Exception as exc:
            raise ProviderError("OpenAI-compatible response missing choices[0].message.content") from exc
    try:
        blocks = payload.get("content") or []
        texts = [b.get("text", "") for b in blocks if isinstance(b, dict)]
        text = "\n".join(t for t in texts if t)
        if not text:
            raise KeyError("content")
        return text
    except Exception as exc:
        raise ProviderError("Anthropic response missing content text") from exc
