#!/usr/bin/env bash
# Local SDK canary: run the suite against the LATEST signalwire-sdk.
#
# Same check as .github/workflows/sdk-canary.yml, runnable without GitHub.
# Builds a throwaway venv (so your dev venv keeps the pinned SDK), installs
# requirements.txt, upgrades only signalwire-sdk, and runs pytest.
#
# The SDK's step validation (3.4+) does not reserve the platform-native
# `get_visual_input`; experiences/common.py patches that in. Watch for a
# release that changes RESERVED_NATIVE_TOOL_NAMES.
#
#   ./scripts/sdk_canary.sh                 # latest release
#   ./scripts/sdk_canary.sh 3.4.3           # a specific version
#   ./scripts/sdk_canary.sh latest tests/test_finale_video.py   # subset
#   KEEP_VENV=1 ./scripts/sdk_canary.sh     # keep the venv for poking at
#
# Exit code is pytest's.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${1:-latest}"
shift || true
PYTHON="${PYTHON:-python3.11}"
command -v "$PYTHON" >/dev/null 2>&1 || PYTHON=python3

VENV="$(mktemp -d "${TMPDIR:-/tmp}/sdk-canary.XXXXXX")"
cleanup() {
  if [[ -n "${KEEP_VENV:-}" ]]; then echo "venv kept at $VENV"; else rm -rf "$VENV"; fi
}
trap cleanup EXIT

"$PYTHON" -m venv "$VENV"
"$VENV/bin/pip" install -q --upgrade pip
"$VENV/bin/pip" install -q -r "$ROOT/requirements.txt"
if [[ "$VERSION" == "latest" ]]; then
  "$VENV/bin/pip" install -q -U signalwire-sdk
else
  "$VENV/bin/pip" install -q "signalwire-sdk==$VERSION"
fi

installed="$("$VENV/bin/python" -c "from importlib.metadata import version; print(version('signalwire-sdk'))")"
echo "signalwire-sdk $installed (pinned: $(grep -i '^signalwire-sdk' "$ROOT/requirements.txt"))"

cd "$ROOT"
set +e
"$VENV/bin/python" -m pytest -q -p no:cacheprovider "$@"
code=$?
set -e
if [[ $code -ne 0 ]]; then
  echo "signalwire-sdk canary: $installed breaks the suite (pytest exit $code)"
else
  echo "signalwire-sdk canary: $installed passes"
fi
exit $code
