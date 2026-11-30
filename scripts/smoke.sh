#!/usr/bin/env bash
# Tier 3 deploy smoke: reachability and auth posture against a RUNNING instance.
#
# Places no calls and mints no tokens, so it costs nothing and is safe to run on
# every deploy. It is checking three things the offline suite cannot:
#   1. the process actually booted and serves (not just that it imports)
#   2. gated endpoints are gated  -- a 200 where 401 is expected means
#      SWML_BASIC_AUTH_PASSWORD / ADMIN_PASSWORD never made it into the env
#   3. gated endpoints EXIST     -- a 404 where 401 is expected means the agent
#      or router failed to register
#
#   ./scripts/smoke.sh                      # defaults to localhost:5000
#   ./scripts/smoke.sh https://your.app     # a deployment
set -uo pipefail
BASE="${1:-http://localhost:5000}"
fail=0

chk() { # chk <expected-csv> <method> <path> [description]
  local want="$1" method="$2" path="$3" desc="${4:-}"
  local got
  got=$(curl -sS -o /dev/null -w '%{http_code}' -X "$method" --max-time 20 "$BASE$path" 2>/dev/null)
  if [[ ",$want," == *",$got,"* ]]; then
    printf '  \033[32mok\033[0m   %-3s %-42s %s %s\n' "$got" "$path" "$method" "$desc"
  else
    printf '  \033[31mFAIL\033[0m %-3s %-42s %s  want %s %s\n' "$got" "$path" "$method" "$want" "$desc"
    fail=1
  fi
}

echo "smoke: $BASE"

echo "-- public pages and APIs (expect 200)"
for p in / /health /ready /experiences /api/nav /api/workshop/status \
         /api/workshop/numbers /api/pathfinder/trees; do
  chk 200 GET "$p"
done
chk 200 GET /static/styles.css

echo "-- gated: must be 401/403, never 404 (404 = failed to register)"
# /admin has three legitimate states and two broken ones. 401/403 = configured
# and gated. 503 = ADMIN_EMAIL unset, so it fails closed by design (there is no
# safe default username to invent). 200 would mean it is wide open; 404 would
# mean routes/pages.py never registered.
adm=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 20 "$BASE/admin" 2>/dev/null)
case "$adm" in
  401|403) printf '  \033[32mok\033[0m   %-3s %-42s GET  configured and gated\n' "$adm" /admin ;;
  503)     printf '  \033[32mok\033[0m   %-3s %-42s GET  closed: ADMIN_EMAIL unset (by design)\n' "$adm" /admin ;;
  *)       printf '  \033[31mFAIL\033[0m %-3s %-42s GET  want 401/403 (gated) or 503 (unconfigured)\n' "$adm" /admin; fail=1 ;;
esac
chk 401,403 GET  /api/space/numbers
chk 401,403 POST /webhooks/postprompt
# /api/setup/* endpoints that touch a space are Depends(require_connected_space),
# so an unconnected visitor gets 403. A 200 would mean the gate is off.
# /api/setup/status is the exception: it reads only the visitor's own session, so
# it must answer anonymously (as it did in the SDK Workshop). A 403 there is the
# regression that made the workshop demand a login before dialing in.
chk 200 GET /api/setup/status
chk 403 GET /api/setup/numbers

echo "-- agents: 401 = registered AND basic auth is set; 200 = password missing"
for a in concierge sidecar guacamole ginos bobbys afterhours utility \
         blackjack santa pathfinder pathfinder_ivr sidecar_customer; do
  chk 401,403 POST "/agents/$a/"
done
for s in hello tool skills complete; do
  chk 401,403 POST "/agents/workshop/$s/"
  chk 401,403 POST "/agents/workshop/$s/swaig/"
done

echo "-- iframe header must stay SAMEORIGIN (app.py middleware ordering)"
xfo=$(curl -sSI --max-time 20 "$BASE/" 2>/dev/null | tr -d '\r' \
      | awk -F': ' 'tolower($1)=="x-frame-options"{print $2}')
if [[ "$xfo" == "SAMEORIGIN" ]]; then
  printf '  \033[32mok\033[0m   X-Frame-Options: SAMEORIGIN\n'
else
  printf '  \033[31mFAIL\033[0m X-Frame-Options: %s (want SAMEORIGIN; /apps iframes break otherwise)\n' "${xfo:-<absent>}"
  fail=1
fi

[[ $fail -eq 0 ]] && echo "PASS" || echo "FAILURES ABOVE"
exit $fail
