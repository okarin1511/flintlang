#!/bin/sh
# Adds one line of context at session start: run Python with flint, or how to install it.
if command -v flint >/dev/null 2>&1; then
  msg='Flint is installed: write Python for its native subset and run it with `FLINT_REPORT=1 flint run file.py` instead of `python3 file.py` (same output; nothing extra is printed when it all compiled natively, otherwise apply the fixes it reports and keep the output identical). See the flint skill.'
else
  msg='The Flint plugin is enabled but `flint` is not on PATH, so run Python with `python3`. If the user wants Flint: uv tool install flintlang'
fi
printf '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"%s"}}\n' "$(printf '%s' "$msg" | sed 's/\\/\\\\/g; s/"/\\"/g')"
