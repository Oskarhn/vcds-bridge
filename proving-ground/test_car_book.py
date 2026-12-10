"""The car book: one folder per car in Documents/VCDS Bridge, with reports a person can open. SIMULATED."""
import json
from pathlib import Path

from vcds_bridge import cars
from vcds_bridge.config import Config

SIM_VIN = "WAUZZZ8K0AA000000"  # the simulator's made-up Audi A4


def _book(tmp_path) -> Path:
    return tmp_path / "car-book"


def test_a_car_folder_is_named_by_model_and_year_not_by_vin():
    assert cars.car_name(SIM_VIN, "8K0") == "Audi A4 2010"
    assert cars.car_name("WVWZZZAUZGW000000", "5G0 (5Q0)") == "VW Golf 7 2016"
    assert cars.car_name("TMBZZZ1ZZ9B000000", None) == "Skoda 2009"


def test_a_chassis_that_disagrees_with_the_vin_is_left_out_of_the_name():
    # A VW VIN with an Audi chassis code: say only what the VIN says.
    assert cars.car_name("WVWZZZ8VZGA000000", "8V0") == "VW 8V 2016"


def test_names_are_safe_on_every_file_system():
    assert cars._safe('Audi: A3/S3 "quattro"?') == "Audi A3 S3 quattro"
    assert cars._safe("...") == "Car"


def test_the_same_car_is_found_again_after_the_user_renames_its_folder(tmp_path):
    root = _book(tmp_path)
    first = cars.car_folder(root, {"vin": SIM_VIN, "chassis": "8K0"})
    renamed = first.with_name("Kari's Audi")
    first.rename(renamed)
    assert cars.car_folder(root, {"vin": SIM_VIN, "chassis": "8K0"}) == renamed


def test_two_cars_of_the_same_model_and_year_get_their_own_folders(tmp_path):
    root = _book(tmp_path)
    a = cars.car_folder(root, {"vin": "WAUZZZ8K1AA000000", "chassis": "8K0"})
    b = cars.car_folder(root, {"vin": "WAUZZZ8K2AA000000", "chassis": "8K0"})
    assert a != b
    assert (a.name, b.name) == ("Audi A4 2010 - WAUZZZ8K1AA000000", "Audi A4 2010 - WAUZZZ8K2AA000000")


def test_before_the_vin_is_known_files_go_to_one_clearly_named_folder(tmp_path):
    assert cars.car_folder(_book(tmp_path), {}).name == "Car not identified yet"


def test_an_autoscan_and_a_fault_read_are_filed_in_the_cars_folder(make_bridge, tmp_path):
    b = make_bridge()
    scan = b.handle("autoscan", {})
    assert scan["ok"], scan
    folder = Path(scan["car_folder"])
    assert folder.parent == _book(tmp_path) and folder.name == "Audi A4 2010 - " + SIM_VIN
    assert Path(scan["report_file"]).parent == folder and scan["report_file"].endswith("Auto-Scan.html")
    faults = b.handle("module", {"action": "faults", "address": "01"})
    assert faults["ok"], faults
    assert Path(faults["car_folder"]) == folder

    marker = json.loads((folder / cars.MARKER).read_text(encoding="utf-8"))
    assert [e["title"] for e in marker["entries"]] == ["Auto-Scan", "Fault codes 01"]
    assert any(f.startswith("Technical details/") for f in marker["entries"][0]["files"])
    page = (folder / "index.html").read_text(encoding="utf-8")
    assert "Auto-Scan" in page and "Fault codes 01" in page
    assert SIM_VIN in page  # the book is the user's own record: the VIN in full, even while agents see it masked

    listed = b.handle("cars", {})
    assert listed["ok"] and [c["name"] for c in listed["cars"]] == ["Audi A4 2010 - " + SIM_VIN]
    assert listed["cars"][0]["entries"] == 2


def test_the_report_in_the_book_has_the_vin_while_the_agent_sees_it_masked(make_bridge):
    b = make_bridge()
    scan = b.handle("autoscan", {})
    page = Path(scan["report_file"]).read_text(encoding="utf-8")
    assert SIM_VIN in page
    from vcds_bridge.mcp_server import _apply_redaction
    assert SIM_VIN not in json.dumps(_apply_redaction("autoscan", scan))


def test_a_folder_named_the_old_way_takes_the_vin_unless_the_user_renamed_it(tmp_path):
    root = _book(tmp_path)
    old = cars.car_folder(root, {"vin": SIM_VIN, "chassis": "8K0"})
    data = json.loads((old / cars.MARKER).read_text(encoding="utf-8"))
    legacy = old.rename(root / "Audi A4 2010")  # as 0.1 named it
    (legacy / cars.MARKER).write_text(json.dumps({**data, "name": "Audi A4 2010"}), encoding="utf-8")
    assert cars.car_folder(root, {"vin": SIM_VIN}).name == "Audi A4 2010 - " + SIM_VIN
    mine = (root / ("Audi A4 2010 - " + SIM_VIN)).rename(root / "Kari's car")
    assert cars.car_folder(root, {"vin": SIM_VIN}) == mine


def test_the_vin_in_vcds_module_list_title_identifies_the_car_without_a_scan(make_bridge):
    b = make_bridge()
    assert b.handle("module", {"action": "open", "address": "01"})["ok"]
    assert b.session.vehicle.get("vin") == SIM_VIN
    res = b.handle("module", {"action": "faults", "address": "01"})
    assert Path(res["car_folder"]).name.endswith(SIM_VIN)


def test_a_broken_car_book_never_costs_the_read(make_bridge, tmp_path, monkeypatch):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x")
    monkeypatch.setenv("VCDS_BRIDGE_LIBRARY", str(blocker))
    b = make_bridge()
    scan = b.handle("autoscan", {})
    assert scan["ok"] and "car_folder" not in scan and scan["module_count"] > 0


def test_opening_an_unknown_car_says_which_cars_exist(make_bridge):
    b = make_bridge()
    b.handle("autoscan", {})
    res = b.handle("cars", {"open_folder": True, "name": "Volvo"})
    assert res["ok"] is False and res["error"] == "not_found"
    assert "Audi A4 2010" in json.dumps(res)


def test_the_library_follows_config_when_no_env_is_set(tmp_path, monkeypatch):
    monkeypatch.delenv("VCDS_BRIDGE_LIBRARY")
    assert cars.library_root(Config(library_dir=str(tmp_path / "mine"))) == tmp_path / "mine"
    assert cars.library_root(Config()).name == "VCDS Bridge"


def test_a_car_sorted_into_a_subfolder_is_still_found(tmp_path):
    root = _book(tmp_path)
    first = cars.car_folder(root, {"vin": SIM_VIN, "chassis": "8K0"})
    (root / "Customers").mkdir()
    moved = root / "Customers" / first.name
    first.rename(moved)
    assert cars.car_folder(root, {"vin": SIM_VIN, "chassis": "8K0"}) == moved
    assert [c["name"] for c in cars.list_cars(Config())] == ["Audi A4 2010 - " + SIM_VIN]


def test_the_technical_details_keep_vcds_text_as_it_was(make_bridge):
    b = make_bridge()
    scan = b.handle("autoscan", {})
    details = Path(scan["car_folder"]) / cars.DETAILS
    texts = [p.read_text(encoding="utf-8") for p in details.glob("*.txt")]
    assert texts and all(SIM_VIN in t for t in texts)


def test_what_was_filed_before_the_vin_was_known_moves_to_the_car_once_it_is(make_bridge, tmp_path):
    # Live 2026-12-08: a fresh VCDS shows the VIN only after it has talked to a module once, so the first read
    # of a session was filed under "Car not identified yet".
    b = make_bridge()
    b.vcds.sc["vin"] = None  # the first module list shows no VIN
    first = b.handle("module", {"action": "faults", "address": "01"})
    assert Path(first["car_folder"]).name == cars.UNKNOWN
    b.vcds.sc["vin"] = SIM_VIN
    second = b.handle("module", {"action": "faults", "address": "17"})
    car = Path(second["car_folder"])
    assert car.name.endswith(SIM_VIN)
    titles = [e["title"] for e in json.loads((car / cars.MARKER).read_text(encoding="utf-8"))["entries"]]
    assert titles == ["Fault codes 01", "Fault codes 17"]
    assert not list((_book(tmp_path) / cars.UNKNOWN).glob("*Fault codes 01*"))
    assert list(car.glob("*Fault codes 01*.html"))


def test_a_file_that_cannot_move_stays_and_the_new_result_is_still_filed(make_bridge, tmp_path, monkeypatch):
    # Review 2026-12-10: one file held open (a viewer) stopped all later filing.
    b = make_bridge()
    b.vcds.sc["vin"] = None
    first = b.handle("module", {"action": "faults", "address": "01"})
    unknown = Path(first["car_folder"])
    b.vcds.sc["vin"] = SIM_VIN
    real = Path.replace

    def held_open(self, target):
        if self.suffix == ".html" and self.parent == unknown:
            raise PermissionError("in use")
        return real(self, target)
    monkeypatch.setattr(Path, "replace", held_open)
    second = b.handle("module", {"action": "faults", "address": "17"})
    car = Path(second["car_folder"])
    assert second.get("report_file") and Path(second["report_file"]).parent == car
    left = json.loads((unknown / cars.MARKER).read_text(encoding="utf-8"))["entries"]
    assert [e["title"] for e in left] == ["Fault codes 01"] and (unknown / left[0]["report"]).is_file()
    here = json.loads((car / cars.MARKER).read_text(encoding="utf-8"))["entries"]
    assert [e["title"] for e in here][-1] == "Fault codes 17"
