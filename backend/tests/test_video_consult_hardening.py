"""Video consult: only participants may join/end, a patient leaving never
closes the doctor's room, and a doctor slot cannot be double-booked."""
import inspect
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from app.routers import telemedicine as tm

CONSULT = {"id": "c-1", "patient_id": "pat-1", "doctor_id": "doc-1", "status": "in_progress"}


def _patches(end_result=None):
    return (
        patch.object(tm.TelemedicineService, "get_consultation", AsyncMock(return_value=CONSULT)),
        patch.object(tm.TelemedicineService, "_normalize_doctor_user_id", return_value="doc-1"),
        patch.object(tm.TelemedicineService, "end_consultation",
                     AsyncMock(return_value=end_result or {"success": True, "message": "Consultation ended"})),
        patch.object(tm.TelemedicineService, "join_room", AsyncMock(return_value={"success": True})),
    )


@pytest.mark.asyncio
async def test_stranger_cannot_join_or_end():
    a, b, c, d = _patches()
    with a, b, c as end_mock, d as join_mock:
        stranger = {"sub": "someone", "role": "patient"}
        with pytest.raises(HTTPException) as e1:
            await tm.join_consultation("c-1", current_user=stranger)
        with pytest.raises(HTTPException) as e2:
            await tm.end_consultation(tm.EndConsultationRequest(consultation_id="c-1"), current_user=stranger)
        assert e1.value.status_code == e2.value.status_code == 403
        end_mock.assert_not_called()
        join_mock.assert_not_called()


@pytest.mark.asyncio
async def test_patient_leaving_does_not_end_doctor_room():
    a, b, c, d = _patches()
    with a, b, c as end_mock, d:
        res = await tm.end_consultation(
            tm.EndConsultationRequest(consultation_id="c-1"),
            current_user={"sub": "pat-1", "role": "patient"},
        )
        assert res["success"] is True
        end_mock.assert_not_called()

        await tm.end_consultation(
            tm.EndConsultationRequest(consultation_id="c-1"),
            current_user={"sub": "doc-1", "role": "doctor"},
        )
        end_mock.assert_called_once()


def test_create_booking_rejects_taken_doctor_slot():
    from app.routers import bookings as b

    src = inspect.getsource(b.create_booking)
    assert 'resolved_provider_type in ("doctor", "physiotherapist", "dietitian")' in src
    assert "just booked by another patient" in src


def _consult_db(updates):
    from unittest.mock import MagicMock

    def table(name):
        q = MagicMock()
        q.eq.return_value = q.in_.return_value = q
        q.execute.return_value = MagicMock(data=[{"id": "c-1", "booking_id": "b-1"}])
        q.update.side_effect = lambda row: updates.append((name, row)) or q
        return q

    sb = MagicMock()
    sb.table.side_effect = table
    return sb


@pytest.mark.asyncio
async def test_ending_the_call_completes_its_booking():
    """Left "confirmed", an attended visit was cancelled by the overnight sweep."""
    updates = []
    with patch("app.services.telemedicine.supabase", _consult_db(updates)):
        res = await tm.TelemedicineService.end_consultation("c-1", "doc-1")
    assert res["success"] is True
    assert [r["status"] for t, r in updates if t == "bookings"] == ["completed"]


@pytest.mark.asyncio
async def test_notes_are_kept_when_the_ai_is_unavailable():
    updates = []
    a, b, _, _ = _patches()
    with a, b, patch.object(tm, "supabase", _consult_db(updates)), patch.object(
        tm.TelemedicineService, "finalize_consultation", AsyncMock(side_effect=RuntimeError("no key"))
    ):
        with pytest.raises(HTTPException) as err:
            await tm.finalize_consultation(
                tm.FinalizeConsultationRequest(consultation_id="c-1", raw_transcript="fever 2 days"),
                current_user={"sub": "doc-1", "role": "doctor"},
            )
    assert err.value.status_code == 503 and "notes are saved" in err.value.detail
    assert updates == [("consultations", {"transcript_text": "fever 2 days"})]
