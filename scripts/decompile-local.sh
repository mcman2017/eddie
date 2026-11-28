#!/usr/bin/env bash
# $0 local decompile runs through the shared llm-gateway (on this host the only sanctioned path to
# the local model), with Eddie's own tenant token. Ember is never reachable from here.
#
#   scripts/decompile-local.sh check
#       list the models the gateway offers this tenant (a $0 GET, no inference)
#   scripts/decompile-local.sh run --chapters 20,3 --passes 2 --db data/state/proof_preview.sqlite
#       python -m eddie.cli decompile run --provider gemma4 ... (all other flags pass through)
#
# The gateway address and the token file live outside the repo, in a git-ignored env file
# (default ~/.config/eddie/local-llm.env, mode 600; EDDIE_LOCAL_LLM_ENV overrides the path):
#   DGX_TEXT_BASE_URL=http://<gateway address>:11434/v1
#   DGX_API_KEY_FILE=<path of the tenant token file>
#   DGX_TEXT_MODEL=<the gateway's chat model>        (optional)
#   DGX_REASONING_EFFORT=none                         (optional: low|medium|high|none|omit; none = no thinking)
# The token itself is never read into this script's arguments or printed.
set -euo pipefail
case "$-" in *x*) echo "refusing to run with shell tracing on" >&2; exit 2 ;; esac

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONF="${EDDIE_LOCAL_LLM_ENV:-$HOME/.config/eddie/local-llm.env}"

die() { echo "refused: $*" >&2; exit 2; }
for v in META_API_KEY EDDIE_KEY_FD; do
  [[ -z "${!v:-}" ]] || die "$v is set: a local run never carries Ember material"
done
[[ "${EDDIE_ALLOW_LIVE_EMBER:-}" != "true" ]] || die "EDDIE_ALLOW_LIVE_EMBER=true: a local run never enables Ember"
[[ -f "$CONF" ]] || die "no $CONF: write DGX_TEXT_BASE_URL and DGX_API_KEY_FILE there (see this script's header)"
set -a
# shellcheck disable=SC1090
. "$CONF"
set +a
[[ -n "${DGX_TEXT_BASE_URL:-}" ]] || die "DGX_TEXT_BASE_URL is empty in $CONF"
[[ -n "${DGX_API_KEY_FILE:-}" && -r "${DGX_API_KEY_FILE/#\~/$HOME}" ]] || die "DGX_API_KEY_FILE is missing or unreadable"
case "$DGX_TEXT_BASE_URL" in *meta.ai*) die "DGX_TEXT_BASE_URL may never name a Meta host" ;; esac
export EDDIE_PROVIDER=gemma4 EDDIE_BACKEND=dgx
unset EDDIE_ALLOW_LIVE_EMBER

case "${1:-}" in
  check)
    token_file="${DGX_API_KEY_FILE/#\~/$HOME}"
    # the bearer goes to curl on stdin (--config -), never in argv
    printf 'header = "Authorization: Bearer %s"\n' "$(tr -d '\n' < "$token_file")" \
      | curl -sS --fail-with-body --max-time 20 --config - "${DGX_TEXT_BASE_URL%/}/models" \
      | "$ROOT/.venv/bin/python" -I -c 'import json,sys; d=json.load(sys.stdin); print("models offered to this tenant:", ", ".join(m.get("id","?") for m in d.get("data", [])) or "none")'
    ;;
  run)
    shift
    for a in "$@"; do
      [[ "$a" != "ember" && "$a" != --provider* ]] || die "the provider is fixed to gemma4 here"
    done
    exec "$ROOT/.venv/bin/python" -m eddie.cli decompile run --provider gemma4 "$@"
    ;;
  *)
    sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'
    exit 2
    ;;
esac
