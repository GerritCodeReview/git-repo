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

"""Unittests for the subcmds/stage.py module."""

from unittest import mock

import pytest

import error
from subcmds import stage


@pytest.mark.usefixtures("agent_session")
def test_interactive_in_agent_session(capsys: pytest.CaptureFixture) -> None:
    """--interactive asks which files to stage, so it stops before that."""
    cmd = stage.Stage()
    cmd.GetProjects = mock.MagicMock()
    opt, args = cmd.OptionParser.parse_args(["--interactive"])

    with pytest.raises(error.NonInteractiveError):
        cmd.Execute(opt, args)

    cmd.GetProjects.assert_not_called()
    assert capsys.readouterr().err == (
        "error: repo does not ask questions in an agent session, so nothing "
        "was staged.\n"
        "hint: --interactive takes a person.  Stage files with `git add` in "
        "the projects instead.\n"
    )
