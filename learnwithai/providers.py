import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from functools import lru_cache
from pathlib import Path

import httpx

from .config import settings as provider_config


class Failure(Exception):
    pass


def classify(message):
    s = message.lower()
    for pattern, hint in [
        (
            "usage limit|quota|rate.limit|429|out of credits",
            "Quota · Check plan limits or retry later.",
        ),
        (
            "login|log in|sign.in|authenticat|401|unauthorized",
            "Authentication · Sign in through the CLI.",
        ),
        (
            "unsupported|unexpected argument|unknown (option|feature)|invalid value|not supported",
            "Unsupported · Check CLI version, model and settings.",
        ),
        (
            "context|too long|too large",
            "Context full · Shorten the brief or increase context.",
        ),
        ("model", "Model unavailable · Check model ID or server settings."),
    ]:
        if re.search(pattern, s):
            return hint
    return "Request failed · Check connectivity or use manual handoff."


def clean_env():
    return {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "PATH",
            "SYSTEMROOT",
            "TEMP",
            "TMP",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "HOMEDRIVE",
            "HOMEPATH",
            "COMSPEC",
            "PATHEXT",
            "PROGRAMFILES",
            "PROGRAMDATA",
            "WINDIR",
            "SYSTEMDRIVE",
        }
    }


def codex_executable():
    configured = provider_config().providers.codex.executable
    return shutil.which(configured or ("codex.exe" if os.name == "nt" else "codex"))


def claude_native_executable():
    configured = provider_config().providers.claude.executable
    if configured:
        return shutil.which(configured)
    name = "claude.exe" if os.name == "nt" else "claude"
    return shutil.which(name) or shutil.which(
        str(Path.home() / ".local" / "bin" / name)
    )


def claude_route():
    transport = provider_config().providers.claude.transport
    if transport != "auto":
        return transport
    return "native" if os.name != "nt" or claude_native_executable() else "wsl"


def wsl_command():
    executable = shutil.which("wsl.exe")
    if not executable:
        raise Failure(
            "Missing executable · Install WSL or configure native Claude Code."
        )
    distro = provider_config().providers.claude.wsl_distro
    return [executable, *(["-d", distro] if distro else [])]


@lru_cache(maxsize=4)
def detect_wsl_claude(executable, distro):
    try:
        result = subprocess.run(
            [
                *wsl_command(),
                "--cd",
                "/tmp",
                "--exec",
                "python3",
                "-c",
                (
                    "from pathlib import Path; import sys,shutil; "
                    "sys.exit(not (shutil.which(sys.argv[1]) if sys.argv[1] else "
                    "(shutil.which('claude') or (Path.home()/'.local/bin/claude').is_file())))"
                ),
                executable,
            ],
            env=clean_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        return result.returncode == 0
    except (Failure, OSError, subprocess.TimeoutExpired):
        return False


def enabled_providers(local):
    """An absent tool never blocks startup or the local reading workflow."""
    cfg = provider_config().providers
    enabled = {}
    for name in ("codex", "claude", "llama"):
        mode = getattr(cfg, name).enabled
        if mode != "auto":
            enabled[name] = mode
        elif name == "codex":
            enabled[name] = bool(codex_executable())
        elif name == "claude":
            enabled[name] = (
                bool(claude_native_executable())
                if claude_route() == "native"
                else detect_wsl_claude(cfg.claude.executable, cfg.claude.wsl_distro)
            )
        else:
            enabled[name] = bool(
                local.exe
                or local.gguf
                or cfg.llama.port
                or shutil.which("llama-server")
            )
    return enabled


def codex_check():
    exe = codex_executable()
    if not exe:
        raise Failure(
            "Missing executable · Put Codex on PATH or set its executable in config.toml."
        )
    if any(
        k.startswith(("CODEX_API_KEY", "OPENAI_", "CODEX_HOME", "CODEX_ACCESS_TOKEN"))
        and v
        for k, v in os.environ.items()
    ):
        raise Failure(
            "Billing unclear · API or routing override detected. Use manual handoff."
        )
    with tempfile.TemporaryDirectory() as folder:

        def inspect(*args):
            p = subprocess.run(
                [exe, *args],
                cwd=folder,
                env=clean_env(),
                capture_output=True,
                timeout=12,
                stdin=subprocess.DEVNULL,
                check=False,
            )
            return (p.stdout + p.stderr).decode(errors="replace").strip()

        status = inspect("login", "status")
        if not status.startswith("Logged in using ChatGPT"):
            if "api" in status.lower():
                raise Failure("API billing blocked · Use ChatGPT sign-in.")
            raise Failure("Authentication · Run codex login with ChatGPT.")
        flags = inspect("exec", "--help")
        if not all(
            x in flags for x in ("--ignore-user-config", "--ephemeral", "--sandbox")
        ):
            raise Failure("Unsupported · Update Codex CLI or use manual handoff.")
    return exe


def codex(brief, settings, cancel):
    exe = codex_check()
    args = [
        exe,
        "exec",
        "--ignore-user-config",
        "--ignore-rules",
        "--skip-git-repo-check",
        "--ephemeral",
        "--sandbox",
        "read-only",
        "--color",
        "never",
        "-c",
        'forced_login_method="chatgpt"',
        "-c",
        'model_provider="openai"',
        "-c",
        'approval_policy="never"',
        "-c",
        "project_doc_max_bytes=0",
        "-c",
        'windows.sandbox="elevated"',
        "-c",
        'web_search="live"' if settings.get("research") else 'web_search="disabled"',
    ]
    for feature in [
        "shell_tool",
        "apps",
        "plugins",
        "hooks",
        "multi_agent",
        "shell_snapshot",
    ]:
        args += ["--disable", feature]
    if settings.get("model"):
        args += ["--model", settings["model"]]
    if settings.get("effort"):
        args += ["-c", 'model_reasoning_effort="' + settings["effort"] + '"']
    with tempfile.TemporaryDirectory() as folder:
        if cancel.is_set():
            raise Failure("Cancelled")
        with subprocess.Popen(
            [*args, "-"],
            cwd=folder,
            env=clean_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as p:
            data = brief.encode()
            start = time.monotonic()
            while True:
                try:
                    out, err = p.communicate(data, timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    data = None
                    if cancel.is_set() or time.monotonic() - start > 240:
                        p.kill()
                        p.communicate()
                        raise Failure(
                            "Cancelled"
                            if cancel.is_set()
                            else "Timed out · Shorten the brief."
                        )
    log = err.decode(errors="replace")
    if p.returncode or not out.strip():
        raise Failure(classify(log[-1500:]))
    confirmed = {"login": "ChatGPT"}
    for key in ("model", "reasoning effort", "sandbox"):
        match = re.search(r"^" + key + r": ([\w. -]+)\r?$", log[:1500], re.MULTILINE)
        if match:
            confirmed[key] = match[1]
    return out.decode().strip(), confirmed


async def read_events(response, on_text):
    """Collect an OpenAI-style event stream, passing each piece of text on."""
    result, pieces, finished = {}, [], False
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            finished = True
            break
        packet = json.loads(data)
        if "error" in packet:
            raise Failure(classify(str(packet["error"])[:500]))
        result.update({k: packet[k] for k in ("model", "usage") if packet.get(k)})
        for choice in packet.get("choices") or []:
            text = (choice.get("delta") or {}).get("content")
            if text:
                pieces.append(text)
                if on_text:
                    on_text(text)
            finished = finished or bool(choice.get("finish_reason"))
    if not finished:
        # Never save half an answer as if it were complete.
        raise Failure("Connection lost · The answer stopped early. Retry.")
    return result, "".join(pieces)


class Llama:
    def __init__(self):
        self.process = None
        self.port = None

    def running(self):
        return self.process is not None and self.process.poll() is None

    def stop(self):
        if self.running():
            if self.process.stdin:
                close_wsl(self.process)
            else:
                self.process.terminate()
                self.process.wait(timeout=10)
        self.process = None
        self.port = None

    def start(self, config, job):
        import socket

        if self.running():
            raise Failure("A managed server is already running.")
        exe, model = Path(config.exe), Path(config.gguf)
        linux = os.name == "nt" and config.exe.startswith("/")
        if not linux and (exe.drive.startswith("\\") or model.drive.startswith("\\")):
            raise Failure("Use local drive paths or Linux paths under /home.")
        if not linux and (
            not exe.is_absolute()
            or exe.name.lower() not in ("llama-server.exe", "llama-server")
            or not exe.is_file()
        ):
            raise Failure(
                "Missing executable · Set the full local path to llama-server."
            )
        if not linux and (
            not model.is_absolute()
            or model.suffix.lower() != ".gguf"
            or not model.is_file()
        ):
            raise Failure("Model unavailable · Set the full local GGUF path.")
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", config.port)) == 0:
                raise Failure(
                    "Port in use · Connect to the existing server or change port."
                )
        job.message = "Loading GGUF…"
        self.process = (
            wsl("server", **config.model_dump())
            if linux
            else subprocess.Popen(
                [
                    str(exe),
                    "-m",
                    str(model),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(config.port),
                    "-c",
                    str(config.context),
                    "--parallel",
                    "1",
                ],
                cwd=exe.parent,
                env=clean_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )
        self.port = config.port
        try:
            for _ in range(240):
                job.check()
                if not self.running():
                    if linux:
                        msg = self.process.stdout.read()
                        close_wsl(self.process)
                        if msg:
                            raise Failure(json.loads(msg)["failure"])
                    raise Failure(
                        "Server exited · Check GGUF compatibility, memory and context size."
                    )
                try:
                    return self.inspect(config.port)
                except httpx.HTTPError:
                    time.sleep(0.5)
            raise Failure("Startup timed out · Try a smaller model or context.")
        except Exception:
            self.stop()
            raise

    def context(self, port):
        """Tokens the loaded model can hold, or None if the server will not say."""
        try:
            with httpx.Client(timeout=2, trust_env=False) as client:
                r = client.get(f"http://127.0.0.1:{port}/props")
                r.raise_for_status()
                return int(r.json()["default_generation_settings"]["n_ctx"])
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return None

    def inspect(self, port):
        with httpx.Client(timeout=2, trust_env=False) as client:
            r = client.get(f"http://127.0.0.1:{port}/v1/models")
            r.raise_for_status()
            models = [m["id"] for m in r.json()["data"]]
            if not models:
                raise Failure("Model unavailable · Load a model first.")
            return {"models": models, "managed": self.running() and self.port == port}

    async def ask(self, port, brief, settings, cancel, on_text=None):
        import asyncio

        async with httpx.AsyncClient(
            timeout=httpx.Timeout(210, connect=4), trust_env=False
        ) as client:

            async def request():
                body = {
                    **settings,
                    "messages": [{"role": "user", "content": brief}],
                    "stream": True,
                    "stream_options": {"include_usage": True},
                }
                url = f"http://127.0.0.1:{port}/v1/chat/completions"
                async with client.stream("POST", url, json=body) as r:
                    if r.is_error:
                        await r.aread()
                        raise Failure(classify(str(r.status_code) + " " + r.text[:500]))
                    if "text/event-stream" in r.headers.get("content-type", ""):
                        result, answer = await read_events(r, on_text)
                    else:
                        # A server that ignores "stream" replies with one JSON object.
                        await r.aread()
                        result = r.json()
                        answer = result["choices"][0]["message"]["content"]
                if not answer or not answer.strip():
                    raise Failure(
                        "Empty answer · Increase output limit or change model."
                    )
                return answer, {k: result[k] for k in ("model", "usage") if k in result}

            task = asyncio.create_task(request())
            for _ in range(1200):
                if cancel.is_set():
                    task.cancel()
                    raise Failure("Cancelled")
                if (await asyncio.wait([task], timeout=0.2))[0]:
                    return task.result()
            task.cancel()
            raise Failure("Timed out · Reduce output limit and retry.")


llama = Llama()


def worker_process(mode, *, transport, **payload):
    worker = Path(__file__).with_name("wsl_worker.py")
    if transport == "wsl":
        command = [
            *wsl_command(),
            "--cd",
            "/tmp",
            "--exec",
            "python3",
            "-c",
            worker.read_text(encoding="utf-8"),
        ]
    else:
        if any(
            k.upper().startswith(("ANTHROPIC_", "CLAUDE_", "AWS_BEARER_TOKEN_BEDROCK"))
            and v
            for k, v in os.environ.items()
        ):
            raise Failure(
                "Billing unclear · Remove Claude provider overrides or use manual handoff."
            )
        command = [sys.executable, str(worker)]
    p = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=clean_env(),
    )
    p.stdin.write((json.dumps(dict(mode=mode, **payload)) + "\n").encode())
    p.stdin.flush()
    return p


def wsl(mode, **payload):
    return worker_process(mode, transport="wsl", **payload)


def close_wsl(p):
    p.stdin.close()
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
    p.stdout.close()


def claude_request(mode, brief=None, settings=None, cancel=None, on_text=None):
    import threading

    transport = claude_route()
    executable = (
        claude_native_executable()
        if transport == "native"
        else provider_config().providers.claude.executable
    )
    if transport == "native" and not executable:
        raise Failure(
            "Missing executable · Install Claude Code or set its executable in config.toml."
        )
    p = worker_process(
        mode, transport=transport, brief=brief, settings=settings, executable=executable
    )
    replies = []

    def read():
        # One JSON object per line. Asking also sends the answer piece by piece.
        for line in p.stdout:
            try:
                packet = json.loads(line)
            except ValueError:
                continue
            if not isinstance(packet, dict):
                continue
            if packet.get("type") == "stream_event":
                delta = packet.get("event", {}).get("delta", {})
                if on_text and delta.get("type") == "text_delta":
                    on_text(delta.get("text", ""))
            elif "failure" in packet or packet.get("type") in (None, "result"):
                replies.append(packet)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        for _ in range(960 if mode == "ask" else 120):
            if not reader.is_alive():
                break
            if cancel and cancel.is_set():
                raise Failure("Cancelled")
            reader.join(0.25)
        else:
            raise Failure("Claude timed out · Check the configured CLI and retry.")
    finally:
        close_wsl(p)
    if not replies:
        raise Failure(
            "Claude unavailable · Verify the configured CLI, sign-in and transport."
        )
    data = replies[-1]
    if "failure" in data:
        raise Failure(data["failure"])
    return data


def claude(brief=None, settings=None, cancel=None, on_text=None):
    mode = "ask" if brief else "check"
    data = claude_request(mode, brief, settings, cancel, on_text)
    if brief is None:
        return "Claude " + data["plan"] + " · subscription verified"
    if data.get("is_error") or not data.get("result"):
        raise Failure(classify(str(data.get("result", ""))))
    return data["result"], {
        "login": "Claude plan",
        "models": list(data.get("modelUsage", {})),
    }
