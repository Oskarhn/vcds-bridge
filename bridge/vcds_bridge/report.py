"""Results as a person reads them: a short Markdown overview for the chat and a full HTML report on disk.

The overview leads with the verdict and keeps every code, number and VCDS status word exact; it explains
nothing itself (the agent does that). The HTML report holds everything VCDS showed, tidy and printable, so the
user need not open VCDS to see it. Both stay on this PC; the MCP layer masks VINs in the overview as elsewhere.
"""
from __future__ import annotations

import html
import re
import time
from pathlib import Path

from .parsers import redact_vins

_STATUS_BITS = re.compile(r"^\[[01]{8}\]$")


# ------------------------------------------------------------------ faults
def _faults_of(entry) -> list[dict]:
    """Faults from either shape: a flow result ({faults: [...]}) or a parsed Auto-Scan module."""
    f = entry.get("faults") if isinstance(entry, dict) else None
    if isinstance(f, dict):
        f = f.get("faults")
    return f if isinstance(f, list) else []


def _status(f: dict) -> str:
    return ", ".join(s for s in f.get("status") or [] if not _STATUS_BITS.match(s))


def _when(f: dict) -> str:
    ff = f.get("freeze_frame") or {}
    parts = []
    if ff.get("Fault Frequency"):
        parts.append(f"seen {ff['Fault Frequency']}×")
    stamp = " ".join(ff[k] for k in ("Date", "Time") if ff.get(k))
    if stamp:
        parts.append(f"last {stamp}")
    if ff.get("Mileage"):
        parts.append(f"at {ff['Mileage']}")
    volt = next((v for k, v in ff.items() if k.lower().startswith("voltage")), None)
    if volt:
        parts.append(volt)
    return ", ".join(parts)


def fault_line(f: dict) -> str:
    symptom = (f.get("symptom") or {}).get("description") or "; ".join(d for d in f.get("details") or [] if d)
    status = _status(f)
    if status and symptom and status.lower() in symptom.lower():
        status = ""  # KWP puts it in the symptom line: "Implausible Signal - Intermittent"
    text = f"`{f.get('code', '?')}` {f.get('description', '').strip()}"
    for part in (symptom, status, _when(f)):
        if part:
            text += f". {part[0].upper()}{part[1:]}"
    return text + "."


# ---------------------------------------------------------------- overviews
def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' * (n != 1)}"


def _short(name: str) -> str:
    return re.sub(r"\s*\([^)]*\)\s*$", "", name).strip()  # "ABS Brakes (J104)" -> "ABS Brakes"


def _mileage(res: dict) -> str | None:
    m = res.get("mileage")
    return m.split("-")[0].replace("km", " km").strip() if isinstance(m, str) and m else None


def _battery(end: dict | None) -> str | None:
    if not end or end.get("vbatt_start") is None:
        return None
    return f"battery {end['vbatt_start']} V → {end.get('vbatt_end')} V"


def _all_modules(res: dict) -> dict[str, dict]:
    """Every scanned module: the status list names them all; detail sections exist only for some."""
    mods = {e["address"]: {"name": e.get("name", ""), "status": e.get("status", "")}
            for e in res.get("status_list") or [] if e.get("address")}
    for a, m in (res.get("modules") or {}).items():
        mods[a] = {**mods.get(a, {}), **m}
    for u in res.get("unreachable") or []:  # status-list entries ({address, name, status}) or bare addresses
        a = u.get("address") if isinstance(u, dict) else u
        if isinstance(a, str) and a:
            mods.setdefault(a, {"name": u.get("name", "") if isinstance(u, dict) else ""})["reachable"] = False
    return mods


def _reachable(m: dict) -> bool:
    return m.get("reachable") is not False and "cannot be reached" not in str(m.get("status", "")).lower()


# A module is OK only when VCDS said so; every other case is named for what is actually known.
STATE_TEXT = {
    "faults": "faults",
    "partial": "fault list cut short",
    "faults_not_read": "VCDS says malfunction, fault list not read",
    "not_reachable": "not reachable",
    "no_status": "no status in the scan",
    "ok": "OK",
}


def module_state(m: dict) -> str:
    """faults / partial (VCDS listed more than could be read) / faults_not_read (status Malfunction, no list) /
    not_reachable / no_status (the scan gave this module no status, e.g. it ended early) / ok (VCDS said OK)."""
    if not _reachable(m):
        return "not_reachable"
    detail = m.get("faults") if isinstance(m.get("faults"), dict) else m  # parsed module, or parsers.fault_fields
    declared = detail.get("declared_count")
    found = _faults_of(m)
    if found:
        return "partial" if (detail.get("complete") is False or (declared and declared > len(found))) else "faults"
    status = str(m.get("status", "")).strip().lower()
    if status.startswith("malfunction") or (declared or 0) > 0:
        return "faults_not_read"
    return "ok" if status.startswith("ok") else "no_status"


def _fault_count_text(m: dict, state: str) -> str:
    n = len(_faults_of(m))
    if state != "partial":
        return str(n)
    detail = m.get("faults") if isinstance(m.get("faults"), dict) else m
    declared = detail.get("declared_count")
    return f"{n} of {declared} (list cut short)" if declared else f"{n} (list cut short)"


def autoscan_overview(res: dict) -> str:
    mods = _all_modules(res)
    state = {a: module_state(m) for a, m in mods.items()}
    faulty = {a: m for a, m in mods.items() if state[a] in ("faults", "partial")}
    unknown = [a for a in mods if state[a] in ("faults_not_read", "no_status")]
    n_faults = sum(len(_faults_of(m)) for m in faulty.values())
    head = [_plural(len(mods), "module"),
            f"{_plural(n_faults, 'fault')} in {_plural(len(faulty), 'module')}" if n_faults
            else ("no faults found" if unknown else "no faults")]
    if unknown:
        head.append(f"{len(unknown)} not confirmed OK")
    if n_unr := sum(s == "not_reachable" for s in state.values()):
        head.append(f"{n_unr} not reachable")
    head += [x for x in (_mileage(res), _battery(res.get("end"))) if x]
    lines = [f"**Auto-Scan:** {', '.join(head)}."]
    if res.get("complete") is False:
        lines.append("⚠ The scan did not finish; modules after the last one listed are missing.")
    if res.get("export_matches_screen") is False:
        lines.append("⚠ VCDS's saved file differed from its screen; this overview is built from the screen.")

    def name(a: str) -> str:
        return f"{a} {_short(mods[a].get('name', ''))}" if a in mods else a
    if faulty:
        lines += ["", "| Module | Faults |", "| --- | --- |",
                  *(f"| {name(a)} | {_fault_count_text(m, state[a])} |"
                    for a, m in faulty.items()), ""]
    for st in ("faults_not_read", "no_status", "not_reachable", "ok"):
        group = [a for a in mods if state[a] == st]
        if group:
            lines.append(f"{STATE_TEXT[st][0].upper()}{STATE_TEXT[st][1:]}: "
                         f"{', '.join(name(a) for a in group).rstrip('.')}.")
    for a, m in faulty.items():
        lines += ["", f"**{name(a)}**", *(f"- {fault_line(f)}" for f in _faults_of(m))]
    return "\n".join(lines)


def faults_overview(res: dict) -> str:
    title = f"{res.get('address', '?')} {(res.get('module') or {}).get('Component', '')}".strip()
    faults = _faults_of(res)
    if not faults:
        if res.get("no_faults_reported") or (res.get("complete", True) and not res.get("declared_count")):
            return f"**{title}:** no fault codes stored."
        listed = f"VCDS listed {res['declared_count']}, " if res.get("declared_count") else ""
        return f"**{title}:** the fault list could not be read ({listed}none came through). Read it again."
    lines = [f"**{title}:** {_plural(len(faults), 'fault')}."]
    if res.get("complete") is False:  # None: VCDS gave no count, so nothing says more were listed
        lines.append(f"⚠ VCDS listed {res.get('declared_count')} but only {len(faults)} could be read.")
    return "\n".join(lines + [f"- {fault_line(f)}" for f in faults])


def port_test_overview(res: dict) -> str:
    if not res.get("interface_found"):
        return "**Port test:** the adapter was not found."
    fw = f" (FW {res['fw_version']})" if res.get("fw_version") else ""
    lines = [f"**Port test:** {res.get('interface_type') or 'adapter'}{fw} found."]
    if res.get("obd_power"):
        lines.append(f"Car: battery {res.get('vbat_v')} V ({res.get('battery')}), "
                     f"ignition {'on' if res.get('ignition_on') else 'off'}.")
    else:
        lines.append("Car: no power from the OBD port (not plugged in, or the car is off).")
    buses = [f"{k.upper()} {res[k]}" for k in ("can", "k1", "k2") if res.get(k)]
    if buses:
        lines.append(f"Lines: {', '.join(buses)}.")
    return " ".join(lines)


def readiness_overview(res: dict) -> str:
    vals = {k.rstrip(":"): v for k, v in (res.get("values") or {}).items()}
    status = vals.pop("Readiness Status", None)
    failed = [k for k, v in vals.items() if "pass" not in v.lower()]
    head = f"**Readiness {res.get('address', '')}:** " + (
        f"{len(vals) - len(failed)} of {len(vals)} passed" if vals else "no values")
    return "\n".join([head + (f" (status {status})." if status else "."), *(f"- {k}: {vals[k]}" for k in failed)])


def overview(op: str, args: dict, res: dict) -> str | None:
    if op == "autoscan" and res.get("modules") is not None:
        return autoscan_overview(res)
    if op == "port_test":
        return port_test_overview(res)
    if op == "module" and args.get("action") == "faults":
        return faults_overview(res)
    if op == "module" and args.get("function") == "readiness":
        return readiness_overview(res)
    return None


# ------------------------------------------------------------------- HTML
_CSS = """body{font:15px/1.5 system-ui,Segoe UI,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem;color:#1d1d1f}
h1{font-size:1.4rem;margin:0}h2{font-size:1.1rem;margin:1.6rem 0 .4rem;border-bottom:1px solid #ddd}
.meta{color:#555}.verdict{font-size:1.05rem;margin:1rem 0;padding:.6rem .8rem;border-radius:6px;background:#eef6f0}
.bad{background:#fdf0ee}table{border-collapse:collapse;width:100%;margin:.4rem 0}
td,th{overflow-wrap:anywhere;border-bottom:1px solid #eee;padding:.25rem .5rem;text-align:left;vertical-align:top}th{color:#555;font-weight:600}
code{font:13px ui-monospace,Consolas,monospace}.fault{margin:.8rem 0;padding:.5rem .8rem;border-left:3px solid #c0392b}
.ok{color:#2d7a3e}.warn{color:#a35a00}.small{font-size:13px;color:#666}.fault.came{border-left-color:#d68910}
.cap{font-size:12px;color:#666;margin:.5rem 0 0;text-transform:uppercase;letter-spacing:.04em}
details{margin:.4rem 0}summary{cursor:pointer;color:#555;font-size:13px}dl{margin:.4rem 0}dt{font-weight:600;float:left;
clear:left;width:9rem}dd{margin:0 0 .3rem 9.5rem;color:#333}a{color:#1a5fb4}
@media print{body{margin:0}.verdict{border:1px solid #ccc}details{display:none}}"""

# What VCDS's status words mean, for the reader who is not a mechanic. Only the words a report uses are shown.
STATUS_WORDS = {
    "intermittent": "came and went; the fault is stored but was not present when VCDS last checked",
    "sporadic": "came and went (older VCDS wording for intermittent)",
    "static": "present right now, at the last check",
    "malfunction": "the module reports one or more stored faults",
    "not tested": "the module has not yet run the check that would set or clear this fault",
    "mil on": "the engine warning light is lit for this fault",
}


def _e(v) -> str:
    return html.escape(str(v), quote=True)


def _kv_table(d: dict) -> str:
    rows = "".join(f"<tr><th>{_e(k)}</th><td>{_e(v)}</td></tr>" for k, v in d.items())
    return f"<table>{rows}</table>" if rows else ""


def _fault_html(f: dict) -> str:
    sym = f.get("symptom") or {}
    status = _status(f)
    if status and status.lower() in (sym.get("description") or "").lower():
        status = ""  # KWP puts it in the symptom line already
    sub = " · ".join(_e(x) for x in (sym.get("code"), sym.get("description"), status) if x)
    details = "".join(f"<div>{_e(d)}</div>" for d in f.get("details") or [] if d)
    ff = f.get("freeze_frame") or {}
    frame = f"<p class=cap>Freeze frame: the car when the fault was stored</p>{_kv_table(ff)}" if ff else ""
    came = " came" if re.search(r"intermittent|sporadic", f"{sym.get('description')} {status}", re.I) else ""
    return (f"<div class='fault{came}'><div><code>{_e(f.get('code', '?'))}</code> <b>{_e(f.get('description', ''))}</b>"
            f"</div><div class=small>{sub}</div>{details}{frame}</div>")


def _glossary(faults: list[dict]) -> str:
    said = " ".join(f"{(f.get('symptom') or {}).get('description', '')} {_status(f)}" for f in faults).lower()
    rows = "".join(f"<dt>{_e(w.capitalize())}</dt><dd>{_e(m)}</dd>" for w, m in STATUS_WORDS.items() if w in said)
    return f"<h2>What the words mean</h2><dl>{rows}</dl>" if rows else ""


def _file_link(path: str) -> str:
    return f"<a href='{_e(Path(path).as_uri())}'>{_e(Path(path).name)}</a>" if Path(path).is_absolute() else _e(path)


def _module_rows(mods: dict) -> str:
    out = []
    for a, m in mods.items():
        n, st = len(_faults_of(m)), module_state(m)
        state = (f"<b>{_plural(n, 'fault')}</b>" if st == "faults" else
                 f"<b>{_e(_fault_count_text(m, st))}</b>" if st == "partial" else
                 f"<span class={'ok' if st == 'ok' else 'warn'}>{_e(STATE_TEXT[st])}</span>")
        ident = m.get("identification") or {}
        part = ident.get("Part No SW") or ident.get("Part No") or ""
        out.append(f"<tr><td><code>{_e(a)}</code></td><td>{_e(m.get('name', ''))}</td><td>{state}</td>"
                   f"<td><code>{_e(part)}</code></td></tr>")
    return "<table><tr><th>Addr</th><th>Module</th><th>Status</th><th>Part no.</th></tr>" + "".join(out) + "</table>"


def html_report(op: str, args: dict, res: dict, meta: dict) -> str:
    title = {"autoscan": "Auto-Scan", "port_test": "Port test"}.get(op) or f"Module {res.get('address', '')}"
    car = " · ".join(_e(x) for x in (res.get("vin"), res.get("chassis"), _mileage(res)) if x)
    head = (f"<h1>{_e(title)}</h1><div class=meta>{time.strftime('%Y-%m-%d %H:%M')} · "
            f"VCDS {_e(meta.get('vcds_version') or '?')}{' · ' + car if car else ''}</div>")
    first = (overview(op, args, res) or "").splitlines()
    verdict = _e(re.sub(r"^\*\*[^*]*:\*\*\s*", "", first[0]).replace("**", "")) if first else ""
    bad = bool(_faults_of(res)) or any(_faults_of(m) for m in (res.get("modules") or {}).values())
    body = [head, f"<div class='verdict{' bad' if bad else ''}'>{verdict}</div>"]
    if isinstance(res.get("since_last"), dict):  # set by the car book (cars.since_last) before this page is made
        from .cars import since_last_line
        body.append(f"<p class=warn>{_e(since_last_line(res['since_last']))}</p>")
    if op == "autoscan":
        mods = _all_modules(res)
        body += ["<h2>Modules</h2>", _module_rows(mods)]
        for a, m in mods.items():
            if _faults_of(m):
                body += [f"<h2>{_e(a)} {_e(m.get('name', ''))}</h2>", *(_fault_html(f) for f in _faults_of(m))]
                if m.get("identification"):
                    body.append(f"<details><summary>Module identification</summary>{_kv_table(m['identification'])}"
                                "</details>")
        faults = [f for m in mods.values() for f in _faults_of(m)]
    else:
        faults = _faults_of(res)
        body += [_kv_table(res.get("module") or {}), *(_fault_html(f) for f in faults)]
    body.append(_glossary(faults))
    if res.get("raw_file"):
        body.append(f"<p class=small>VCDS's own text: {_file_link(res['raw_file'])}</p>")
    return (f"<!doctype html><html><head><meta charset=utf-8><title>{_e(title)}</title><style>{_CSS}</style>"
            f"</head><body>{''.join(body)}</body></html>")


# What a scan's answer keeps of each module's identification. Live 2026-12-08, 19 modules: identification was
# 4.6k of the answer's 12k characters, most of it VCID, Shop # (the licence's workshop code) and module serial
# numbers, which no diagnosis needs and which identify the user. The report and raw_file keep everything.
# A deny-list, not an allow-list: VCDS in German, French or Polish names the useful fields differently.
NOT_FOR_AGENT = re.compile(r"^(?:VCID|VINID|Shop|Betriebs|Werkstatt|Atelier|Taller|Warsztat|Serial|Serien|Seriov|"
                           r"N(?:o|r|º)\.? (?:de )?s[eé]rie|Numer seryjny)", re.I)


# Fields a successful answer repeats: the overview says it in words, or the report and raw files keep it.
# Kept when something went wrong (no interface found, an export that differs from the screen): then they help.
QUIET_FIELDS = {
    "port_test": ("raw_text", "screenshot", "interpretation", "usb_option_present", "usb_checked", "selected_port",
                  "status", "adapter"),
    "autoscan": ("screenshot", "export_header_lines", "export_scan_lines", "screen_lines", "first_difference_line",
                 "chassis"),
}


def for_agent(op: str, res: dict) -> dict:
    """The answer as the agent gets it, after the report and the car book were made from the full one."""
    quiet = QUIET_FIELDS.get(op, ())
    if quiet and res.get("ok") and res.get("interface_found") is not False and res.get("export_matches_screen") is not False:
        res = {k: v for k, v in res.items() if k not in quiet}
    if op == "module" and isinstance(res.get("lines"), list):  # Advanced ID: VCID, shop and serial lines stay in the file
        res = {**res, "lines": [x for x in res["lines"] if not (isinstance(x, str) and NOT_FOR_AGENT.match(x.strip()))]}
    mods = res.get("modules") if op == "autoscan" else None
    if not isinstance(mods, dict):
        return res
    lean = {a: {**m, "identification": {k: v for k, v in (m.get("identification") or {}).items() if not NOT_FOR_AGENT.match(k)}}
            if isinstance(m, dict) else m for a, m in mods.items()}
    return {**res, "modules": lean}


def attach(op: str, args: dict, res: dict, run_dir: Path | None, meta: dict) -> dict:
    """overview, and report_file for scans and fault reads, for a successful result; {} when there is none."""
    if not res.get("ok", True):
        return {}
    text = overview(op, args, res)
    if text is None:
        return {}
    out = {"overview": text}
    if run_dir is not None and (op == "autoscan" or args.get("action") == "faults"):
        addr = f"-{res['address']}" if res.get("address") else ""
        try:
            path = run_dir / f"report-{op}{addr}-{int(time.time() * 1000)}.html"
            page = html_report(op, args, res, meta)
            if meta.get("redact_vin"):  # the same masking the agent sees; vin show lifts both
                page = redact_vins(page)
            path.write_text(page, encoding="utf-8")
            out["report_file"] = str(path)
        except OSError:
            pass  # the overview still answers; a full disk must not fail the read
    return out
