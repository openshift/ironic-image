#!/usr/bin/bash

# This runs INSIDE the image under test, locally or in a ci-operator test pod.
set -euo pipefail

# Use the image's interpreter, never the checkout's or a newly installed Python.
# shellcheck disable=SC1091
. /bin/python-config.sh
if declare -F configure_python >/dev/null; then
    configure_python
fi

exec "python${PYTHON_VERSION}" -u "$(dirname "${BASH_SOURCE[0]}")/startup.py" "$@"
