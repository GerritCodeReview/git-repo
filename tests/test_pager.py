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

"""Unittests for the pager.py module."""

from unittest import mock

import pytest

import pager
import wrapper


@pytest.mark.parametrize(
    "stdin, stdout, expected",
    (
        (True, True, True),
        (False, True, False),
        (True, False, False),
        (False, False, False),
    ),
)
def test_run_pager(
    monkeypatch: pytest.MonkeyPatch,
    stdin: bool,
    stdout: bool,
    expected: bool,
) -> None:
    """A pager only starts for a person at both stdin & stdout."""
    monkeypatch.setenv("GIT_PAGER", "less")
    with mock.patch.object(
        wrapper.Wrapper(),
        "is_interactive",
        side_effect={0: stdin, 1: stdout}.__getitem__,
    ), mock.patch.object(pager, "_ForkPager") as fork_pager, mock.patch.object(
        pager, "_PipePager"
    ) as pipe_pager:
        pager.RunPager(mock.Mock())

    assert (fork_pager.called or pipe_pager.called) == expected
