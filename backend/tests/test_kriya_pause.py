"""Kriya AI / MediAssist paused: no outbound calls, no job churn, callbacks refused."""
import pytest
from fastapi import HTTPException

from app.config import settings


@pytest.fixture
def paused(monkeypatch):
    monkeypatch.setattr(settings, "MEDIASSIST_ENABLED", False)


def test_default_is_paused():
    import inspect, app.config as cfg
    assert 'os.getenv("MEDIASSIST_ENABLED", "false")' in inspect.getsource(cfg)


@pytest.mark.asyncio
async def test_client_makes_no_network_call(paused):
    from app.integrations.mediassist_client import MediAssistClient, MediAssistUnavailableError

    class Boom:
        async def handle_async_request(self, *a, **k):
            raise AssertionError("network must not be touched while paused")

    client = MediAssistClient(base_url="https://x", bearer_token="t", hmac_secret="s", transport=Boom())
    with pytest.raises(MediAssistUnavailableError):
        await client.send_notification(channel="whatsapp", recipient={}, template="t", template_data={})


@pytest.mark.asyncio
async def test_report_submission_skips_without_touching_job(paused):
    from app.services.report_submission import submit_report_job_to_mediassist

    class NoDB:
        def table(self, *_):
            raise AssertionError("job state must not change while paused")

    res = await submit_report_job_to_mediassist(report_job_id="j1", patient_id="p1", db=NoDB(), client=object())
    assert res["status"] == "skipped"


def test_retry_sweep_is_noop(paused):
    from app.workers.tasks.report_retry import retry_due_report_jobs
    assert retry_due_report_jobs.run()["paused"] is True


def test_inbound_callbacks_refused(paused):
    from app.routers.mediassist_inbound import _require_integration_enabled
    with pytest.raises(HTTPException) as e:
        _require_integration_enabled()
    assert e.value.status_code == 503
