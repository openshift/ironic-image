# Container startup smoke test

Starts the image's real Ironic API and conductor with isolated test
configuration. No cluster, hardware, or external services are needed.

## Local execution

Requires rootless Podman, Bash, GNU `timeout`, and an image already available
locally. Run from the repository root:

```bash
make startup-smoke IMAGE=localhost/ironic:my-build
# To choose where logs and results are saved:
./tools/startup-smoke-test.sh localhost/ironic:my-build /path/to/artifacts
```

The launcher does not build or pull images. It removes its container when done
and prints the artifact directory, which contains `ironic-startup/service.log`
and `ironic-startup/result.json`. Use a dedicated artifact directory; an existing
`ironic-startup` path is rejected with exit status 2 without changing its contents.

The test passes when the process stays running, the API reports a live conductor
and registered drivers, and the database contains no managed nodes. These checks
must remain successful for five seconds within a 120-second budget. Override
these defaults with `SMOKE_STABILITY` and `SMOKE_TIMEOUT`.

Exit status 0 means success; nonzero means failure. This is a startup check, not
a deployment/e2e test. Do not supply real credentials or deployment configuration.

## CI execution

The runner is `tests/smoke/run.sh`; production images do not include the smoke
scripts. CI configuration in `openshift/release` must make this directory
available in the test container. With the tested checkout available, run from
its repository root:

```bash
bash tests/smoke/run.sh --artifacts "$ARTIFACT_DIR"
```

The test container needs writable `/tmp`, `/shared`, and artifact storage.
No nested Podman is needed.
