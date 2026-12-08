"""scripts/wait_for_port.sh: the Gateway-socket wait start_engines.sh relies on."""

import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "wait_for_port.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _run(port, timeout_s):
    return subprocess.run(["bash", str(SCRIPT), "127.0.0.1", str(port), str(timeout_s)],
                          capture_output=True, timeout=30)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_returns_zero_when_port_already_open():
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        assert _run(srv.getsockname()[1], 5).returncode == 0


def test_waits_for_port_that_opens_late():
    port = _free_port()
    srv = socket.socket()

    def open_later():
        time.sleep(2)
        srv.bind(("127.0.0.1", port))
        srv.listen()

    t = threading.Thread(target=open_later)
    t.start()
    try:
        assert _run(port, 10).returncode == 0
    finally:
        t.join()
        srv.close()


def test_times_out_nonzero_when_port_never_opens():
    start = time.time()
    assert _run(_free_port(), 2).returncode == 1
    assert time.time() - start < 10
