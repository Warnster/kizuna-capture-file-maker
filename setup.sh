#!/usr/bin/env bash
# setup.sh: fetches melonDS and Pico Loader at fixed versions, adds our changes, and builds everything into build/.
# Run it again after an update of this repository. What it needs is in README.md. It asks for no password and installs nothing.
#   ./setup.sh             everything
#   ./setup.sh emulator    the emulator only
#   ./setup.sh loader      the loader and its starter only
# LOADER_BUILD=docker or LOADER_BUILD=native chooses how the loader is built (default: BlocksDS if it is installed, else Docker).
set -euo pipefail
cd "$(dirname "$0")"
MELONDS_URL=https://github.com/melonDS-emu/melonDS.git
MELONDS_COMMIT=1e654443e4c0a54b40709c0208aa0eeba41e6142
LOADER_URL=https://github.com/LNH-team/pico-loader.git
LOADER_COMMIT=ad2055669b1d5e115d9261c83dc7be3e09a5f2b6
BLOCKSDS_IMAGE=skylyrac/blocksds:slim-v1.20.0
JOBS=${JOBS:-$(getconf _NPROCESSORS_ONLN)}
what=${1:-all}
mkdir -p build third_party

need() { command -v "$1" >/dev/null || { echo "setup.sh: $1 is missing. See \"What you need\" in README.md." >&2; exit 1; }; }

# source NAME URL COMMIT PATCH: third_party/NAME at COMMIT with PATCH applied; fetched again only when one of them changed
fetch() {
  local dir=third_party/$1 stamp
  stamp="$3 $(cksum < "$4")"
  [ -f "$dir/.kizuna" ] && [ "$(cat "$dir/.kizuna")" = "$stamp" ] && return
  echo "== fetching $1"
  rm -rf "$dir"; git -c init.defaultBranch=main init -q "$dir"
  git -C "$dir" fetch -q --depth 1 "$2" "$3"
  git -C "$dir" -c advice.detachedHead=false checkout -q FETCH_HEAD
  git -C "$dir" submodule update -q --init --depth 1
  git -C "$dir" apply --whitespace=nowarn "$PWD/$4"
  echo "$stamp" > "$dir/.kizuna"
}

emulator() {
  need git; need cmake
  fetch melonDS $MELONDS_URL $MELONDS_COMMIT emulator/melonds.patch
  echo "== building the emulator (a few minutes the first time)"
  cmake -S emulator -B build/emulator -DMELONDS="$PWD/third_party/melonDS" -Wno-dev > build/emulator.log 2>&1 &&
    cmake --build build/emulator --target kzrun kzview -j "$JOBS" >> build/emulator.log 2>&1 ||
    { tail -30 build/emulator.log >&2; echo "setup.sh: the emulator did not build, see build/emulator.log" >&2; exit 1; }
  cp build/emulator/kzrun build/emulator/kzview build/
}

loader() {
  need git; need arm-none-eabi-gcc; need python3
  local how=${LOADER_BUILD:-} make='make checklibtwl loader9 loader7 KZ_REDRAW=1'
  if [ -z "$how" ]; then
    if [ -n "${BLOCKSDS:-}" ] || [ -d /opt/wonderful/thirdparty/blocksds/core ]; then how=native
    elif command -v docker >/dev/null && docker info >/dev/null 2>&1; then how=docker
    else return 2; fi
  fi
  fetch pico-loader $LOADER_URL $LOADER_COMMIT loader/loader.patch
  echo "== building the loader ($how)"
  if [ "$how" = native ]; then
    export BLOCKSDS=${BLOCKSDS:-/opt/wonderful/thirdparty/blocksds/core}
    (cd third_party/pico-loader && $make -j "$JOBS") > build/loader.log 2>&1
  else
    # the source goes in and the result comes out through a pipe, so Docker needs no access to this folder
    COPYFILE_DISABLE=1 tar -C third_party/pico-loader --exclude ./.git --exclude ./build -cf - . |
      docker run --rm -i $BLOCKSDS_IMAGE sh -c "mkdir /w && cd /w && tar xmf - 2>/dev/null && $make -j4 >&2 && tar cf - picoLoader9_DSPICO.bin picoLoader7.bin" 2> build/loader.log |
      tar -C third_party/pico-loader -xf -
  fi || { tail -30 build/loader.log >&2; echo "setup.sh: the loader did not build, see build/loader.log" >&2; exit 1; }
  mkdir -p build/pico
  cp third_party/pico-loader/picoLoader9_DSPICO.bin build/pico/picoLoader9.bin
  cp third_party/pico-loader/picoLoader7.bin build/pico/
  python3 loader/lists.py third_party/pico-loader/data build/pico
  python3 starter/mkboot.py build/pico /games/game.nds build/start.nds
}

need python3; need arm-none-eabi-gcc
case $what in
  emulator) emulator;;
  loader) loader || { echo "setup.sh: neither BlocksDS nor Docker was found" >&2; exit 1; };;
  all) emulator
    if loader; then echo "Ready: ./make.py GAME.nds SAVE.sav"
    else echo "The emulator is ready, but neither BlocksDS nor a running Docker was found, so the loader was not built."
         echo "You can make files for Diamond, Pearl and Platinum. The other games and --check need the loader: see README.md."; fi;;
  *) echo "usage: ./setup.sh [all|emulator|loader]" >&2; exit 2;;
esac
