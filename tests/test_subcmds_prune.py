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

"""Unittests for the subcmds/prune.py module."""

import optparse
from typing import List, Tuple
from unittest import mock

import pytest

import git_config
from subcmds import prune


def _parse_args(
    cmd: prune.Prune, *argv: str
) -> Tuple[optparse.Values, List[str]]:
    """Parse and validate options for Prune.Execute."""
    opt, args = cmd.OptionParser.parse_args(["--jobs=1", *argv])
    cmd.CommonValidateOptions(opt, args)
    cmd.ValidateOptions(opt, args)
    return opt, args


def _make_project(
    relpath: str,
    *,
    is_linked: bool = False,
    use_git_worktrees: bool = False,
) -> mock.MagicMock:
    """Create a mock project for Prune tests."""
    proj = mock.MagicMock()
    proj.RelPath.return_value = relpath
    proj.IsLinkedWorktree = is_linked
    proj.use_git_worktrees = use_git_worktrees
    proj.PruneHeads.return_value = []
    return proj


def test_prune_rejects_linked_worktree() -> None:
    """repo prune fails upfront on external linked git worktrees."""
    cmd = prune.Prune()
    linked_proj = _make_project("wt_proj", is_linked=True)
    normal_proj = _make_project("normal_proj")
    cmd.GetProjects = mock.MagicMock(return_value=[linked_proj, normal_proj])
    opt, args = _parse_args(cmd)

    with pytest.raises(prune.Error) as exc_info:
        cmd.Execute(opt, args)

    msg = str(exc_info.value)
    assert "linked git worktrees" in msg
    assert "wt_proj" in msg
    assert "normal_proj" not in msg
    assert "main checkout" in msg
    linked_proj.PruneHeads.assert_not_called()
    normal_proj.PruneHeads.assert_not_called()


def test_prune_allows_repo_managed_worktree() -> None:
    """repo prune still works for repo --worktree projects."""
    cmd = prune.Prune()
    proj = _make_project("repo_wt", is_linked=True, use_git_worktrees=True)
    cmd.GetProjects = mock.MagicMock(return_value=[proj])
    opt, args = _parse_args(cmd)

    cmd.Execute(opt, args)

    proj.PruneHeads.assert_called_once_with()


def test_prune_reports_pending_branches_for_non_linked_project(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """repo prune prints pending branches on a regular project."""
    cmd = prune.Prune()
    proj = _make_project("normal_proj")
    proj.config = git_config.GitConfig.ForUser()
    branch = mock.MagicMock()
    branch.project = proj
    branch.name = "topic"
    branch.current = True
    branch.base_exists = True
    branch.commits = ["abc12345 work"]
    branch.date = "today"
    proj.PruneHeads.return_value = [branch]
    cmd.GetProjects = mock.MagicMock(return_value=[proj])
    opt, args = _parse_args(cmd)

    cmd.Execute(opt, args)

    proj.PruneHeads.assert_called_once_with()
    out = capsys.readouterr().out
    assert "Pending Branches" in out
    assert "project normal_proj/" in out
    assert "topic" in out
