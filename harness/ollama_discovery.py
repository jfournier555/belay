"""Ollama auto-discovery for Belay.

Scans the local network for a reachable Ollama instance in a
specific order:
1. localhost (127.0.0.1:11434)
2. Hostname guesses (ollama.local, host.docker.internal)
3. Common IPs on the local /24 subnet (concurrent)
4. Full /24 sweep of remaining octets (concurrent)

Set BELAY_NO_AUTO_DISCOVER=1 to disable discovery entirely.

Returns an Ollama API base URL like "http://192.168.1.5:11434" or None.
"""

import concurrent.futures
import os
import socket
import time

from .config import OLLAMA_DEFAULT_MODEL
from .llm import ollama_models, ollama_reachable


def _get_local_subnet() -> str | None:
    """The local /24 subnet prefix, via the UDP socket trick: connect
    a UDP socket to 8.8.8.8:80 (no traffic is sent) and read the
    local address. None when it cannot be determined."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            local_ip = s.getsockname()[0]
        parts = local_ip.split(".")
        if len(parts) == 4:
            return ".".join(parts[:3])
    except Exception:
        pass
    return None


def _probe_candidate(api_base: str, timeout: float) -> str | None:
    """Probe one candidate. Returns api_base when it is verified as
    Ollama (reachable AND /api/tags answers with a list), else None.
    An open port that is not Ollama does not count."""
    if ollama_reachable(api_base + "/v1", timeout=timeout):
        models = ollama_models(api_base, timeout=timeout)
        if models is not None:
            return api_base
    return None


def discover_ollama(timeout: float = 3.0) -> str | None:
    """Discover an Ollama instance on the network.

    Scan order (stop at the first verified hit):
    a. localhost:11434 (0.2s timeout)
    b. ollama.local, host.docker.internal (0.5s each)
    c. Common IPs on local /24: 1, 100, 101, 2, 50, 10, 254
       (0.3s each, concurrent)
    d. Full /24 sweep of remaining 1-254 (0.05s each, concurrent)

    BELAY_NO_AUTO_DISCOVER=1 disables discovery entirely. Total
    wall-clock time never exceeds the timeout parameter.
    """
    if os.environ.get("BELAY_NO_AUTO_DISCOVER") == "1":
        return None

    start_time = time.monotonic()

    def remaining() -> float:
        return max(0.0, timeout - (time.monotonic() - start_time))

    # a. Localhost
    if remaining() > 0:
        result = _probe_candidate(
            "http://127.0.0.1:11434", min(0.2, remaining())
        )
        if result:
            return result

    # b. Hostname guesses
    for hostname in ("ollama.local", "host.docker.internal"):
        if remaining() <= 0:
            break
        try:
            ip = socket.gethostbyname(hostname)
        except socket.gaierror:
            continue
        result = _probe_candidate(
            "http://%s:11434" % ip, min(0.5, remaining())
        )
        if result:
            return result

    # c. Common IPs on the local /24
    subnet = _get_local_subnet()
    common_octets = [1, 100, 101, 2, 50, 10, 254]

    if subnet and remaining() > 0:
        probe_timeout = min(0.3, remaining())
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=len(common_octets)
        ) as executor:
            futures = {
                executor.submit(
                    _probe_candidate,
                    "http://%s.%d:11434" % (subnet, octet),
                    probe_timeout,
                ): octet
                for octet in common_octets
            }
            for future in concurrent.futures.as_completed(futures):
                if remaining() <= 0:
                    break
                result = future.result()
                if result:
                    return result

    # d. Full /24 sweep of the remaining octets
    if subnet and remaining() > 0:
        probed = set(common_octets)
        remaining_octets = [o for o in range(1, 255) if o not in probed]
        probe_timeout = min(0.05, remaining())
        if remaining_octets and probe_timeout > 0:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=50
            ) as executor:
                futures = {
                    executor.submit(
                        _probe_candidate,
                        "http://%s.%d:11434" % (subnet, octet),
                        probe_timeout,
                    ): octet
                    for octet in remaining_octets
                }
                for future in concurrent.futures.as_completed(futures):
                    if remaining() <= 0:
                        break
                    result = future.result()
                    if result:
                        return result

    return None


def integrate_discovery(
    env_path: str,
    model: str,
    out=None,
    input_fn=None,
) -> bool:
    """Run discovery and save the result to .env when a host is found.

    Saves HARNESS_LLM_BASE_URL (with the /v1 suffix, the way the
    config expects it). When the requested model is not on that host,
    saves HARNESS_LLM_MODEL as the first available model instead.
    Prints a one-line confirmation and returns True. When nothing is
    found, returns False silently (the caller falls through to the
    manual prompt). `input_fn` is accepted for signature
    compatibility and unused: discovery never prompts."""
    _ = input_fn  # Unused, for signature compatibility.
    write = out or print

    host = discover_ollama()
    if not host:
        return False

    models = ollama_models(host)
    updates = {"HARNESS_LLM_BASE_URL": host + "/v1"}
    if models is not None and model not in models:
        if models:
            chosen = models[0]
            updates["HARNESS_LLM_MODEL"] = chosen
            write(
                "%s is not pulled on that host; using %s instead."
                % (model, chosen)
            )
        else:
            chosen = model
            write(
                "No models pulled on that host yet; Belay will use %s "
                "once you pull it there (`ollama pull %s`)."
                % (model, model)
            )
    else:
        chosen = model

    from .setup import write_env_values  # noqa: PLC0415 - lazy, avoids a cycle

    write_env_values(env_path, updates)
    write("Discovered Ollama at %s (%s)." % (host, chosen))
    return True
