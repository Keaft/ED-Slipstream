#!/usr/bin/env bash
# Start ED Slipstream. Any options are passed through, e.g. ./run.sh --journal-dir "/path"
cd "$(dirname "$0")" || exit 1

# The over-the-game overlay needs Python's tkinter. NixOS's Python doesn't include it, so there we
# start inside a nix-shell that has it (see shell.nix). Everywhere else this just runs python3.
if ! python3 -c "import tkinter" 2>/dev/null && [ -z "$EDLB_IN_NIX" ] && [ -f shell.nix ] && command -v nix-shell >/dev/null 2>&1; then
    echo "tkinter not found: starting through nix-shell so the in-game overlay can open (first time may download)."
    export EDLB_IN_NIX=1
    args=""
    [ $# -gt 0 ] && args=$(printf ' %q' "$@")
    exec nix-shell shell.nix --run "python3 -m edslipstream$args"
fi
exec python3 -m edslipstream "$@"
