from pathlib import Path

from vcds_bridge.parsers import parse_autoscan, parse_faults, parse_measure_csv, parse_port_test

FIX = Path(__file__).parent / "fixtures"


def test_port_test_real_dialog_without_car():
    r = parse_port_test((FIX / "port_test_no_car.txt").read_text())
    assert r["interface_found"] and r["interface_type"] == "HEX-V2"
    assert r["obd_power"] is False and r["ignition_on"] is False
    assert r["k1"] == "NO POWER" and r["vbat_v"] == 0.01


def test_autoscan_mqb_epb_in_abs():
    r = parse_autoscan((FIX / "autoscan_mqb_synthetic.txt").read_text())
    assert r["complete"] and r["end"]["vbatt_start"] == 12.5
    assert r["chassis"] == "8V (5Q0)" and r["vin"] == "WAUZZZ8V0JA000000"
    assert len(r["status_list"]) == 9 and "53" not in r["modules"]
    abs_ = r["modules"]["03"]
    assert abs_["faults"]["declared_count"] == 2 and abs_["faults"]["complete"]
    f = abs_["faults"]["faults"][0]
    assert f["code"] == "C10E900" and "Confirmed" in f["status"]
    assert f["freeze_frame"]["Parking brake motor current left"] == "0.0 A"
    assert abs_["identification"]["Component"].startswith("ESC")
    assert r["modules"]["5F"]["reachable"] is False
    assert r["modules"]["01"]["faults"]["no_faults_reported"] is True


def test_kwp_fault_with_inline_status():
    r = parse_faults((FIX / "faults_kwp_synthetic.txt").read_text())
    f = r["faults"][0]
    assert f["code"] == "00532" and f["symptom"]["code"] == "07-10"
    assert "Intermittent" in f["status"] and f["freeze_frame"]["RPM"] == "0 /min"


def test_incomplete_autoscan_is_flagged():
    text = (FIX / "autoscan_mqb_synthetic.txt").read_text().split("End---")[0]
    assert parse_autoscan(text)["complete"] is False


def test_fault_count_mismatch_is_flagged():
    r = parse_faults("3 Faults Found:\n01314 - Engine Control Module\n  49-10 - No Communications - Intermittent\n")
    assert r["complete"] is False and r["declared_count"] == 3


def test_measure_csv_pairs_values_with_their_time():
    r = parse_measure_csv((FIX / "amv_log_synthetic.csv").read_text())
    assert r["ok"] and r["sample_count"] == 4
    assert [c["unit"] for c in r["channels"]] == ["A", "A", "mm"]
    v = r["samples"][2]["values"]["Parking brake motor current left"]
    assert v == {"raw": "4.80", "value": 4.8, "t": 0.5}
    assert r["samples"][2]["marker"] == "1"


def test_measure_csv_without_header_is_incomplete():
    assert parse_measure_csv("just,some\nrandom,text\n")["error"] == "incomplete_data"


def test_port_test_adapter_on_usb_without_car():
    from vcds_bridge.parsers import parse_port_test
    r = parse_port_test((FIX / "port_test_adapter_no_car.txt").read_text())
    assert r["interface_found"] is True and r["obd_power"] is False
    assert r["vbat_v"] == 0.0 and r["ignition_on"] is False
    assert r["k1"] == "NO POWER" and r["can"] == "Testing"


def test_port_test_window_is_a_read_screen():
    from vcds_bridge.screens import classify_window
    assert classify_window("VCDS Release 26.9.0:  Port Test", ["", "OK", "Port Status: OK"]) == ("port_test_result", "read")
