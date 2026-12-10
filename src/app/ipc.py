import multiprocessing
import os
from multiprocessing.managers import BaseManager
from queue import Queue
from typing import Any


class QueueManager(BaseManager):
    def get_command_queue(self) -> Queue[Any]:
        raise NotImplementedError

    def Queue(self) -> Queue[Any]:
        raise NotImplementedError


# Define the queue globally so it can be registered
_command_queue: Queue[Any] = Queue()


def _get_default_authkey() -> bytes:
    # This key is only used for localhost IPC between the web and writer processes.
    # It must be identical across processes, otherwise Manager proxy calls can fail
    # with AuthenticationError ('digest sent was rejected').
    raw = os.environ.get("PODLY_IPC_AUTHKEY", "podly_secret")
    return raw.encode("utf-8")


def _ensure_process_authkey(authkey: bytes) -> None:
    try:
        multiprocessing.current_process().authkey = authkey
    except Exception:  # noqa: BLE001
        # Best-effort: if we can't set it, the explicit authkey passed to the
        # manager will still be used for direct manager connections.
        pass


def get_queue() -> Queue[Any]:
    return _command_queue


def make_server_manager(
    address: tuple[str, int] = ("127.0.0.1", 50001),
    authkey: bytes | None = None,
) -> QueueManager:
    if authkey is None:
        authkey = _get_default_authkey()
    _ensure_process_authkey(authkey)
    QueueManager.register("get_command_queue", callable=get_queue)
    # Register Queue so we can pass it around for replies
    QueueManager.register("Queue", callable=Queue)
    manager = QueueManager(address=address, authkey=authkey)
    return manager


def make_client_manager(
    address: tuple[str, int] = ("127.0.0.1", 50001),
    authkey: bytes | None = None,
) -> QueueManager:
    if authkey is None:
        authkey = _get_default_authkey()
    _ensure_process_authkey(authkey)
    QueueManager.register("get_command_queue")
    QueueManager.register("Queue")
    manager = QueueManager(address=address, authkey=authkey)
    manager.connect()
    return manager


def send_reply(server: Any, reply_queue: Any, result: Any) -> None:
    """Reply to a waiting caller, then drop the server's hold on its reply queue.

    Unpickling the caller's proxy here, in the manager's own process, adds the
    queue to the server's id_to_local_proxy_obj, which multiprocessing never
    clears (CPython gh-103136), so every answered command leaked a queue (#312).
    """
    try:
        reply_queue.put(result)
    finally:
        try:
            server.id_to_local_proxy_obj.pop(reply_queue._token.id, None)
        except Exception:  # noqa: BLE001
            # Best-effort: these are multiprocessing internals.
            pass
