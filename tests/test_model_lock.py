"""The machine-wide model lock: one model call at a time across processes, waiting outside the timeout."""

import asyncio
from pathlib import Path

import httpx
import pytest
import respx

from aol.config import Settings
from aol.harness.model_lock import ModelBusy, ModelLock
from aol.harness.models import ModelClient, ModelUnavailable
from aol.harness.prompts import Prompt
from tests.test_models import OLLAMA, Angles, chat_reply

PROMPT = Prompt(name="demo", version=1, tier="cheap", body="Q")


async def test_a_second_holder_waits_until_the_first_lets_go(tmp_path: Path) -> None:
    path = tmp_path / "model.lock"
    first, second = ModelLock(path, wait_s=5), ModelLock(path, wait_s=5)  # like two processes
    order: list[str] = []

    async def hold_first() -> None:
        async with first.hold():
            order.append("first in")
            await asyncio.sleep(0.5)
            order.append("first out")

    async def hold_second() -> float:
        await asyncio.sleep(0.1)
        async with second.hold() as waited:
            order.append("second in")
            return waited

    _, waited = await asyncio.gather(hold_first(), hold_second())
    assert order == ["first in", "first out", "second in"]
    assert waited >= 0.3


async def test_waiting_past_the_limit_is_busy(tmp_path: Path) -> None:
    path = tmp_path / "model.lock"
    async with ModelLock(path, wait_s=5).hold():
        with pytest.raises(ModelBusy, match="another model call"):
            async with ModelLock(path, wait_s=0.3).hold():
                pass  # pragma: no cover
    async with ModelLock(path, wait_s=0.3).hold() as waited:  # free again once released
        assert waited < 0.3


async def test_calls_in_one_process_take_turns(tmp_path: Path) -> None:
    lock = ModelLock(tmp_path / "model.lock", wait_s=5)
    inside = 0
    most = 0

    async def call() -> None:
        nonlocal inside, most
        async with lock.hold():
            inside += 1
            most = max(most, inside)
            await asyncio.sleep(0.05)
            inside -= 1

    await asyncio.gather(*(call() for _ in range(4)))
    assert most == 1


@respx.mock
async def test_a_busy_model_server_is_unavailable_and_nothing_is_sent(tmp_path: Path) -> None:
    path = tmp_path / "model.lock"
    route = respx.post(f"{OLLAMA}/api/chat").mock(return_value=chat_reply({"angles": []}))
    settings = Settings(
        _env_file=None, ollama_url=OLLAMA, aol_model_lock_file=str(path), aol_model_wait_s=0.3
    )  # type: ignore[call-arg]
    async with ModelLock(path, wait_s=5).hold(), ModelClient(settings) as models:
        with pytest.raises(ModelUnavailable, match="AOL_MODEL_WAIT_S"):
            await models.complete_json(PROMPT, Angles)
    assert not route.called


@respx.mock
async def test_the_lock_is_free_after_a_failed_call(tmp_path: Path) -> None:
    path = tmp_path / "model.lock"
    respx.post(f"{OLLAMA}/api/chat").mock(side_effect=httpx.ConnectError("down"))
    settings = Settings(
        _env_file=None, ollama_url=OLLAMA, aol_model_lock_file=str(path), aol_model_wait_s=0.3
    )  # type: ignore[call-arg]
    async with ModelClient(settings) as models:
        with pytest.raises(ModelUnavailable, match="not running"):
            await models.complete_json(PROMPT, Angles)
    async with ModelLock(path, wait_s=0.3).hold():
        pass
