#!/usr/bin/env bash

# Local launcher only. CI can invoke tests/smoke/run.sh in the built image.
set -euo pipefail

usage()
{
    echo "Usage: $0 IMAGE [ARTIFACT_DIRECTORY]"
    echo "Environment: SMOKE_TIMEOUT=120 SMOKE_STABILITY=5"
    echo "             SMOKE_CONFIG_OVERLAY=/path/to/test-overrides.conf"
}

if [[ $# -eq 1 && "$1" == "--help" ]]; then
    usage
    exit 0
fi
if [[ $# -lt 1 || $# -gt 2 || -z "${1:-}" ]]; then
    usage >&2
    exit 2
fi
if [[ "$(id -u)" -eq 0 || "$(podman info --format '{{.Host.Security.Rootless}}')" != true ]]; then
    echo "Run this launcher as an unprivileged user with rootless Podman." >&2
    exit 2
fi

image="$1"
timeout="${SMOKE_TIMEOUT:-120}"
stability="${SMOKE_STABILITY:-5}"
if [[ ! "$timeout" =~ ^[1-9][0-9]*$ || ! "$stability" =~ ^[1-9][0-9]*$ ]] || (( timeout <= stability )); then
    echo "SMOKE_TIMEOUT and SMOKE_STABILITY must be positive integers; timeout must exceed stability." >&2
    exit 2
fi
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
artifacts="${2:-$(mktemp -d "${TMPDIR:-/tmp}/ironic-startup-artifacts.XXXXXX")}"
mkdir -p "$artifacts"
artifacts="$(cd "$artifacts" && pwd)"
if [[ -e "$artifacts/ironic-startup" ]]; then
    echo "Use a fresh artifact directory: $artifacts/ironic-startup already exists" >&2
    exit 2
fi
container=""
attach_pid=""
cleanup()
{
    local status=$?
    trap - EXIT INT TERM
    if [[ -n "$container" ]]; then
        # Normally the runner has already stopped. On interruption or outer
        # timeout, give it a chance to save diagnostics before removing it.
        podman stop --time 15 "$container" >/dev/null 2>&1 || true
        podman logs "$container" > "$artifacts/container.log" 2>&1 || true
        podman inspect "$container" > "$artifacts/container-inspect.json" || true
        podman rm --force "$container" >/dev/null || true
    fi
    if [[ -n "$attach_pid" ]]; then
        wait "$attach_pid" 2>/dev/null || true
    fi
    echo "Artifacts: $artifacts"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mounts=()
arguments=()
if [[ -n "${SMOKE_CONFIG_OVERLAY:-}" ]]; then
    overlay="$(realpath "$SMOKE_CONFIG_OVERLAY")"
    [[ -f "$overlay" ]] || { echo "Missing config overlay: $overlay" >&2; exit 2; }
    mounts+=(--volume "$overlay:/smoke-overlay.conf:ro,Z")
    arguments+=(--config-overlay /smoke-overlay.conf)
fi
podman image inspect "$image" > "$artifacts/image-inspect.json"
container="$(podman create --pull=never --network=none --cap-drop=all \
    --security-opt=no-new-privileges \
    --volume "$root/tests/smoke:/smoke:ro,z" \
    --volume "$artifacts:/artifacts:rw,Z" \
    --tmpfs /shared:rw,mode=1777 \
    "${mounts[@]}" --entrypoint /bin/bash "$image" \
    /smoke/run.sh --artifacts /artifacts --timeout "$timeout" \
    --stability "$stability" "${arguments[@]}")"
# Bound even a stuck startup wrapper, probe, or runner cleanup. No host ports,
# host devices, credentials, or external network are exposed to the service.
timeout --signal=TERM --kill-after=15 "$((timeout + 30))" podman start --attach "$container" &
attach_pid=$!
# Waiting on a background child lets Bash handle signals immediately, rather
# than deferring the cleanup trap until the foreground attach command returns.
wait "$attach_pid"
