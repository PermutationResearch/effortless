#!/bin/sh
# Prepare an Effortless checkout: initialize engines, install harness deps,
# and build Karyo when its native Python extension is missing.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
STACK="$ROOT/integrations/reverse-stack"
KARYO="${KARYO_HOME:-$STACK/engines/karyo}"
REVA="${REVA_HOME:-$STACK/engines/reva}"

if [ -d "$ROOT/.git" ]; then
  git -C "$ROOT" submodule update --init --recursive
fi

if [ ! -d "$ROOT/node_modules" ]; then
  echo "Installing Effortless workspace dependencies..."
  (
    cd "$ROOT"
    if command -v corepack >/dev/null 2>&1; then
      corepack pnpm install --frozen-lockfile --ignore-scripts
    else
      pnpm install --frozen-lockfile --ignore-scripts
    fi
  )
fi

if [ -d "$KARYO/python/karyo" ] && ! ls "$KARYO"/build/python/_karyo_native*.so >/dev/null 2>&1; then
  echo "Building Karyo in $KARYO ..."
  jobs=${KARYO_BUILD_JOBS:-$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2)}
  (
    cd "$KARYO"
    # shellcheck disable=SC2086
    cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo ${KARYO_CMAKE_ARGS:-}
    cmake --build build -j"$jobs"
  )
fi

if [ -d "$REVA" ] && [ ! -d "$REVA/node_modules" ]; then
  echo "Installing REVA dependencies in $REVA ..."
  (cd "$REVA" && npm ci --omit=dev)
fi

echo "Effortless bootstrap complete."
