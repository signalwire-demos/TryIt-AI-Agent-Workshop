#!/usr/bin/env bash
# Copy the workshop step agents into a checkout of the public
# signalwire-demos/workshop repo, under tryit/.
#
# The workshop page's "View Python source" buttons link there, because this
# repo is private. Run this whenever a file below changes, then commit and
# open a PR in the workshop repo.
#
#   bash scripts/export_workshop_source.sh ../workshop
#
# tests/test_workshop_source_export.py checks that every step the page links
# is in this list.
set -euo pipefail

dest="${1:?usage: export_workshop_source.sh <path to signalwire-demos/workshop checkout>}"
root="$(cd "$(dirname "$0")/.." && pwd)"

FILES=(
  experiences/workshop_steps/step04_hello.py
  experiences/workshop_steps/step08_weather.py
  experiences/workshop_steps/step10_skills.py
  experiences/workshop_steps/step11_complete.py
  experiences/workshop_steps/_stamp.py
  experiences/workshop_steps/_weather.py
  experiences/workshop_steps/_caller_identity.py
  experiences/workshop_steps/_postprompt_params.py
  experiences/workshop_staging/v1_hello.py
  experiences/workshop_staging/v2_tools.py
  experiences/workshop_staging/v3_knowledge.py
  experiences/workshop_staging/v4_complete.py
)

for f in "${FILES[@]}"; do
  mkdir -p "$dest/tryit/$(dirname "$f")"
  cp "$root/$f" "$dest/tryit/$f"
done
echo "copied ${#FILES[@]} files to $dest/tryit/"
