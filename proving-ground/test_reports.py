"""Results as a person reads them: the chat overview, the HTML report, and showing VCDS on request."""
from pathlib import Path

from vcds_bridge import report
from vcds_bridge.parsers import parse_autoscan, parse_port_test

FIX = Path(__file__).parent / "fixtures"


def _mqb():
    return parse_autoscan((FIX / "autoscan_mqb_synthetic.txt").read_text(encoding="utf-8"))


def test_autoscan_overview_leads_with_the_verdict_and_counts_every_module():
    text = report.autoscan_overview(_mqb())
    first = text.splitlines()[0]
    assert first.startswith("**Auto-Scan:** 9 modules, 2 faults in 1 module, 1 not reachable, 98765 km")
    assert "Not reachable: 5F Information Electr." in text and ".." not in text
    assert "OK: 01 Engine, 08 Auto HVAC" in text and "44 Steering Assist." in text


def test_fault_lines_keep_codes_and_vcds_words_exact():
    text = report.autoscan_overview(_mqb())
    assert ("- `C10E900` Parking Brake Motor Left. Electrical Malfunction. Confirmed, Tested Since Memory Clear. "
            "Seen 3×, last 2026.11.30 08:14:22, at 98701 km, 12.1 V.") in text
    assert "[00101111]" not in text  # status bits stay in the report, not the chat


def test_a_status_already_in_the_symptom_is_not_said_twice():
    f = {"code": "03228", "description": "Parking Brake Motor Left (V282)", "status": ["Intermittent"],
         "symptom": {"code": "008", "description": "Implausible Signal - Intermittent"}}
    assert report.fault_line(f) == "`03228` Parking Brake Motor Left (V282). Implausible Signal - Intermittent."


def test_a_table_is_followed_by_a_blank_line_so_markdown_ends_it():
    lines = report.autoscan_overview(_mqb()).splitlines()
    last_row = max(i for i, x in enumerate(lines) if x.startswith("|"))
    assert lines[last_row + 1] == ""


def test_port_test_without_a_car_says_so_plainly():
    r = parse_port_test((FIX / "port_test_no_car.txt").read_text(encoding="utf-8"))
    text = report.port_test_overview(r)
    assert text.startswith("**Port test:**") and "no power from the OBD port" in text


def test_html_report_holds_everything_and_escapes_what_vcds_wrote():
    r = _mqb()
    r["modules"]["03"]["faults"]["faults"][0]["description"] = "<script>alert(1)</script>"
    page = report.html_report("autoscan", {}, r, {"vcds_version": "26.9.0"})
    assert "<script>alert" not in page and "&lt;script&gt;" in page
    for must in ("Steering Assist", "not reachable", "Parking brake motor current left", "5Q0 907 379 AA",
                 "Module identification", "VCDS 26.9.0", "Freeze frame", "What the words mean"):
        assert must in page


def test_scans_and_fault_reads_come_with_overview_and_report(make_bridge):
    b = make_bridge()
    scan = b.handle("autoscan", {})
    assert scan["overview"].startswith("**Auto-Scan:** 5 modules, 1 fault in 1 module")
    assert Path(scan["report_file"]).read_text(encoding="utf-8").startswith("<!doctype html>")
    faults = b.handle("module", {"action": "faults", "address": "01"})
    assert faults["overview"].startswith("**01 Engine:** no fault codes stored.") and faults["report_file"]
    assert faults["since_last"]["new"] == {} and "no change" in faults["overview"]  # compared with the scan
    assert "overview" not in b.handle("inspect", {})
    assert "overview" not in b.handle("clear_codes", {"address": "53"})  # an error gets no overview


def test_a_full_disk_costs_the_report_not_the_read(make_bridge, monkeypatch):
    b = make_bridge()
    real = Path.write_text

    def full(self, *a, **k):
        if self.name.startswith("report-"):
            raise OSError(28, "No space left on device")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "write_text", full)
    r = b.handle("module", {"action": "faults", "address": "53"})
    assert r["ok"] and r["overview"] and "report_file" not in r


def test_show_puts_vcds_on_screen_at_the_faults_and_hide_puts_it_away(make_bridge):
    b = make_bridge()
    b.session.started_by_us, b.session.visible = True, False
    shown = b.handle("show", {"address": "53"})
    assert shown["ok"] and shown["visible"] and shown["screen"]["screen"] == "fault_codes"
    assert b.session.visible and b.session.focus_back is False
    b.session.started_by_us = True  # as a real start sets it; the simulator always "attaches"
    hidden = b.handle("show", {"visible": False})
    assert hidden["ok"] and not hidden["visible"] and hidden["screen"]["screen"] == "main"


def test_a_vcds_the_user_opened_is_not_closed_to_show_it(make_bridge):
    b = make_bridge()
    b.session.started_by_us, b.session.visible = False, False
    r = b.handle("show", {})
    assert r["error"] == "not_actionable" and b.session is not None


def test_show_and_hide_from_the_cli_and_mcp():
    from vcds_bridge.cli import build_parser, to_request
    p = build_parser()
    assert to_request(p.parse_args(["show", "53"])) == ("show", {"visible": True, "address": "53"})
    assert to_request(p.parse_args(["hide"])) == ("show", {"visible": False})
    from vcds_bridge import mcp_server
    assert "vcds_session(action=\"show\", address=<module>)" in mcp_server.INSTRUCTIONS


def test_a_report_that_cannot_be_built_costs_the_overview_not_the_read(make_bridge, monkeypatch):
    b = make_bridge()
    monkeypatch.setattr(report, "overview", lambda *a: 1 / 0)
    r = b.handle("module", {"action": "faults", "address": "53"})
    assert r["ok"] and "overview" not in r and r["faults"]


def test_the_run_folder_page_masks_the_vin_and_the_car_books_page_keeps_it(make_bridge):
    # The user decides (2026-12-08): the car book keeps the VIN, to tell two cars of the same model apart.
    b = make_bridge()
    scan = b.handle("autoscan", {})
    vin = b.vcds.sc.get("vin") or ""
    run_page = next(b.session.run_dir.glob("report-autoscan-*.html")).read_text(encoding="utf-8")
    assert vin and vin not in run_page
    assert vin in Path(scan["report_file"]).read_text(encoding="utf-8")


def test_hide_takes_no_address(make_bridge):
    assert make_bridge().handle("show", {"visible": False, "address": "53"})["error"] == "bad_request"


def _scan_result(**over):
    """An autoscan result shaped exactly as scan.autoscan returns it."""
    r = _mqb()
    reach = [m for m in r["status_list"] if "cannot be reached" in (m["status"] or "").lower()]
    out = {"ok": True, "complete": r["complete"], "unreachable": reach, "status_list": r["status_list"],
           "export_matches_screen": True, "mileage": r.get("mileage"), "end": r.get("end"),
           "modules": {a: {"name": m["name"], "fault_count": m["faults"]["parsed_count"],
                           "faults": m["faults"]["faults"], "reachable": m["reachable"],
                           "identification": m["identification"]} for a, m in r["modules"].items()}}
    return {**out, **over}


def test_an_unreachable_module_from_a_real_scan_result_does_not_break_the_overview():
    # The bridge hands unreachable modules over as status-list entries (dicts); the overview took them for addresses.
    text = report.autoscan_overview(_scan_result())
    assert "Not reachable: 5F Information Electr." in text
    assert "<html" not in report.html_report("autoscan", {}, _scan_result(), {})[:5]


def test_a_module_is_ok_only_when_vcds_said_so():
    r = _scan_result()
    r["status_list"] = [*r["status_list"], {"address": "52", "name": "Door Elect, Pass.", "status": "Malfunction"},
                        {"address": "42", "name": "Door Elect, Driver", "status": ""}]
    text = report.autoscan_overview(r)
    assert "not confirmed OK" in text.splitlines()[0] and "no faults" not in text.splitlines()[0].replace("2 faults", "")
    assert "VCDS says malfunction, fault list not read: 52 Door Elect, Pass." in text
    assert "No status in the scan: 42 Door Elect, Driver." in text
    assert "52" not in text.split("OK: ")[1]


def test_a_fault_list_that_could_not_be_read_is_never_called_empty():
    cut = {"address": "53", "faults": [], "complete": False, "declared_count": 2, "no_faults_reported": False}
    assert "could not be read" in report.faults_overview(cut) and "no fault codes" not in report.faults_overview(cut)
    empty = {"address": "53", "faults": [], "complete": True, "declared_count": None, "no_faults_reported": True}
    assert report.faults_overview(empty).endswith("no fault codes stored.")


def test_a_scan_answer_leaves_out_ids_no_diagnosis_needs_but_the_report_keeps_them(make_bridge):
    # Live 2026-12-08 (19 modules): identification was 4.6k of 12k characters, mostly VCID, Shop # and serials.
    b = make_bridge()
    r = b.handle("autoscan", {})
    ident = r["modules"]["53"]["identification"]
    assert ident["Coding"] and ident["Component"] and ident["Part No"]
    assert not {"VCID", "Shop #", "Serial number"} & set(ident)
    page = Path(r["report_file"]).read_text(encoding="utf-8")
    assert "VCID" in page and "Serial number" in page


def test_a_simulated_car_is_never_filed_in_the_users_real_car_book(monkeypatch, tmp_path):
    from vcds_bridge import cars
    from vcds_bridge.config import Config
    monkeypatch.delenv("VCDS_BRIDGE_LIBRARY", raising=False)
    cfg = Config(backend="sim", runs_dir=str(tmp_path / "runs"))
    assert cars.library_root(cfg) == tmp_path / "runs" / "simulated car book"
