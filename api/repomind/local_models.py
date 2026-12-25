"""Opt-in, single-process model settings for the 127.0.0.1 desktop launcher."""

from __future__ import annotations

import re
import secrets
import threading
import time
from dataclasses import replace

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from . import indexer, provider_reply
from .config import Config
from .provider import local_chat_options

# Only this table can choose a destination. URLs, headers, paths and proxy
# settings are never accepted from the browser, model list or a model reply.
_ENDPOINTS = {
    "openai": ("OpenAI", "https://api.openai.com/v1"),
    "deepseek": ("DeepSeek", "https://api.deepseek.com"),
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1"),
}
FORBIDDEN = "仅允许本机开发者从同源工作台操作"
_INVALID = "请检查模型配置格式"
_STALE = "模型配置已更新，请重新打开设置"
_PROTOCOL = "模型服务返回格式异常或响应过大"
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,149}")
_KEY = re.compile(r"[!-~]{8,512}")


def trusted(request: Request) -> bool:
    """Use the actual listener address; the launcher disables proxy headers."""
    listener = request.scope.get("server")
    if (
        not request.client
        or request.client.host != "127.0.0.1"
        or not listener
        or listener[0] != "127.0.0.1"
        or request.scope.get("scheme") != "http"
    ):
        return False
    host = "127.0.0.1" + (f":{listener[1]}" if listener[1] != 80 else "")
    headers = request.headers
    origins = headers.getlist("origin")
    if (
        headers.getlist("host") != [host]
        or any(h == "forwarded" or h.startswith("x-forwarded-") for h in headers)
        or (origins and origins != ["http://" + host])
    ):
        return False
    site = headers.getlist("sec-fetch-site")
    if request.method in ("GET", "HEAD"):
        return site in ([], ["none"], ["same-origin"])
    return bool(origins) and site in ([], ["same-origin"])


def _safe_model(model: object, *keys: str) -> bool:
    return (
        isinstance(model, str)
        and bool(_MODEL.fullmatch(model))
        and "://" not in model
        and not model.lower().startswith("sk-")
        and not indexer.is_sensitive(model)
        and not any(key and key in model for key in keys)
    )


def _probe(provider: str, key: str, model: str | None):
    """One credential-scoped call. Never accept code, user prompts or a target URL."""
    test = model is not None
    url = _ENDPOINTS[provider][1] + ("/chat/completions" if test else "/models")
    body = None
    if test:
        body = {
            "model": model,
            "messages": [{"role": "user", "content": "Reply only with OK."}],
            **local_chat_options(provider, 96),
        }
    headers = {"Authorization": f"Bearer {key}", "Accept-Encoding": "identity"}
    deadline = time.monotonic() + 25
    try:
        with httpx.Client(
            trust_env=False, follow_redirects=False, timeout=httpx.Timeout(18, connect=6)
        ) as client:
            with client.stream(
                "POST" if test else "GET", url, headers=headers, json=body
            ) as response:
                if response.status_code != 200:
                    raise HTTPException(502, f"模型服务返回 HTTP {response.status_code}")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ValueError
                buf = bytearray()
                for chunk in response.iter_bytes():
                    if len(buf) + len(chunk) > (65536 if test else 4 * 1024 * 1024):
                        raise ValueError
                    if time.monotonic() > deadline:
                        raise httpx.ReadTimeout("timeout")
                    buf.extend(chunk)
        envelope = provider_reply.parse(buf.decode("utf-8"))
        if not isinstance(envelope, dict) or envelope.get("error") is not None:
            raise ValueError
        if test:
            if not provider_reply.completion_text(envelope, False).strip():
                raise ValueError
            return {"ok": True}
        rows = envelope.get("data")
        if not isinstance(rows, list) or len(rows) > 10000:
            raise ValueError
        models = sorted(
            {row["id"] for row in rows if isinstance(row, dict) and _safe_model(row.get("id"), key)}
        )
        if rows and not models:
            raise ValueError
        return {"models": models}
    except httpx.HTTPError:
        raise HTTPException(502, "模型服务连接失败或超时，未自动重试") from None
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
        OverflowError,
        provider_reply.ProviderError,
    ):
        raise HTTPException(502, _PROTOCOL) from None


class LocalModels:
    """A replaceable, revocable binding. Only this instance retains a saved key."""

    def __init__(self, base: Config):
        if not base.demo or not base.embedded or base.remote or base.keys or base.key:
            raise ValueError("Local settings require an unconfigured embedded demo.")
        self._base = base
        self._lock = threading.RLock()
        self.clear()

    def clear(self):
        with self._lock:
            self._revision = secrets.token_hex(16)
            self._current = self._base
            self._secret = ""

    def current(self) -> Config:
        with self._lock:
            return self._current

    @property
    def remote(self):
        return self.current().remote

    def _credential(self, route: Config) -> str:
        # A worker holding an obsolete immutable snapshot cannot obtain a
        # replacement key or make the next call after settings are cleared.
        with self._lock:
            if route is not self._current or not self._secret:
                raise provider_reply.ProviderError("模型配置已变更，请重新创建任务")
            return self._secret

    def status(self):
        with self._lock:
            cfg = self._current
            return {
                "enabled": cfg.remote,
                "provider": cfg.provider if cfg.remote else "openai",
                "model": cfg.model if cfg.remote else "",
                "revision": self._revision,
                "providers": [
                    {"id": name, "label": label, "base_url": url}
                    for name, (label, url) in _ENDPOINTS.items()
                ],
            }

    def apply(self, action: str, data):
        with self._lock:
            if not isinstance(data, dict) or not isinstance(data.get("revision"), str):
                raise HTTPException(422, _INVALID)
            if data["revision"] != self._revision:
                raise HTTPException(409, _STALE)
            if action == "clear":
                if data.keys() != {"revision"}:
                    raise HTTPException(422, _INVALID)
                self.clear()
                return self.status()
            provider = data.get("provider")
            key = data.get("api_key", "")
            if (
                data.keys() - {"revision", "provider", "api_key", "model"}
                or not isinstance(provider, str)
                or provider not in _ENDPOINTS
                or not isinstance(key, str)
            ):
                raise HTTPException(422, _INVALID)
            if provider == self._current.provider:
                key = key or self._secret
            elif key and key == self._secret:
                raise HTTPException(422, "切换服务商时请使用对应的新密钥")
            if not _KEY.fullmatch(key):
                raise HTTPException(422, "请填写所选服务商的 API 密钥")
            model = None if action == "models" else data.get("model")
            if action != "models" and not _safe_model(model, key, self._secret):
                raise HTTPException(422, "请检查模型 ID")
            if action == "enable":
                revision = secrets.token_hex(16)
                self._current = replace(
                    self._base,
                    provider=provider,
                    model=model,
                    base_url=_ENDPOINTS[provider][1],
                    local_revision=revision,
                    local_key=self._credential,
                )
                self._secret = key
                self._revision = revision
                return self.status()
        # Never hold the settings lock over DNS, TLS or a model request.
        result = _probe(provider, key, model)
        with self._lock:
            if data["revision"] != self._revision:
                raise HTTPException(409, _STALE)
            return result

    def router(self, principal):
        router = APIRouter(prefix="/api/local-model")

        def developer(request: Request, person=Depends(principal)):
            if person.role != "developer" or request.scope.get("query_string"):
                raise HTTPException(403, FORBIDDEN)

        @router.get("", dependencies=[Depends(developer)])
        def settings():
            return self.status()

        @router.post("/{action}", dependencies=[Depends(developer)])
        async def configure(action: str, request: Request):
            if action not in ("models", "test", "enable", "clear"):
                raise HTTPException(404, "操作不存在")
            headers = request.headers
            if (
                headers.getlist("x-repomind-local") != ["1"]
                or len(headers.getlist("content-type")) != 1
                or headers["content-type"].partition(";")[0].strip().lower() != "application/json"
            ):
                raise HTTPException(403, FORBIDDEN)
            # Deliberately avoid default validation errors, which reflect
            # submitted fields (including malformed credential input).
            try:
                raw = await request.body()
                if len(raw) > 16384:
                    raise ValueError
                data = provider_reply.parse(raw.decode("utf-8"))
            except (ValueError, RecursionError, OverflowError):
                raise HTTPException(422, _INVALID) from None
            return await run_in_threadpool(self.apply, action, data)

        return router
