#!/usr/bin/env bash
# Fedora: unpack a MinGW-w64 cross compiler into .toolchain/ (no root, nothing installed system-wide).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)/.toolchain"
mkdir -p "$root/rpms" "$root/root"
cd "$root/rpms"
dnf download -q --repo=fedora --repo=updates --resolve --alldeps mingw64-gcc mingw64-headers mingw64-crt mingw64-binutils mingw64-winpthreads-static
cd "$root/root"
for f in ../rpms/mingw*.rpm; do rpm2cpio "$f" | cpio -idm --quiet 2>/dev/null; done
echo "toolchain ready: $root/root/usr/bin/x86_64-w64-mingw32-gcc"
