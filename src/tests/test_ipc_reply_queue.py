"""The writer's IPC server must not keep every reply queue it has answered.

Each ``WriterClient.submit(wait=True)`` creates a reply queue on the writer's
manager server and sends its proxy along with the command. When the writer
unpickles that proxy, ``multiprocessing`` records the queue in the server's
``id_to_local_proxy_obj`` and never removes it (CPython gh-103136), so without
``send_reply`` the writer grows by one queue per command for as long as it runs.
"""

import gc
import threading
from collections.abc import Iterator
from multiprocessing import process
from typing import Any, cast

import pytest

from app.ipc import get_queue, make_client_manager, make_server_manager, send_reply
from app.writer.client import WriterClient
from app.writer.protocol import WriteCommand, WriteCommandType, WriteResult


@pytest.fixture
def server() -> Iterator[Any]:
    """A manager server on a free port, run in a thread as the writer runs it."""
    server = cast(Any, make_server_manager(address=("127.0.0.1", 0)).get_server())
    # The writer and the web app are separate processes; here they share
    # QueueManager's class registry, and make_client_manager re-registers "Queue"
    # without its callable. Give the server its own copy, as a separate process has.
    server.registry = dict(server.registry)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.stop_event.set()
        server.listener.close()
        thread.join(timeout=5)
        # serve_forever marks this process as the manager's; undo it for other tests.
        if getattr(process.current_process(), "_manager_server", None) is server:
            del process.current_process()._manager_server  # type: ignore[attr-defined]


def _client(server: Any) -> WriterClient:
    client = WriterClient()
    client.manager = make_client_manager(address=server.address)
    client.queue = client.manager.get_command_queue()
    return client


def _command(i: int) -> WriteCommand:
    return WriteCommand(
        id=f"cmd-{i}", type=WriteCommandType.ACTION, model=None, data={}
    )


def _writer(server: Any, commands: int) -> tuple[threading.Thread, list[str]]:
    """Answer ``commands`` commands the way the writer loop does.

    Returns the thread and the ids it replied to.
    """
    replied: list[str] = []

    def run() -> None:
        queue = get_queue()
        for _ in range(commands):
            cmd = queue.get(timeout=10)
            send_reply(server, cmd.reply_queue, WriteResult(cmd.id, True))
            replied.append(cmd.id)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, replied


def test_answered_reply_queues_are_released(server: Any) -> None:
    client = _client(server)
    writer, _ = _writer(server, 50)

    for i in range(50):
        result = client.submit(_command(i), wait=True, timeout=10)
        assert result is not None and result.command_id == f"cmd-{i}"
    writer.join(timeout=10)

    assert server.id_to_local_proxy_obj == {}


def test_a_late_reply_to_a_caller_that_gave_up_is_still_delivered_and_released(
    server: Any,
) -> None:
    client = _client(server)
    with pytest.raises(TimeoutError):
        client.submit(_command(0), wait=True, timeout=0.05)
    # The caller has dropped its proxy, so only the writer's reference keeps the
    # queue alive: the reply still goes through, and then the queue is released.
    gc.collect()

    writer, replied = _writer(server, 1)
    writer.join(timeout=10)
    assert replied == ["cmd-0"]

    assert server.id_to_local_proxy_obj == {}
