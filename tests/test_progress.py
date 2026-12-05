# Copyright (C) 2026 The Android Open Source Project
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unittests for the progress.py module."""

import io
import re
import time
from unittest import mock

import pytest

import progress
import repo_trace
import wrapper


# What the tests below draw, as regular expressions.
_HALF = r"\rSyncing: 50% \(1/2\) foo\x1b\[K"
_DONE = r"\rSyncing:  50% \(1/2\), done in [0-9.]+s\x1b\[K\n"


@pytest.mark.parametrize(
    "can_redraw, quiet, trace_to_stderr, expected",
    (
        # The message takes the place of the progress line, which moves down.
        pytest.param(
            True,
            False,
            False,
            _HALF + r"\r\x1b\[2Knote\n" + _HALF + _DONE,
            id="redraws",
        ),
        # Nothing draws progress here, but the message is still printed.
        pytest.param(False, False, False, r"note\n", id="no-redraws"),
        pytest.param(True, True, False, r"note\n", id="quiet"),
        pytest.param(True, False, True, r"note\n", id="trace-to-stderr"),
    ),
)
def test_display_message(
    monkeypatch: pytest.MonkeyPatch,
    can_redraw: bool,
    quiet: bool,
    trace_to_stderr: bool,
    expected: str,
) -> None:
    """Messages are printed whether or not progress is drawn around them."""
    stderr = io.StringIO()
    monkeypatch.setattr(progress, "_STDERR", stderr)

    with mock.patch.object(
        repo_trace, "IsTraceToStderr", return_value=trace_to_stderr
    ), mock.patch.object(
        wrapper.Wrapper(), "can_redraw", return_value=can_redraw
    ) as mock_can_redraw:
        pm = progress.Progress("Syncing", 2, delay=False, quiet=quiet)
        pm.update(msg="foo")
        pm.display_message("note")
        pm.end()

    # Progress goes to stderr, so that is the stream that has to redraw.
    mock_can_redraw.assert_called_once_with(stderr)
    assert re.fullmatch(expected, stderr.getvalue()), repr(stderr.getvalue())


@pytest.mark.parametrize(
    "delay, updates, ends, expected",
    (
        pytest.param(True, True, False, r"note\n", id="not-drawn-yet"),
        pytest.param(False, False, False, r"note\n", id="no-update-yet"),
        pytest.param(False, True, True, _HALF + _DONE + r"note\n", id="ended"),
    ),
)
def test_display_message_without_progress_line(
    monkeypatch: pytest.MonkeyPatch,
    delay: bool,
    updates: bool,
    ends: bool,
    expected: str,
) -> None:
    """Messages only replace a progress line that is there."""
    stderr = io.StringIO()
    monkeypatch.setattr(progress, "_STDERR", stderr)
    monkeypatch.setattr(repo_trace, "IsTraceToStderr", lambda: False)
    # The clock stands still, so that a progress line that is not drawn at
    # once does not get drawn while the test runs.
    monkeypatch.setattr(time, "time", lambda: 0.0)

    with mock.patch.object(wrapper.Wrapper(), "can_redraw", return_value=True):
        pm = progress.Progress("Syncing", 2, delay=delay)
        if updates:
            pm.update(msg="foo")
        if ends:
            pm.end()
        pm.display_message("note")

    assert re.fullmatch(expected, stderr.getvalue()), repr(stderr.getvalue())


@pytest.mark.parametrize(
    "can_redraw, quiet, trace_to_stderr, expected",
    (
        pytest.param(True, False, False, True, id="redraws"),
        pytest.param(False, False, False, False, id="no-redraws"),
        pytest.param(True, True, False, False, id="quiet"),
        pytest.param(True, False, True, False, id="trace-to-stderr"),
    ),
)
def test_elapsed_time_thread(
    monkeypatch: pytest.MonkeyPatch,
    can_redraw: bool,
    quiet: bool,
    trace_to_stderr: bool,
    expected: bool,
) -> None:
    """The thread that redraws the elapsed time only runs if it is drawn."""
    monkeypatch.setattr(progress, "_STDERR", io.StringIO())

    with mock.patch.object(
        repo_trace, "IsTraceToStderr", return_value=trace_to_stderr
    ), mock.patch.object(
        wrapper.Wrapper(), "can_redraw", return_value=can_redraw
    ):
        pm = progress.Progress("Syncing", 2, quiet=quiet, show_elapsed=True)
        try:
            assert pm._update_thread.is_alive() == expected
        finally:
            pm.end()
            # The thread is to be done before the patches are gone.
            if pm._update_thread.ident is not None:
                pm._update_thread.join(timeout=5)
        assert not pm._update_thread.is_alive()
