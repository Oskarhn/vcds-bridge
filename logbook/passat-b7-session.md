# Live session #2: 2012 VW Passat B7 2.0 TDI (CFFB)

**Date:** 6 December 2026
**Setup:** Fedora 45, VCDS 26.9.0 (x64) under Wine 11.22, Ross-Tech HEX-V2 (CB 0.4713.4, FW 0.258), ignition on with a battery charger attached (11.9–12.1 V throughout).

The Audi A6 (4F) from session #1 was a pure TP2.0/KWP2000 car, and we only ran read functions on it. The Passat B7 is a much better stress test: it mixes **UDS/ODX modules** (`01-Engine` EDC17C46, `08-HVAC`, `16-Steering wheel`, `17-Instruments`, `37-Navigation`, `42`/`52` doors) with **TP2.0/CAN modules** (`02-Auto Trans`, `03-ABS`, `09-Cent. Elect.`, `19-CAN Gateway`, `53-Parking Brake`), and we had green light to run real, reversible writes.

Going into the car, all 141 simulator tests were green. Within twenty minutes on real hardware, the Passat found **nine bugs** the simulator never could. Every one of them was fixed and re-tested on the car during the same session.

---

## 1. Auto-Scan and the 4-second Gateway shortcut

A full Auto-Scan found all **19 installed modules** (0 unreachable, 7 stored faults across `09`, `19`, `37`, `42`) in **1m 46s** — VCDS's own timer reported `01:44`, so the bridge added about two seconds of overhead. The saved export matched the on-screen list line for line.

While mapping `Applications`, we also noticed that **Gateway Installation List** returns all 24 gateway entries and their `OK 0000` / `Malfunction 0010` flags in **4.25 seconds**. That is now wired directly into `vcds_autoscan(gateway_only=True)` for quick health checks when you do not need a full two-minute scan.

![Passat B7 Gateway Installation List after clearing module 09](img/54-passat-gateway-list.png)

---

## 2. Live UDS engine data: 687 channels, on-the-fly swaps, and a token trap

Opening `Adv. Meas. Values` on `01-Engine` (CFFB 2.0 TDI) returned **687 UDS channels**.

- Searching for `"particle"` pulled all 17 DPF channels cleanly. Selecting 6 of them gave live readings directly off the ListView in milliseconds (no CSV export needed): differential pressure `2 hPa`, oil ash `0.11 l`, calculated soot `22.29 g`, measured soot `3.14 g`, `432 871 m` since last regeneration.
- Mid-session, we swapped out four DPF channels for `Coolant temperature` (`11 °C`) via `vcds_measure(action="select")` without closing AMV or reconnecting to the ECU.
- A 3-second CSV log captured 11 samples (~3.6 Hz) and parsed cleanly.

![Live UDS DPF Advanced Measuring Values on 01-Engine](img/55-passat-uds-dpf-amv.png)

Two token traps showed up right away on UDS:
1. Calling `channels` without `search=` on a 687-channel ECU would dump ~20 000 tokens in one call. The bridge now caps unfiltered lists at 100 rows and tells the agent to pass `search=`.
2. UDS bitfield channels (`Bits 0-7`) produce 43 duplicate names on this ECU; `amv_channels` previously returned all 43 strings on every search (~900 wasted tokens per call). It now caps the list at 5 and adds `duplicate_count`.

---

## 3. What broke on real UDS + TP2.0 hardware (and how we fixed it)

1. **`open_module()` returned before VCDS finished talking to the ECU.** On `01-Engine`, the `Open Controller` window appeared before `VAG Number`, `Component`, `Soft. Coding`, and `Protocol` were filled in, so `controller_fields` came back `{}`. Fixed by waiting for `controller_fields` to populate; re-verified live on `01`, `09`, `17`, `4F`, and `53`.
2. **UDS diesel Readiness had shifted labels.** On `01-Engine`, the four binary status byte boxes (`1244..1247`) sit above the labels (`1346..1350`), while the values (`1236..1240`) sit on the right. Top-down geometry pairing mismatched them. `_label_values()` now pairs VCDS's UDS Readiness control IDs directly (`id - 110`) and joins the four status bytes. Re-verified live:

![UDS Diesel Readiness on 01-Engine](img/56-passat-uds-diesel-readiness.png)

3. **UDS Adaptation is a different screen from classic Adaptation.** Classic TP2.0 Adaptation uses `Done, Go Back`, numeric channels `0..255`, and `Test` + `Save`. UDS Adaptation (`01-Engine`, `17-Instruments`) uses `Go Back`, named `IDE` channels in a ComboBox, `Stored value` / `New value` groupboxes, and `Do It!`. Both `adaptation_read` and `_run_change("adaptation")` now detect UDS Adaptation and handle both layouts. Re-verified live on `01-Engine` (9 channels listed, `IDE00263` read as `ARZ3DS8`).
4. **Greyed-out UDS buttons hung for 30 seconds.** `Meas. Blocks - 08` is permanently disabled on UDS controllers, so `_press_function()` waited the full 30-second timeout. Once `Fault Codes - 02` is enabled and `controller_fields` is populated, `_press_function()` now fails in milliseconds with `unsupported` and points to `Adv. Meas. Values`.
5. **Unavailable Measuring Block groups hung for 20 seconds.** On `09-Cent. Elect.`, groups `001` and `002` returned `ERROR: Group 001 Not Available`, and VCDS kept `Go!` enabled so the user could type another group. `_go_used()` now treats either a greyed-out `Go!` or populated value boxes as done. Re-verified live on `09` (~2 s) and `53` (groups `001`–`003` with live values).
6. **Long Coding has two enabled `"coding"` Edit fields.** `Recode Module` on Long Coding modules has both `Current coding:` and `New coding:` enabled. `_run_change("coding")` now targets `new coding` first and falls back to `coding` for Short Coding modules.
7. **0-control tooltip balloons hid `find("coding")`.** Opening `Coding - 07` on `53-Parking Brake` pops up a 0-control tooltip titled `"Parking Brake (J540) Coding"` above `Recode Module`. `active()` already ignored it, but `Session.find()` returned the first match (the tooltip). `find()` now prefers screens that actually have controls.
8. **`Long Coding Helper` (`LCode.EXE`) runs as a separate Windows process.** Because `vcdshelper.exe` only enumerated `VCDS.EXE`'s PID, `LCode.EXE` was completely invisible. Adding `is_lcode_pid()` to `hands/vcdshelper.c` unlocked the full 30-byte `LCode.EXE` window on `09-Cent. Elect.` (`Ver.2.1.18 32 - Long Coding - 30 Bytes long`).
9. **`Maps` (`Controller Channel Map`) had title `VCDS Release 26.9.0: Maps`.** Added `:\s+Maps$` and a `"restore adaptations"` control fingerprint to `screens.py` (classed as `write` so `Restore Adaptations` stays gated).

---

## 4. First live writes to a real car

All writes ran with explicit user approval and were verified by reading back from the ECU:

- **Reversible Adaptation (`09-Cent. Elect.`, channel 31 `Comfort Turn Signals (Cycles)`):**
  - Prepared plan (`3 → 4`), confirmed that calling `execute` without approval failed closed with `approval_required`.
  - Executed `3 → 4` by channel name (10 s). The bridge caught and confirmed VCDS's real modal `"Save Value: 4 To Channel: 31 With WSC: 05311 — Are you SURE?"` dialog.
  - Read back channel 31: `stored_value: "4"`.
  - Restored `4 → 3` by numeric channel `"31"` (10 s) and read back `stored_value: "3"`.
- **Clear Codes (`09-Cent. Elect.`):** cleared the single intermittent 2021 DRL bulb fault (`02746`); read `before: 1`, `after: 0`, and confirmed `09-Cent. Elect. -- Status: OK 0000` in the Gateway Installation List.
- **Output Tests (`17-Instruments`):** ran `IDE00282` (caught UDS NRC `7F 2F 31` cleanly) and `IDE00286-Segment test` (ran 2 s, pressed `Stop`, verified `Activated Output: Stopped`, returned to Main Screen).
- **Coding (`53-Parking Brake`):** re-wrote the module's existing `Soft. Coding` (`0022167 → 0022167`, safe no-op) end-to-end via `vcds_change(kind="coding")` in 11 s — ignored the 0-control tooltip balloon, disambiguated `Software Coding` among four enabled Edit fields, confirmed `"Coding accepted"`, reopened module `53`, and verified `verify_controller_fields["Soft. Coding"] == "0022167"`.
- **Security Access (`01-Engine`):** entered EDC17 access key `27971`, confirmed VCDS's modal `"Security access 27971 accepted!"` dialog (titled `"Security access sucessful"`), and added `security_access` as a guided kind in `vcds_change` that leaves the controller open so subsequent Adaptation/Basic Settings calls stay unlocked.

---

## 5. Token efficiency measured

Trimming repetitive wording in `INSTRUCTIONS` and the 12 MCP tool docstrings cut per-turn overhead from **12 565 chars (~3 141 tokens)** down to **8 762 chars (~2 190 tokens)** — a **30.3% reduction (~950 tokens saved on every turn)** with zero features removed. Combined with the 100-channel UDS AMV cap and the 5-item `duplicates` cap, a full Passat diagnostic session uses a fraction of the tokens it did before.
