#!/usr/bin/env python3
"""Recording HTTP proxy in front of the Magpie OpenAI-compatible API.

Every run gets a unique token; its models.json baseUrl points at
    http://127.0.0.1:<port>/r/<token>/v1
and the harness registers token -> log directory with this server.  Each
request is stored as

    <log_dir>/requests/<seq>-request.json     full request body + headers
    <log_dir>/requests/<seq>-meta.json        response metadata + usage
    <log_dir>/requests/<seq>-response.sse     raw upstream response body

The upstream API key is taken from a file (never logged) or forwarded from the
request's Authorization header (also never logged).

Usage:
    python3 harness/proxy.py --port 18080 --log-root results \
        --upstream https://magpie.naqerl.com --api-key-file ~/.pi/agent/models.json
or import and start via RecordingProxy(port, log_root, upstream, api_key).serve_forever()
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import pathlib
import re
import ssl
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def load_magpie_key(models_json: str | os.PathLike | None = None) -> str:
    """Read the Magpie API key from the user's models.json programmatically."""
    path = pathlib.Path(models_json or os.path.expanduser("~/.pi/agent/models.json"))
    data = json.loads(path.read_text())
    return data["providers"]["magpie"]["apiKey"]


# Magpie public list prices for magpie/auto/deepseek-v4.1-flash ($ per million tokens),
# identical to the cost table in ~/.pi/agent/models.json.
PRICE_IN = 0.15
PRICE_OUT = 0.60
PRICE_CACHE_READ = 0.003
PRICE_CACHE_WRITE = 0.0
MAX_COST_USD = 1.0          # paper per-run cost cap (censored stop=cost)
MAX_CONTEXT_TOKENS = 200_000  # paper per-request context cap (censored stop=context)


def _usage_from_meta(meta: dict) -> dict:
    u = meta.get("usage") or {}
    pt = int(u.get("prompt_tokens") or 0)
    ct = int(u.get("completion_tokens") or 0)
    cached = int((u.get("prompt_tokens_details") or {}).get("cached_tokens")
                 or u.get("cached_tokens") or 0)
    return {"input": max(0, pt - cached), "output": ct, "cache_read": cached,
            "cache_write": 0, "prompt_tokens": pt}


def _cost(usage: dict) -> float:
    return (usage["input"] * PRICE_IN + usage["output"] * PRICE_OUT
            + usage["cache_read"] * PRICE_CACHE_READ
            + usage["cache_write"] * PRICE_CACHE_WRITE) / 1e6


class ProxyState:
    def __init__(self, log_root: pathlib.Path, upstream: str, api_key: str):
        self.log_root = log_root
        self.upstream = upstream
        self.api_key = api_key
        self.tokens: dict[str, pathlib.Path] = {}
        self.lock = threading.Lock()
        self.seq: dict[str, int] = {}
        self.totals: dict[str, dict] = {}
        self.limit: dict[str, str] = {}

    def register(self, token: str, log_dir: str) -> None:
        p = pathlib.Path(log_dir)
        p.mkdir(parents=True, exist_ok=True)
        (p / "requests").mkdir(parents=True, exist_ok=True)
        with self.lock:
            self.tokens[token] = p
            self.seq.setdefault(token, 0)
            self.totals[token] = {"requests": 0, "input": 0, "output": 0,
                                  "cache_read": 0, "cache_write": 0,
                                  "cost_usd": 0.0, "last_prompt_tokens": 0,
                                  "max_prompt_tokens": 0}

    def log_dir(self, token: str) -> pathlib.Path | None:
        with self.lock:
            return self.tokens.get(token)

    def next_seq(self, token: str) -> int:
        with self.lock:
            n = self.seq.get(token, 0) + 1
            self.seq[token] = n
            return n

    def init_totals(self, token: str) -> None:
        with self.lock:
            self.totals.setdefault(token, {"requests": 0, "input": 0, "output": 0,
                                           "cache_read": 0, "cache_write": 0,
                                           "cost_usd": 0.0, "last_prompt_tokens": 0,
                                           "max_prompt_tokens": 0})

    def update_totals(self, token: str, meta: dict) -> dict:
        u = _usage_from_meta(meta)
        with self.lock:
            t = self.totals.setdefault(token, {"requests": 0, "input": 0, "output": 0,
                                               "cache_read": 0, "cache_write": 0,
                                               "cost_usd": 0.0, "last_prompt_tokens": 0,
                                               "max_prompt_tokens": 0})
            t["requests"] += 1
            for k in ("input", "output", "cache_read", "cache_write"):
                t[k] += u[k]
            t["cost_usd"] = round(t["cost_usd"] + _cost(u), 8)
            t["last_prompt_tokens"] = u["prompt_tokens"]
            t["max_prompt_tokens"] = max(t["max_prompt_tokens"], u["prompt_tokens"])
            lim = None
            if t["cost_usd"] >= MAX_COST_USD:
                lim = "cost"
            elif t["max_prompt_tokens"] >= MAX_CONTEXT_TOKENS:
                lim = "context"
            if lim and token not in self.limit:
                self.limit[token] = lim
            return dict(t)


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    out = {}
    for k, v in headers.items():
        if k.lower() in ("authorization", "x-api-key", "cookie", "proxy-authorization"):
            out[k] = "<redacted>"
        else:
            out[k] = v
    return out


def summarize_request(body: dict) -> dict:
    msgs = body.get("messages") or []
    roles = [m.get("role") for m in msgs]
    system_text = "\n".join(
        c.get("text", "") if isinstance(c, dict) else str(c)
        for m in msgs if m.get("role") in ("system", "developer")
        for c in (m.get("content") if isinstance(m.get("content"), list) else [m.get("content", "")])
    )
    total_chars = 0
    for m in msgs:
        c = m.get("content")
        if isinstance(c, str):
            total_chars += len(c)
        elif isinstance(c, list):
            for b in c:
                if isinstance(b, dict) and b.get("type") == "text":
                    total_chars += len(b.get("text", ""))
        for tc in m.get("tool_calls") or []:
            total_chars += len(tc.get("function", {}).get("name", "")) + len(
                tc.get("function", {}).get("arguments", "") or ""
            )
    tools = body.get("tools") or []
    return {
        "model": body.get("model"),
        "stream": body.get("stream"),
        "message_count": len(msgs),
        "roles": roles,
        "tool_count": len(tools),
        "tool_names": [t.get("function", {}).get("name") for t in tools if isinstance(t, dict)],
        "system_chars": len(system_text),
        "messages_chars": total_chars,
        "estimated_tokens_chars4": (len(system_text) + total_chars + 4096) // 4,
        "max_tokens": body.get("max_tokens") or body.get("max_completion_tokens"),
        "thinking": {k: body.get(k) for k in ("reasoning_effort", "thinking", "enable_thinking") if k in body},
    }


def parse_sse_meta(raw: bytes) -> dict:
    """Extract metadata, usage, message content and tool calls from an SSE or JSON body."""
    meta = {
        "response_id": None,
        "model": None,
        "usage": None,
        "finish_reasons": [],
        "content_text": "",
        "reasoning_text": "",
        "tool_calls": [],
        "error": None,
        "chunk_count": 0,
    }
    tool_acc: dict[int, dict] = {}
    text: list[dict] = []
    data_lines = []
    text_for = raw.decode("utf-8", "replace")

    def handle_obj(obj: dict):
        if "error" in obj and obj["error"] and not meta["error"]:
            meta["error"] = obj["error"]
        if obj.get("id") and not meta["response_id"]:
            meta["response_id"] = obj.get("id")
        if obj.get("model") and not meta["model"]:
            meta["model"] = obj.get("model")
        if obj.get("usage"):
            meta["usage"] = obj["usage"]
        for ch in obj.get("choices") or []:
            fr = ch.get("finish_reason")
            if fr and fr not in meta["finish_reasons"]:
                meta["finish_reasons"].append(fr)
            delta = ch.get("delta") or ch.get("message") or {}
            for key, target in (("content", meta), ("reasoning_content", None), ("reasoning", None)):
                val = delta.get(key)
                if val:
                    if key == "content":
                        # support list-of-parts content
                        if isinstance(val, str):
                            meta["content_text"] += val
                        else:
                            meta["content_text"] += json.dumps(val)
                    else:
                        meta["reasoning_text"] += val if isinstance(val, str) else json.dumps(val)
            for tc in delta.get("tool_calls") or []:
                idx = tc.get("index", len(tool_acc))
                slot = tool_acc.setdefault(idx, {"id": None, "type": "function", "function": {"name": "", "arguments": ""}})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                if tc.get("type"):
                    slot["type"] = tc["type"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["function"]["arguments"] += fn["arguments"]

    # Try plain JSON first
    stripped = text_for.lstrip()
    if stripped.startswith("{"):
        try:
            handle_obj(json.loads(stripped))
            meta["chunk_count"] = 1
            meta["tool_calls"] = [tool_acc[k] for k in sorted(tool_acc)]
            return meta
        except Exception:
            pass
    for line in text_for.splitlines():
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload == "[DONE]":
                continue
            data_lines.append(payload)
    for payload in data_lines:
        try:
            obj = json.loads(payload)
        except Exception:
            continue
        meta["chunk_count"] += 1
        handle_obj(obj)
    meta["tool_calls"] = [tool_acc[k] for k in sorted(tool_acc)]
    return meta


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "RecordingProxy/1.0"

    def log_message(self, fmt, *args):
        pass

    @property
    def state(self) -> ProxyState:
        return self.server.state  # type: ignore[attr-defined]

    def _send_json(self, status: int, obj: dict):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self._send_json(200, {"ok": True, "tokens": len(self.state.tokens)})
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/_register":
            n = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(n) or b"{}")
            if data.get("token") and data.get("log_dir"):
                self.state.register(data["token"], data["log_dir"])
                self._send_json(200, {"ok": True})
            else:
                self._send_json(400, {"error": "token and log_dir required"})
            return

        m = re.match(r"^/r/([^/]+)(/.*)$", parsed.path)
        if not m:
            self._send_json(404, {"error": "unknown path; use /r/<token>/v1/..."})
            return
        token, upstream_path = m.group(1), m.group(2)
        log_dir = self.state.log_dir(token)
        if log_dir is None:
            self._send_json(404, {"error": f"unregistered token {token}"})
            return

        n = int(self.headers.get("Content-Length", "0"))
        raw_req = self.rfile.read(n)
        seq = self.state.next_seq(token)
        req_path = log_dir / "requests"
        req_path.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        try:
            req_json = json.loads(raw_req)
        except Exception:
            req_json = None

        if req_json is not None:
            req_record = {
                "seq": seq,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "method": "POST",
                "path": upstream_path,
                "headers": redact_headers({k: v for k, v in self.headers.items()}),
                "summary": summarize_request(req_json),
                "body": req_json,
            }
        else:
            req_record = {
                "seq": seq,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "method": "POST",
                "path": upstream_path,
                "headers": redact_headers({k: v for k, v in self.headers.items()}),
                "body_raw": raw_req.decode("utf-8", "replace"),
            }
        (req_path / f"{seq:04d}-request.json").write_text(json.dumps(req_record, ensure_ascii=False, indent=1))

        # Paper harness limits: stop before sending the next request once the run has
        # spent $1 or a request used 200k tokens.
        lim = self.state.limit.get(token)
        if lim:
            meta = {"seq": seq, "status": 400, "duration_ms": 0,
                    "upstream_error": f"limit reached: {lim}", "usage": None,
                    "finish_reasons": [], "request_bytes": len(raw_req)}
            (req_path / f"{seq:04d}-meta.json").write_text(json.dumps(meta, indent=1))
            (log_dir / "limit.json").write_text(json.dumps({"limit": lim, "seq": seq}))
            err = json.dumps({"error": {"message": f"harness {lim} limit reached"}}).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(err)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(err)
            self.close_connection = True
            return

        upstream = self.state.upstream.rstrip("/")
        u = urllib.parse.urlsplit(upstream)
        conn_cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(u.hostname, u.port or (443 if u.scheme == "https" else 80), timeout=900)
        headers = {
            "Content-Type": self.headers.get("Content-Type", "application/json"),
            "Authorization": self.headers.get("Authorization") or f"Bearer {self.state.api_key}",
            "Accept": self.headers.get("Accept", "text/event-stream, application/json"),
        }
        if self.headers.get("Accept-Encoding"):
            headers["Accept-Encoding"] = self.headers["Accept-Encoding"]
        status = None
        resp_body = b""
        upstream_error = None
        try:
            conn.request("POST", upstream_path, body=raw_req, headers=headers)
            resp = conn.getresponse()
            status = resp.status
            resp_body = resp.read()
            resp_headers = dict(resp.getheaders())
        except Exception as e:  # upstream failure
            upstream_error = repr(e)
            resp_headers = {}
            status = 502

        duration_ms = int((time.time() - t0) * 1000)
        if upstream_error is not None:
            err_body = json.dumps({"error": {"message": f"upstream proxy error: {upstream_error}"}}).encode()
            resp_body = err_body
            resp_headers = {"Content-Type": "application/json"}

        (req_path / f"{seq:04d}-response.sse").write_bytes(resp_body)
        meta = parse_sse_meta(resp_body)
        meta.update(
            {
                "seq": seq,
                "status": status,
                "duration_ms": duration_ms,
                "upstream_error": upstream_error,
                "request_bytes": len(raw_req),
                "response_bytes": len(resp_body),
                "response_headers": {k: v for k, v in resp_headers.items() if k.lower() not in ("set-cookie",)},
            }
        )
        (req_path / f"{seq:04d}-meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
        if status == 200:
            totals = self.state.update_totals(token, meta)
            (log_dir / "usage.json").write_text(json.dumps(totals, indent=1))
            if token in self.state.limit:
                (log_dir / "limit.json").write_text(json.dumps({"limit": self.state.limit[token], "seq": seq}))
        if req_json is not None:
            req_record["response_summary"] = {
                "status": status,
                "duration_ms": duration_ms,
                "usage": meta.get("usage"),
                "finish_reasons": meta.get("finish_reasons"),
                "response_bytes": len(resp_body),
                "upstream_error": upstream_error,
            }
            (req_path / f"{seq:04d}-request.json").write_text(json.dumps(req_record, ensure_ascii=False, indent=1))

        # Return to client.  Streaming bodies are relayed as one chunked payload;
        # print mode does not need incremental display, and this keeps framing simple.
        self.send_response(status)
        ctype = resp_headers.get("Content-Type") or resp_headers.get("content-type") or "application/json"
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(resp_body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(resp_body)
        self.close_connection = True
        try:
            conn.close()
        except Exception:
            pass


class RecordingProxy:
    def __init__(self, port: int, log_root: str | os.PathLike, upstream: str, api_key: str):
        self.state = ProxyState(pathlib.Path(log_root), upstream, api_key)
        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        self.server.state = self.state  # type: ignore[attr-defined]

    @property
    def port(self) -> int:
        return self.server.server_address[1]

    def serve_forever(self):
        self.server.serve_forever()

    def shutdown(self):
        self.server.shutdown()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18080)
    ap.add_argument("--log-root", default="results")
    ap.add_argument("--upstream", default="https://magpie.naqerl.com")
    ap.add_argument("--models-json", default=None)
    ap.add_argument("--api-key", default=None)
    args = ap.parse_args()
    key = args.api_key or load_magpie_key(args.models_json)
    proxy = RecordingProxy(args.port, args.log_root, args.upstream, key)
    print(f"recording proxy listening on 127.0.0.1:{proxy.port}", flush=True)
    try:
        proxy.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
