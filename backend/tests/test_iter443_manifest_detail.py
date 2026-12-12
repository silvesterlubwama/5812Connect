"""iter443 — manifest export carries full descriptions, weights, values and
vehicle engine/chassis numbers."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from routers.shipments_pkg._common import (  # noqa: E402
    _normalise_item,
    _full_description,
    _vehicle_ids,
    _is_vehicle,
)


def test_new_fields_normalised():
    it = _normalise_item({
        "name": "Toyota Hiace",
        "description": "2008 diesel minibus",
        "engine_number": " 2kd-1234567 ",
        "chassis_number": "kdh205-0098776",
        "vin": "jtfsx22p900123456",
    })
    assert it["description"] == "2008 diesel minibus"
    assert it["engine_number"] == "2KD-1234567"
    assert it["chassis_number"] == "KDH205-0098776"
    assert it["vin"] == "JTFSX22P900123456"


def test_description_long_text_not_truncated_to_80():
    long_desc = "A" * 300
    it = _normalise_item({"name": "Crate of books", "description": long_desc})
    assert len(_full_description(it)) >= 300


def test_full_description_merges_notes_and_attributes():
    it = _normalise_item({
        "name": "Hardback novel",
        "description": "First edition hardback",
        "notes": "Slight water damage",
        "category": "Books",
        "author": "Chinua Achebe",
        "isbn": "9780385474542",
        "dims_cm": {"length": 20, "width": 14, "height": 4},
    })
    out = _full_description(it)
    assert "First edition hardback" in out
    assert "Slight water damage" in out
    assert "Author: Chinua Achebe" in out
    assert "ISBN 9780385474542" in out
    assert "20×14×4 cm" in out


def test_duplicate_notes_not_repeated():
    it = _normalise_item({"name": "Box", "description": "Kitchen pots", "notes": "kitchen pots"})
    assert _full_description(it).count("itchen pots") == 1


def test_vehicle_detected_by_hs_code():
    assert _is_vehicle({"name": "Unit 4", "hs_code": "8703.23"})
    assert _is_vehicle({"name": "Outboard motor", "hs_code": ""})
    assert not _is_vehicle({"name": "School backpack", "hs_code": "4202.92"})


def test_engine_number_read_out_of_notes():
    it = _normalise_item({
        "name": "Nissan pickup",
        "notes": "Engine no. TD27-445566, chassis D21-778899",
    })
    ids = _vehicle_ids(it)
    assert ids["engine_number"] == "TD27-445566"
    assert ids["chassis_number"] == "D21-778899"


def test_typed_fields_win_over_text():
    it = _normalise_item({
        "name": "Toyota truck",
        "engine_number": "AAA111",
        "notes": "engine number BBB222",
    })
    assert _vehicle_ids(it)["engine_number"] == "AAA111"


def test_bare_vin_picked_up():
    it = _normalise_item({"name": "Honda car", "description": "VIN 1HGCM82633A004352"})
    assert _vehicle_ids(it)["vin"] == "1HGCM82633A004352"


def test_non_vehicle_has_no_identifiers():
    it = _normalise_item({"name": "Mosquito net", "notes": "Family size"})
    assert _vehicle_ids(it) == {}


def test_vehicle_without_numbers_still_flagged():
    it = _normalise_item({"name": "Motorcycle", "hs_code": "8711.20"})
    assert _is_vehicle(it)
    assert _vehicle_ids(it) == {}


def test_needs_vehicle_ids_only_for_real_vehicles():
    from routers.shipments_pkg._common import _needs_vehicle_ids
    assert _needs_vehicle_ids({"hs_code": "8703.23"})
    assert _needs_vehicle_ids({"hs_code": "8711.20"})
    assert not _needs_vehicle_ids({"hs_code": "8433.11"})  # lawn mower
    assert not _needs_vehicle_ids({"hs_code": ""})
