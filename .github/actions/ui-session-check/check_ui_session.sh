#!/usr/bin/env bash
#
# check_ui_session.sh: fails unless the runner user owns the console and the screen of its console
# session is not locked. XCUIApplication activates the app only in the session that is on the
# console, with the screen not locked.
#
# `IOConsoleUsers` of `ioreg -n Root -d1 -a` lists each GUI session of the Mac: other users of
# fast user switching, and a Screen Sharing or Remote Desktop session. Only the entry with
# `kCGSSessionUserNameKey` equal to the runner user and `kCGSSessionOnConsoleKey` true counts. Its
# `CGSSessionScreenIsLocked` is true when the screen is locked; `ioreg` leaves the key out when it
# is not. The same check is `check_ui_session` of `Scripts/xcodebuild-app.sh` in TestudoApp.
#
# Tests: python3 -I tests/ui-session-check/test_check_ui_session.py
#
# Written for the bash 3.2 of macOS.

set -uo pipefail

# Prints the state of the screen lock of the console session of the user $1, from the output of
# `ioreg -n Root -d1 -a` on stdin: `locked <session>`, `unlocked <session>`, or `none` when no
# entry is on the console and belongs to $1. <session> is the `kCGSSessionIDKey` of the entry.
console_session_lock_state() {
    local user="$1" plist count index name on_console locked session
    plist="$(cat)"
    if ! count="$(plutil -extract IOConsoleUsers raw -o - - <<< "$plist" 2>/dev/null)"; then
        echo none
        return
    fi
    for ((index = 0; index < count; index++)); do
        name="$(plutil -extract "IOConsoleUsers.$index.kCGSSessionUserNameKey" raw -o - - <<< "$plist" 2>/dev/null || true)"
        on_console="$(plutil -extract "IOConsoleUsers.$index.kCGSSessionOnConsoleKey" raw -o - - <<< "$plist" 2>/dev/null || true)"
        if [ "$name" != "$user" ] || [ "$on_console" != true ]; then
            continue
        fi
        session="$(plutil -extract "IOConsoleUsers.$index.kCGSSessionIDKey" raw -o - - <<< "$plist" 2>/dev/null || echo unknown)"
        locked="$(plutil -extract "IOConsoleUsers.$index.CGSSessionScreenIsLocked" raw -o - - <<< "$plist" 2>/dev/null || echo false)"
        if [ "$locked" = true ]; then
            echo "locked $session"
        else
            echo "unlocked $session"
        fi
        return
    done
    echo none
}

user="$(whoami)"
console_user="$(stat -f %Su /dev/console)"
echo "Runner user: ${user}. Console user: ${console_user}."
if [ "$console_user" != "$user" ]; then
    echo "error: the console belongs to ${console_user}, not to ${user}. Switch the console of the runner to ${user}." >&2
    exit 1
fi
state="$(ioreg -n Root -d1 -a | console_session_lock_state "$user")"
case "$state" in
    locked\ *)
        pmset -g || true
        echo "error: the screen of the console session ${state#locked } of ${user} is locked, so the UI tests cannot activate the app. Turn off the screen lock and the display sleep of ${user}." >&2
        exit 1
        ;;
    none)
        echo "warning: IOConsoleUsers has no session of ${user} on the console, so this check cannot read the screen lock of ${user}." >&2
        ;;
    *)
        echo "Console session ${state#unlocked } of ${user}: the screen is not locked."
        ;;
esac
