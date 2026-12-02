"""A stand-in model provider and a stand-in trace collector, on loopback."""

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass
class Received:
    port: int
    requests: list[tuple[str, dict[str, str], bytes]] = field(default_factory=list)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


Reply = tuple[int, str, bytes]  # status, content type, body


def _completion(text: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": "stand-in",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3},
    }


def provider_reply(echo: str) -> Any:
    """Answer in the OpenAI format, putting ``echo`` in whatever a provider can fill in."""

    def reply(path: str, body: bytes) -> Reply:
        sent = json.loads(body)
        if sent["model"] == "refuses":
            error = {"error": {"message": echo, "code": echo, "type": echo}}
            return 400, "application/json", json.dumps(error).encode()
        if path.endswith("/embeddings"):
            vectors = {
                "object": "list",
                "model": echo,
                "data": [{"object": "embedding", "index": 0, "embedding": [0.5]}],
                "usage": {"prompt_tokens": 2},
            }
            return 200, "application/json", json.dumps(vectors).encode()
        if sent.get("stream"):
            events = [
                {"choices": [{"index": 0, "delta": {"content": echo}, "finish_reason": echo}]},
                {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}},
            ]
            stream = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
            return 200, "text/event-stream", f"{stream}data: [DONE]\n\n".encode()
        return 200, "application/json", json.dumps(_completion(echo)).encode()

    return reply


def accept(_path: str, _body: bytes) -> Reply:
    return 200, "application/x-protobuf", b""


@contextmanager
def serving(reply: Any) -> Iterator[Received]:
    received = Received(0)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("content-length", 0)))
            headers = {name.lower(): value for name, value in self.headers.items()}
            received.requests.append((self.path, headers, body))
            status, kind, answer = reply(self.path, body)
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *_: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    received.port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield received
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)
