#!/usr/bin/env bash
# Fedora: unpack Xvfb into the bridge's state dir without root or dnf install.
set -euo pipefail
dest="${XDG_STATE_HOME:-$HOME/.local/state}/vcds-bridge/xvfb"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
(cd "$tmp" && dnf download -q --repo=fedora --repo=updates xorg-x11-server-Xvfb)
mkdir -p "$dest"
(cd "$dest" && rpm2cpio "$tmp"/xorg-x11-server-Xvfb-*.rpm | cpio -idm --quiet)
"$dest/usr/bin/Xvfb" -help >/dev/null 2>&1 && echo "Xvfb ready: $dest/usr/bin/Xvfb"
