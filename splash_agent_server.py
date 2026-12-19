#!/usr/bin/env python3
"""Local OpenAI-compatible agent for the KBZHU photo flow.

Exposes POST /v1/chat/completions on top of Splash (OpenAI-compatible chat with
vision) and fooddb (REST catalog). Splash has no server-side MCP, so the tool
loop lives here: the agent accepts a chat request with an image, gives the model
one lookup_foods tool (or search_foods in --mode native), queries fooddb for
every tool call, and returns the final JSON in message.content.

Only the standard library is required. Run next to Splash (:8000) and fooddb
(:8010), then point the HTTPS tunnel at this process (default :8001).

    python3 splash_agent_server.py --port 8001 --mode batch
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from splash_fooddb_loop import (
    BATCH_TOOL,
    SEARCH_TOOL,
    SYSTEM_BATCH,
    SYSTEM_NATIVE,
    exec_tool,
)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8001)
    ap.add_argument("--splash-url", default="http://127.0.0.1:8000")
    ap.add_argument("--model", default="unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M")
    ap.add_argument("--mode", choices=["batch", "native"], default="batch")
    ap.add_argument("--token", default=os.environ.get("AGENT_TOKEN", ""))
    ap.add_argument("--max-rounds", type=int, default=6)
    ap.add_argument("--timeout", type=float, default=240.0)
    return ap.parse_args()


ARGS = parse_args()
MODE = ARGS.mode
SYSTEM_PROMPT = SYSTEM_BATCH if MODE == "batch" else SYSTEM_NATIVE
TOOLS = [BATCH_TOOL] if MODE == "batch" else [SEARCH_TOOL]


def splash_chat(payload: dict[str, Any]) -> dict[str, Any]:
    url = ARGS.splash_url.rstrip("/") + "/v1/chat/completions"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=ARGS.timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")[:1200]
        raise RuntimeError(f"Splash HTTP {exc.code}: {body}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Splash недоступен: {exc.reason}") from None


def run_tool_loop(
    messages: list[dict[str, Any]], user_foods: list[dict[str, Any]] | None = None
) -> tuple[str, dict[str, int]]:
    has_system = bool(messages) and messages[0].get("role") == "system"
    if not has_system:
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, *messages]
    usage = {"prompt_tokens": 0, "completion_tokens": 0}
    for _ in range(ARGS.max_rounds):
        payload = {
            "model": ARGS.model,
            "messages": messages,
            "tools": TOOLS,
            "tool_choice": "auto",
            "max_tokens": 1200,
            "temperature": 0.1,
            "reasoning_effort": "none",
            "stream": False,
        }
        data = splash_chat(payload)
        u = data.get("usage") or {}
        usage["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
        usage["completion_tokens"] += int(u.get("completion_tokens") or 0)
        msg = (data.get("choices") or [{}])[0].get("message") or {}
        calls = msg.get("tool_calls") or []
        content = msg.get("content") or ""
        if not calls:
            return content, usage
        messages.append({"role": "assistant", "content": content or None, "tool_calls": calls})
        for call in calls:
            fn = call.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except json.JSONDecodeError:
                args = {"_raw": raw_args}
            result = exec_tool(fn.get("name") or "", args, user_foods or [])
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id"),
                    "content": json.dumps(result, ensure_ascii=False, separators=(",", ":")),
                }
            )
    raise RuntimeError("модель не завершила цикл вызовов инструментов")


class Handler(BaseHTTPRequestHandler):
    server_version = "kbzhu-splash-agent/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        print("[agent]", fmt % args, file=sys.stderr, flush=True)

    def send_json(self, status: int, data: dict[str, Any]) -> None:
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self) -> bool:
        if not ARGS.token:
            return True
        header = self.headers.get("Authorization", "")
        return header == f"Bearer {ARGS.token}"

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self.send_json(200, {"ok": True, "mode": MODE, "model": ARGS.model})
            return
        if self.path == "/v1/models":
            try:
                with urllib.request.urlopen(ARGS.splash_url.rstrip("/") + "/v1/models", timeout=5) as resp:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(resp.read())
            except Exception as exc:  # noqa: BLE001 - health endpoint, report the reason
                self.send_json(502, {"error": {"message": f"Splash недоступен: {exc}"}})
            return
        self.send_json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/v1/chat/completions":
            self.send_json(404, {"error": {"message": "not found"}})
            return
        if not self.authorized():
            self.send_json(401, {"error": {"message": "invalid token"}})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode() or "{}")
        except (ValueError, json.JSONDecodeError):
            self.send_json(400, {"error": {"message": "invalid JSON body"}})
            return
        messages = body.get("messages") or []
        if not isinstance(messages, list) or not messages:
            self.send_json(400, {"error": {"message": "messages is required"}})
            return
        user_foods = body.get("user_foods") or []
        if not isinstance(user_foods, list):
            user_foods = []
        started = time.time()
        try:
            content, usage = run_tool_loop(messages, user_foods)
        except RuntimeError as exc:
            self.send_json(502, {"error": {"message": str(exc)}})
            return
        result = {
            "id": f"chatcmpl-kbzhu-{int(started * 1000)}",
            "object": "chat.completion",
            "created": int(started),
            "model": ARGS.model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": usage["prompt_tokens"],
                "completion_tokens": usage["completion_tokens"],
                "total_tokens": usage["prompt_tokens"] + usage["completion_tokens"],
            },
        }
        self.send_json(200, result)


def main() -> None:
    server = ThreadingHTTPServer((ARGS.host, ARGS.port), Handler)
    print(f"Splash agent on http://{ARGS.host}:{ARGS.port} (mode={MODE})", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
