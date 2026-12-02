"""Run a gateway in a process of its own, and report every address it connects to.

Run as ``python watched_gateway.py <configuration> <report>``. A Python audit hook sees each
connection and name look-up, in every thread. It cannot see connections that compiled code
makes without Python's ``socket`` module. Requests reach the application in memory, so the
only connections are the ones it makes itself. Everything is logged at the finest level.
"""

import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any


def main(config: Path, report: Path) -> None:
    # Made before watching starts: on Windows a new loop connects a socket to itself. A
    # selector loop connects through the socket module, where the hook can see it.
    loop = asyncio.SelectorEventLoop()
    seen: set[str] = set()

    def watch(event: str, args: tuple[Any, ...]) -> None:
        if event in ("socket.connect", "socket.sendto"):
            address = args[1]
            seen.add(f"connect {address[0]}:{address[1]}")
        elif event == "socket.getaddrinfo":
            seen.add(f"lookup {args[0]}")

    sys.addaudithook(watch)
    logging.basicConfig(level=logging.DEBUG, stream=sys.stderr)
    try:
        answers = loop.run_until_complete(_use(config))
    finally:
        loop.close()
    report.write_text(json.dumps({"seen": sorted(seen), "answers": answers}), encoding="utf-8")


async def _use(config: Path) -> list[tuple[int, str]]:
    import httpx  # noqa: PLC0415 - imported while watched, so that imports are watched too

    from sanvaya.config import load_settings  # noqa: PLC0415
    from sanvaya.gateway import create_app  # noqa: PLC0415

    app = create_app(load_settings(config, os.environ))
    prompt = os.environ["PROMPT"]
    chat = {"model": "m", "messages": [{"role": "user", "content": prompt}]}
    requests = [
        ("/v1/chat/completions", chat),
        ("/v1/chat/completions", chat),
        ("/v1/chat/completions", {**chat, "stream": True}),
        ("/v1/embeddings", {"model": "m", "input": prompt}),
        ("/v1/chat/completions", {**chat, "model": "failing"}),
    ]
    headers = {"Authorization": f"Bearer {os.environ['APP_KEY']}"}
    answers = []
    # The lifespan sends the spans that are waiting when it ends.
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
            for path, body in requests:
                response = await client.post(path, json=body, headers=headers)
                answers.append((response.status_code, response.text))
    return answers


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
