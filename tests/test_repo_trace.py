# Copyright (C) 2022 The Android Open Source Project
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

"""Unittests for the repo_trace.py module."""

import errno
import os
from pathlib import Path
import sys
from unittest import mock

import pytest

import platform_utils
import repo_trace


_SKIP_CHMOD_RO = pytest.mark.skipif(
    sys.platform == "win32"
    or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="chmod(0o555) does not block writes on Windows or as root",
)


def test_trace_max_size_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check Trace behavior."""
    content = "git chicken"

    # Enable trace for the test, in case users have it disabled.
    monkeypatch.setattr(repo_trace, "_TRACE", True)

    with repo_trace.Trace(content, first_trace=True):
        pass
    first_trace_size = os.path.getsize(repo_trace._TRACE_FILE)

    with repo_trace.Trace(content):
        pass
    assert os.path.getsize(repo_trace._TRACE_FILE) > first_trace_size

    # Check we clear everything if the last chunk is larger than _MAX_SIZE.
    monkeypatch.setattr(repo_trace, "_MAX_SIZE", 0)
    with repo_trace.Trace(content, first_trace=True):
        pass
    assert os.path.getsize(repo_trace._TRACE_FILE) == first_trace_size

    # Check we only clear the chunks we need to.
    new_max = (first_trace_size + 1) / (1024 * 1024)
    monkeypatch.setattr(repo_trace, "_MAX_SIZE", new_max)
    with repo_trace.Trace(content, first_trace=True):
        pass
    assert os.path.getsize(repo_trace._TRACE_FILE) == first_trace_size * 2

    with repo_trace.Trace(content, first_trace=True):
        pass
    assert os.path.getsize(repo_trace._TRACE_FILE) == first_trace_size * 2


@_SKIP_CHMOD_RO
def test_trace_readonly_dir_does_not_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tracing should degrade gracefully when .repo dir is read-only."""
    ro_dir = tmp_path / ".repo"
    ro_dir.mkdir()
    trace_file = str(ro_dir / "TRACE_FILE")
    monkeypatch.setattr(repo_trace, "_TRACE", True)
    monkeypatch.setattr(repo_trace, "_TRACE_FILE", trace_file)
    monkeypatch.setattr(repo_trace, "_FAILED_TRACE_FILE", None)

    ro_dir.chmod(0o555)
    try:
        with repo_trace.Trace("status", first_trace=True):
            with repo_trace.Trace("git status"):
                pass
        assert not os.path.exists(trace_file)
        assert repo_trace._FAILED_TRACE_FILE == trace_file
    finally:
        ro_dir.chmod(0o755)


def test_trace_erofs_disables_file_writes_and_preserves_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """EROFS latches file tracing off after one attempt while keeping stderr."""
    trace_file = str(tmp_path / "TRACE_FILE")
    monkeypatch.setattr(repo_trace, "_TRACE", True)
    monkeypatch.setattr(repo_trace, "_TRACE_TO_STDERR", True)
    monkeypatch.setattr(repo_trace, "_TRACE_FILE", trace_file)
    monkeypatch.setattr(repo_trace, "_FAILED_TRACE_FILE", None)

    erofs = OSError(errno.EROFS, "Read-only file system", trace_file)
    with mock.patch("builtins.open", side_effect=erofs) as mock_open:
        with repo_trace.Trace("first"):
            pass
        with repo_trace.Trace("second"):
            pass

    assert mock_open.call_count == 1
    assert repo_trace._FAILED_TRACE_FILE == trace_file
    stderr = capsys.readouterr().err
    assert "START:" in stderr
    assert "END:" in stderr
    assert ":first" in stderr
    assert ":second" in stderr


@_SKIP_CHMOD_RO
def test_clear_old_traces_readonly_dir_does_not_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rotating an oversized TRACE_FILE in a read-only dir must not crash."""
    ro_dir = tmp_path / ".repo"
    ro_dir.mkdir()
    trace_path = ro_dir / "TRACE_FILE"
    original = f"PID: 1 START: 1 :{repo_trace._NEW_COMMAND_SEP} old\n"
    trace_path.write_text(original)
    trace_file = str(trace_path)

    monkeypatch.setattr(repo_trace, "_TRACE", True)
    monkeypatch.setattr(repo_trace, "_TRACE_FILE", trace_file)
    monkeypatch.setattr(repo_trace, "_FAILED_TRACE_FILE", None)
    monkeypatch.setattr(repo_trace, "_MAX_SIZE", 0)

    ro_dir.chmod(0o555)
    try:
        with repo_trace.Trace("status", first_trace=True):
            pass
        assert list(ro_dir.iterdir()) == [trace_path]
        assert trace_path.read_text() == original
        assert repo_trace._FAILED_TRACE_FILE == trace_file
    finally:
        ro_dir.chmod(0o755)


def test_clear_old_traces_rename_error_cleans_up_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failed rename during trace rotation cleans up the temp file."""
    trace_path = tmp_path / "TRACE_FILE"
    trace_path.write_text(
        f"PID: 1 START: 1 :{repo_trace._NEW_COMMAND_SEP} old\n"
    )
    trace_file = str(trace_path)

    monkeypatch.setattr(repo_trace, "_TRACE", True)
    monkeypatch.setattr(repo_trace, "_TRACE_FILE", trace_file)
    monkeypatch.setattr(repo_trace, "_FAILED_TRACE_FILE", None)
    monkeypatch.setattr(repo_trace, "_MAX_SIZE", 0)

    enospc = OSError(errno.ENOSPC, "No space left on device")
    with mock.patch.object(platform_utils, "rename", side_effect=enospc):
        with repo_trace.Trace("status", first_trace=True):
            pass

    assert list(tmp_path.iterdir()) == [trace_path]
    assert repo_trace._FAILED_TRACE_FILE == trace_file


@_SKIP_CHMOD_RO
def test_trace_recovers_for_new_trace_file_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An OSError on one path does not disable tracing on a writable path."""
    ro_dir = tmp_path / "ro"
    ro_dir.mkdir()
    ro_trace = str(ro_dir / "TRACE_FILE")
    rw_trace = tmp_path / "rw" / "TRACE_FILE"
    rw_trace.parent.mkdir()

    monkeypatch.setattr(repo_trace, "_TRACE", True)
    monkeypatch.setattr(repo_trace, "_TRACE_FILE", ro_trace)
    monkeypatch.setattr(repo_trace, "_FAILED_TRACE_FILE", None)

    ro_dir.chmod(0o555)
    try:
        with repo_trace.Trace("ro-cmd"):
            pass
        assert repo_trace._FAILED_TRACE_FILE == ro_trace

        monkeypatch.setattr(repo_trace, "_TRACE_FILE", str(rw_trace))
        with repo_trace.Trace("rw-cmd"):
            pass
        content = rw_trace.read_text()
        assert "START:" in content
        assert "END:" in content
        assert ":rw-cmd" in content
    finally:
        ro_dir.chmod(0o755)
