"""Pluggable LLM backends.

Any OpenAI-compatible endpoint works (Ollama, LM Studio, llama.cpp, vLLM, the local
FreeLLMBackend router, OpenRouter, Groq, Gemini, Z.ai, OpenAI) plus native Anthropic.
Profiles live in profiles.json; keys are read from the environment via "env:NAME".
"""
from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET

import httpx


class LLMError(Exception):
    pass


def load_profiles(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def profile_meta(name: str, p: dict) -> dict:
    """Safe description of a profile: never leaks the key."""
    return {"name": name, "kind": p.get("kind", "openai_compat"),
            "model": p.get("model", ""), "base_url": p.get("base_url", ""),
            "local": str(p.get("base_url", "")).startswith(("http://localhost", "http://127."))}


class LLM:
    def __init__(self, profile: dict):
        self.kind = profile.get("kind", "openai_compat")
        self.base_url = os.path.expandvars(profile.get("base_url", "")).rstrip("/")
        self.model = profile.get("model", "")
        key = profile.get("api_key", "")
        self.api_key = os.getenv(key[4:], "") if key.startswith("env:") else key
        self.timeout = float(profile.get("timeout", 180))
        self.max_tokens = int(profile.get("max_tokens", 1200))

    def chat(self, system: str, user: str, temperature: float = 0.2) -> str:
        try:
            if self.kind == "anthropic":
                r = httpx.post("https://api.anthropic.com/v1/messages", timeout=self.timeout, headers={
                    "x-api-key": self.api_key, "anthropic-version": "2023-06-01"}, json={
                    "model": self.model, "max_tokens": self.max_tokens,
                    "temperature": temperature, "system": system,
                    "messages": [{"role": "user", "content": user}]})
                r.raise_for_status()
                return "".join(b.get("text", "") for b in r.json().get("content", []))
            if not self.base_url:
                raise LLMError("profile has no base_url")
            headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
            r = httpx.post(f"{self.base_url}/chat/completions", timeout=self.timeout, headers=headers, json={
                "model": self.model, "temperature": temperature, "max_tokens": self.max_tokens,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}]})
            if r.status_code >= 400:
                raise LLMError(f"HTTP {r.status_code}: {r.text[:300]}")
            body = r.json()
            msg = (body.get("choices") or [{}])[0].get("message") or {}
            content = msg.get("content")
            if not content:
                # reasoning models can spend the whole budget before emitting content
                raise LLMError(f"empty content (finish_reason="
                               f"{(body.get('choices') or [{}])[0].get('finish_reason')}); "
                               f"raise max_tokens in profiles.json")
            return content
        except LLMError:
            raise
        except Exception as ex:  # noqa: BLE001 - network layer
            raise LLMError(f"{type(ex).__name__}: {ex}") from ex

    def ping(self) -> dict:
        text = self.chat("You are a health check.", "Reply with the single word: ok", 0)
        return {"ok": True, "reply": text.strip()[:80], "model": self.model}


SYSTEM = (
    "You are a cautious sports betting analyst. Use ONLY the facts in the CONTEXT block "
    "(injuries, suspensions, form, schedule, news). Never invent facts. If the context says nothing "
    "useful, return zero adjustments and low confidence. Reply with JSON only, no prose, in this shape: "
    '{"adjust":{"home":0.0,"draw":0.0,"away":0.0},"confidence":0.0,"notes":["..."]} '
    "where each adjust value is between -1 and 1 (positive = outcome more likely than the market "
    "implies) and confidence is between 0 and 1."
)


def research(llm: LLM, event, context: str, market_probs: dict) -> dict:
    user = (f"EVENT: {event.home} vs {event.away} ({event.league}), start {event.start}\n"
            f"MARKET PROBABILITIES (no margin): {json.dumps({k: round(v, 3) for k, v in market_probs.items()})}\n"
            f"CONTEXT:\n{context or '(none provided)'}")
    raw = llm.chat(SYSTEM, user)
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        d = {}
    adj = {}
    for k in ("home", "draw", "away"):
        try:
            adj[k] = max(-1.0, min(1.0, float((d.get("adjust") or {}).get(k, 0) or 0)))
        except (TypeError, ValueError):
            adj[k] = 0.0
    try:
        conf = max(0.0, min(1.0, float(d.get("confidence", 0) or 0)))
    except (TypeError, ValueError):
        conf = 0.0
    return {"adjust": adj, "confidence": conf,
            "notes": [str(n) for n in (d.get("notes") or [])][:6], "raw": raw[:2000]}


def tilt_from_research(res: dict, max_tilt: float = 0.15) -> dict:
    """Bounded log-odds tilt: an LLM may nudge the estimate, never dominate it."""
    return {k: v * res["confidence"] * max_tilt for k, v in res["adjust"].items()}


def news(query: str, n: int = 8, locale: str = "en") -> str:
    """Headlines from Google News RSS (free, no key). Fed to the LLM as context."""
    hl, gl = ("ru", "RU") if locale.startswith("ru") else ("en", "US")
    try:
        r = httpx.get("https://news.google.com/rss/search",
                      params={"q": query, "hl": hl, "gl": gl, "ceid": f"{gl}:{hl}"},
                      timeout=20, follow_redirects=True)
        r.raise_for_status()
        items = ET.fromstring(r.text).findall(".//item")[:n]
        return "\n".join(f"- {i.findtext('title')} ({i.findtext('pubDate')})" for i in items)
    except Exception:  # noqa: BLE001
        return ""
