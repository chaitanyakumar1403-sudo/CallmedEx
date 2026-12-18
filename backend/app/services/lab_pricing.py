"""Server-side price of a lab / imaging / health-package booking.

The booking page used to send `total_price` (and could take a price from the
URL), and that figure was what the patient was billed. Here every selected
item is priced from records the browser cannot touch:

  * CallMedex (partner-blind) bookings: app/data/lab_price_list.json, generated
    from the owner's price sheet by scripts/build_price_catalog.py.
  * A patient-chosen centre that publishes its own list: that centre's
    provider_services.base_price / provider_packages.price.

Name conventions the booking page sends (frontend/src/app/(public)/packages):
  "<package>"                      single plan
  "<package> (Couple Plan)"        couple plan
  "<test> (Add-on 30% OFF)"        add-on to a package, 30% off the test price
"""
import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Iterable, List, Optional

COUPLE_SUFFIX = " (Couple Plan)"
ADDON_SUFFIX = " (Add-on 30% OFF)"
ADDON_PAY_RATE = 0.70  # the package add-on offer: 30% off each add-on test

_PRICE_LIST = Path(__file__).resolve().parent.parent / "data" / "lab_price_list.json"


class LabPriceError(ValueError):
    """An item that cannot be priced; the message is safe to show the patient."""


def _key(name: str) -> str:
    return re.sub(r"\s+", " ", str(name or "")).strip().lower()


@lru_cache(maxsize=1)
def _callmedex_list():
    data = json.loads(_PRICE_LIST.read_text())
    tests = {_key(n): float(p) for n, p in data["tests"].items()}
    packages = {_key(n): v for n, v in data["packages"].items()}
    return tests, packages


def _addon_price(base: float) -> float:
    # Same arithmetic as the add-on modal's Math.round(price * 0.70), so the
    # server and the screen agree to the rupee.
    return float(math.floor(base * ADDON_PAY_RATE + 0.5))


def _strip(name: str, suffix: str) -> Optional[str]:
    n = str(name or "").strip()
    return n[: -len(suffix)] if n.lower().endswith(suffix.lower()) else None


def plain_name(name: str) -> str:
    """The test/package a priced variant refers to (drops the add-on / couple suffix)."""
    return _strip(name, ADDON_SUFFIX) or _strip(name, COUPLE_SUFFIX) or str(name or "")


def price_items(names: Iterable[str], tests: dict, packages: dict) -> List[dict]:
    """Price each selected item; raises LabPriceError on anything unpriceable.

    `tests` maps normalised name -> price. `packages` maps normalised name ->
    {"single": price, "couple": price-or-None}.
    """
    names = [str(n) for n in (names or []) if str(n or "").strip()]
    if not names:
        raise LabPriceError("Please select at least one test.")

    has_package = any(
        _key(n) in packages or _key(_strip(n, COUPLE_SUFFIX) or "") in packages for n in names
    )
    priced: List[dict] = []
    for name in names:
        key = _key(name)
        if key in tests:
            priced.append({"name": name, "price": tests[key], "kind": "test"})
            continue
        if key in packages:
            priced.append({"name": name, "price": float(packages[key]["single"]), "kind": "package"})
            continue
        couple = _strip(name, COUPLE_SUFFIX)
        if couple is not None and _key(couple) in packages:
            price = packages[_key(couple)].get("couple")
            if not price:
                raise LabPriceError(f"{couple} has no couple plan.")
            priced.append({"name": name, "price": float(price), "kind": "package"})
            continue
        addon = _strip(name, ADDON_SUFFIX)
        if addon is not None and _key(addon) in tests:
            if not has_package:
                raise LabPriceError("Add-on discounts apply only together with a health package.")
            priced.append({"name": name, "price": _addon_price(tests[_key(addon)]), "kind": "addon"})
            continue
        raise LabPriceError(f"'{name}' is not on the CallMedex price list. Please refresh and select it again.")
    return priced


def price_callmedex(names: Iterable[str]) -> List[dict]:
    tests, packages = _callmedex_list()
    return price_items(names, tests, packages)


def centre_lists(services: List[dict], centre_packages: List[dict]):
    """A centre's own published list in price_items' shape."""
    tests = {_key(s.get("name")): float(s.get("base_price") or 0)
             for s in services if float(s.get("base_price") or 0) > 0}
    packages = {_key(p.get("name")): {"single": float(p.get("price") or 0), "couple": None}
                for p in centre_packages if float(p.get("price") or 0) > 0}
    return tests, packages


def total(priced: List[dict]) -> float:
    return round(sum(p["price"] for p in priced), 2)
