"""Dispatch only offers a nurse the treatments they switched on."""
from app.services.nurse_dispatch import _match_local_and_city_nurses, offered_service_ids


def _nurse(uid, scope):
    return {
        "user_id": uid, "lat": 17.72, "lng": 83.30, "service_radius_km": 10,
        "nurse_type": "full_time", "city": "Visakhapatnam",
        "offered_services": offered_service_ids(scope),
    }


def test_offered_service_ids():
    assert offered_service_ids(None) is None
    assert offered_service_ids([]) is None
    ids = offered_service_ids([
        {"id": "nurse_injection", "is_active": True},
        {"id": "nurse_catheter", "is_active": False},
    ])
    assert ids == {"nurse_injection"}


def test_legacy_codes_keep_unlisted_treatments():
    ids = offered_service_ids([{"code": "NUR-01", "enabled": True}, {"code": "NUR-06", "enabled": False}])
    assert "nurse_injection" in ids
    assert "nurse_tracheostomy" not in ids  # explicitly switched off
    assert "nurse_vitals" in ids            # never shown on the old list


def test_matcher_filters_by_service():
    nurses = [
        _nurse("all", None),
        _nurse("inj-only", [{"id": "nurse_injection", "is_active": True}]),
    ]
    local, _ = _match_local_and_city_nurses(nurses, 17.72, 83.30, "Visakhapatnam", "nurse_catheter")
    assert [n["user_id"] for n in local] == ["all"]
    local, _ = _match_local_and_city_nurses(nurses, 17.72, 83.30, "Visakhapatnam", "nurse_injection")
    assert {n["user_id"] for n in local} == {"all", "inj-only"}


def test_booking_insert_survives_old_booking_kind_check(monkeypatch):
    import app.services.nurse_dispatch as nd

    class Q:
        def __init__(self, sink): self.sink = sink
        def insert(self, row): self.row = row; return self
        def execute(self):
            if self.row.get("booking_kind") == "nurse_visit":
                raise Exception('new row violates check constraint "bookings_booking_kind_check"')
            self.sink.append(self.row)
            return type("R", (), {"data": [self.row]})()

    rows = []
    monkeypatch.setattr(nd, "supabase", type("S", (), {"table": lambda self, n: Q(rows)})())
    out = nd._safe_insert_booking({"id": "b1", "booking_kind": "nurse_visit", "patient_id": "p"})
    assert out["booking_kind"] == "legacy" and rows
