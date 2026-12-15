"""Online load control: per-account sliding windows + concurrency cap."""

from __future__ import annotations

import asyncio

import pytest

from services import online_quota as oq

_ENV = (
    "ARIA_CHAT_HOURLY_QUOTA",
    "ARIA_CHAT_DAILY_QUOTA",
    "ARIA_ONLINE_MAX_CONCURRENT",
    "ARIA_ONLINE_QUEUE_WAIT",
    "ARIA_DATA_DIR",
)


@pytest.fixture(autouse=True)
def _clear(monkeypatch):
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)


def test_quotas_disabled_by_default(tmp_path):
    path = tmp_path / "quota.json"
    quota = oq.ChatQuota(path)
    assert quota.check("alice", now=1000)[0] is True
    assert not path.exists()


def test_hourly_quota_and_retry_after(tmp_path, monkeypatch):
    monkeypatch.setenv("ARIA_CHAT_HOURLY_QUOTA", "2")
    quota = oq.ChatQuota(tmp_path / "quota.json")

    assert quota.check("alice", now=1000) == (True, 0, "")
    assert quota.check("alice", now=1010) == (True, 0, "")
    allowed, retry_after, reason = quota.check("alice", now=1020)
    assert allowed is False
    assert reason == "hourly"
    assert retry_after > 0

    # Another account has its own window.
    assert quota.check("bob", now=1020)[0] is True

    # The oldest stamp expires after an hour.
    assert quota.check("alice", now=1000 + 3601)[0] is True


def test_daily_quota(tmp_path, monkeypatch):
    monkeypatch.setenv("ARIA_CHAT_DAILY_QUOTA", "3")
    quota = oq.ChatQuota(tmp_path / "quota.json")
    for i in range(3):
        assert quota.check("alice", now=1000 + i)[0] is True
    allowed, retry_after, reason = quota.check("alice", now=1005)
    assert allowed is False
    assert reason == "daily"
    assert retry_after > 0


def test_quota_persists_across_instances(tmp_path, monkeypatch):
    monkeypatch.setenv("ARIA_CHAT_HOURLY_QUOTA", "1")
    path = tmp_path / "quota.json"
    assert oq.ChatQuota(path).check("alice", now=1000)[0] is True
    assert oq.ChatQuota(path).check("alice", now=1001)[0] is False


def test_corrupt_quota_file_fails_open_then_repairs(tmp_path, monkeypatch):
    monkeypatch.setenv("ARIA_CHAT_HOURLY_QUOTA", "1")
    path = tmp_path / "quota.json"
    path.write_text("not json", encoding="utf-8")
    quota = oq.ChatQuota(path)

    assert quota.check("alice", now=1000)[0] is True
    assert quota.check("alice", now=1001)[0] is False
    assert '"users"' in path.read_text(encoding="utf-8")


def test_invalid_env_values_fall_back(tmp_path, monkeypatch):
    monkeypatch.setenv("ARIA_CHAT_HOURLY_QUOTA", "nonsense")
    monkeypatch.setenv("ARIA_ONLINE_MAX_CONCURRENT", "-4")
    monkeypatch.setenv("ARIA_ONLINE_QUEUE_WAIT", "oops")
    assert oq.hourly_limit() == 0
    assert oq.max_concurrent() == 0
    assert oq.queue_wait_seconds() == oq._DEFAULT_QUEUE_WAIT


def test_concurrency_cap_rejects_when_full(monkeypatch):
    monkeypatch.setenv("ARIA_ONLINE_MAX_CONCURRENT", "1")
    monkeypatch.setenv("ARIA_ONLINE_QUEUE_WAIT", "0")

    async def scenario():
        first = await oq.acquire_generation_slot()
        assert first.held is True
        with pytest.raises(oq.ConcurrencyLimitError) as excinfo:
            await oq.acquire_generation_slot()
        assert excinfo.value.retry_after >= 1
        first.release()
        first.release()  # idempotent
        second = await oq.acquire_generation_slot()
        assert second.held is True
        second.release()

    asyncio.run(scenario())


def test_inert_slot_when_cap_unset():
    async def scenario():
        slot = await oq.acquire_generation_slot()
        assert slot.held is False
        slot.release()
        slot.release()

    asyncio.run(scenario())


def test_quota_wrapper_uses_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ARIA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ARIA_CHAT_DAILY_QUOTA", "1")
    assert oq.check_chat_quota("alice", now=1000)[0] is True
    assert oq.check_chat_quota("alice", now=1001)[0] is False
    assert (tmp_path / "chat_quota.json").exists()


def test_load_snapshot_tracks_active_peak_and_rejections(monkeypatch):
    monkeypatch.setenv("ARIA_ONLINE_MAX_CONCURRENT", "1")
    monkeypatch.setenv("ARIA_ONLINE_QUEUE_WAIT", "0")

    async def scenario():
        first = await oq.acquire_generation_slot()
        active = oq.load_snapshot()
        assert active["active_generations"] >= 1
        assert active["peak_generations"] >= 1
        assert active["max_concurrent"] == 1
        with pytest.raises(oq.ConcurrencyLimitError):
            await oq.acquire_generation_slot()
        rejected = oq.load_snapshot()
        assert rejected["rejected_total"] >= 1
        first.release()
        assert oq.load_snapshot()["active_generations"] == 0

    asyncio.run(scenario())
