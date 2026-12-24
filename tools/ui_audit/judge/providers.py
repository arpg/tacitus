"""Pluggable VLM provider interface and built-in adapters (default: OpenAI-compatible Qwen4 VLM).

Configuration resolves from CLI flags, environment variables, or an optional local
dotenv profile file (default auto-load if present: ~/.config/ui-audit/profile.env):
  - UI_AUDIT_VLM_BASE_URL      (default: http://127.0.0.1:8000/v1)
  - UI_AUDIT_VLM_MODEL         (default: qwen4-vl)
  - UI_AUDIT_VLM_API_KEY       (optional for local servers)
  - UI_AUDIT_VLM_API_KEY_FILE  (optional path to a file containing the API key)
  - UI_AUDIT_VLM_MAX_CONCURRENCY (default: 4)
  - UI_AUDIT_VLM_TIMEOUT       (default: 120)

Still 100% pluggable: swap to `openai`, `ollama`, `command`, `mock`, or register
any custom VLMProvider via register_provider().
"""
from __future__ import annotations

import base64
import json
import os
import re
import shlex
import subprocess
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable

DEFAULT_VLM_BASE_URL = "http://127.0.0.1:8000/v1"
DEFAULT_VLM_MODEL = "qwen4-vl"
DEFAULT_MAX_CONCURRENCY = 4
DEFAULT_ENV_PROFILE = Path.home() / ".config" / "ui-audit" / "profile.env"

_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.S | re.I)


def load_env_profile(profile_path: Path | str | None = None) -> dict[str, str]:
    """Read key=value pairs from an optional local dotenv profile (never overwrites explicit env vars)."""
    path = Path(profile_path).expanduser() if profile_path else DEFAULT_ENV_PROFILE
    loaded: dict[str, str] = {}
    try:
        if not path.is_file():
            return loaded
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key:
                loaded[key] = val
    except OSError:
        return {}
    return loaded


def _setting(
    explicit: str | None,
    env_names: list[str],
    profile: dict[str, str],
    default: str,
) -> str:
    if explicit:
        return explicit.strip()
    for name in env_names:
        if name and os.environ.get(name):
            return os.environ[name].strip()
    for name in env_names:
        if name and profile.get(name):
            return profile[name].strip()
    return default


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Robustly parse JSON returned by a VLM (handles <think> blocks and markdown fences)."""
    cleaned = _THINK_RE.sub("", raw_text or "").strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    m = _FENCE_RE.search(cleaned)
    if m:
        parsed = json.loads(m.group(1))
        if isinstance(parsed, dict):
            return parsed

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        parsed = json.loads(cleaned[start : end + 1])
        if isinstance(parsed, dict):
            return parsed

    raise ValueError(f"Could not extract JSON object from VLM response: {cleaned[:240]!r}")


def _encode_png_b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def resolve_api_key(
    *,
    api_key: str | None = None,
    api_key_env: str | None = None,
    api_key_file: Path | str | None = None,
    profile: dict[str, str] | None = None,
    fallback: str = "local",
) -> str:
    """Resolve an API key safely from arg, env, local profile, or key file without logging secrets."""
    prof = profile or {}
    if api_key:
        return api_key.strip()
    for env_name in [api_key_env, "UI_AUDIT_VLM_API_KEY"]:
        if env_name and os.environ.get(env_name):
            return os.environ[env_name].strip()
    for env_name in [api_key_env, "UI_AUDIT_VLM_API_KEY"]:
        if env_name and prof.get(env_name):
            return prof[env_name].strip()

    file_candidates = [
        api_key_file,
        os.environ.get("UI_AUDIT_VLM_API_KEY_FILE"),
        prof.get("UI_AUDIT_VLM_API_KEY_FILE"),
    ]
    for candidate in file_candidates:
        if not candidate:
            continue
        p = Path(candidate).expanduser()
        try:
            if p.is_file():
                val = p.read_text(encoding="utf-8").strip()
                if val:
                    return val
        except OSError:
            pass
    return fallback


class VLMProvider(ABC):
    """Minimal pluggable contract for any multimodal/vision LLM backend."""

    name: str = "base"
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY

    @abstractmethod
    def evaluate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path],
    ) -> dict[str, Any]:
        """Return a parsed JSON dict matching the UX evaluation schema."""

    def healthcheck(self) -> dict[str, Any]:
        """Optional read-only preflight check (does not load or evict models)."""
        return {"ok": True, "provider": self.name}


class OpenAICompatibleVLMProvider(VLMProvider):
    """OpenAI-compatible multimodal /v1/chat/completions provider (vLLM, SGLang, Ollama /v1, etc.)."""

    name = "openai"
    max_concurrency = DEFAULT_MAX_CONCURRENCY

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        api_key_env: str | None = None,
        api_key_file: Path | str | None = None,
        env_file: Path | str | None = None,
        timeout_s: float | None = None,
        temperature: float = 0.1,
        max_tokens: int = 2048,
        max_retries: int = 3,
        max_concurrency: int | None = None,
        chat_template_kwargs: dict[str, Any] | None = None,
    ) -> None:
        profile = load_env_profile(env_file)
        raw_base = _setting(base_url, ["UI_AUDIT_VLM_BASE_URL"], profile, DEFAULT_VLM_BASE_URL).rstrip("/")
        if not raw_base.endswith("/v1"):
            raw_base = f"{raw_base}/v1"
        self.base_url = raw_base
        self.model = _setting(model, ["UI_AUDIT_VLM_MODEL"], profile, DEFAULT_VLM_MODEL)
        self.api_key = resolve_api_key(
            api_key=api_key,
            api_key_env=api_key_env,
            api_key_file=api_key_file,
            profile=profile,
            fallback="local",
        )
        raw_timeout = str(timeout_s) if timeout_s is not None else None
        self.timeout_s = float(_setting(raw_timeout, ["UI_AUDIT_VLM_TIMEOUT"], profile, "120"))
        raw_conc = str(max_concurrency) if max_concurrency is not None else None
        self.max_concurrency = max(
            1, int(_setting(raw_conc, ["UI_AUDIT_VLM_MAX_CONCURRENCY"], profile, str(DEFAULT_MAX_CONCURRENCY)))
        )
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.max_retries = max(1, int(max_retries))
        self.chat_template_kwargs = dict(chat_template_kwargs) if chat_template_kwargs is not None else None

    def _headers(self) -> dict[str, str]:
        hdrs = {"Content-Type": "application/json", "User-Agent": "ui-audit/0.2"}
        if self.api_key:
            hdrs["Authorization"] = f"Bearer {self.api_key}"
        return hdrs

    def list_models(self) -> list[str]:
        """Read-only GET /v1/models check (never loads or evicts any model)."""
        url = f"{self.base_url}/models"
        req = urllib.request.Request(url, method="GET", headers=self._headers())
        with urllib.request.urlopen(req, timeout=min(self.timeout_s, 20.0)) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return [str(m.get("id", "")) for m in body.get("data", []) if isinstance(m, dict)]

    def healthcheck(self) -> dict[str, Any]:
        models = self.list_models()
        return {
            "ok": self.model in models if models else True,
            "provider": self.name,
            "base_url": self.base_url,
            "model": self.model,
            "available_models": models,
        }

    def build_payload(
        self, *, system_prompt: str, user_prompt: str, image_paths: list[Path]
    ) -> dict[str, Any]:
        user_content: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
        for p in image_paths:
            b64 = _encode_png_b64(p)
            user_content.append(
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}
            )
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        }
        if self.chat_template_kwargs is not None:
            payload["chat_template_kwargs"] = self.chat_template_kwargs
        return payload

    def evaluate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path],
    ) -> dict[str, Any]:
        payload = self.build_payload(
            system_prompt=system_prompt, user_prompt=user_prompt, image_paths=image_paths
        )
        url = f"{self.base_url}/chat/completions"
        data = json.dumps(payload).encode("utf-8")

        last_err: Exception | None = None
        for attempt in range(self.max_retries):
            req = urllib.request.Request(url, data=data, method="POST", headers=self._headers())
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:400]
                if exc.code in (429, 502, 503, 504) and attempt + 1 < self.max_retries:
                    time.sleep(1.5 * (2**attempt))
                    last_err = exc
                    continue
                raise RuntimeError(f"VLM endpoint {url} returned HTTP {exc.code}: {detail}") from exc
            except urllib.error.URLError as exc:
                if attempt + 1 < self.max_retries:
                    time.sleep(1.0 * (2**attempt))
                    last_err = exc
                    continue
                raise RuntimeError(
                    f"Could not reach VLM endpoint {url}: {exc.reason}. "
                    f"Configure UI_AUDIT_VLM_BASE_URL or ~/.config/ui-audit/profile.env."
                ) from exc
        else:  # pragma: no cover
            raise RuntimeError(f"VLM request failed after {self.max_retries} attempts: {last_err}")

        choices = body.get("choices") or []
        if not choices:
            raise RuntimeError(f"VLM response contained no choices: {body}")
        choice0 = choices[0]
        msg = choice0.get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        if not content:
            raise RuntimeError(
                f"VLM returned empty content (finish_reason={choice0.get('finish_reason')}, "
                f"has_reasoning={bool(msg.get('reasoning_content'))}). "
                f"Increase max_tokens or disable thinking mode."
            )
        parsed = extract_json_object(str(content))
        parsed.setdefault("_provider", self.name)
        parsed.setdefault("_model", self.model)
        return parsed


class Qwen4OpenAIProvider(OpenAICompatibleVLMProvider):
    """Default Qwen4 VLM provider over any OpenAI-compatible multimodal endpoint (vLLM, SGLang, etc.).

    Disables verbose reasoning tokens by default (`enable_thinking=False`) so
    structured JSON verdicts complete reliably and quickly, and enforces a polite
    default concurrency ceiling (`<= 4` unless overridden via config).
    """

    name = "qwen4"
    max_concurrency = DEFAULT_MAX_CONCURRENCY

    def __init__(self, **kwargs: Any) -> None:
        enable_thinking = bool(kwargs.pop("enable_thinking", False))
        conc = kwargs.get("max_concurrency")
        if conc is not None:
            kwargs["max_concurrency"] = max(1, min(int(conc), DEFAULT_MAX_CONCURRENCY))
        kwargs.setdefault("chat_template_kwargs", {"enable_thinking": enable_thinking})
        if enable_thinking:
            kwargs.setdefault("max_tokens", 4096)
        super().__init__(**kwargs)
        self.max_concurrency = max(1, min(self.max_concurrency, DEFAULT_MAX_CONCURRENCY))


class OllamaNativeProvider(VLMProvider):
    """Native Ollama /api/chat vision provider."""

    name = "ollama"
    max_concurrency = 2

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        env_file: Path | str | None = None,
        timeout_s: float | None = None,
    ) -> None:
        profile = load_env_profile(env_file)
        self.base_url = _setting(base_url, ["UI_AUDIT_VLM_BASE_URL"], profile, "http://127.0.0.1:11434").rstrip("/")
        self.model = _setting(model, ["UI_AUDIT_VLM_MODEL"], profile, DEFAULT_VLM_MODEL)
        raw_timeout = str(timeout_s) if timeout_s is not None else None
        self.timeout_s = float(_setting(raw_timeout, ["UI_AUDIT_VLM_TIMEOUT"], profile, "120"))

    def evaluate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path],
    ) -> dict[str, Any]:
        payload = {
            "model": self.model,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.1},
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": user_prompt,
                    "images": [_encode_png_b64(p) for p in image_paths],
                },
            ],
        }
        url = f"{self.base_url}/api/chat"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        content = body.get("message", {}).get("content", "")
        parsed = extract_json_object(str(content))
        parsed.setdefault("_provider", self.name)
        parsed.setdefault("_model", self.model)
        return parsed


class CommandProvider(VLMProvider):
    """Subprocess adapter: pipes JSON {system_prompt, user_prompt, image_paths} to any CLI."""

    name = "command"
    max_concurrency = DEFAULT_MAX_CONCURRENCY

    def __init__(self, command: str | list[str], *, timeout_s: float = 120.0) -> None:
        self.command = shlex.split(command) if isinstance(command, str) else list(command)
        self.timeout_s = timeout_s

    def evaluate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path],
    ) -> dict[str, Any]:
        req_payload = {
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "image_paths": [str(p) for p in image_paths],
        }
        proc = subprocess.run(
            self.command,
            input=json.dumps(req_payload),
            capture_output=True,
            text=True,
            timeout=self.timeout_s,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"VLM command provider failed (exit {proc.returncode}): {proc.stderr.strip()[:300]}"
            )
        parsed = extract_json_object(proc.stdout)
        parsed.setdefault("_provider", self.name)
        return parsed


class MockVLMProvider(VLMProvider):
    """Deterministic offline provider for dry-runs and automated pipeline tests."""

    name = "mock"
    max_concurrency = DEFAULT_MAX_CONCURRENCY

    def evaluate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path],
    ) -> dict[str, Any]:
        return {
            "overall_score": 4.2,
            "verdict": "pass",
            "summary": f"Mock Qwen4 VLM dry-run evaluated {len(image_paths)} image(s).",
            "findings": [],
            "_provider": self.name,
            "_model": "qwen4-vl-mock",
        }


ProviderFactory = Callable[..., VLMProvider]

_PROVIDERS: dict[str, ProviderFactory] = {
    "qwen4": Qwen4OpenAIProvider,
    "openai": OpenAICompatibleVLMProvider,
    "ollama": OllamaNativeProvider,
    "command": CommandProvider,
    "mock": MockVLMProvider,
}


def register_provider(name: str, factory: ProviderFactory) -> None:
    """Register a custom VLM provider factory by name."""
    _PROVIDERS[name.lower()] = factory


def list_providers() -> list[str]:
    return sorted(_PROVIDERS)


def create_provider(name: str = "qwen4", **kwargs: Any) -> VLMProvider:
    key = name.lower()
    if key not in _PROVIDERS:
        raise ValueError(
            f"Unknown VLM provider {name!r}. Available: {', '.join(sorted(_PROVIDERS))}"
        )
    factory = _PROVIDERS[key]
    clean_kw = {k: v for k, v in kwargs.items() if v is not None}
    return factory(**clean_kw)
