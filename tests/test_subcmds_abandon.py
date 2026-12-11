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

"""Unittests for the subcmds/abandon.py module."""

import optparse
from typing import List, Tuple
from unittest import mock

import pytest

from subcmds import abandon


def _parse_args(
    cmd: abandon.Abandon, *argv: str
) -> Tuple[optparse.Values, List[str]]:
    """Parse and validate options for Abandon.Execute."""
    opt, args = cmd.OptionParser.parse_args(["--jobs=1", "--quiet", *argv])
    cmd.CommonValidateOptions(opt, args)
    cmd.ValidateOptions(opt, args)
    return opt, args


def _make_project(
    relpath: str,
    *,
    is_linked: bool = False,
    use_git_worktrees: bool = False,
) -> mock.MagicMock:
    """Create a mock project for Abandon tests."""
    proj = mock.MagicMock()
    proj.RelPath.return_value = relpath
    proj.IsLinkedWorktree = is_linked
    proj.use_git_worktrees = use_git_worktrees
    proj.AbandonBranch.return_value = True
    proj.GetBranches.return_value = {"topic": mock.MagicMock()}
    return proj


@pytest.mark.parametrize("argv", [["topic"], ["--all"]])
def test_abandon_rejects_linked_worktree(argv: List[str]) -> None:
    """repo abandon fails upfront on external linked git worktrees."""
    cmd = abandon.Abandon()
    linked_proj = _make_project("wt_proj", is_linked=True)
    normal_proj = _make_project("normal_proj")
    cmd.GetProjects = mock.MagicMock(return_value=[linked_proj, normal_proj])
    opt, args = _parse_args(cmd, *argv)

    with pytest.raises(abandon.AbandonError) as exc_info:
        cmd.Execute(opt, args)

    msg = str(exc_info.value)
    assert "linked git worktrees" in msg
    assert "wt_proj" in msg
    assert "normal_proj" not in msg
    assert "main checkout" in msg
    linked_proj.AbandonBranch.assert_not_called()
    normal_proj.AbandonBranch.assert_not_called()


def test_abandon_allows_repo_managed_worktree() -> None:
    """repo abandon still works for repo --worktree projects."""
    cmd = abandon.Abandon()
    proj = _make_project("repo_wt", is_linked=True, use_git_worktrees=True)
    cmd.GetProjects = mock.MagicMock(return_value=[proj])
    opt, args = _parse_args(cmd, "topic")

    cmd.Execute(opt, args)

    proj.AbandonBranch.assert_called_once_with("topic")


def test_abandon_allows_non_linked_project() -> None:
    """repo abandon succeeds on a regular project."""
    cmd = abandon.Abandon()
    proj = _make_project("normal_proj")
    cmd.GetProjects = mock.MagicMock(return_value=[proj])
    opt, args = _parse_args(cmd, "topic")

    cmd.Execute(opt, args)

    proj.AbandonBranch.assert_called_once_with("topic")
