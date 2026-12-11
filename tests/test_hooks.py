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

import builtins
import io
import os
from pathlib import Path
import subprocess
import sys
from typing import Optional, Type
from unittest import mock

import pytest

import error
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


def _unapproved_hook(
    hook_type: str, approved: Optional[str] = None, **kwargs: bool
) -> hooks.RepoHook:
    """Return a hook that takes approval.

    Args:
        hook_type: The type of the hook.
        approved: The manifest URL that a person approved hooks from before,
            if any.  The hook is from another one.
        kwargs: Other arguments for the hook.
    """
    project = mock.Mock(worktree="/hooks", enabled_repo_hooks=[hook_type])
    project.config.GetString.return_value = approved
    return hooks.RepoHook(
        hook_type=hook_type,
        hooks_project=project,
        repo_topdir="/topdir",
        manifest_url="https://example.com/manifest",
        **kwargs,
    )


@pytest.mark.parametrize("tty", (True, False))
@pytest.mark.parametrize(
    "abort_if_user_denies, ignore_hooks, raises, stderr",
    (
        # A required hook, as for `repo upload`: stop, and name both options.
        (
            True,
            False,
            error.NonInteractiveError,
            "error: repo does not ask questions in an agent session, so the "
            "pre-upload hook from https://example.com/manifest was not "
            "approved.\n"
            "hint: Pass --verify to run the hook, or --no-verify to skip it.\n",
        ),
        # --ignore-hooks: as when a person says no, which Run() carries on
        # from.
        (True, True, error.HookError, ""),
        # An optional hook, as for `repo sync`: skip it, and say so.
        (
            False,
            False,
            None,
            "note: skipped the pre-upload hook from "
            "https://example.com/manifest, because repo does not ask "
            "questions in an agent session.\n",
        ),
    ),
)
def test_hook_approval_in_agent_session(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    tty: bool,
    abort_if_user_denies: bool,
    ignore_hooks: bool,
    raises: Optional[Type[Exception]],
    stderr: str,
) -> None:
    """Nobody is asked to approve a hook in an agent session, tty or not."""
    monkeypatch.setenv("REPO_NON_INTERACTIVE", "1")
    hook = _unapproved_hook(
        "pre-upload",
        abort_if_user_denies=abort_if_user_denies,
        ignore_hooks=ignore_hooks,
    )

    with mock.patch.object(
        sys.stdout, "isatty", return_value=tty
    ), mock.patch.object(builtins, "input") as ask:
        if raises:
            with pytest.raises(raises):
                hook._CheckForHookApproval()
        else:
            assert hook._CheckForHookApproval() is False

    assert not ask.called
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", stderr)


@pytest.mark.parametrize(
    "approved, fix, hint",
    (
        (
            None,
            False,
            "Pass --verify to run the hook, or --no-verify to skip it.",
        ),
        # --no-verify cannot go with --fix.
        (None, True, "Pass --verify to run the hook."),
        # A person approved hooks from another manifest before: say what
        # changed, as the question to a person does.
        (
            "https://example.com/other",
            False,
            "Manifest URL has changed since pre-upload was allowed.  Pass "
            "--verify to run the hook, or --no-verify to skip it.",
        ),
        (
            "https://example.com/other",
            True,
            "Manifest URL has changed since pre-upload was allowed.  Pass "
            "--verify to run the hook.",
        ),
    ),
)
def test_hook_approval_hint_in_agent_session(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    approved: Optional[str],
    fix: bool,
    hint: str,
) -> None:
    """The stop says why approval is due again & what goes with --fix."""
    monkeypatch.setenv("REPO_NON_INTERACTIVE", "1")
    hook = _unapproved_hook(
        "pre-upload", approved=approved, abort_if_user_denies=True, fix=fix
    )

    with pytest.raises(error.NonInteractiveError):
        hook._CheckForHookApproval()

    assert capsys.readouterr().err == (
        "error: repo does not ask questions in an agent session, so the "
        "pre-upload hook from https://example.com/manifest was not "
        f"approved.\nhint: {hint}\n"
    )


@pytest.mark.parametrize(
    "tty, answer, abort_if_user_denies, approved",
    (
        (True, "yes", True, True),
        (True, "no", True, None),
        (True, "no", False, False),
        # No terminal: nobody is asked.
        (False, None, True, None),
        (False, None, False, False),
    ),
)
def test_hook_approval(
    capsys: pytest.CaptureFixture,
    tty: bool,
    answer: Optional[str],
    abort_if_user_denies: bool,
    approved: Optional[bool],
) -> None:
    """Outside of an agent session, a person at the terminal is asked."""
    hook = _unapproved_hook(
        "pre-upload", abort_if_user_denies=abort_if_user_denies
    )

    with mock.patch.object(
        sys.stdout, "isatty", return_value=tty
    ), mock.patch.object(builtins, "input", return_value=answer) as ask:
        if approved is None:
            with pytest.raises(
                error.HookError,
                match="You must allow the pre-upload hook or use --no-verify.",
            ):
                hook._CheckForHookApproval()
        else:
            assert hook._CheckForHookApproval() is approved

    assert ask.called == tty
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "approved, expected",
    (
        # What a person approved before still holds ...
        ("https://example.com/manifest", True),
        # ... but not for hooks from somewhere else.
        ("https://example.com/other", False),
    ),
)
def test_hook_prior_approval_in_agent_session(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    approved: str,
    expected: bool,
) -> None:
    """An agent session takes the approval that is there, and asks for none."""
    monkeypatch.setenv("REPO_NON_INTERACTIVE", "1")
    hook = _unapproved_hook("post-sync", approved=approved)

    with mock.patch.object(builtins, "input") as ask:
        assert hook._CheckForHookApproval() is expected

    assert not ask.called
    assert ("note: skipped the post-sync hook" in capsys.readouterr().err) == (
        not expected
    )


@pytest.mark.parametrize("ignore_hooks", (False, True))
def test_run_required_hook_in_agent_session(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    ignore_hooks: bool,
) -> None:
    """Without approval, Run() stops, or goes on without the hook if told to."""
    monkeypatch.setenv("REPO_NON_INTERACTIVE", "1")
    hook = _unapproved_hook(
        "pre-upload", abort_if_user_denies=True, ignore_hooks=ignore_hooks
    )

    with mock.patch.object(hook, "_CheckHook"), mock.patch.object(
        hook, "_ExecuteHook"
    ) as execute:
        if ignore_hooks:
            assert hook.Run(project_list=[], worktree_list=[]) is True
        else:
            with pytest.raises(error.NonInteractiveError):
                hook.Run(project_list=[], worktree_list=[])

    execute.assert_not_called()
    assert ("continuing anyways" in capsys.readouterr().err) == ignore_hooks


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
