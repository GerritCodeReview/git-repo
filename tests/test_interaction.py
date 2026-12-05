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

"""Unittests for the interaction.py module."""

import contextlib
import functools
import sys
from typing import Callable
from unittest import mock

import pytest

import error
import interaction


@pytest.fixture
def agent_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the test in an agent session."""
    monkeypatch.setenv("REPO_NON_INTERACTIVE", "1")


@pytest.mark.usefixtures("agent_session")
def test_require_person_in_agent_session(
    capsys: pytest.CaptureFixture,
) -> None:
    """A step that takes a person stops a command in an agent session."""
    with pytest.raises(error.NonInteractiveError) as excinfo:
        interaction.require_person(
            "nothing was uploaded", hint="To upload, pass --yes."
        )

    assert excinfo.value.exit_code == 1
    # The message is printed here, so main.py is to add nothing to it.
    assert isinstance(excinfo.value, error.SilentRepoExitError)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "error: repo does not ask questions in an agent session, so nothing "
        "was uploaded.\n"
        "hint: To upload, pass --yes.\n"
    )


@pytest.mark.usefixtures("agent_session")
def test_note_skipped_in_agent_session(
    capsys: pytest.CaptureFixture,
) -> None:
    """An agent session says which questions it went without."""
    interaction.note_skipped("the color question")

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "note: skipped the color question, because repo does not ask "
        "questions in an agent session.\n"
    )


FUNCTIONS = (
    pytest.param(
        functools.partial(
            interaction.require_person,
            "nothing was uploaded",
            hint="Pass --yes.",
        ),
        id="require_person",
    ),
    pytest.param(
        functools.partial(interaction.note_skipped, "the color question"),
        id="note_skipped",
    ),
)


@pytest.mark.parametrize("func", FUNCTIONS)
def test_outside_of_agent_session(
    capsys: pytest.CaptureFixture, func: Callable[[], None]
) -> None:
    """Nothing changes for people & scripts: repo goes on to ask."""
    func()

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


@pytest.mark.usefixtures("agent_session")
@pytest.mark.parametrize("func", FUNCTIONS)
def test_output_order(
    monkeypatch: pytest.MonkeyPatch, func: Callable[[], None]
) -> None:
    """The message is in order with the rest of the output, even if buffered.

    That takes what the command printed so far to be written out first, and
    then the message.
    """
    streams = mock.Mock()
    monkeypatch.setattr(sys, "stdout", streams.stdout)
    monkeypatch.setattr(sys, "stderr", streams.stderr)

    with contextlib.suppress(error.NonInteractiveError):
        func()

    calls = [name for name, _, _ in streams.mock_calls]
    assert calls[:2] == ["stdout.flush", "stderr.write"]
    assert calls[-1] == "stderr.flush"
    assert "stdout.write" not in calls
