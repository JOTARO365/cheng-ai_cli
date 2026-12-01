#!/usr/bin/env bash
# Tests for deploy/ops/fm-lane-claude with a fake `claude` binary (T-80 / FX-86).
#
# Needs no root and installs nothing: everything lives in a temp directory.
# Run from Windows as an unprivileged user:
#   wsl.exe -d Ubuntu -u nobody --exec bash \
#       /mnt/d/claude_workspace/ai-agent-cli/tests/floormon/test_lane_wrapper.sh
set -uo pipefail

WRAPPER="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/deploy/ops/fm-lane-claude"
WORK=$(mktemp -d /tmp/fmwrap.XXXXXXXX)
trap 'rm -rf -- "$WORK"' EXIT
mkdir -p "$WORK/home/.local/bin" "$WORK/jobs" "$WORK/empty-home"
PASS=0
FAIL=0

# The fake CLI records how it was called, then behaves as $HOME/mode says.
cat > "$WORK/home/.local/bin/claude" <<'FAKE'
#!/usr/bin/env bash
printf '%s\n' "$@" > "$HOME/argv"
pwd > "$HOME/cwd"
mode=$(cat "$HOME/mode")
[[ "$1" == "auth" ]] || cat > "$HOME/stdin"
case "$mode" in
    ok)          echo '{"result":"fine","usage":{"input_tokens":3,"output_tokens":4},"total_cost_usd":0.5}' ;;
    mentions)    echo '{"result":"user saw login expired and a session limit","usage":{}}' ;;
    logged_out)  echo '{"is_error":true,"result":"Not logged in · Please run /login"}'; exit 1 ;;
    limit)       echo "You've hit your session limit"; exit 1 ;;
    messy)       printf 'bad "quote" \\ back\nsecond line\ttab\n' >&2; exit 3 ;;
    big)         head -c 5000 /dev/zero | tr '\0' x ;;
    # The child lets go of stdout, so only a real kill (not a blocked pipe) removes it.
    hang)        sleep 30 >/dev/null 2>&1 & echo $! > "$HOME/child"; wait ;;
    auth_ok)     printf 'Account: someone\nSign-in ends: 2027-01-31\n' ;;
    auth_out)    echo 'You are signed out'; exit 1 ;;
    auth_broken) echo 'unexpected crash'; exit 2 ;;
esac
FAKE
chmod 755 "$WORK/home/.local/bin/claude"

job() {
    # job <template> <kind> [extra python dict entries]
    python3 -c "import json; d={'template_id':'$1','kind':'$2','model':'claude-opus-4-5','prompt':'secret-prompt \$(id) ทดสอบ','system_prompt':'sys','timeout_sec':20,'auth_mode':'subscription'}; d.update({${3:-}}); print(json.dumps(d))"
}

run() {
    # run <mode> <job json> [home] — sets OUT and RC
    local home="${3:-$WORK/home}"
    echo "$1" > "$home/mode"
    rm -f "$home/argv" "$home/stdin" "$home/cwd" "$home/child"
    OUT=$(printf '%s' "$2" | HOME="$home" FM_LANE_JOB_ROOT="$WORK/jobs" bash "$WRAPPER")
    RC=$?
}

field() {
    # field <name> — value of a field in OUT; "NOT-JSON" if OUT is not one JSON object
    printf '%s' "$OUT" | python3 -c "import json,sys
try: print(json.loads(sys.stdin.read()).get('$1'))
except Exception: print('NOT-JSON')"
}

check() {
    # check <label> <command...>
    local label="$1"
    shift
    if "$@"; then
        PASS=$((PASS + 1))
        echo "  [PASS] $label"
    else
        FAIL=$((FAIL + 1))
        echo "  [FAIL] $label  rc=$RC out=${OUT:0:300}"
    fi
}

is() { [[ "$(field "$1")" == "$2" ]]; }
argv_has() { grep -qxF -- "$1" "$WORK/home/argv"; }
argv_lacks() { ! grep -qF -- "$1" "$WORK/home/argv"; }
not_run() { [[ ! -e "$WORK/home/argv" ]]; }
no_jobs_left() { [[ -z "$(ls -A "$WORK/jobs")" ]]; }

echo "== query"
run ok "$(job claude.analyze claude)"
check "success is reported" is result fine
check "print mode (-p)" argv_has -p
check "subscription mode has no --bare" argv_lacks --bare
check "prompt is not in argv" argv_lacks secret-prompt
check "prompt arrives on stdin unchanged" grep -qF 'secret-prompt $(id) ทดสอบ' "$WORK/home/stdin"
check "system prompt passed as a file" argv_has --system-prompt-file
check "CLI runs inside the job directory" grep -q "^$WORK/jobs/job\." "$WORK/home/cwd"
check "job directory removed" no_jobs_left
run ok "$(job claude.analyze claude "'auth_mode':'api_key'")"
check "api_key mode adds --bare" argv_has --bare
run mentions "$(job claude.analyze claude)"
check "reply that mentions limits is still a success" is ok True

echo "== rejected jobs (CLI must not run)"
for case in "claude.evil|claude||bad_template" "claude.health|claude||bad_kind" \
            "claude.analyze|shell||bad_kind" \
            "claude.analyze|claude|'model':'--dangerously-skip-permissions'|bad_job" \
            "claude.analyze|claude|'auth_mode':'root'|bad_auth_mode" \
            "claude.analyze|claude|'timeout_sec':'1; id'|bad_job" \
            "claude.analyze|claude|'prompt':''|bad_job"; do
    IFS='|' read -r tmpl kind extra code <<< "$case"
    run ok "$(job "$tmpl" "$kind" "$extra")"
    check "$tmpl $kind $extra -> $code" is error "$code"
    check "  CLI not started" not_run
done
run ok 'this is not json'
check "non-JSON stdin -> bad_job" is error bad_job
run ok '[1,2]'
check "JSON array -> bad_job" is error bad_job
check "no job directory left behind" no_jobs_left

echo "== failures"
run logged_out "$(job claude.analyze claude)"
check "logged out -> not_logged_in" is error not_logged_in
run limit "$(job claude.analyze claude)"
check "limit -> limit" is error limit
run messy "$(job claude.analyze claude)"
check "quotes and newlines still give valid JSON" is error error
OUT=$(job claude.analyze claude | HOME="$WORK/home" FM_LANE_JOB_ROOT="$WORK/jobs" FM_LANE_MAX_OUTPUT_BYTES=100 bash -c 'echo big > "$HOME/mode"; exec bash "$0"' "$WRAPPER"); RC=$?
check "oversized output -> output_too_large" is error output_too_large
run ok "$(job claude.analyze claude)" "$WORK/empty-home"
check "CLI missing -> not_installed" is error not_installed

echo "== timeout"
STARTED=$SECONDS
run hang "$(job claude.analyze claude "'timeout_sec':2")"
check "wrapper returns soon after the timeout" test $((SECONDS - STARTED)) -lt 15
check "hang -> timeout" is error timeout
sleep 1
check "child process was started" test -s "$WORK/home/child"
check "no child process left" bash -c '! kill -0 "$(cat "$1")" 2>/dev/null' _ "$WORK/home/child"
check "job directory removed after timeout" no_jobs_left

echo "== health"
run auth_ok "$(job claude.health health)"
check "logged in" is logged_in True
check "only the expiry line is returned" is plan_line "Sign-in ends: 2027-01-31"
run auth_out "$(job claude.health health)"
check "logged out" is logged_in False
run auth_broken "$(job claude.health health)"
check "unknown failure is not reported as logged in" is ok False
run ok "$(job claude.health health)" "$WORK/empty-home"
check "CLI missing -> not_installed, not 'logged in'" is error not_installed

echo
echo "passed=$PASS failed=$FAIL"
[[ $FAIL -eq 0 ]]
