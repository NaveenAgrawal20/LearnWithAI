"""Answers reach the page piece by piece, and half an answer is never saved."""

import asyncio
import io
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from learnwithai import app, providers


def event(text=None, finish=None):
    choice = {"delta": {"content": text} if text else {}, "finish_reason": finish}
    return "data: " + json.dumps({"model": "toy", "choices": [choice]}) + "\n\n"


@pytest.fixture
def llama_server():
    """A loopback server that replies with whatever the test puts in `reply`."""
    reply = {"type": "text/event-stream", "body": ""}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            reply["sent"] = json.loads(
                self.rfile.read(int(self.headers["Content-Length"]))
            )
            self.send_response(200)
            self.send_header("Content-Type", reply["type"])
            self.end_headers()
            self.wfile.write(reply["body"].encode())

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port, reply
    server.shutdown()


def ask(port, seen):
    return asyncio.run(
        providers.llama.ask(port, "Why?", {}, threading.Event(), seen.append)
    )


def test_llama_passes_on_each_piece(llama_server):
    port, reply = llama_server
    usage = 'data: {"choices": [], "usage": {"total_tokens": 7}}\n\n'
    reply["body"] = event("Be") + event("cause.") + event(finish="stop") + usage
    reply["body"] += "data: [DONE]\n\n"
    seen = []
    answer, confirmed = ask(port, seen)
    assert seen == ["Be", "cause."] and answer == "Because."
    assert confirmed == {"model": "toy", "usage": {"total_tokens": 7}}
    assert reply["sent"]["stream"] is True


def test_llama_rejects_a_cut_off_answer(llama_server):
    port, reply = llama_server
    reply["body"] = event("Be")
    with pytest.raises(providers.Failure, match="stopped early"):
        ask(port, [])


def test_llama_still_accepts_a_plain_reply(llama_server):
    port, reply = llama_server
    reply["type"] = "application/json"
    reply["body"] = json.dumps({"choices": [{"message": {"content": "Whole."}}]})
    assert ask(port, [])[0] == "Whole."


def test_claude_reads_pieces_then_the_result(monkeypatch):
    def delta(kind, text):
        inner = {"type": "content_block_delta", "delta": {"type": kind, "text": text}}
        return {"type": "stream_event", "event": inner}

    packets = [
        {"type": "system"},
        delta("thinking_delta", "hidden"),
        delta("text_delta", "Hel"),
        delta("text_delta", "lo"),
        {"type": "result", "result": "Hello", "modelUsage": {"m": {}}},
    ]
    worker = SimpleNamespace(
        stdout=io.BytesIO("".join(json.dumps(p) + "\n" for p in packets).encode()),
        stdin=io.BytesIO(),
        wait=lambda timeout=None: 0,
    )
    monkeypatch.setattr(providers, "claude_route", lambda: "wsl")
    monkeypatch.setattr(providers, "worker_process", lambda *_, **__: worker)
    seen = []
    answer, confirmed = providers.claude("Hi", {}, threading.Event(), seen.append)
    assert seen == ["Hel", "lo"] and answer == "Hello"
    assert confirmed["models"] == ["m"]


def test_worker_forwards_a_line_before_the_cli_finishes(tmp_path):
    release = tmp_path / "release"
    # The stand-in CLI prints one line, then waits until the test has received it.
    cli = (
        "import sys, time, pathlib\n"
        "print(len(sys.stdin.read()), flush=True)\n"
        f"while not pathlib.Path({str(release)!r}).exists(): time.sleep(0.05)\n"
        "print('end')\n"
    )
    run = (
        "import sys; from learnwithai import wsl_worker; "
        f"wsl_worker.supervise([sys.executable, '-c', {cli!r}], b'x' * 200000)"
    )
    with subprocess.Popen(
        [sys.executable, "-c", run],
        cwd=Path(__file__).parent,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as worker:
        guard = threading.Timer(20, worker.kill)
        guard.start()
        try:
            assert worker.stdout.readline().strip() == b"200000"
            release.touch()
            assert worker.stdout.readline().strip() == b"end"
        finally:
            guard.cancel()
            worker.stdin.close()


def test_stream_endpoint_sends_the_text_and_ends():
    job = app.Job("Waiting")
    job.write("Hel")
    job.write("lo")
    job.state = "done"
    app.active["stream-test"] = job
    try:
        client = TestClient(app.app, base_url="http://127.0.0.1")
        response = client.get("/api/jobs/stream-test/stream")
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.text == 'data: "Hello"\n\nevent: end\ndata: {}\n\n'
        assert client.get("/api/jobs/missing/stream").status_code == 400
    finally:
        del app.active["stream-test"]
