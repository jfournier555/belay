"""Ollama first-run flow: detect, start, and pull the default model.

A new user with nothing configured gets real responses out of the
box: on the first interactive run, Belay checks whether Ollama is
running, starts it when it is not, and pulls llama3.1:8b with a
text progress bar. When Ollama is not installed, the flow prints
install instructions and the run continues with the stub LLM: the
first run never blocks on a missing Ollama.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time

from .config import OLLAMA_API_BASE, OLLAMA_DEFAULT_MODEL
from .llm import _model_pulled, ollama_models, ollama_reachable

INSTALL_INSTRUCTIONS = (
    "Ollama is not installed, so Belay is running with the stub LLM "
    "(sample drafts, no real responses).\n"
    "Install Ollama to get real responses:\n"
    "  macOS / Windows: https://ollama.com/download\n"
    "  Linux: curl -fsSL https://ollama.com/install.sh | sh\n"
    "Then run `belay run` again and Belay will pull llama3.1:8b for you."
)


def ollama_cli_available() -> bool:
    """True when the `ollama` CLI is on PATH."""
    return shutil.which("ollama") is not None


def ollama_installed() -> bool:
    """True when Ollama is usable: the CLI is present or the server
    already answers on localhost:11434."""
    return ollama_cli_available() or ollama_reachable(OLLAMA_API_BASE + "/v1")


def start_ollama(timeout: float = 30.0) -> bool:
    """Start the Ollama server in the background and wait until it
    answers. Returns True when the server is reachable afterwards.
    Prefers the CLI (`ollama serve`); without the CLI there is
    nothing to start, so False."""
    if not ollama_cli_available():
        return False
    if ollama_reachable(OLLAMA_API_BASE + "/v1"):
        return True
    try:
        subprocess.Popen(
            ["ollama", "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        if ollama_reachable(OLLAMA_API_BASE + "/v1"):
            return True
        time.sleep(0.5)
    return False


def _progress_bar(done: float, total: float, width: int = 30) -> str:
    """A text progress bar: [##########----------]  42%."""
    if total <= 0:
        return "[%s] ..." % ("-" * width)
    frac = max(0.0, min(1.0, done / total))
    filled = int(frac * width)
    return "[%s%s] %3d%%" % (
        "#" * filled,
        "-" * (width - filled),
        int(frac * 100),
    )


def pull_model(
    model: str = OLLAMA_DEFAULT_MODEL,
    out=None,
    http_post=None,
) -> bool:
    """Pull a model into Ollama, showing a text progress bar.

    The `ollama` CLI is preferred (`ollama pull` streams its own
    progress). Without the CLI, the native /api/pull endpoint is
    called directly and the streamed JSON progress is rendered as a
    bar. `http_post` is an injectable post function for tests:
    post(url, json=...) -> an iterable of response-line dicts.
    Returns True when the model is pulled (or already was)."""
    write = out or print
    if _model_pulled(ollama_models(), model):
        return True
    if ollama_cli_available():
        try:
            proc = subprocess.Popen(
                ["ollama", "pull", model],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
        except OSError:
            return False
        assert proc.stdout is not None
        for line in proc.stdout:
            write(line.rstrip("\n"))
        proc.wait()
        return proc.returncode == 0
    # No CLI: stream /api/pull and render the progress ourselves.
    if http_post is None:
        from .llm import http_client  # noqa: PLC0415 - lazy, avoids a cycle

        def _post(url, payload):
            with http_client(600.0, url) as client:
                with client.stream("POST", url, json=payload) as resp:
                    for line in resp.iter_lines():
                        if line:
                            yield json.loads(line)

        http_post = _post
    done = 0
    total = 0
    try:
        for event in http_post(OLLAMA_API_BASE + "/api/pull", {"name": model}):
            if not isinstance(event, dict):
                continue
            if event.get("status") == "success":
                write("\r%s pulled." % model)
                return True
            total = event.get("total") or total
            done = event.get("completed") or done
            write(
                "\r%s %s"
                % (_progress_bar(done, total), event.get("status", "pulling")),
                end="",
                flush=True,
            )
    except Exception:  # noqa: BLE001 - a failed pull falls back to the stub
        return False
    write("")
    return _model_pulled(ollama_models(), model)


def ensure_ollama(
    model: str = OLLAMA_DEFAULT_MODEL,
    out=None,
    interactive: bool = True,
) -> bool:
    """The first-run flow. Returns True when Ollama is running with
    the model pulled (real responses available), False otherwise
    (the run continues with the stub LLM).

    Non-interactive runs never start a download: pulling a multi-GB
    model is a user-visible step, so it only happens on a terminal."""
    write = out or print
    if ollama_reachable(OLLAMA_API_BASE + "/v1") and _model_pulled(
        ollama_models(), model
    ):
        return True
    if not interactive:
        return False
    if not ollama_installed():
        write(INSTALL_INSTRUCTIONS)
        return False
    write("First run: setting up the local model (Ollama, llama3.1:8b).")
    if not ollama_reachable(OLLAMA_API_BASE + "/v1"):
        write("Starting Ollama...")
        if not start_ollama():
            write(
                "Could not start Ollama. Continuing with the stub LLM; "
                "start Ollama yourself (`ollama serve`) and re-run."
            )
            return False
    if not _model_pulled(ollama_models(), model):
        write("Pulling %s (about 4.7 GB, one time)..." % model)
        if not pull_model(model, out=write):
            write(
                "Could not pull %s. Continuing with the stub LLM; "
                "run `ollama pull %s` yourself and re-run." % (model, model)
            )
            return False
    write("Ollama is ready.")
    return True
