#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")"
case "${1:-}" in
  --check|--live|--inbox) ;;
  *) echo 'Usage: sh start.sh --check|--live|--inbox you@gmail.com [~/Downloads/client_secret.json]' >&2; exit 2;;
esac
if [ "$(uname -s)" != Darwin ]; then
  echo "The live launcher uses macOS Keychain." >&2
  exit 1
fi
if [ "$1" = --live ]; then codex --version; fi
if command -v uv >/dev/null 2>&1; then
  if [ ! -x .venv/bin/python ]; then uv venv --python 3.12 .venv; fi
  uv pip install --python .venv/bin/python -r requirements.txt
else
  python3 -c 'import sys; assert sys.version_info >= (3,10), "Use Python 3.10+ or uv"'
  if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi
  .venv/bin/python -m pip install -q -r requirements.txt
fi
.venv/bin/python -m unittest discover -s tests -q
exec .venv/bin/python -m gtm.launch "$@"
