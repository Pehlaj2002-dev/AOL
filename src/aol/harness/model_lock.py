"""One model call at a time on this machine, across every AOL process.

Ollama on a 16 GB Mac answers one request at a time and cannot keep Jev and Qwen loaded together. Two jobs
(or a job's CLI and its MCP server) calling at once used to queue inside Ollama, and the time spent waiting
counted against the call's timeout: a 57 s planner call timed out at 180 s behind another job's calls.

Now each call first takes a lock file (`AOL_MODEL_LOCK_FILE`), so waiting happens here, in the open:
the timeout starts only once the call is sent, and the wait has its own limit (`AOL_MODEL_WAIT_S`).
The OS frees the lock when a process dies, so a crashed job never leaves it stuck.
"""

import asyncio
import fcntl
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

POLL_S = 0.2


class ModelBusy(Exception):
    """Another call held the lock for longer than the wait limit."""


class ModelLock:
    """`async with lock.hold() as waited_s:` — exclusive use of the local model server."""

    def __init__(self, path: Path | None, wait_s: float) -> None:
        self.path = path  # None: no lock (one process only, or tests)
        self.wait_s = wait_s
        self._local = asyncio.Lock()  # calls in this process queue here, without polling the file

    @asynccontextmanager
    async def hold(self) -> AsyncIterator[float]:
        started = time.monotonic()
        if self.path is None:
            yield 0.0
            return
        try:
            await asyncio.wait_for(self._local.acquire(), timeout=self.wait_s)
        except TimeoutError:
            raise ModelBusy(self._busy(started)) from None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() - started >= self.wait_s:
                            raise ModelBusy(self._busy(started)) from None
                        await asyncio.sleep(POLL_S)
                try:
                    yield time.monotonic() - started
                finally:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
        finally:
            self._local.release()

    def _busy(self, started: float) -> str:
        return (
            f"waited {time.monotonic() - started:.0f} s for another model call on this machine "
            f"(another AOL job running?) — AOL_MODEL_WAIT_S"
        )
