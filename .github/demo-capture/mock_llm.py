#!/usr/bin/env python3
"""OpenAI-compatible mock LLM for the AgentOS demo capture.

No real key, no network: this only ever runs on 127.0.0.1 in CI (or a
local capture) and answers the demo agents deterministically.

Behaviour, mirroring a real tool-using model:
  1. If the request carries tools and no tool result yet, answer with
     one tool call. Order questions pick the order-status tool,
     policy/refund questions pick the knowledge-base search tool,
     anything else picks the first tool offered.
  2. Once a tool result is in the messages, answer in plain text,
     using what the tool actually returned when it is parseable.
  3. With no tools, answer directly. The reply varies with the prompt
     (classify / research / brief / review / summarize) so workflow
     nodes and different agents do not all say the same sentence.

Streaming (stream=true) is supported both ways: content streams word
by word, and a tool call streams as tool_calls delta chunks, ending
with finish_reason="tool_calls". A final usage chunk is always sent,
so token/cost accounting in AgentOS sees real numbers from the mock.

Env: MOCK_LLM_HOST (default 127.0.0.1), MOCK_LLM_PORT (default 8899).
"""

import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("MOCK_LLM_HOST", "127.0.0.1")
PORT = int(os.environ.get("MOCK_LLM_PORT", "8899"))
MODEL = "deepseek/deepseek-v4-flash"

ORDER_ANSWER = (
    "Order {order_id} is on its way. It left the Mumbai hub this morning "
    "and should reach you by Friday. I have also flagged it for priority "
    "handling, so you will get a tracking update as soon as it is out "
    "for delivery. Anything else I can help with?"
)
REFUND_ANSWER = (
    "Our refund policy processes refunds within 5 business days of "
    "approval, back to the original payment method. Gold-tier and above "
    "customers get priority handling with 48-hour refunds. Want me to "
    "start a refund for a specific order?"
)


def log(*args):
    print("[mock-llm]", *args, file=sys.stderr, flush=True)


def last_user_text(messages):
    for msg in reversed(messages):
        if msg.get("role") == "user":
            content = msg.get("content") or ""
            if isinstance(content, list):  # multimodal parts
                content = " ".join(
                    part.get("text", "") for part in content if isinstance(part, dict)
                )
            return str(content)
    return ""


def tool_result_text(messages):
    for msg in reversed(messages):
        if msg.get("role") == "tool":
            return str(msg.get("content") or "")
    return None


def order_id_from(text, fallback="ORD-1234"):
    match = re.search(r"ORD-\d+", text or "", re.IGNORECASE)
    return match.group(0).upper() if match else fallback


def pick_tool(tools, user_text):
    """Return (tool_name, arguments) or None when no tool fits."""
    names = []
    for tool in tools or []:
        fn = tool.get("function") or {}
        if fn.get("name"):
            names.append(fn["name"])
    if not names:
        return None
    lowered = user_text.lower()
    if "order" in lowered or re.search(r"ORD-\d+", user_text, re.IGNORECASE):
        for name in names:
            if "order" in name:
                return name, {"order_id": order_id_from(user_text)}
    if any(word in lowered for word in ("refund", "policy", "return", "warranty")):
        for name in names:
            if "knowledge" in name or "search" in name:
                return name, {"query": user_text.strip() or "refund policy"}
    # A tool is offered and unused: a real model would call the most
    # relevant one. Fill its required string argument from the prompt.
    name = names[0]
    schema = {}
    for tool in tools or []:
        fn = tool.get("function") or {}
        if fn.get("name") == name:
            schema = (fn.get("parameters") or {}).get("properties") or {}
            required = (fn.get("parameters") or {}).get("required") or []
            break
    else:
        required = []
    args = {}
    for key in required:
        if key == "order_id":
            args[key] = order_id_from(user_text)
        elif key == "query":
            args[key] = user_text.strip() or "refund policy"
        else:
            args[key] = user_text.strip()[:200] or "demo"
    return name, args


def final_answer(messages):
    user_text = last_user_text(messages)
    lowered = user_text.lower()
    result = tool_result_text(messages)

    if result is not None:
        # Answer from what the tool returned, not from thin air.
        if "refund" in lowered or "policy" in lowered:
            return REFUND_ANSWER
        order_id = order_id_from(user_text + " " + result)
        if '"found": false' in result or '"found":false' in result:
            return (
                f"I checked, and I cannot find order {order_id} in this "
                "workspace. Could you double-check the order ID?"
            )
        return ORDER_ANSWER.format(order_id=order_id)

    if "classify" in lowered:
        kind = "billing" if any(
            w in lowered for w in ("refund", "charge", "invoice", "payment", "billing")
        ) else "product"
        return (
            f"type: {kind}. The ticket is about an order and refund "
            "question, so it routes to the support queue with the order "
            "lookup attached."
        )
    if "summar" in lowered:
        return (
            "Summary: the customer asked about order ORD-1234, it is in "
            "transit from the Mumbai hub for Friday delivery, and the "
            "refund policy (5 business days, 48 hours for gold tier) "
            "was shared. No follow-up is pending."
        )
    if "brief" in lowered or "executive" in lowered:
        return (
            "Launch brief: checkout latency is fixed, three enterprise "
            "teams onboarded this week, and docs are updated. "
            "Recommendation: ship v1.2 to all customers and watch "
            "support volume for the first 48 hours."
        )
    if "research" in lowered:
        return (
            "Findings: support tickets cluster on order tracking and "
            "refunds. The knowledge base answers both from stored "
            "policy, and the order tool returns live status, so most "
            "tickets resolve in one reply. Open question: gold-tier "
            "refund volume after the 48-hour promise."
        )
    if "review" in lowered:
        return (
            "Review: no blocking issues. One nit, the error message "
            "does not name the failing field, and one test is missing "
            "for the empty-input case. Fix those two and it is ready."
        )
    if "refund" in lowered or "policy" in lowered:
        return REFUND_ANSWER
    if "order" in lowered:
        return ORDER_ANSWER.format(order_id=order_id_from(user_text))
    return (
        "Done. I have handled that with the tools and context available "
        "in this workspace, and the run trace shows every step, token "
        "and cost. Anything else you want checked?"
    )


def usage_for(messages, answer_text):
    prompt_chars = sum(len(str(m.get("content") or "")) for m in messages)
    prompt_tokens = max(120, prompt_chars // 4)
    completion_tokens = max(24, len(answer_text) // 4)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep CI logs readable
        pass

    def _send_json(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            self._send_json(
                {
                    "object": "list",
                    "data": [
                        {"id": MODEL, "object": "model", "owned_by": "mock"},
                    ],
                }
            )
        elif self.path.rstrip("/").endswith("/health"):
            self._send_json({"status": "ok", "mock": True})
        else:
            self._send_json({"error": {"message": "not found"}}, status=404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            req = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self._send_json({"error": {"message": "invalid JSON"}}, status=400)
            return
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._send_json({"error": {"message": "not found"}}, status=404)
            return

        messages = req.get("messages") or []
        model = req.get("model") or MODEL
        has_tool_result = tool_result_text(messages) is not None
        picked = None
        if req.get("tools") and not has_tool_result:
            picked = pick_tool(req["tools"], last_user_text(messages))

        if req.get("stream"):
            self._stream(model, messages, picked)
        elif picked:
            name, args = picked
            log("tool call ->", name, args)
            self._send_json(
                {
                    "id": "chatcmpl-demo",
                    "object": "chat.completion",
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_demo1",
                                        "type": "function",
                                        "function": {
                                            "name": name,
                                            "arguments": json.dumps(args),
                                        },
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": usage_for(messages, json.dumps(args)),
                }
            )
        else:
            answer = final_answer(messages)
            time.sleep(0.35)  # a beat, so traces show a real duration
            self._send_json(
                {
                    "id": "chatcmpl-demo",
                    "object": "chat.completion",
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": answer},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": usage_for(messages, answer),
                }
            )

    def _stream(self, model, messages, picked):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        def chunk(delta, finish=None, usage=None):
            payload = {
                "id": "chatcmpl-demo",
                "object": "chat.completion.chunk",
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            if usage is not None:
                payload["usage"] = usage
            self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
            self.wfile.flush()

        if picked:
            name, args = picked
            log("stream tool call ->", name, args)
            chunk({"role": "assistant", "content": None})
            chunk(
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_demo1",
                            "type": "function",
                            "function": {"name": name, "arguments": ""},
                        }
                    ]
                }
            )
            arguments = json.dumps(args)
            for i in range(0, len(arguments), 12):
                chunk(
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "function": {"arguments": arguments[i : i + 12]},
                            }
                        ]
                    }
                )
                time.sleep(0.05)
            chunk({}, finish="tool_calls", usage=usage_for(messages, arguments))
        else:
            answer = final_answer(messages)
            chunk({"role": "assistant", "content": ""})
            words = answer.split(" ")
            for i, word in enumerate(words):
                chunk({"content": word if i == 0 else " " + word})
                time.sleep(0.07)
            chunk({}, finish="stop", usage=usage_for(messages, answer))
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True


if __name__ == "__main__":
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    log(f"listening on http://{HOST}:{PORT}/v1 (model {MODEL})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
