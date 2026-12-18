"""A booking's slot as IST wall-clock values.

slot_start is a timestamptz written with an explicit offset ("...T08:00:00+05:30"),
but Postgres hands it back in UTC ("...T02:30:00+00:00"). Slicing the clock
digits out of that string showed an 08:00 IST visit as 02:30 -- so always
convert to IST. slot_id ("<kind>|YYYY-MM-DD|HH:MM[|service]") is IST already.
"""
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def _slot_start_ist(row: dict):
    raw = str(row.get("slot_start") or "").strip()
    if "T" not in raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    # A naive value has no offset to convert from; read it as written.
    return dt.astimezone(IST) if dt.tzinfo else dt


def _to_24h(text: str) -> str:
    """'08:00' / '8:00 AM' / '02:30 PM' -> 'HH:MM'; '' for anything else (e.g. 'NOW')."""
    raw = text.strip().upper()
    for fmt in ("%H:%M", "%I:%M %p", "%I:%M%p"):
        try:
            return datetime.strptime(raw, fmt).strftime("%H:%M")
        except ValueError:
            continue
    return ""


def slot_hhmm_ist(row: dict) -> str:
    """HH:MM IST of the booking's slot, '' when it has no time."""
    parts = str(row.get("slot_id") or "").split("|")
    if len(parts) >= 3:
        hhmm = _to_24h(parts[2])
        if hhmm:
            return hhmm
    dt = _slot_start_ist(row)
    return dt.strftime("%H:%M") if dt else ""


def slot_date_ist(row: dict) -> str:
    """YYYY-MM-DD (IST) of the booking's slot, '' when unknown."""
    parts = str(row.get("slot_id") or "").split("|")
    if len(parts) >= 3 and len(parts[1]) == 10 and parts[1][4] == "-":
        return parts[1]
    dt = _slot_start_ist(row)
    return dt.strftime("%Y-%m-%d") if dt else ""
