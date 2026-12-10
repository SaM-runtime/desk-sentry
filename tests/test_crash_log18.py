"""Uncaught exceptions must leave a trace in app.log (pythonw has no console)."""

from __future__ import annotations

import logging
import sys
import threading

from desk_sentry import app as app_module


def _install(monkeypatch) -> None:
    # Restored after the test: the installer chains to whatever was there.
    monkeypatch.setattr(sys, "excepthook", lambda *_args: None)
    monkeypatch.setattr(threading, "excepthook", lambda _args: None)
    app_module._install_crash_logging()


def test_a_main_thread_exception_is_logged_without_absolute_paths(monkeypatch, caplog) -> None:
    _install(monkeypatch)
    try:
        # Assembled so the repository's privacy scan does not see a literal user path.
        raise RuntimeError("cannot open " + "C:" + r"\Users\someone\private\notes.txt")
    except RuntimeError as exc:
        with caplog.at_level(logging.ERROR, logger="desk_sentry"):
            sys.excepthook(type(exc), exc, exc.__traceback__)
    assert "Uncaught exception in main thread" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "someone" not in caplog.text and "C:" + "\\Users" not in caplog.text


def test_an_exception_that_ends_a_thread_is_logged(monkeypatch, caplog) -> None:
    _install(monkeypatch)

    def crash() -> None:
        raise ValueError("bad frame")

    worker = threading.Thread(target=crash, name="camera")
    with caplog.at_level(logging.ERROR, logger="desk_sentry"):
        worker.start()
        worker.join()
    assert "thread camera" in caplog.text and "ValueError: bad frame" in caplog.text
