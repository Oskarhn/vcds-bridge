# hands

`vcdshelper.c` is the part of the bridge that lives inside the Windows world. It is a small Win32 program that runs next to VCDS, in the same Wine prefix, wineserver and display, and does what a hand and an eye would do:

- lists every window and control: class, ID, text, state, position;
- presses buttons, sets text, picks tabs and list items, ticks list-view rows;
- reads list views and combo boxes page by page, and captures one window to PNG;
- tells the bridge when VCDS is busy talking to the car, so a slow car is never mistaken for a broken bridge.

It speaks one JSON object per line on stdin and stdout. It never injects code into VCDS and never touches its files, only documented Win32 messages, MSAA and UI Automation. It binds only to a `VCDS.EXE` process.

## Building it

```bash
toolbox/fetch-toolchain.sh   # MinGW-w64 from Fedora's RPMs, unpacked into .toolchain/ (no root)
hands/build.sh               # writes bridge/vcds_bridge/bin/vcdshelper.exe
```

`build.sh` uses `x86_64-w64-mingw32-gcc` from `PATH` if there is one, and builds with `-Wall -Wextra`. VCDS 26.9.0 is 64-bit, and so is the helper: it reads list-view rows by writing an `LVITEMW` into VCDS's memory, and the pointer sizes must match.
