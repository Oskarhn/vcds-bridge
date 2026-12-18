#!/usr/bin/env bash
# Build vcdshelper.exe with a MinGW-w64 cross compiler.
# Uses x86_64-w64-mingw32-gcc from PATH if present, otherwise the project-local
# toolchain extracted by toolbox/fetch-toolchain.sh (no root needed).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/.." && pwd)"
out="${1:-$root/bridge/vcds_bridge/bin/vcdshelper.exe}"
mkdir -p "$(dirname "$out")"

if command -v x86_64-w64-mingw32-gcc >/dev/null 2>&1; then
    cc=(x86_64-w64-mingw32-gcc)
else
    tc="$root/.toolchain/root/usr"
    [[ -x "$tc/bin/x86_64-w64-mingw32-gcc" ]] || {
        echo "no MinGW compiler; run toolbox/fetch-toolchain.sh first" >&2; exit 1; }
    export PATH="$tc/bin:$PATH"
    cc=("$tc/bin/x86_64-w64-mingw32-gcc" "-B$tc/libexec/gcc/x86_64-w64-mingw32/16/"
        "--sysroot=$tc/x86_64-w64-mingw32/sys-root")
fi

tmp="${out}.tmp.$$"
trap 'rm -f "$tmp"' EXIT
"${cc[@]}" -O2 -Wall -Wextra -Wno-unused-parameter -Wno-cast-function-type \
    -D_WIN32_WINNT=0x0A00 -mconsole -o "$tmp" "$here/vcdshelper.c" \
    -static -lcomctl32 -loleacc -lole32 -loleaut32 -luuid -luser32 -lgdi32
mv -f "$tmp" "$out"
# The checksum ships next to the exe; proving-ground checks the two belong together.
(cd "$(dirname "$out")" && sha256sum "$(basename "$out")" > "$(basename "$out").sha256")
echo "built $out"
