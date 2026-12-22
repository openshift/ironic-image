#!/usr/bin/env python3
"""Start the image's real Ironic API/conductor with isolated test inputs."""

import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request


class SmokeFailure(Exception):
    pass


def positive(value):
    value = float(value)
    if not 0 < value < float("inf"):
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return value


def environment(state):
    # Do not inherit credentials or OS_* oslo.config overrides from a CI pod.
    env = {key: value for key, value in os.environ.items()
           if key in ("PATH", "HOME", "LANG", "LC_ALL", "PYTHON_VERSION")}
    env.update({
        "CUSTOM_CONFIG_DIR": str(state / "conf"),
        "CUSTOM_DATA_DIR": str(state / "data"),
        "PROVISIONING_INTERFACE": "lo",
        "IRONIC_IP": "127.0.0.1",
        "LISTEN_ALL_INTERFACES": "false",
        "IRONIC_CONDUCTOR_HOST": "startup-smoke",
        "IRONIC_USE_MARIADB": "false",
        "IRONIC_SKIP_DBSYNC": "false",
        "IRONIC_REVERSE_PROXY_SETUP": "false",
        "IRONIC_EXPOSE_JSON_RPC": "false",
        "IRONIC_NETWORKING_ENABLED": "false",
        "IRONIC_ENABLE_DISCOVERY": "false",
        "IRONIC_AUTOMATED_CLEAN": "false",
        "IRONIC_INJECT_IPA": "false",
        "SEND_SENSOR_DATA": "false",
        "NUMWORKERS": "1",
        "IRONIC_IP_WAIT_TIMEOUT": "10",
        "IRONIC_DBSYNC_TIMEOUT": "10",
        "NO_PROXY": "*",
    })
    return env


def request_json(opener, path):
    request = urllib.request.Request(
        "http://127.0.0.1:6385" + path,
        headers={"X-OpenStack-Ironic-API-Version": "1.50"})
    with opener.open(request, timeout=1) as response:
        return json.load(response)


def readiness(opener):
    conductors = request_json(opener, "/v1/conductors")
    if not any(c.get("hostname") == "startup-smoke" and c.get("alive") is True
               for c in conductors["conductors"]):
        raise SmokeFailure("API responds, but the test conductor is not alive")
    nodes = request_json(opener, "/v1/nodes")
    if nodes["nodes"]:
        raise SmokeFailure("test database unexpectedly contains managed nodes")
    drivers = request_json(opener, "/v1/drivers")
    if not drivers["drivers"]:
        raise SmokeFailure("conductor has not registered any drivers")
    return {"conductors": conductors, "nodes": nodes, "drivers": drivers}


def wait_ready(process, opener, timeout, stability):
    deadline = time.monotonic() + timeout
    ready_since = None
    last_error = "no successful readiness probe"
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise SmokeFailure(f"runironic exited early with status {process.returncode}")
        try:
            evidence = readiness(opener)
        except (OSError, ValueError, KeyError, TypeError, SmokeFailure,
                urllib.error.URLError) as exc:
            ready_since = None
            last_error = str(exc)
        else:
            if ready_since is None:
                print("API, conductor and drivers ready; checking stability", flush=True)
                ready_since = time.monotonic()
            if time.monotonic() - ready_since >= stability:
                # Do not accept a probe response from a process that just exited.
                if process.poll() is not None:
                    raise SmokeFailure("runironic exited during readiness checks")
                return evidence
        time.sleep(0.5)
    raise SmokeFailure(f"startup/stability timeout after {timeout}s: {last_error}")


def stop(process):
    # Include helpers forked by the image wrapper, not just its foreground PID.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=5)


def interrupted(signum, _frame):
    raise SmokeFailure(f"interrupted by signal {signum}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", default=os.environ.get("ARTIFACT_DIR"))
    parser.add_argument("--timeout", type=positive, default=120)
    parser.add_argument("--stability", type=positive, default=5)
    parser.add_argument("--config-overlay", type=Path,
                        help="additional test-only INI overrides (also useful for negative tests)")
    args = parser.parse_args()
    if args.timeout <= args.stability:
        parser.error("--timeout must exceed --stability")
    artifacts = Path(args.artifacts or tempfile.mkdtemp(prefix="ironic-smoke-artifacts-"))
    artifacts.mkdir(parents=True, exist_ok=True)
    # Refuse to overwrite evidence from an earlier test run.
    run = artifacts / "ironic-startup"
    try:
        run.mkdir()
    except FileExistsError:
        print(f"ERROR: artifact path already exists: {run}; use a fresh artifact directory",
              file=sys.stderr)
        # We do not own this path: do not write a result or modify old evidence.
        return 2
    print(f"Artifacts: {run}", flush=True)
    result = {"passed": False, "python": sys.version, "executable": sys.executable}
    process = None
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, interrupted)
    try:
        # A runner owns this container's loopback port. Never accept stale API
        # readiness from an existing service in a reused container.
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 6385))
        result["os_release"] = Path("/etc/os-release").read_text()
        result["ironic_version"] = importlib.metadata.version("ironic")
        result["distributions"] = sorted(
            (dist.metadata["Name"], dist.version, str(dist.locate_file("")))
            for dist in importlib.metadata.distributions() if dist.metadata["Name"])
        with tempfile.TemporaryDirectory(prefix="ironic-smoke-") as directory:
            state = Path(directory)
            conf = state / "conf" / "ironic"
            conf.mkdir(parents=True)
            shutil.copyfile(Path(__file__).with_name("ironic.conf"), conf / "zz-smoke.conf")
            if args.config_overlay:
                shutil.copyfile(args.config_overlay, conf / "zzz-overlay.conf")
            with (run / "service.log").open("w") as log:
                process = subprocess.Popen(
                    ["/bin/runironic"], env=environment(state),
                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                try:
                    result["readiness"] = wait_ready(
                        process, urllib.request.build_opener(urllib.request.ProxyHandler({})),
                        args.timeout, args.stability)
                    result["passed"] = True
                finally:
                    # Always stop the service, even if diagnostics cannot be
                    # written. Avoid a second signal interrupting cleanup.
                    for sig in (signal.SIGTERM, signal.SIGINT):
                        signal.signal(sig, signal.SIG_IGN)
                    try:
                        shutil.copytree(conf, run / "config", dirs_exist_ok=True)
                    finally:
                        stop(process)
                        result["service_exit_status"] = process.returncode
    except (SmokeFailure, OSError, ValueError, ImportError, subprocess.SubprocessError) as exc:
        result["passed"] = False
        result["error"] = str(exc)
        print(f"FAIL: {exc}", file=sys.stderr)
    finally:
        (run / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        if not result["passed"] and (run / "service.log").exists():
            # Full output is retained; keep the terminal failure summary bounded.
            print("\n".join((run / "service.log").read_text(errors="replace").splitlines()[-80:]),
                  file=sys.stderr)
    print("PASS" if result["passed"] else "FAIL", flush=True)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
