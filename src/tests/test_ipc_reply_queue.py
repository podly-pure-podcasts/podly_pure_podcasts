import gc
import threading
from collections.abc import Generator
from multiprocessing import process
from multiprocessing.connection import Client
from typing import Any, cast

import pytest

from app.ipc import get_queue, make_client_manager, make_server_manager, send_reply
from app.writer.client import WriterClient
from app.writer.protocol import WriteCommand, WriteCommandType, WriteResult


@pytest.fixture
def ipc_server() -> Generator[Any, None, None]:
    # A real manager server in this process, as the writer service runs it.
    server = cast(Any, make_server_manager(address=("127.0.0.1", 0)).get_server())
    # make_client_manager re-registers "Queue" without its callable on the shared
    # QueueManager class; the writer, in its own process, keeps the original.
    server.registry = dict(server.registry)
    # What serve_forever does, but with an accept loop that can stop: the stock
    # one never exits.
    process.current_process()._manager_server = server  # type: ignore[attr-defined]
    server.stop_event = threading.Event()

    def accept() -> None:
        while not server.stop_event.is_set():
            conn = server.listener.accept()
            threading.Thread(
                target=server.handle_request, args=(conn,), daemon=True
            ).start()

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    _drain_commands()
    yield server
    server.stop_event.set()
    Client(server.address, authkey=server.authkey).close()  # wake accept()
    thread.join(timeout=5)
    server.listener.close()
    del process.current_process()._manager_server  # type: ignore[attr-defined]
    _drain_commands()


def _drain_commands() -> None:
    # The command queue is module-global; don't let one test answer another's.
    while not get_queue().empty():
        get_queue().get_nowait()


def _client(server: Any) -> WriterClient:
    client = WriterClient()
    client.manager = make_client_manager(address=server.address)
    client.queue = client.manager.get_command_queue()
    return client


def _action(cmd_id: str) -> WriteCommand:
    return WriteCommand(
        id=cmd_id, type=WriteCommandType.ACTION, model=None, data={"action": "noop"}
    )


def _answer(server: Any, count: int) -> tuple[threading.Thread, list[str]]:
    """Reply to ``count`` commands the way the writer service does."""
    replied: list[str] = []

    def run() -> None:
        for _ in range(count):
            cmd = get_queue().get(timeout=10)
            send_reply(server, cmd.reply_queue, WriteResult(cmd.id, True))
            replied.append(cmd.id)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, replied


def test_answered_reply_queues_are_released(ipc_server: Any) -> None:
    client = _client(ipc_server)
    writer, _ = _answer(ipc_server, 3)

    for i in range(3):
        result = client.submit(_action(f"cmd-{i}"), wait=True, timeout=10)
        assert result is not None
        assert result.command_id == f"cmd-{i}"
    writer.join(timeout=10)

    # Each submit sends a new reply queue; none may outlive its reply (#312).
    assert ipc_server.id_to_local_proxy_obj == {}


def test_late_reply_after_a_timeout_is_delivered_and_released(
    ipc_server: Any,
) -> None:
    client = _client(ipc_server)
    held_before = set(ipc_server.id_to_obj)
    with pytest.raises(TimeoutError):
        client.submit(_action("cmd-1"), wait=True, timeout=0.05)
    # The caller has dropped its proxy, so only the server's entry keeps the queue
    # alive for the writer's reply.
    gc.collect()

    writer, replied = _answer(ipc_server, 1)
    writer.join(timeout=10)

    assert replied == ["cmd-1"]
    assert ipc_server.id_to_local_proxy_obj == {}
    assert set(ipc_server.id_to_obj) == held_before
