"""Read the installed CLIs' model catalogs without starting a generation turn."""

import json
import queue
import subprocess
import tempfile
import threading
import time

from . import providers
from .providers import Failure


def codex_models():
    exe = providers.codex_check()

    # Use stdio and the same first-party route as the existing Codex integration.
    # The only requests sent are initialization and model/list.
    args = [
        exe,
        "app-server",
        "--listen",
        "stdio://",
        "-c",
        'forced_login_method="chatgpt"',
        "-c",
        'model_provider="openai"',
        "-c",
        "analytics.enabled=false",
        "--disable",
        "apps",
        "--disable",
        "plugins",
        "--disable",
        "hooks",
        "--disable",
        "shell_tool",
    ]
    with (
        tempfile.TemporaryDirectory() as folder,
        subprocess.Popen(
            args,
            cwd=folder,
            env=providers.clean_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as process,
    ):
        try:
            return list_codex_models(process)
        finally:
            # Codex needs stdin to remain open until the last RPC returns.
            process.stdin.close()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def list_codex_models(process):
    messages = queue.Queue()
    deadline = time.monotonic() + 15

    def read():
        try:
            for line in process.stdout:
                try:
                    messages.put(json.loads(line))
                except ValueError:
                    continue
        finally:
            messages.put(None)

    threading.Thread(target=read, daemon=True).start()

    def send(message):
        process.stdin.write((json.dumps(message) + "\n").encode())
        process.stdin.flush()

    def result(request_id):
        while time.monotonic() < deadline:
            try:
                message = messages.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                break
            if message is None:
                raise Failure(
                    "Codex closed its catalog connection. Check the CLI or enter a model ID."
                )
            if not isinstance(message, dict) or message.get("id") != request_id:
                continue
            value = message.get("result")
            if not isinstance(value, dict):
                raise Failure(
                    "The installed Codex CLI could not list models. Update it or enter an exact ID."
                )
            return value
        raise Failure("Codex model refresh timed out. Retry or enter an exact ID.")

    try:
        send(
            {
                "id": 1,
                "method": "initialize",
                "params": {
                    "clientInfo": {
                        "name": "learnwithai",
                        "title": "LearnWithAI",
                        "version": "1.0.0",
                    }
                },
            }
        )
        result(1)
        send({"method": "initialized"})

        models = []
        cursor = None
        seen_cursors = set()
        for request_id in range(2, 22):
            params = {"limit": 50, "includeHidden": False}
            if cursor:
                params["cursor"] = cursor
            send({"id": request_id, "method": "model/list", "params": params})
            page = result(request_id)
            entries = page.get("data")
            if not isinstance(entries, list):
                raise Failure(
                    "The installed Codex CLI returned an unreadable model list."
                )
            models.extend(
                {
                    "id": entry.get("model") or entry.get("id"),
                    "label": entry.get("displayName"),
                    "default": entry.get("isDefault") is True,
                }
                for entry in entries
                if isinstance(entry, dict) and not entry.get("hidden")
            )
            cursor = page.get("nextCursor")
            if not cursor:
                return clean_models(models)
            if not isinstance(cursor, str) or cursor in seen_cursors:
                raise Failure("Codex returned an invalid model list cursor.")
            seen_cursors.add(cursor)
    except OSError as exc:
        raise Failure(
            "Codex model refresh failed. Retry or enter an exact ID."
        ) from exc
    raise Failure("Codex returned too many model catalog pages.")


def claude_models():
    # The WSL worker uses the installed CLI and verifies personal plan sign-in
    # before opening a stream-json initialization session.
    data = providers.claude_request("models")
    return clean_models(
        [
            {
                "id": item.get("value"),
                "label": item.get("displayName"),
                "default": item.get("value") == "default",
            }
            for item in data["models"]
            if isinstance(item, dict)
        ]
    )


def clean_models(models):
    """Return only picker fields. CLI account metadata never reaches the browser."""
    choices = {}
    for item in models:
        model = item["id"]
        if not isinstance(model, str) or not 1 <= len(model) <= 320:
            continue
        label = item["label"]
        choices.setdefault(
            model,
            {
                "id": model,
                "label": label[:180] if isinstance(label, str) and label else model,
                "default": item["default"],
            },
        )
    if not choices:
        raise Failure(
            "The CLI returned an empty model catalog. Enter an exact ID or use its default."
        )
    return list(choices.values())
