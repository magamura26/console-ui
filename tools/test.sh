#!/usr/bin/env bash
# Run the console_ui test suite. pytest is required — three test files
# (test_app_tick.py, test_widgets_ext_list.py, test_widgets_ext_textview.py)
# use pytest-style bare functions/asserts and are not collected by
# `python -m unittest discover`.
#
#   tools/test.sh                 backend: auto (Rust accelerator if built)
#   tools/test.sh --core py       pure Python only
#   tools/test.sh --core rust     compiled accelerator only
#   tools/test.sh --core both     py, then rust (rust port gate)
# Remaining arguments go to pytest. Uses python on PATH (tools/build-core.sh
# installs the accelerator into it).
set -euo pipefail
cd "$(dirname "$0")/.."
core=auto
if [ "${1:-}" = "--core" ]; then core="$2"; shift 2; fi
py=python
case "$core" in both) modes="py rust" ;; auto|py|rust) modes="$core" ;;
  *) echo "--core must be auto, py, rust or both" >&2; exit 2 ;; esac
rc=0
for m in $modes; do
  echo "== CONUI_CORE=$m"
  CONUI_CORE="$m" "$py" -m pytest tests -q "$@" || rc=$?
done
exit $rc
