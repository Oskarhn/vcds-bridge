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
    a = cars.car_folder(root, {"vin": "WAUZZZ8K0AA000001", "chassis": "8K0"})
    b = cars.car_folder(root, {"vin": "WAUZZZ8K0AA000002", "chassis": "8K0"})
    assert a != b
    assert a.name == "Audi A4 2010" and b.name == "Audi A4 2010 (0002)"


def test_before_the_vin_is_known_files_go_to_one_clearly_named_folder(tmp_path):
    assert cars.car_folder(_book(tmp_path), {}).name == "Car not identified yet"


def test_an_autoscan_and_a_fault_read_are_filed_in_the_cars_folder(make_bridge, tmp_path):
    b = make_bridge()
    scan = b.handle("autoscan", {})
    assert scan["ok"], scan
    folder = Path(scan["car_folder"])
    assert folder.parent == _book(tmp_path) and folder.name == "Audi A4 2010"
    assert Path(scan["report_file"]).parent == folder and scan["report_file"].endswith("Auto-Scan.html")
    faults = b.handle("module", {"action": "faults", "address": "01"})
    assert faults["ok"], faults
    assert Path(faults["car_folder"]) == folder

    marker = json.loads((folder / cars.MARKER).read_text(encoding="utf-8"))
    assert [e["title"] for e in marker["entries"]] == ["Auto-Scan", "Fault codes 01"]
    assert any(f.startswith("Technical details/") for f in marker["entries"][0]["files"])
    page = (folder / "index.html").read_text(encoding="utf-8")
    assert "Auto-Scan" in page and "Fault codes 01" in page
    assert SIM_VIN not in page  # the VIN is hidden by default, in the book's page too

    listed = b.handle("cars", {})
    assert listed["ok"] and [c["name"] for c in listed["cars"]] == ["Audi A4 2010"]
    assert listed["cars"][0]["entries"] == 2


def test_the_index_shows_the_vin_when_the_user_chose_to_show_it(make_bridge):
    b = make_bridge()
    assert b.handle("vin", {"mode": "show"})["ok"]
    scan = b.handle("autoscan", {})
    page = (Path(scan["car_folder"]) / "index.html").read_text(encoding="utf-8")
    assert SIM_VIN in page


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
    assert [c["name"] for c in cars.list_cars(Config())] == ["Audi A4 2010"]


def test_a_hidden_vin_stays_hidden_in_the_technical_details(make_bridge):
    b = make_bridge()
    scan = b.handle("autoscan", {})
    details = Path(scan["car_folder"]) / cars.DETAILS
    texts = [p.read_text(encoding="utf-8") for p in details.glob("*.txt")]
    assert texts and all(SIM_VIN not in t for t in texts)
