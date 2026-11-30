"""Behaviour that must hold on Windows as well as POSIX: pipes, text encoding and the browser lock."""
import io
import json
import signal
import subprocess
import sys
import time

import pytest

from rsrc import cli, proc
from rsrc.channels.x import browser


def child(code):
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def test_threaded_reader_returns_both_streams_as_utf8():
    out, err = proc._communicate_threads(
        child("import sys; sys.stdout.buffer.write('caf\\u00e9 \\u2713\\r\\n'.encode()); sys.stderr.write('warn')"),
        10, 1024)
    assert (out, err) == ("café ✓\n", "warn")


def test_threaded_reader_stops_one_byte_past_the_limit():
    c = child("import sys; sys.stdout.write('x' * 5000); sys.stdout.flush(); import time; time.sleep(5)")
    with pytest.raises(proc.Overflow):
        proc._communicate_threads(c, 10, 100)
    c.kill()
    c.communicate()


def test_threaded_reader_times_out_on_a_silent_child():
    c = child("import time; time.sleep(5)")
    with pytest.raises(subprocess.TimeoutExpired):
        proc._communicate_threads(c, 0.3, 100)
    c.kill()
    c.communicate()


def test_run_kills_a_child_past_its_timeout():
    with pytest.raises(proc.Timeout):
        proc.run([sys.executable, "-c", "import time; time.sleep(5)"], 0.5)


def test_run_decodes_text_output_as_utf8_whatever_the_locale():
    result = proc.run([sys.executable, "-c", "import sys; sys.stdout.buffer.write('\\u00fc\\u4e2d'.encode())"], 10)
    assert result.stdout == "ü中"


@pytest.mark.parametrize("child_waits", [True, False])
@pytest.mark.parametrize("stdout_limit", [None, 1000])
def test_a_timeout_also_ends_a_grandchild_holding_the_pipes(child_waits, stdout_limit, tmp_path):
    started, lived = tmp_path / "grandchild-started", tmp_path / "grandchild-lived"
    grandchild = (f"import time; open({str(started)!r}, 'w').close(); time.sleep(2); "
                  f"open({str(lived)!r}, 'w').close(); time.sleep(30)")
    code = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {grandchild!r}])"
    if child_waits:
        code += "; import time; time.sleep(30)"
    begun = time.monotonic()
    with pytest.raises(proc.Timeout):
        proc.run([sys.executable, "-c", code], 1, stdout_limit=stdout_limit)
    assert time.monotonic() - begun < 10
    # Wait until a live grandchild would have written, counted from when it actually started.
    time.sleep(max(0.0, started.stat().st_mtime + 2.5 - time.time()))
    assert not lived.exists()


HARNESS = """
import signal, sys, time
from rsrc import proc
signal.signal(getattr(signal, "SIGBREAK", signal.SIGINT), signal.default_int_handler)
child = "import sys, time; open(sys.argv[1], 'w').close(); time.sleep(30)"
limit = None if sys.argv[2] == "none" else int(sys.argv[2])
try:
    proc.run([sys.executable, "-c", child, sys.argv[1]], 30, stdout_limit=limit)
except KeyboardInterrupt:
    sys.exit(42)
"""


@pytest.mark.parametrize("stdout_limit", ["none", "1000"])
def test_an_interrupt_ends_a_run_long_before_its_timeout(stdout_limit, tmp_path):
    """Windows does not break a blocking wait for Ctrl+C, so proc.run must wait in slices there."""
    ready = tmp_path / "child-running"
    windows = sys.platform == "win32"
    harness = subprocess.Popen([sys.executable, "-c", HARNESS, str(ready), stdout_limit],
                               creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if windows else 0)
    try:
        deadline = time.monotonic() + 20
        while not ready.exists():
            assert time.monotonic() < deadline and harness.poll() is None
            time.sleep(0.05)
        time.sleep(0.3)  # into proc.run's wait
        sent = time.monotonic()
        harness.send_signal(signal.CTRL_BREAK_EVENT if windows else signal.SIGINT)
        assert harness.wait(10) == 42
        assert time.monotonic() - sent < 3
    finally:
        harness.kill()
        harness.wait()


def test_envelope_is_utf8_even_when_stdout_is_a_legacy_codepage(monkeypatch):
    raw = io.BytesIO()
    stdout = io.TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", stdout)
    cli.print_envelope({"text": "中文 ✓"})
    assert json.loads(raw.getvalue().decode("utf-8")) == {"text": "中文 ✓"}


def test_browser_lock_refuses_a_second_holder(tmp_path):
    path = tmp_path / "x-copper.lock"
    with path.open("a") as first, path.open("a") as second:
        browser._lock(first)
        with pytest.raises((BlockingIOError, PermissionError)):
            browser._lock(second)


def _searcher(tmp_path, monkeypatch, sleep):
    from types import SimpleNamespace
    monkeypatch.setenv("HOME", str(tmp_path))
    ctx = SimpleNamespace(environ={"XDG_CACHE_HOME": str(tmp_path)}, sleep=sleep, runner=None)
    return browser.Searcher(None, ctx)


def test_second_browser_x_command_waits_its_turn(tmp_path, monkeypatch):
    (tmp_path / ".cache/rsrc").mkdir(parents=True)
    holder = (tmp_path / ".cache/rsrc/x-copper.lock").open("a")
    browser._lock(holder)
    pauses = []

    def sleep(seconds):
        pauses.append(seconds)
        if len(pauses) == 3:
            holder.close()  # the first command finishes

    searcher = _searcher(tmp_path, monkeypatch, sleep)
    with searcher:
        assert len(pauses) == 3


def test_browser_x_command_gives_up_after_the_lock_wait(tmp_path, monkeypatch):
    (tmp_path / ".cache/rsrc").mkdir(parents=True)
    with (tmp_path / ".cache/rsrc/x-copper.lock").open("a") as holder:
        browser._lock(holder)
        searcher = _searcher(tmp_path, monkeypatch, lambda seconds: None)
        with pytest.raises(browser.BrowserError) as caught:
            searcher.__enter__()
        assert caught.value.code == "timeout"
