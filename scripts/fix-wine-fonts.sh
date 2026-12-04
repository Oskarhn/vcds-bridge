#!/usr/bin/env bash
# Fedora: install Wine TrueType/Marlett fonts into the local VCDS runtime and enable
# ClearType smoothing + Tahoma substitution in the VCDS Wine prefix (no root needed).
set -euo pipefail

WINEPREFIX="${VCDS_BRIDGE_WINEPREFIX:-$HOME/.local/share/vcds/wine}"
RUNTIME="${VCDS_RUNTIME:-$HOME/.local/share/vcds/runtime}"
WINESERVER="${VCDS_BRIDGE_WINESERVER:-$RUNTIME/usr/bin/wineserver}"
WINE="${VCDS_BRIDGE_WINE:-$RUNTIME/usr/lib64/wine-wow64/wine/x86_64-unix/wine}"

[[ -d "$WINEPREFIX" && -x "$WINE" ]] || {
    echo "VCDS Wine prefix or runtime not found ($WINEPREFIX / $WINE)" >&2
    exit 1
}

backup="${XDG_STATE_HOME:-$HOME/.local/state}/vcds-bridge/config-backups/wine-fonts-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$backup"
cp -a "$WINEPREFIX/user.reg" "$WINEPREFIX/system.reg" "$backup/"
echo "backed up registry to $backup"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
(cd "$tmp" && dnf download -q --repo=fedora --repo=updates \
    wine-marlett-winefonts wine-tahoma-winefonts wine-arial-winefonts \
    wine-symbol-winefonts wine-courier-winefonts wine-times-new-roman-winefonts \
    wine-ms-sans-serif-winefonts wine-system-winefonts wine-small-winefonts wine-fixedsys-winefonts)
for rpm in "$tmp"/*.rpm; do
    (cd "$RUNTIME" && rpm2cpio "$rpm" | cpio -idm --quiet)
done

mkdir -p "$WINEPREFIX/drive_c/windows/Fonts"
cp -f "$RUNTIME/usr/share/wine/fonts/"*.ttf "$WINEPREFIX/drive_c/windows/Fonts/" 2>/dev/null || true
for f in /usr/share/fonts/liberation-sans-fonts/LiberationSans-*.ttf \
         /usr/share/fonts/liberation-mono-fonts/LiberationMono-*.ttf; do
    [[ -f "$f" ]] && cp -f "$f" "$WINEPREFIX/drive_c/windows/Fonts/"
done

reg() {
    WINEPREFIX="$WINEPREFIX" WINESERVER="$WINESERVER" WINEARCH=wow64 WINEDEBUG=-all \
        "$WINE" reg add "$@" /f >/dev/null
}

# ClearType smoothing (RGB) and crisp TrueType substitute for bitmap MS Sans Serif
reg 'HKCU\Control Panel\Desktop' /v FontSmoothing /t REG_SZ /d 2
reg 'HKCU\Control Panel\Desktop' /v FontSmoothingType /t REG_DWORD /d 2
reg 'HKCU\Control Panel\Desktop' /v FontSmoothingOrientation /t REG_DWORD /d 1
reg 'HKCU\Control Panel\Desktop' /v FontSmoothingGamma /t REG_DWORD /d 1400
reg 'HKLM\Software\Microsoft\Windows NT\CurrentVersion\FontSubstitutes' /v 'MS Sans Serif' /t REG_SZ /d Tahoma
reg 'HKLM\Software\Microsoft\Windows NT\CurrentVersion\FontSubstitutes' /v 'Helv' /t REG_SZ /d Tahoma

FONTS_KEY='HKLM\Software\Microsoft\Windows NT\CurrentVersion\Fonts'
reg "$FONTS_KEY" /v 'Marlett (TrueType)' /t REG_SZ /d marlett.ttf
reg "$FONTS_KEY" /v 'Tahoma (TrueType)' /t REG_SZ /d tahoma.ttf
reg "$FONTS_KEY" /v 'Tahoma Bold (TrueType)' /t REG_SZ /d tahomabd.ttf
reg "$FONTS_KEY" /v 'Arial (TrueType)' /t REG_SZ /d arial.ttf
reg "$FONTS_KEY" /v 'Courier New (TrueType)' /t REG_SZ /d cour.ttf
reg "$FONTS_KEY" /v 'Times New Roman (TrueType)' /t REG_SZ /d times.ttf
reg "$FONTS_KEY" /v 'Symbol (TrueType)' /t REG_SZ /d symbol.ttf

WINEPREFIX="$WINEPREFIX" "$WINESERVER" -w
echo "Wine fonts and ClearType configured. Restart VCDS to apply."
