"""AI reading of hand-written events pages and PDF programmes.

Pages that publish proper event data (JSON-LD, calendar feeds) are read by the ordinary rules,
because that data is exact. Hand-written pages, where rules of thumb go wrong, are sent to an AI
model with instructions to list the forthcoming events in a fixed format. Every event comes back
with a short quote from the page, which the engine checks against the page text, so nothing
invented gets through.

Which model does the reading is a setting (see settings.toml):

  local       a small open model run by Ollama on the same machine (the default; free, no account)
  openrouter  a model on OpenRouter, e.g. a free one (needs OPENROUTER_API_KEY)
  claude      Anthropic's Claude (needs ANTHROPIC_API_KEY; costs about a pound or two a full run)
  none        no AI; the ordinary rules read every page

Answers are cached by page content in ai_cache.json, so a page that hasn't changed is not read again.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
import time
from typing import Optional

import requests

from . import prompts

log = logging.getLogger("scrape")

# Change this to make every page be read again (e.g. after changing the instructions).
PROMPT_VERSION = "ukhe-2026-12-10a"


class AIKeyError(RuntimeError):
    """The service refused the key, or the account can't be used. The run carries on without AI."""


class AIBudgetSpent(RuntimeError):
    """This run's time or page budget for AI reading is used up. Remaining pages use the rules."""


# ---------------------------------------------------------------------------
# Backends: each turns (system, user, schema) into the parsed answer {"events": [...], "page_note": ""}
# ---------------------------------------------------------------------------

class Backend:
    name = "none"
    model = ""
    max_chars = 60000                 # longer pages are read in pieces of this size
    lite = False                      # use the shorter answer format

    def call(self, system: str, user: str, schema: dict) -> Optional[dict]:
        raise NotImplementedError

    def usage(self) -> str:
        return ""


def _parse_answer(raw) -> Optional[dict]:
    """Accept a dict or a JSON string; tolerate the list arriving as a string or the dict without 'events'."""
    if isinstance(raw, str):
        raw = raw.strip()
        m = re.search(r"\{.*\}", raw, re.S)          # some models wrap JSON in prose or code fences
        if not m:
            return None
        try:
            raw = json.loads(m.group(0))
        except ValueError:
            return None
    if not isinstance(raw, dict):
        return None
    evs = raw.get("events")
    if isinstance(evs, str):
        try:
            evs = json.loads(evs)
        except ValueError:
            evs = []
    if isinstance(evs, dict):
        evs = evs.get("events") or [evs]
    if not isinstance(evs, list):
        evs = []
    return {"events": [e for e in evs if isinstance(e, dict)], "page_note": str(raw.get("page_note") or "")}


class OllamaBackend(Backend):
    """A small open model run locally by Ollama (https://ollama.com). Free, no account, no key."""
    name = "local"

    def __init__(self, model: str, url: str = "http://127.0.0.1:11434", num_ctx: int = 8192,
                 max_chars: int = 12000, timeout: int = 900, threads: int = 0, max_tokens: int = 2048):
        self.model, self.url, self.num_ctx, self.max_chars, self.timeout = model, url.rstrip("/"), num_ctx, max_chars, timeout
        self.max_tokens = max_tokens      # cap on the answer's length, so a model that starts repeating itself stops
        self.threads = threads
        self.lite = True
        self.tokens_in = self.tokens_out = 0
        self.seconds = 0.0

    def check(self) -> None:
        """Fail early, with a clear message, if Ollama isn't running or the model isn't downloaded."""
        try:
            r = requests.get(self.url + "/api/tags", timeout=10)
            r.raise_for_status()
        except requests.RequestException as e:
            raise AIKeyError(f"Ollama isn't running at {self.url} ({e}). Start it with 'ollama serve'.")
        names = {m.get("name", "") for m in r.json().get("models", [])}
        if self.model not in names and self.model + ":latest" not in names:
            raise AIKeyError(f"The model {self.model} isn't downloaded. Run 'ollama pull {self.model}'.")

    def call(self, system: str, user: str, schema: dict) -> Optional[dict]:
        opts = {"temperature": 0, "num_ctx": self.num_ctx, "num_predict": self.max_tokens}
        if self.threads:
            opts["num_thread"] = self.threads
        body = {"model": self.model, "stream": False, "format": schema, "options": opts, "think": False,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user + "\n\nAnswer with JSON in the required format only."}]}
        t0 = time.time()
        for attempt in range(2):
            try:
                r = requests.post(self.url + "/api/chat", json=body, timeout=self.timeout)
            except requests.RequestException as e:
                log.warning("  local model request failed (%s)", e)
                if isinstance(e, requests.Timeout):
                    self.seconds += time.time() - t0      # count the wait against the time budget, and don't retry
                    return None
                if attempt == 0 and "think" in body:
                    continue
                return None
            if r.status_code == 400 and "think" in r.text and "think" in body:
                body.pop("think")                  # models without a thinking switch reject the option
                continue
            if r.status_code != 200:
                log.warning("  local model error %s: %s", r.status_code, r.text[:300])
                return None
            j = r.json()
            self.seconds += time.time() - t0
            self.tokens_in += int(j.get("prompt_eval_count") or 0)
            self.tokens_out += int(j.get("eval_count") or 0)
            if j.get("done_reason") == "length":
                log.warning("  local model reply was cut short")
            return _parse_answer((j.get("message") or {}).get("content") or "")
        return None

    def usage(self) -> str:
        return f"{self.tokens_in:,} tokens in, {self.tokens_out:,} out, {self.seconds / 60:.1f} minutes of model time"


class OpenAICompatBackend(Backend):
    """Any service with the common chat-completions interface: OpenRouter, NVIDIA, or Ollama's /v1."""
    name = "openrouter"

    def __init__(self, model: str, key: str, url: str = "https://openrouter.ai/api/v1", max_chars: int = 40000,
                 timeout: int = 300):
        self.model, self.key, self.url, self.max_chars, self.timeout = model, key, url.rstrip("/"), max_chars, timeout
        self.tokens_in = self.tokens_out = 0

    def call(self, system: str, user: str, schema: dict) -> Optional[dict]:
        body = {"model": self.model, "temperature": 0,
                "response_format": {"type": "json_schema", "json_schema": {"name": "record_events", "strict": False, "schema": schema}},
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user + "\n\nAnswer with JSON in the required format only."}]}
        headers = {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json",
                   "X-Title": "UK history events"}
        for attempt in range(5):
            try:
                r = requests.post(self.url + "/chat/completions", headers=headers, json=body, timeout=self.timeout)
            except requests.RequestException as e:
                log.warning("  AI request failed (%s) – retrying", e)
                time.sleep(3 * (attempt + 1))
                continue
            if r.status_code in (401, 403):
                raise AIKeyError(f"The {self.name} key was refused")
            if r.status_code == 402:
                raise AIKeyError(f"The {self.name} account has no credit")
            if r.status_code == 429:
                if "per-day" in r.text.lower() or "daily" in r.text.lower():
                    raise AIBudgetSpent("the free daily allowance is used up")
                time.sleep(min(float(r.headers.get("retry-after") or 10 * (attempt + 1)), 60))
                continue
            if r.status_code >= 500:
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code == 400 and "response_format" in r.text and "response_format" in body:
                body.pop("response_format")          # model without structured output: ask in words instead
                continue
            if r.status_code != 200:
                log.warning("  AI error %s: %s", r.status_code, r.text[:300])
                return None
            j = r.json()
            u = j.get("usage") or {}
            self.tokens_in += int(u.get("prompt_tokens") or 0)
            self.tokens_out += int(u.get("completion_tokens") or 0)
            try:
                content = j["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError):
                return None
            return _parse_answer(content or "")
        return None

    def usage(self) -> str:
        return f"{self.tokens_in:,} tokens in, {self.tokens_out:,} out"


class ClaudeBackend(Backend):
    """Anthropic's Claude, using a forced tool call so the answer always has the right shape."""
    name = "claude"
    API_URL = "https://api.anthropic.com/v1/messages"

    def __init__(self, model: str, key: str, max_chars: int = 60000):
        self.model, self.key, self.max_chars = model, key, max_chars
        self.tokens_in = self.tokens_out = 0

    def call(self, system: str, user: str, schema: dict) -> Optional[dict]:
        tool = {"name": "record_events", "description": prompts.TOOL["description"], "input_schema": schema}
        body = {"model": self.model, "max_tokens": 16000, "system": system, "tools": [tool],
                "tool_choice": {"type": "tool", "name": "record_events"}, "messages": [{"role": "user", "content": user}]}
        headers = {"x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        for attempt in range(5):
            try:
                r = requests.post(self.API_URL, headers=headers, json=body, timeout=120)
            except requests.RequestException as e:
                log.warning("  AI request failed (%s) – retrying", e)
                time.sleep(3 * (attempt + 1))
                continue
            if r.status_code in (429, 500, 502, 503, 529):
                time.sleep(min(float(r.headers.get("retry-after") or 5 * (attempt + 1)), 60))
                continue
            if r.status_code in (401, 403):
                raise AIKeyError("The Anthropic API key was refused")
            if r.status_code == 400 and "credit" in r.text.lower():
                raise AIKeyError("The Anthropic account has run out of credit")
            if r.status_code == 400 and "tool_choice" in r.text and body["tool_choice"].get("type") != "auto":
                body["tool_choice"] = {"type": "auto"}
                body["messages"][0]["content"] = user + "\n\nRecord your answer by calling the record_events tool."
                continue
            if r.status_code != 200:
                log.warning("  AI error %s: %s", r.status_code, r.text[:300])
                return None
            j = r.json()
            u = j.get("usage", {})
            self.tokens_in += u.get("input_tokens", 0)
            self.tokens_out += u.get("output_tokens", 0)
            for block in j.get("content", []):
                if block.get("type") == "tool_use" and block.get("name") == "record_events":
                    return _parse_answer(block.get("input") or {})
            return None
        return None

    def usage(self) -> str:
        return f"{self.tokens_in:,} tokens in, {self.tokens_out:,} out"


# ---------------------------------------------------------------------------
# The reader the engine talks to
# ---------------------------------------------------------------------------

class AIReader:
    def __init__(self, backend: Backend, cache_path: str, max_pages: int = 2000, max_minutes: float = 0,
                 cache_days: int = 28, strong: Optional[Backend] = None):
        self.backend, self.strong = backend, strong
        self.model = backend.model
        self.strong_model = strong.model if strong else None
        self.cache_path, self.max_pages, self.max_minutes, self.cache_days = cache_path, max_pages, max_minutes, cache_days
        self.started = time.time()
        self.calls = self.cached = self.failures = self.rereads = self.skipped = 0
        self.fail_reasons: dict = {}
        self.spent = ""                     # why AI reading stopped early, if it did
        try:
            with open(cache_path, encoding="utf-8") as f:
                self.cache = json.load(f)
        except (OSError, ValueError):
            self.cache = {}

    # -- budget ---------------------------------------------------------------
    def _budget_left(self) -> bool:
        if self.spent:
            return False
        if self.calls >= self.max_pages:
            self.spent = f"page limit of {self.max_pages} reached"
        elif self.max_minutes and getattr(self.backend, "seconds", time.time() - self.started) / 60 >= self.max_minutes:
            # counts the model's own time, not time spent fetching pages between readings
            self.spent = f"time limit of {self.max_minutes:.0f} minutes reached"
        return not self.spent

    # -- reading --------------------------------------------------------------
    def read(self, src, page_url: str, text: str, links: list, today: dt.date, site: str = "",
             model: Optional[str] = None) -> Optional[tuple[list[dict], str]]:
        """Return (events, page_note), or None if the AI could not be used (the engine falls back to the rules)."""
        backend = self.strong if (model and self.strong and model == self.strong.model) else self.backend
        text = (text or "").strip()
        if len(text) < 40:
            return [], ""
        size = backend.max_chars
        parts = [text[i:i + size] for i in range(0, min(len(text), size * 3), size)]
        schema = prompts.lite_schema() if backend.lite else prompts.TOOL["input_schema"]
        out, notes = [], []
        for n, chunk in enumerate(parts, 1):
            part = f"(part {n} of {len(parts)})" if len(parts) > 1 else ""
            h = hashlib.sha256("\x1f".join([PROMPT_VERSION, backend.name, backend.model, src.Organisation, src.Kind or "",
                                            page_url, chunk, json.dumps(links[:120]), site]).encode("utf-8")).hexdigest()
            hit = self.cache.get(h)
            if hit and hit.get("when", "") >= (today - dt.timedelta(days=self.cache_days)).isoformat():
                self.cached += 1
                out += hit["events"]; notes.append(hit.get("note", ""))
                continue
            if not self._budget_left():
                self.skipped += 1
                return None
            try:
                res = backend.call(prompts._system(today), prompts._user(src, page_url, chunk, links, part, site), schema)
            except AIBudgetSpent as e:
                self.spent = str(e)
                self.skipped += 1
                return None
            self.calls += 1
            if res is None:
                self.failures += 1
                self.fail_reasons["no usable answer"] = self.fail_reasons.get("no usable answer", 0) + 1
                return None
            self.cache[h] = {"when": today.isoformat(), "events": res["events"], "note": res["page_note"]}
            out += res["events"]; notes.append(res["page_note"])
        return out, " ".join(n for n in notes if n).strip()

    def save(self) -> None:
        cutoff = (dt.date.today() - dt.timedelta(days=self.cache_days * 3)).isoformat()
        self.cache = {k: v for k, v in self.cache.items() if v.get("when", "") >= cutoff}
        try:
            with open(self.cache_path, "w", encoding="utf-8") as f:
                json.dump(self.cache, f, ensure_ascii=False, indent=0)
        except OSError as e:
            log.warning("could not save %s: %s", self.cache_path, e)

    def summary(self) -> str:
        s = (f"AI reading ({self.backend.name}: {self.model}): {self.calls} pages read, {self.cached} unchanged pages reused "
             f"from the cache, {self.failures} gave no usable answer")
        if self.rereads:
            s += f", {self.rereads} re-read with {self.strong_model}"
        if self.skipped:
            s += f"; {self.skipped} pages left to the ordinary rules because the {self.spent or 'budget was used up'}"
        u = self.backend.usage()
        return s + (f"; {u}" if u else "")


def _norm(s: str) -> str:
    s = re.sub(r"[‘’']", "'", s or "")
    s = re.sub(r"[“”\"]", '"', s)
    s = re.sub(r"[–—]", "-", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def quote_found(quote: str, text: str, min_len: int = 8) -> bool:
    """Is the AI's quote really on the page? Allow for spacing, curly quotes and dashes."""
    q = _norm(quote)
    if len(q) < min_len:
        return False
    t = _norm(text)
    if q in t:
        return True
    # long quotes sometimes span a line break the page text dropped; accept if both halves are there
    a, b = q[: len(q) // 2].strip(), q[len(q) // 2:].strip()
    return len(a) >= 8 and len(b) >= 8 and a in t and b in t


def make_reader(cfg: dict, cache_path: str) -> Optional[AIReader]:
    """Build the reader from the [ai] settings. Returns None for provider 'none' or when no key is set."""
    provider = (os.environ.get("UKHE_AI_PROVIDER") or cfg.get("provider") or "local").lower()
    if provider == "none":
        return None
    budget = dict(max_pages=int(cfg.get("max_pages", 2000)), max_minutes=float(cfg.get("max_minutes", 0)),
                  cache_days=int(cfg.get("cache_days", 28)))
    if provider == "local":
        lc = cfg.get("local", {})
        b = OllamaBackend(os.environ.get("UKHE_LOCAL_MODEL") or lc.get("model", "qwen3:4b"),
                          url=lc.get("url", "http://127.0.0.1:11434"), num_ctx=int(lc.get("num_ctx", 8192)),
                          max_chars=int(lc.get("max_chars", 12000)), timeout=int(lc.get("timeout", 900)),
                          threads=int(lc.get("threads", 0)), max_tokens=int(lc.get("max_tokens", 2048)))
        b.check()
        return AIReader(b, cache_path, **budget)
    if provider == "openrouter":
        oc = cfg.get("openrouter", {})
        key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if not key:
            raise AIKeyError("provider is openrouter but OPENROUTER_API_KEY is not set")
        b = OpenAICompatBackend(oc.get("model", "nvidia/nemotron-3-ultra-550b-a55b:free"), key,
                                url=oc.get("url", "https://openrouter.ai/api/v1"))
        return AIReader(b, cache_path, **budget)
    if provider == "claude":
        cc = cfg.get("claude", {})
        key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        if not key:
            raise AIKeyError("provider is claude but ANTHROPIC_API_KEY is not set")
        strong = ClaudeBackend(cc["strong_model"], key) if cc.get("strong_model") else None
        return AIReader(ClaudeBackend(cc.get("model", "claude-haiku-5-5"), key), cache_path, strong=strong, **budget)
    raise AIKeyError(f"unknown AI provider '{provider}' (use local, openrouter, claude or none)")
