"""Pretend Claude and Gemini APIs that enforce the rule the tool-state store exists for.

Their tool call comes with a thinking block or a thought signature. A follow-up that does
not bring it back unchanged is refused with a 400, as their documentation describes.
"""

import json
from collections.abc import Iterator
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

SIGNATURE = "c2ltdWxhdGVkLXNpZ25hdHVyZQ=="
THINKING = {"type": "thinking", "thinking": "", "signature": SIGNATURE}
TOOL_USE = {"type": "tool_use", "id": "toolu_sim", "name": "weather", "input": {"city": "Pune"}}
GEMINI_CALL = {
    "functionCall": {"name": "weather", "args": {"city": "Pune"}},
    "thoughtSignature": SIGNATURE,
}


def _refusal(message: str) -> JSONResponse:
    return JSONResponse({"error": {"type": "invalid_request_error", "message": message}}, 400)


def _events(events: list[dict[str, Any]]) -> StreamingResponse:
    def body() -> Iterator[str]:
        for event in events:
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(body(), media_type="text/event-stream")


def _claude_events(blocks: list[dict[str, Any]], stop_reason: str) -> list[dict[str, Any]]:
    message = {"id": "msg_sim", "model": "claude-sim", "usage": {"input_tokens": 3}}
    events: list[dict[str, Any]] = [{"type": "message_start", "message": message}]
    for index, block in enumerate(blocks):
        if block["type"] == "thinking":
            opening = {**block, "signature": ""}
            change = {"type": "signature_delta", "signature": block["signature"]}
        elif block["type"] == "tool_use":
            opening = {**block, "input": {}}
            change = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        else:
            opening = {**block, "text": ""}
            change = {"type": "text_delta", "text": block["text"]}
        events += [
            {"type": "content_block_start", "index": index, "content_block": opening},
            {"type": "content_block_delta", "index": index, "delta": change},
            {"type": "content_block_stop", "index": index},
        ]
    finish = {"type": "message_delta", "delta": {"stop_reason": stop_reason}}
    return [*events, {**finish, "usage": {"output_tokens": 2}}, {"type": "message_stop"}]


def _gemini_reply(part: dict[str, Any]) -> dict[str, Any]:
    return {
        "candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}],
        "usageMetadata": {
            "promptTokenCount": 3,
            "candidatesTokenCount": 2,
            "totalTokenCount": 5,
        },
        "modelVersion": "gemini-sim",
        "responseId": "resp-sim",
    }


def add_native_routes(app: FastAPI, record: Any) -> None:
    @app.post("/v1/messages")
    async def messages(request: Request) -> Response:
        body = await request.json()
        record("claude", dict(request.headers), body)
        if request.headers.get("anthropic-version") != "2026-10-21":
            return _refusal("unexpected API version")
        if {"temperature", "top_p", "top_k"} & set(body):
            return _refusal("sampling fields are not accepted")
        asked = [m for m in body["messages"] if m["role"] == "assistant"]
        if asked and asked[-1]["content"] != [THINKING, TOOL_USE]:
            return _refusal("the thinking block was not passed back unchanged")
        blocks: list[dict[str, Any]] = [{"type": "text", "text": "31 C"}]
        stop_reason = "end_turn"
        if body.get("tools") and not asked:
            blocks, stop_reason = [THINKING, TOOL_USE], "tool_use"
        if body.get("stream"):
            return _events(_claude_events(blocks, stop_reason))
        return JSONResponse(
            {
                "id": "msg_sim",
                "model": "claude-sim",
                "content": blocks,
                "stop_reason": stop_reason,
                "usage": {"input_tokens": 3, "output_tokens": 2},
            }
        )

    @app.post("/v1/models/{target}")
    async def gemini(target: str, request: Request) -> Response:
        body = await request.json()
        record(target, dict(request.headers), body)
        method = target.rpartition(":")[2]
        if method == "batchEmbedContents":
            return JSONResponse({"embeddings": [{"values": [0.5, -0.25]}] * len(body["requests"])})
        asked = [c for c in body["contents"] if c["role"] == "model"]
        if asked and asked[-1]["parts"] != [GEMINI_CALL]:
            return _refusal("Function call is missing a thought_signature")
        part: dict[str, Any] = {"text": "31 C"}
        if body.get("tools") and not asked:
            part = GEMINI_CALL
        if method == "streamGenerateContent":
            return _events([_gemini_reply(part)])
        return JSONResponse(_gemini_reply(part))
