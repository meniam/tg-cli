#!/usr/bin/env bash
# tg-doctor.sh: check the CLI, profiles, Daemons and login state.
# On macOS, the first status check can move profile data from the old default
# location when neither config home nor TG_CLI_HOME is set. Ask the user
# before first use. Doctor does not start or stop a Daemon.
#
# Prints: tg path and version, the configuration file path, every profile found
# on disk with its Daemon state, the details of the selected profile, and a last
# line "verdict: <word> profile=<name>".
#
# Usage:
#   bash tg-doctor.sh [--profile <name>]
# Without --profile the selected profile is the configured default
# (default_profile in config.toml). Every other profile is listed, never guessed.
# Requires Bash 3.2+ and jq on Linux or macOS.
#
# Verdicts and exit codes. Read the verdict, not the code: the codes are not tg codes.
#   ready                       0  the Daemon of the profile runs and the account is logged in
#   daemon_stopped              1  no Daemon answers for the profile (start it)
#   daemon_connecting           2  the Daemon runs but is not connected yet (wait, check again)
#   login_pending               2  a login is in progress (the human finishes it)
#   login_missing               2  the Daemon runs, no account is logged in or the login was lost
#   daemon_running_login_unknown 2 the Daemon answered but the login state could not be read
#   status_unreadable           2  configuration or Daemon state could not be read
#   no_tg                       2  tg is not in PATH
#   bad_arguments               2  wrong doctor arguments

set -uo pipefail

PROFILE=''

usage() { sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'; }
verdict() { printf '\nverdict: %s profile=%s\n' "$1" "$2"; }

bad_arguments() {
    printf '%s\n' "$1" >&2
    verdict bad_arguments -
    exit 2
}

while [ $# -gt 0 ]; do
    case "$1" in
        --profile)
            [[ -n "${2:-}" && "$2" != -* ]] || bad_arguments '--profile needs a value'
            PROFILE=$2
            shift 2
            ;;
        -h|--help) usage; exit 0 ;;
        *) bad_arguments "unknown option: $1" ;;
    esac
done

PROFILE_RE='^[a-z0-9][a-z0-9_-]{0,31}$'
if [ -n "$PROFILE" ] && [[ ! "$PROFILE" =~ $PROFILE_RE ]]; then
    bad_arguments 'invalid profile name: use 1-32 chars of a-z, 0-9, _ and -'
fi

section() { printf '\n== %s ==\n' "$1"; }
note() { printf '   %s\n' "$*"; }

# Print a scalar from a successful envelope. Missing or mistyped fields fail.
json_get() {
    printf '%s' "$1" | jq -er --arg path "$2" --arg want "${3:-}" '
        select(.ok == true)
        | getpath($path | split("."))
        | select(. != null and ($want == "" or type == $want))
        | tostring
    ' 2>/dev/null
}

unreadable() {
    note "$1"
    verdict status_unreadable "${PROFILE:--}"
    exit 2
}

section "CLI"
if ! command -v tg >/dev/null 2>&1; then
    note 'tg not found in PATH'
    note 'build and install the binary from the tg-cli repository: just install (it also stops and starts the default profile Daemon)'
    verdict no_tg
    exit 2
fi
command -v jq >/dev/null 2>&1 || unreadable 'jq is required to read the tg configuration'
note "binary:   $(command -v tg)"
version_json=$(tg --format json version 2>/dev/null)
note "version:  $(json_get "$version_json" data.version string || echo unknown), revision $(json_get "$version_json" data.revision string | cut -c1-12)"
config_json=$(tg --format json config path 2>/dev/null)
note "config:   $(json_get "$config_json" data.path string || echo unknown)"

# probe <profile>: sets P_RC, P_JSON and P_STATE (running, stopped, unreadable).
# The state comes from the exit code alone: 0 the Daemon answered, 3 nobody
# answers on the socket of this profile. Any other code is "unreadable".
probe() {
    P_JSON=$(tg --format json --profile "$1" daemon status)
    P_RC=$?
    case "$P_RC" in
        0) P_STATE=running ;;
        3) P_STATE=stopped ;;
        *) P_STATE=unreadable ;;
    esac
}

config_show=$(tg --format json config show) || unreadable 'tg config show failed'
default_profile=$(json_get "$config_show" data.default_profile string)
if [[ ! "$default_profile" =~ $PROFILE_RE ]]; then
    unreadable 'tg config show did not return a valid default profile'
fi
home="${TG_CLI_HOME:-$(json_get "$config_show" data.home string)}"
session_file=$(json_get "$config_show" data.files.session string)
if [ -z "$home" ] || [ -z "$session_file" ]; then
    unreadable 'tg config show did not return the profile directory or session file name'
fi
SELECTED="${PROFILE:-$default_profile}"

# The selected probe can migrate profiles on macOS. Scan after it completes.
probe "$SELECTED"
status_json=$P_JSON
status_rc=$P_RC
state=$P_STATE

section "Profiles"
note "data directory: $home"
note "default profile: $default_profile (selected: $SELECTED${PROFILE:+, by --profile})"
found=("$SELECTED")
for dir in "$home"/*/; do
    [ -d "$dir" ] || continue
    name=$(basename "$dir")
    case "$name" in
        db|models|"$SELECTED") continue ;;
    esac
    [[ "$name" =~ $PROFILE_RE ]] || continue
    if [ -e "$dir/daemon.sock" ] || [ -e "$dir/$session_file" ]; then
        found+=("$name")
    fi
done
for name in "${found[@]}"; do
    if [ "$name" = "$SELECTED" ]; then
        mark='*'
        P_JSON=$status_json
        P_RC=$status_rc
        P_STATE=$state
    else
        mark=' '
        probe "$name"
    fi
    case "$P_STATE" in
        running)
            line="Daemon running, pid $(json_get "$P_JSON" data.pid number || echo '?'), connection $(json_get "$P_JSON" data.connection string || echo '?')"
            user=$(json_get "$P_JSON" data.user.username string 2>/dev/null)
            [ -n "$user" ] && line="$line, @$user"
            ;;
        stopped) line='no Daemon' ;;
        *) line="status unreadable (exit code $P_RC)" ;;
    esac
    note "$mark $name: $line"
done
note '(* marks the selected profile; give --profile to check another one)'
if [ "${#found[@]}" -gt 1 ] && [ -z "$PROFILE" ]; then
    note 'several profiles are listed. If the task does not identify one, ask the user which to use.'
fi

section "Daemon of profile $SELECTED"
case "$state" in
    running)
        note "running:    pid $(json_get "$status_json" data.pid), profile $(json_get "$status_json" data.profile), connection $(json_get "$status_json" data.connection)"
        note "transport:  $(json_get "$status_json" data.transport) (active $(json_get "$status_json" data.active_transport)), dc $(json_get "$status_json" data.dc)"
        note "active requests: $(json_get "$status_json" data.active_requests)"
        note "access filter: enabled=$(json_get "$status_json" data.access.enabled boolean), write list size $(json_get "$status_json" data.access.write number)"
        ;;
    stopped) note 'not running (exit code 3: nothing answers on the socket of this profile)' ;;
    *)
        note "cannot read the Daemon status (exit code $status_rc); this does not mean the Daemon is stopped"
        error_text=$(printf '%s' "$status_json" | jq -er '.error.message | strings' 2>/dev/null)
        [ -n "$error_text" ] && note "tg says: $error_text"
        ;;
esac

section "Login"
result=unreadable
if [ "$state" = running ]; then
    connection=$(json_get "$status_json" data.connection string)
    auth_lost=$(json_get "$status_json" data.auth_lost string 2>/dev/null)
    login_state=$(json_get "$status_json" data.login_state string 2>/dev/null)
    connected=$(json_get "$status_json" data.connected boolean)
    authorized=$(json_get "$status_json" data.authorized boolean)
    if [ -n "$login_state" ] && [ "$login_state" != authorized ]; then
        note "a login is in progress (login_state: $login_state)"
        result=pending
    elif [ -n "$auth_lost" ]; then
        note "the login was lost (auth_lost: $auth_lost); the Daemon keeps running"
        result=no-login
    elif [ "$connected" = false ]; then
        note "the Daemon is not connected yet (connection: ${connection:-unknown}): the login state is unknown"
        result=connecting
    elif [ "$connected" = true ] && [ "$authorized" = true ]; then
        note "logged in as @$(json_get "$status_json" data.user.username) (id $(json_get "$status_json" data.user.id))"
        result=ready
    elif [ "$connected" = true ] && [ "$authorized" = false ]; then
        note 'the Daemon runs but no account is logged in'
        result=no-login
    else
        result=login-unknown
    fi
elif [ "$state" = stopped ]; then
    note 'unknown: the login state is known only while the Daemon runs'
    result=stopped
else
    note 'unknown'
fi

section "Result"
case "$result" in
    ready)
        note "ready: run commands with --profile $SELECTED"
        verdict ready "$SELECTED"
        exit 0
        ;;
    connecting)
        note 'wait a few seconds and run this check again; do not start a second Daemon'
        verdict daemon_connecting "$SELECTED"
        exit 2
        ;;
    login-unknown)
        note "the Daemon runs; check the login: tg --profile $SELECTED auth status"
        verdict daemon_running_login_unknown "$SELECTED"
        exit 2
        ;;
    stopped)
        note "start the Daemon: tg --profile $SELECTED daemon start"
        note 'first setup uses the desktop preset by default (or TG_API_ID and TG_API_HASH); then the human logs in:'
        note "  ! tg --profile $SELECTED auth login   (in Claude Code)"
        verdict daemon_stopped "$SELECTED"
        exit 1
        ;;
    pending)
        note "the human finishes the pending login (code, password or QR scan) in the terminal where it runs, or with tg --profile $SELECTED auth code or auth password if it was started with --no-input; do not start another login"
        verdict login_pending "$SELECTED"
        exit 2
        ;;
    no-login)
        note "the human logs in again in the same Daemon: ! tg --profile $SELECTED auth login   (in Claude Code)"
        verdict login_missing "$SELECTED"
        exit 2
        ;;
    *)
        note 'fix the problem above, then run this check again; do not start a Daemon on an unreadable status'
        verdict status_unreadable "$SELECTED"
        exit 2
        ;;
esac
