#!/bin/sh
# Launch our REVA × Karyo reverse-stack build of Pentest Harness.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
STACK="$ROOT/integrations/reverse-stack"

export REVERSE_STACK_ROOT="$STACK"
export REVERSE_INPUT_ROOT="${REVERSE_INPUT_ROOT:-$PWD}"
export DSH_HOME="${DSH_HOME:-$ROOT/.dsh-home}"

if [ -z "${KARYO_HOME:-}" ]; then
  if [ -d "$ROOT/../gate/karyo" ]; then
    export KARYO_HOME="$ROOT/../gate/karyo"
  elif [ -d "$STACK/engines/karyo" ]; then
    export KARYO_HOME="$STACK/engines/karyo"
  fi
fi

if [ -z "${REVERSE_PYTHON:-}" ]; then
  # The local Karyo build can be tied to one CPython ABI; prefer python3.12
  # when available because the sibling Karyo build targets cpython-312.
  if command -v python3.12 >/dev/null 2>&1; then
    REVERSE_PYTHON=python3.12
  else
    REVERSE_PYTHON=python3
  fi
  export REVERSE_PYTHON
fi

if [ ! -d "$ROOT/node_modules" ]; then
  echo "pentest-harness dependencies are missing. Run:" >&2
  echo "  \"$STACK/bootstrap.sh\"" >&2
  exit 1
fi

cd "$ROOT"
if command -v corepack >/dev/null 2>&1; then
  exec corepack pnpm dsh web --patch "$STACK/default.patch.yml" "$@"
fi
exec pnpm dsh web --patch "$STACK/default.patch.yml" "$@"
