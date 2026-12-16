"""Interactive terminals and supervised commands for registered checkouts."""
import asyncio
import contextlib
import fcntl
import hmac
import os
import pty
import signal
import struct
import termios
from dataclasses import dataclass, field

from fastapi import HTTPException

from apps.server.app.workspace_dev_store import record_activity

BUFFER_LIMIT = 65536
PROCESS_LIMIT = 32
PREVIEW_PORTS = range(8300, 8320)


def check_key(given: str) -> None:
    expected = os.environ.get("ANA_WORKSPACE_TERMINAL_TOKEN", "")
    if not expected:
        raise HTTPException(503, "터미널과 명령 실행에 ANA_WORKSPACE_TERMINAL_TOKEN 설정이 필요합니다.")
    if not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(403, "작업 공간 실행 키를 확인하세요.")


def process_env(port: int | None = None) -> dict[str, str]:
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL") if key in os.environ}
    env["TERM"] = "xterm-256color"
    if port is not None:
        env.update(PORT=str(port), HOST="0.0.0.0")
    return env


@dataclass
class WorkspaceProcess:
    workspace_id: str
    name: str
    process: asyncio.subprocess.Process
    command: str = ""
    port: int | None = None
    fd: int | None = None
    buffer: bytearray = field(default_factory=bytearray)
    updates: set[asyncio.Queue] = field(default_factory=set)
    finalized: asyncio.Event = field(default_factory=asyncio.Event)

    def add_output(self, data: bytes) -> None:
        self.buffer.extend(data)
        if len(self.buffer) > BUFFER_LIMIT:
            del self.buffer[:-BUFFER_LIMIT]
        for reader in tuple(self.updates):
            if reader.full():
                reader.get_nowait()
            reader.put_nowait(data)

    def snapshot(self) -> dict:
        return {"name": self.name, "running": self.process.returncode is None,
                "exit_code": self.process.returncode, "port": self.port,
                "log": self.buffer.decode("utf-8", errors="replace")}

    def resize(self, rows: int, cols: int) -> None:
        if self.fd is not None:
            with contextlib.suppress(OSError):
                fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def input(self, text: str) -> None:
        if self.fd is not None:
            with contextlib.suppress(OSError):
                os.write(self.fd, text.encode("utf-8")[:32768])

    async def stop(self) -> None:
        if self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(self.process.wait(), timeout=3)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.process.pid, signal.SIGKILL)
                await self.process.wait()
        await self.finalized.wait()


class WorkspaceProcesses:
    def __init__(self, pool):
        self.pool = pool
        self.items: dict[tuple[str, str], WorkspaceProcess] = {}
        self.lock = asyncio.Lock()
        self.monitors: set[asyncio.Task] = set()

    async def start(self, workspace, name: str, command: str = "", port: int | None = None) -> WorkspaceProcess:
        async with self.lock:
            key = (workspace.id, name)
            current = self.items.get(key)
            if current and current.process.returncode is None:
                return current
            active = [item for item in self.items.values() if item.process.returncode is None]
            if len(active) >= PROCESS_LIMIT:
                raise HTTPException(409, "실행 중인 터미널과 명령이 너무 많습니다.")
            if port is not None:
                if port not in PREVIEW_PORTS:
                    raise HTTPException(422, "미리보기 포트는 8300~8319 중에서 선택하세요.")
                if any(item.port == port for item in active) or await port_ready(port):
                    raise HTTPException(409, "해당 포트를 이미 사용하고 있습니다.")
            if command:
                process = await asyncio.create_subprocess_exec(
                    "/bin/bash", "-c", command, cwd=workspace.path, env=process_env(port),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                    stdin=asyncio.subprocess.DEVNULL, start_new_session=True,
                )
                entry = WorkspaceProcess(workspace.id, name, process, command, port)
            else:
                master, slave = pty.openpty()
                try:
                    process = await asyncio.create_subprocess_exec(
                        "script", "-qefc", "exec /bin/bash --noprofile --norc -i", "/dev/null",
                        cwd=workspace.path, env=process_env(), stdin=slave, stdout=slave, stderr=slave,
                        start_new_session=True,
                    )
                except BaseException:
                    os.close(master)
                    raise
                finally:
                    os.close(slave)
                os.set_blocking(master, False)
                entry = WorkspaceProcess(workspace.id, name, process, fd=master)
                entry.resize(24, 80)
                asyncio.get_running_loop().add_reader(master, self._read_terminal, entry)
            self.items[key] = entry
            monitor = asyncio.create_task(self._monitor(entry))
            self.monitors.add(monitor)
            monitor.add_done_callback(self.monitors.discard)
            return entry

    @staticmethod
    def _read_terminal(entry: WorkspaceProcess) -> None:
        if entry.fd is None:
            return
        try:
            incoming = os.read(entry.fd, 16384)
        except BlockingIOError:
            return
        except OSError:
            incoming = b""
        if incoming:
            entry.add_output(incoming)
            return
        WorkspaceProcesses._close_terminal(entry)

    @staticmethod
    def _close_terminal(entry: WorkspaceProcess) -> None:
        if entry.fd is not None:
            asyncio.get_running_loop().remove_reader(entry.fd)
            os.close(entry.fd)
            entry.fd = None

    async def _monitor(self, entry: WorkspaceProcess) -> None:
        try:
            if entry.process.stdout:
                while data := await entry.process.stdout.read(16384):
                    entry.add_output(data)
            code = await entry.process.wait()
            if entry.command:
                await record_activity(self.pool, entry.workspace_id, "command", {
                    "name": entry.name, "command": entry.command, "exit_code": code,
                    "port": entry.port, "log": entry.snapshot()["log"][-8000:],
                })
        finally:
            self._close_terminal(entry)
            for reader in entry.updates:
                if reader.full():
                    reader.get_nowait()
                reader.put_nowait(None)
            entry.finalized.set()

    async def statuses(self, workspace_id: str, *, log: bool = False) -> list[dict]:
        active = [item for (owner, name), item in self.items.items()
                  if owner == workspace_id and name != "terminal"]
        status = []
        for entry in active:
            view = entry.snapshot()
            if not log:
                view.pop("log")
            view["ready"] = bool(entry.port and view["running"] and await port_ready(entry.port))
            status.append(view)
        return status

    async def stop_workspace(self, workspace_id: str) -> None:
        async with self.lock:
            for key, item in list(self.items.items()):
                if key[0] == workspace_id:
                    await item.stop()
                    self.items.pop(key, None)

    async def close(self) -> None:
        for owner in {key[0] for key in self.items}:
            await self.stop_workspace(owner)


async def port_ready(port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 0.25)
        writer.close()
        await writer.wait_closed()
        return True
    except (OSError, TimeoutError):
        return False
