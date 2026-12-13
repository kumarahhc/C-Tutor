"""Client for a local LLM. Uses only the Python standard library.

provider "ollama" (default): Ollama native API, http://127.0.0.1:11434/api/chat
provider "openai": any OpenAI-compatible server (llama.cpp llama-server,
                   LM Studio, ...), e.g. http://127.0.0.1:8080/v1

Qwen3 notes
  * think=True enables the model's reasoning mode (slower on CPU, deeper).
    Reasoning text is discarded; only the final answer is returned.
  * think=False is much faster. Use thinking only where it pays off.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request

THINK_RE = re.compile(r"<think>.*?</think>", re.S)


class LLMError(RuntimeError):
    pass


class LLMClient:
    def __init__(self, cfg: dict):
        self.provider = cfg.get("provider", "ollama")
        default_url = "http://127.0.0.1:11434" if self.provider == "ollama" else "http://127.0.0.1:8080/v1"
        self.base_url = cfg.get("base_url", default_url).rstrip("/")
        self.model = cfg.get("model", "qwen3-30b-a3b")
        # Ollama: keep num_ctx identical on every request, otherwise the model reloads
        self.num_ctx = int(cfg.get("num_ctx", 12288))
        self.keep_alive = cfg.get("keep_alive", "60m")
        self.api_key = cfg.get("api_key", "")
        self.timeout = int(cfg.get("timeout_sec", 900))
        self.think = cfg.get("thinking", {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "max_tokens": 3000})
        self.fast = cfg.get("no_thinking", {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "max_tokens": 1200})
        # never route localhost traffic through a system proxy
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.stats = {"calls": 0, "seconds": 0.0, "completion_tokens": 0}

    # ------------------------------------------------------------- transport
    def _post(self, payload: dict, path: str) -> dict:
        req = urllib.request.Request(self.base_url + path,
                                     data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        if self.api_key:
            req.add_header("Authorization", f"Bearer {self.api_key}")
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as e:
            raise LLMError(f"HTTP {e.code}: {e.read().decode(errors='replace')[:400]}") from e
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            raise LLMError(f"cannot reach LLM at {self.base_url}: {e}") from e

    def chat(self, messages: list[dict], think: bool = False) -> str:
        if self.provider == "ollama":
            return self._chat_ollama(messages, think)
        return self._chat_openai(messages, think)

    def _chat_ollama(self, messages: list[dict], think: bool) -> str:
        """Ollama native /api/chat: thinking is returned separately in message.thinking."""
        p = self.think if think else self.fast
        payload = {
            "model": self.model, "messages": messages, "stream": False,
            "think": think, "keep_alive": self.keep_alive,
            "options": {"temperature": p["temperature"], "top_p": p["top_p"], "top_k": p["top_k"],
                        "num_predict": p["max_tokens"], "num_ctx": self.num_ctx},
        }
        t0 = time.perf_counter()
        try:
            r = self._post(payload, "/api/chat")
        except LLMError as e:
            if think and "does not support thinking" in str(e):
                raise LLMError("this Ollama model has no thinking support - create it with the "
                               "Modelfile from the README, or set agent.think_conclude=false") from e
            raise
        self.stats["calls"] += 1
        self.stats["seconds"] += time.perf_counter() - t0
        self.stats["completion_tokens"] += int(r.get("eval_count", 0))
        content = (r.get("message") or {}).get("content") or ""
        content = THINK_RE.sub("", content)  # in case the template leaves tags inline
        if "<think>" in content:
            content = content.split("</think>")[-1] if "</think>" in content else ""
        return content.strip()

    def _chat_openai(self, messages: list[dict], think: bool) -> str:
        msgs = [dict(m) for m in messages]
        if not think:  # Qwen3 soft switch on the last user turn
            for m in reversed(msgs):
                if m["role"] == "user":
                    m["content"] = m["content"].rstrip() + "\n/no_think"
                    break
        p = self.think if think else self.fast
        payload = {
            "model": self.model, "messages": msgs, "stream": False,
            "temperature": p["temperature"], "top_p": p["top_p"], "top_k": p["top_k"],
            "max_tokens": p["max_tokens"], "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": think},
        }
        t0 = time.perf_counter()
        r = self._post(payload, "/chat/completions")
        self.stats["calls"] += 1
        self.stats["seconds"] += time.perf_counter() - t0
        self.stats["completion_tokens"] += int((r.get("usage") or {}).get("completion_tokens", 0))
        try:
            msg = r["choices"][0]["message"]
        except (KeyError, IndexError) as e:
            raise LLMError(f"unexpected response: {str(r)[:300]}") from e
        content = msg.get("content") or ""
        content = THINK_RE.sub("", content)
        if "<think>" in content:  # reasoning was cut off by max_tokens
            content = content.split("</think>")[-1] if "</think>" in content else ""
        return content.strip()

    def chat_json(self, messages: list[dict], think: bool = False, retries: int = 1) -> dict:
        text = ""
        for attempt in range(retries + 1):
            text = self.chat(messages, think=think if attempt == 0 else False)
            obj = extract_json(text)
            if obj is not None:
                return obj
            messages = messages + [
                {"role": "assistant", "content": text or "(empty)"},
                {"role": "user", "content": "Reply again with ONLY the JSON object, no other text."},
            ]
        raise LLMError(f"model did not return valid JSON: {text[:300]!r}")

    def ping(self) -> tuple[bool, str]:
        try:
            out = self.chat([{"role": "user", "content": "Reply with the single word: ready"}])
            return True, out[:40]
        except LLMError as e:
            return False, str(e)


def extract_json(text: str) -> dict | None:
    text = re.sub(r"^```(?:json)?\s*|\s*```\s*$", "", text.strip())
    for candidate in (text, *_brace_blocks(text)):
        try:
            v = json.loads(candidate)
            if isinstance(v, dict):
                return v
        except json.JSONDecodeError:
            continue
    return None


def _brace_blocks(text: str):
    """Yield balanced {...} substrings, longest first."""
    blocks, depth, start, in_str, esc = [], 0, None, False, False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0 and start is not None:
                blocks.append(text[start:i + 1])
    return sorted(blocks, key=len, reverse=True)
