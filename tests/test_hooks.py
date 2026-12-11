# Copyright (C) 2019 The Android Open Source Project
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

"""Unittests for the hooks.py module."""

import io
import os
from pathlib import Path
import subprocess
import sys
from unittest import mock

import pytest

import git_config
import hooks
import project


@pytest.mark.parametrize(
    "data",
    (
        "",
        "#\n# foo\n",
        "# Bad shebang in script\n#!/foo\n",
    ),
)
def test_no_shebang(data: str) -> None:
    """Lines w/out shebangs should be rejected."""
    assert hooks.RepoHook._ExtractInterpFromShebang(data) is None


@pytest.mark.parametrize(
    "shebang, interp",
    (
        ("#!/foo", "/foo"),
        ("#! /foo", "/foo"),
        ("#!/bin/foo ", "/bin/foo"),
        ("#! /usr/foo ", "/usr/foo"),
        ("#! /usr/foo -args", "/usr/foo"),
    ),
)
def test_direct_interp(shebang: str, interp: str) -> None:
    """Lines whose shebang points directly to the interpreter."""
    assert hooks.RepoHook._ExtractInterpFromShebang(shebang) == interp


@pytest.mark.parametrize(
    "shebang, interp",
    (
        ("#!/usr/bin/env foo", "foo"),
        ("#!/bin/env foo", "foo"),
        ("#! /bin/env /bin/foo ", "/bin/foo"),
    ),
)
def test_env_interp(shebang: str, interp: str) -> None:
    """Lines whose shebang launches through `env`."""
    assert hooks.RepoHook._ExtractInterpFromShebang(shebang) == interp


def test_post_sync_argument_validation() -> None:
    """Test that post-sync hook requires exact API arguments."""

    class FakeProject:

        def __init__(self):
            self.worktree = "/some/path"
            self.enabled_repo_hooks = ["post-sync"]

    hook = hooks.RepoHook(
        hook_type="post-sync",
        hooks_project=FakeProject(),
        repo_topdir="/topdir",
        manifest_url="https://gerrit",
        allow_all_hooks=True,
    )

    old_stderr = sys.stderr
    sys.stderr = io.StringIO()

    try:
        # Call with missing arg `sync_duration_seconds`
        res = hook.Run(repo_topdir="/topdir")
        assert res is False
        assert "hook 'post-sync' called incorrectly" in sys.stderr.getvalue()

        # Mock _CheckHook and _ExecuteHook to test success path
        hook._CheckHook = lambda: None

        executed_kwargs = {}

        def fake_execute(**kw):
            executed_kwargs.update(kw)

        hook._ExecuteHook = fake_execute

        res = hook.Run(repo_topdir="/topdir", sync_duration_seconds=12.345)
        assert res is True
        assert executed_kwargs.get("sync_duration_seconds") == 12.345

    finally:
        sys.stderr = old_stderr


@pytest.mark.parametrize("yes_val", (True, False))
def test_repo_upload_yes_arg(tmp_path: Path, yes_val: bool) -> None:
    """Test that yes is passed in kwargs during hook execution."""

    class FakeProject:
        def __init__(self, worktree: str) -> None:
            self.worktree = worktree
            self.enabled_repo_hooks = ["pre-upload"]
            self.config = None

    hook_file = tmp_path / "pre-upload.py"

    hook_content = """
def main(project_list, **kwargs):
    project_list.append(kwargs.get("yes"))
"""
    hook_file.write_text(hook_content)

    hook = hooks.RepoHook(
        hook_type="pre-upload",
        hooks_project=FakeProject(str(tmp_path)),
        repo_topdir=str(tmp_path),
        manifest_url="https://gerrit",
        allow_all_hooks=True,
        yes=yes_val,
    )

    project_list = []
    res = hook.Run(project_list=project_list, worktree_list=[])

    assert res is True
    assert project_list == [yes_val]


@pytest.mark.parametrize("fix_val", (True, False))
def test_repo_upload_fix_arg(tmp_path: Path, fix_val: bool) -> None:
    """Test that fix is passed in kwargs during hook execution."""

    class FakeProject:
        def __init__(self, worktree: str) -> None:
            self.worktree = worktree
            self.enabled_repo_hooks = ["pre-upload"]
            self.config = None

    hook_file = tmp_path / "pre-upload.py"

    hook_content = """
def main(project_list, **kwargs):
    project_list.append(kwargs.get("fix"))
"""
    hook_file.write_text(hook_content)

    hook = hooks.RepoHook(
        hook_type="pre-upload",
        hooks_project=FakeProject(str(tmp_path)),
        repo_topdir=str(tmp_path),
        manifest_url="https://gerrit",
        allow_all_hooks=True,
        fix=fix_val,
    )

    project_list = []
    res = hook.Run(project_list=project_list, worktree_list=[])

    assert res is True
    assert project_list == [fix_val]


def test_from_subcmd_without_fix_option() -> None:
    """Test that FromSubcmd works when opt does not have fix attribute."""

    class Remote:
        url = "https://gerrit"

    class FakeManifest:
        repo_hooks_project = None
        topdir = "/fake/topdir"

        class manifestProject:
            @staticmethod
            def GetRemote(name: str) -> "Remote":
                return Remote()

        class contactinfo:
            bugurl = "https://bugs"

    class FakeOpt:
        bypass_hooks = False
        allow_all_hooks = False
        ignore_hooks = False

    hook = hooks.RepoHook.FromSubcmd(FakeManifest(), FakeOpt(), "post-sync")
    assert hook._fix is False


def test_pre_upload_hook_with_linked_worktree(tmp_path: Path) -> None:
    """RepoHook reads hash and runs scripts from a linked worktree."""
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": "Test User",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test User",
            "GIT_COMMITTER_EMAIL": "test@example.com",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        }
    )

    def run_git(cwd: Path, *args: str) -> str:
        res = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        return res.stdout.strip()

    main_hooks = tmp_path / "main-hooks"
    main_hooks.mkdir()
    run_git(main_hooks, "init", "-b", "main")
    (main_hooks / "pre-upload.py").write_text(
        "def main(project_list, worktree_list, **kwargs):\n"
        "    raise AssertionError('should not run main checkout hook')\n"
    )
    run_git(main_hooks, "add", "pre-upload.py")
    run_git(main_hooks, "commit", "-m", "main hook")
    main_sha = run_git(main_hooks, "rev-parse", "HEAD")

    wt_hooks = tmp_path / "wt-hooks"
    run_git(main_hooks, "worktree", "add", "-b", "wt-hooks", str(wt_hooks))
    marker = tmp_path / "recorded.txt"
    (wt_hooks / "pre-upload.py").write_text(
        "from pathlib import Path\n"
        "def main(project_list, worktree_list, **kwargs):\n"
        f"    Path({str(marker)!r}).write_text(','.join(worktree_list))\n"
    )
    run_git(wt_hooks, "add", "pre-upload.py")
    run_git(wt_hooks, "commit", "-m", "wt hook")
    wt_sha = run_git(wt_hooks, "rev-parse", "HEAD")
    assert wt_sha != main_sha

    manifest = mock.MagicMock()
    manifest.IsMirror = False
    manifest.is_multimanifest = False
    manifest.topdir = str(tmp_path)
    manifest.globalConfig = git_config.GitConfig.ForUser()
    manifest.manifestProject.use_local_gitdirs = False
    manifest.manifestProject.reproject_cmd = None
    manifest.manifestProject.config.GetBoolean.return_value = False

    remote = mock.MagicMock()
    remote.name = "origin"
    remote.url = "http://example.com/hooks"

    hooks_proj = project.Project(
        manifest=manifest,
        name="hooks",
        remote=remote,
        gitdir=str(main_hooks / ".git"),
        objdir=str(main_hooks / ".git"),
        worktree=str(wt_hooks),
        relpath="wt-hooks",
        revisionExpr="refs/heads/main",
        revisionId=None,
    )
    hooks_proj.enabled_repo_hooks = ["pre-upload"]

    hook = hooks.RepoHook(
        hook_type="pre-upload",
        hooks_project=hooks_proj,
        repo_topdir=str(tmp_path),
        manifest_url="http://example.com/manifest",
        allow_all_hooks=True,
    )
    assert hook._GetHash() == wt_sha

    target_wt = str(tmp_path / "target-wt")
    assert hook.Run(project_list=["proj"], worktree_list=[target_wt]) is True
    assert marker.read_text() == target_wt
