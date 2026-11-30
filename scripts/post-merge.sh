#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# Reconcile dependencies without creating a second Python environment.
python -m pip install --no-input --disable-pip-version-check -r requirements.txt

# Workflow reconciliation restarts the server after this script completes.
# Database initialization stays in the application's existing startup path.
