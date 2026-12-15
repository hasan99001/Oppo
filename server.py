#!/usr/bin/env python3
"""ULTRON backend: a small authenticated proxy between the Android app and an AI model.

Contract used by the Android starter:
  POST /chat
    Header: X-ULTRON-Token: <app token>
    Body:   {"message": "...", "history": [{"role": "user"|"assistant", "content": "..."}]}
            ("history" is optional)
    200:    {"reply": "..."}
  GET /health -> {"status": "ok"}

Only the Python standard library is used. The AI provider key stays on this server.

Run locally:
  export ANTHROPIC_API_KEY=sk-ant-...
  export ULTRON_APP_TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(48))")
  python3 server.py

Put it behind HTTPS (Caddy, nginx, or a Cloudflare Tunnel) before the Android app uses it.
Plain HTTP is only for testing on your own machine.
"""

import json
import logging
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_MODEL = "claude-haiku-5-5"

MAX_BODY_BYTES = 64 * 1024
MAX_MESSAGE_CHARS = 2000
MAX_HISTORY_ITEMS = 20
MAX_HISTORY_CHARS = 2000
HANDLER_TIMEOUT_SECONDS = 30

SYSTEM_PROMPT = (
    "You are অপ্পো, a personal AI assistant that speaks Bengali. "
    "Always reply in Bengali script only. Do not write English words or sentences. "
    "If a technical term has no common Bengali word, write it in Bengali script (for example, ফোন, ইন্টারনেট). "
    "Write numbers with Bengali digits (০-৯). "
    "Your replies are read aloud by text-to-speech, so keep them short and conversational "
    "(usually 1 to 4 sentences unless the user asks for more). Do not use markdown, bullet points, "
    "emojis, or code blocks unless the user explicitly asks for code. "
    "If you do not know something or need real-time information, say so. "
    "You cannot yet make calls, set alarms, or send messages on the phone, so do not claim you did."
)

MAX_BACKUP_BYTES = 5 * 1024 * 1024
BACKUP_FILE = "chat_backup.json"

FALLBACK_REPLY = "দুঃখিত, এখন উত্তর দিতে পারছি না। একটু পরে আবার চেষ্টা করো।"


class BadRequest(Exception):
    pass


class UpstreamError(Exception):
    pass


def load_config(env=None):
    env = os.environ if env is None else env
    api_key = env.get("ANTHROPIC_API_KEY", "").strip()
    token = env.get("ULTRON_APP_TOKEN", "").strip()
    if not api_key:
        raise ValueError("ANTHROPIC_API_KEY is not set")
    if len(token) < 32:
        raise ValueError("ULTRON_APP_TOKEN must be set and at least 32 characters long")
    return {
        "api_key": api_key,
        "token": token,
        "model": env.get("ULTRON_MODEL", DEFAULT_MODEL),
        "max_tokens": int(env.get("ULTRON_MAX_TOKENS", "512")),
        "rate_limit_per_min": int(env.get("ULTRON_RATE_PER_MIN", "30")),
        "host": env.get("HOST", "127.0.0.1"),
        "port": int(env.get("PORT", "8080")),
        "backup_dir": env.get("ULTRON_BACKUP_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "backups")),
    }


def validate_request(payload):
    """Return (message, history) after checking the request shape and sizes."""
    if not isinstance(payload, dict):
        raise BadRequest("JSON object expected")

    message = payload.get("message")
    if not isinstance(message, str) or not message.strip():
        raise BadRequest("'message' must be a non-empty string")
    if len(message) > MAX_MESSAGE_CHARS:
        raise BadRequest(f"'message' must be at most {MAX_MESSAGE_CHARS} characters")

    history = payload.get("history", [])
    if not isinstance(history, list):
        raise BadRequest("'history' must be a list")
    history = history[-MAX_HISTORY_ITEMS:]  # keep the most recent turns

    clean = []
    for item in history:
        if not isinstance(item, dict):
            raise BadRequest("each history item must be an object")
        if item.get("role") not in ("user", "assistant"):
            raise BadRequest("history role must be 'user' or 'assistant'")
        content = item.get("content")
        if not isinstance(content, str):
            raise BadRequest("history content must be a string")
        content = content.strip()[:MAX_HISTORY_CHARS]
        if content:
            clean.append({"role": item["role"], "content": content})

    return message.strip(), clean


def normalize_messages(history, message):
    """Build a message list the API accepts: starts with 'user', roles alternate."""
    msgs = []
    for item in history:
        if msgs and msgs[-1]["role"] == item["role"]:
            msgs[-1]["content"] += "\n" + item["content"]
        else:
            msgs.append(dict(item))
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    if msgs and msgs[-1]["role"] == "user":
        msgs[-1]["content"] += "\n" + message
    else:
        msgs.append({"role": "user", "content": message})
    return msgs


class RateLimiter:
    """Sliding-window limit: at most `per_minute` requests in any 60-second window."""

    def __init__(self, per_minute, clock=time.monotonic):
        self.limit = per_minute
        self.clock = clock
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key):
        now = self.clock()
        with self.lock:
            q = self.hits[key]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True


def call_anthropic(cfg, messages):
    """Send the conversation to the model and return the reply text."""
    body = json.dumps({
        "model": cfg["model"],
        "max_tokens": cfg["max_tokens"],
        "system": SYSTEM_PROMPT,
        "messages": messages,
    }).encode("utf-8")
    req = urllib.request.Request(
        ANTHROPIC_URL,
        data=body,
        method="POST",
        headers={
            "content-type": "application/json",
            "x-api-key": cfg["api_key"],
            "anthropic-version": ANTHROPIC_VERSION,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise UpstreamError(str(e)) from e

    text = "".join(
        block.get("text", "")
        for block in data.get("content", [])
        if block.get("type") == "text"
    ).strip()
    return text or FALLBACK_REPLY


def valid_backup(data):
    return isinstance(data, dict) and isinstance(data.get("messages"), list) and isinstance(data.get("pending"), list)


def make_handler(cfg, ask_model, limiter):
    token_bytes = cfg["token"].encode("utf-8")
    os.makedirs(cfg["backup_dir"], exist_ok=True)
    backup_path = os.path.join(cfg["backup_dir"], BACKUP_FILE)

    class UltronHandler(BaseHTTPRequestHandler):
        server_version = "ULTRON"
        timeout = HANDLER_TIMEOUT_SECONDS

        def log_message(self, fmt, *args):
            logging.info("%s %s", self.address_string(), fmt % args)

        def _send_json(self, status, obj):
            self._send_bytes(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

        def _send_bytes(self, status, body):
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self):
            supplied = self.headers.get("X-ULTRON-Token", "").encode("utf-8")
            return secrets.compare_digest(supplied, token_bytes)

        def _body_length(self, limit):
            """Return the request body length, or send an error and return None."""
            length_header = self.headers.get("Content-Length")
            if not length_header or not length_header.isdigit():
                self._send_json(411, {"error": "Content-Length required"})
                return None
            length = int(length_header)
            if length == 0:
                self._send_json(400, {"error": "empty body"})
                return None
            if length > limit:
                self._send_json(413, {"error": "request too large"})
                return None
            return length

        def do_GET(self):
            if self.path == "/health":
                return self._send_json(200, {"status": "ok"})
            if self.path == "/backup":
                if not self._authorized():
                    return self._send_json(401, {"error": "unauthorized"})
                if not os.path.exists(backup_path):
                    return self._send_json(404, {"error": "no backup"})
                with open(backup_path, "rb") as f:
                    return self._send_bytes(200, f.read())
            return self._send_json(404, {"error": "not found"})

        def do_POST(self):
            if self.path not in ("/chat", "/backup"):
                return self._send_json(404, {"error": "not found"})
            if not self._authorized():
                return self._send_json(401, {"error": "unauthorized"})
            if self.path == "/backup":
                return self._store_backup()
            return self._chat()

        def _store_backup(self):
            length = self._body_length(MAX_BACKUP_BYTES)
            if length is None:
                return
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return self._send_json(400, {"error": "invalid JSON"})
            if not valid_backup(data):
                return self._send_json(400, {"error": "invalid backup"})
            tmp_path = backup_path + ".tmp"
            with open(tmp_path, "wb") as f:
                f.write(raw)
            os.replace(tmp_path, backup_path)
            return self._send_json(200, {"saved": True, "bytes": length})

        def _chat(self):
            length = self._body_length(MAX_BODY_BYTES)
            if length is None:
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                message, history = validate_request(payload)
            except (UnicodeDecodeError, json.JSONDecodeError):
                return self._send_json(400, {"error": "invalid JSON"})
            except BadRequest as e:
                return self._send_json(400, {"error": str(e)})

            if not limiter.allow("app"):
                return self._send_json(429, {"error": "too many requests, slow down"})

            messages = normalize_messages(history, message)
            try:
                reply = ask_model(cfg, messages)
            except UpstreamError:
                logging.exception("AI provider call failed")
                return self._send_json(502, {"error": "AI service unavailable"})

            return self._send_json(200, {"reply": reply})

    return UltronHandler


def build_server(cfg, ask_model=call_anthropic):
    limiter = RateLimiter(cfg["rate_limit_per_min"])
    return ThreadingHTTPServer((cfg["host"], cfg["port"]), make_handler(cfg, ask_model, limiter))


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        cfg = load_config()
    except ValueError as e:
        print(f"Configuration error: {e}", file=sys.stderr)
        sys.exit(1)

    server = build_server(cfg)
    logging.info("ULTRON backend listening on %s:%d (model: %s)",
                 cfg["host"], cfg["port"], cfg["model"])
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
