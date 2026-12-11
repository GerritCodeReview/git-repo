# Copyright (C) 2023 The Android Open Source Project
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

"""Unittests for the subcmds/upload.py module."""

import builtins
import sys
from typing import Iterator, List, Optional, Tuple, Type
from unittest import mock

import pytest

import editor
import error
import git_superproject
from subcmds import upload


class UnexpectedError(Exception):
    """An exception not expected by upload command."""


# A stub people list (reviewers, cc).
_STUB_PEOPLE = ([], [])


@pytest.fixture
def cmd() -> Iterator[upload.Upload]:
    """Fixture to provide an Upload command instance with mocked methods."""
    cmd = upload.Upload()
    with mock.patch.object(
        cmd, "_AppendAutoList", return_value=None
    ), mock.patch.object(cmd, "git_event_log"):
        yield cmd


def test_UploadAndReport_UploadError(cmd: upload.Upload) -> None:
    """Check UploadExitError raised when UploadError encountered."""
    opt, _ = cmd.OptionParser.parse_args([])
    with mock.patch.object(
        cmd, "_UploadBranch", side_effect=error.UploadError("")
    ):
        with pytest.raises(upload.UploadExitError):
            cmd._UploadAndReport(opt, [mock.MagicMock()], _STUB_PEOPLE)


def test_UploadAndReport_GitError(cmd: upload.Upload) -> None:
    """Check UploadExitError raised when GitError encountered."""
    opt, _ = cmd.OptionParser.parse_args([])
    with mock.patch.object(
        cmd, "_UploadBranch", side_effect=error.GitError("")
    ):
        with pytest.raises(upload.UploadExitError):
            cmd._UploadAndReport(opt, [mock.MagicMock()], _STUB_PEOPLE)


def test_UploadAndReport_UnhandledError(cmd: upload.Upload) -> None:
    """Check UnexpectedError passed through."""
    opt, _ = cmd.OptionParser.parse_args([])
    with mock.patch.object(cmd, "_UploadBranch", side_effect=UnexpectedError):
        with pytest.raises(UnexpectedError):
            cmd._UploadAndReport(opt, [mock.MagicMock()], _STUB_PEOPLE)


def test_GetMergeBranch_explicit_branch(cmd: upload.Upload) -> None:
    """Verify _GetMergeBranch reads branch.merge for explicit local_branch."""
    mock_project = mock.MagicMock()
    mock_branch = mock.MagicMock()
    mock_branch.merge = "refs/heads/main"
    mock_project.GetBranch.return_value = mock_branch

    res = cmd._GetMergeBranch(mock_project, local_branch="feature")
    assert res == "refs/heads/main"
    mock_project.GetBranch.assert_called_once_with("feature")


def test_GetMergeBranch_current_branch(cmd: upload.Upload) -> None:
    """Verify _GetMergeBranch falls back to project.CurrentBranch."""
    mock_project = mock.MagicMock()
    mock_project.CurrentBranch = "auto-cbr"
    mock_branch = mock.MagicMock()
    mock_branch.merge = "refs/heads/upstream-main"
    mock_project.GetBranch.return_value = mock_branch

    res = cmd._GetMergeBranch(mock_project, local_branch=None)
    assert res == "refs/heads/upstream-main"
    mock_project.GetBranch.assert_called_once_with("auto-cbr")


def test_GetMergeBranch_none_when_no_branch(cmd: upload.Upload) -> None:
    """Verify _GetMergeBranch returns empty string when detached HEAD."""
    mock_project = mock.MagicMock()
    mock_project.CurrentBranch = None

    res = cmd._GetMergeBranch(mock_project, local_branch=None)
    assert res == ""


def test_GatherOne_returns_resolved_current_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upload error reporting reuses the branch gathered by the worker."""
    project = mock.MagicMock()
    project.CurrentBranch = "topic"
    branch = mock.sentinel.branch
    project.GetUploadableBranch.return_value = branch
    monkeypatch.setattr(
        upload.Upload,
        "get_parallel_context",
        lambda: {"projects": [project]},
    )
    opt = mock.MagicMock(current_branch=True, ignore_remote_commits=False)

    assert upload.Upload._GatherOne(opt, 0) == (0, [branch], "topic")

    project.GetUploadableBranch.assert_called_once_with(
        "topic", ignore_remote_commits=False
    )


def test_GatherOne_forwards_ignore_remote_commits(
    cmd: upload.Upload,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_GatherOne forwards --ignore-remote-commits to project methods."""
    project = mock.MagicMock()
    project.CurrentBranch = "topic"
    branch = mock.sentinel.branch
    project.GetUploadableBranch.return_value = branch
    project.GetUploadableBranches.return_value = [branch]
    monkeypatch.setattr(
        upload.Upload,
        "get_parallel_context",
        lambda: {"projects": [project]},
    )

    opt_cbr, _ = cmd.OptionParser.parse_args(
        ["--cbr", "--ignore-remote-commits"]
    )
    assert upload.Upload._GatherOne(opt_cbr, 0) == (0, [branch], "topic")
    project.GetUploadableBranch.assert_called_once_with(
        "topic", ignore_remote_commits=True
    )

    opt_br, _ = cmd.OptionParser.parse_args(
        ["--br", "topic", "--ignore-remote-commits"]
    )
    assert upload.Upload._GatherOne(opt_br, 0) == (0, [branch], None)
    project.GetUploadableBranches.assert_called_once_with(
        "topic", ignore_remote_commits=True
    )


def _create_mock_branch(
    name: str = "main",
    commits: Optional[List[str]] = None,
    project_relpath: str = "project-a",
) -> mock.MagicMock:
    """Helper to construct a mock ReviewableBranch."""
    branch = mock.MagicMock()
    branch.name = name
    branch.commits = commits if commits is not None else ["commit1"]

    project = mock.MagicMock()
    project.RelPath.return_value = project_relpath
    branch.project = project
    return branch


def test_MultipleBranches_yes_with_current_branch_flag_bypasses_editor(
    cmd: upload.Upload,
) -> None:
    """_MultipleBranches with --yes and -c flag bypasses editor."""
    opt, _ = cmd.OptionParser.parse_args(["-c", "-y"])
    branch1 = _create_mock_branch("b1", project_relpath="p1")
    branch2 = _create_mock_branch("b2", project_relpath="p2")
    pending = [(branch1.project, [branch1]), (branch2.project, [branch2])]

    with mock.patch.object(
        cmd, "_UploadAndReport"
    ) as mock_upload, mock.patch.object(
        editor.Editor, "EditString"
    ) as mock_edit:
        cmd._MultipleBranches(opt, pending, _STUB_PEOPLE)
        mock_edit.assert_not_called()
        mock_upload.assert_called_once_with(
            opt, [branch1, branch2], _STUB_PEOPLE
        )


def test_MultipleBranches_yes_with_cbr_flag_bypasses_editor(
    cmd: upload.Upload,
) -> None:
    """_MultipleBranches with --yes and --cbr flag bypasses editor."""
    opt, _ = cmd.OptionParser.parse_args(["--cbr", "--yes"])
    branch1 = _create_mock_branch("b1", project_relpath="p1")
    branch2 = _create_mock_branch("b2", project_relpath="p2")
    pending = [(branch1.project, [branch1]), (branch2.project, [branch2])]

    with mock.patch.object(
        cmd, "_UploadAndReport"
    ) as mock_upload, mock.patch.object(
        editor.Editor, "EditString"
    ) as mock_edit:
        cmd._MultipleBranches(opt, pending, _STUB_PEOPLE)
        mock_edit.assert_not_called()
        mock_upload.assert_called_once_with(
            opt, [branch1, branch2], _STUB_PEOPLE
        )


def test_MultipleBranches_yes_with_branch_flag_bypasses_editor(
    cmd: upload.Upload,
) -> None:
    """_MultipleBranches with --yes and --br flag bypasses editor."""
    opt, _ = cmd.OptionParser.parse_args(["--br", "feature", "-y"])
    branch1 = _create_mock_branch("feature", project_relpath="p1")
    branch2 = _create_mock_branch("feature", project_relpath="p2")
    pending = [(branch1.project, [branch1]), (branch2.project, [branch2])]

    with mock.patch.object(
        cmd, "_UploadAndReport"
    ) as mock_upload, mock.patch.object(
        editor.Editor, "EditString"
    ) as mock_edit:
        cmd._MultipleBranches(opt, pending, _STUB_PEOPLE)
        mock_edit.assert_not_called()
        mock_upload.assert_called_once_with(
            opt, [branch1, branch2], _STUB_PEOPLE
        )


def test_MultipleBranches_yes_with_branch_flag_empty_pending_dies(
    cmd: upload.Upload,
) -> None:
    """_MultipleBranches with --yes and empty pending branches dies."""
    opt, _ = cmd.OptionParser.parse_args(["--br", "feature", "-y"])
    mock_project = mock.MagicMock()
    pending = [(mock_project, [])]

    with pytest.raises(
        upload.UploadExitError, match="nothing ready for upload"
    ):
        cmd._MultipleBranches(opt, pending, _STUB_PEOPLE)


def test_MultipleBranches_yes_without_branch_or_cbr_uses_editor(
    cmd: upload.Upload,
) -> None:
    """_MultipleBranches with -y but no -c/--br falls back to editor."""
    opt, _ = cmd.OptionParser.parse_args(["-y"])
    branch1 = _create_mock_branch("b1", project_relpath="p1")
    branch1.date = "2026-08-26"
    mock_remote = mock.MagicMock()
    branch1.project.dest_branch = None
    branch1.project.revisionExpr = "refs/heads/main"
    branch_config = mock.MagicMock()
    branch_config.remote = mock_remote
    branch1.project.GetBranch.return_value = branch_config
    pending = [(branch1.project, [branch1])]

    edited_script = (
        "project p1/:\n"
        "  branch b1 ( 1 commit, 2026-08-26) to remote branch "
        "refs/heads/main:\n"
    )
    with mock.patch.object(
        cmd, "_UploadAndReport"
    ) as mock_upload, mock.patch.object(
        editor.Editor, "EditString", return_value=edited_script
    ) as mock_edit:
        cmd._MultipleBranches(opt, pending, _STUB_PEOPLE)
        mock_edit.assert_called_once()
        mock_upload.assert_called_once_with(opt, [branch1], _STUB_PEOPLE)


@pytest.mark.parametrize(
    "argv, expected",
    (
        (["--fix", "--ignore-hooks"], "not be part of the upload"),
        (["--fix", "--no-verify"], "--fix would have no effect"),
        (
            ["--fix", "--ignore-hooks", "--no-verify"],
            "--fix and --ignore-hooks are mutually exclusive",
        ),
    ),
)
def test_ValidateOptions_fix_conflicts(
    cmd: upload.Upload,
    capsys: pytest.CaptureFixture,
    argv: List[str],
    expected: str,
) -> None:
    """Check --fix is rejected with --ignore-hooks or --no-verify."""
    opt, args = cmd.OptionParser.parse_args(argv)
    with pytest.raises(SystemExit):
        cmd.ValidateOptions(opt, args)
    assert expected in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    (
        [],
        ["--fix"],
        ["--fix", "--verify"],
        ["--fix", "-y"],
        ["--ignore-hooks"],
        ["--no-verify"],
        ["--ignore-hooks", "--no-verify"],
    ),
)
def test_ValidateOptions_allowed(cmd: upload.Upload, argv: List[str]) -> None:
    """Check valid hook option combinations are accepted."""
    opt, args = cmd.OptionParser.parse_args(argv)
    cmd.ValidateOptions(opt, args)


@pytest.mark.parametrize("argv,expected_quiet", [([], False), (["-q"], True)])
def test_UploadBranch_forwards_quiet(
    cmd: upload.Upload, argv: List[str], expected_quiet: bool
) -> None:
    """Check _UploadBranch forwards opt.quiet to branch.UploadForReview."""
    opt, _ = cmd.OptionParser.parse_args(argv)
    cmd.CommonValidateOptions(opt, [])
    branch = mock.MagicMock()
    branch.project.dest_branch = None
    with mock.patch.object(
        git_superproject, "UseSuperproject", return_value=False
    ):
        cmd._UploadBranch(opt, branch, _STUB_PEOPLE)

    branch.UploadForReview.assert_called_once()
    _, kwargs = branch.UploadForReview.call_args
    assert kwargs["quiet"] is expected_quiet


def test_UploadAndReport_quiet_suppresses_ok_summary(
    cmd: upload.Upload, capsys: pytest.CaptureFixture
) -> None:
    """Check -q suppresses non-error [OK] summary output."""
    opt, _ = cmd.OptionParser.parse_args(["-q"])
    cmd.CommonValidateOptions(opt, [])
    branch = mock.MagicMock()
    branch.name = "topic"
    branch.project.RelPath.return_value = "proj"
    with mock.patch.object(cmd, "_UploadBranch"):
        cmd._UploadAndReport(opt, [branch], _STUB_PEOPLE)

    assert capsys.readouterr().err == ""


def test_UploadAndReport_quiet_still_prints_errors(
    cmd: upload.Upload, capsys: pytest.CaptureFixture
) -> None:
    """Check -q still prints [FAILED] error summary when upload fails."""
    opt, _ = cmd.OptionParser.parse_args(["-q"])
    cmd.CommonValidateOptions(opt, [])
    branch = mock.MagicMock()
    branch.name = "topic"
    branch.project.RelPath.return_value = "proj"
    with mock.patch.object(
        cmd, "_UploadBranch", side_effect=error.UploadError("boom")
    ):
        with pytest.raises(upload.UploadExitError):
            cmd._UploadAndReport(opt, [branch], _STUB_PEOPLE)

    err = capsys.readouterr().err
    assert "[FAILED]" in err
    assert "[OK    ]" not in err


def _stop(hint: str) -> str:
    """Return what an upload prints as it stops in an agent session."""
    return (
        "error: repo does not ask questions in an agent session, so nothing "
        f"was uploaded.\nhint: {hint}\n"
    )


def _ready_branch(
    name: str, project_relpath: str, commits: int = 1
) -> mock.MagicMock:
    """Return a mock branch with `commits` commits ready for upload.

    Its project has the default settings: repo asks before it uploads, and
    again if there are more than 5 commits.
    """
    branch = _create_mock_branch(
        name,
        commits=[f"abc123{i} Fix {i}" for i in range(commits)],
        project_relpath=project_relpath,
    )
    branch.date = "2026-08-26"
    branch.project.dest_branch = None
    branch.project.revisionExpr = "main"
    branch.project.config.GetBoolean.return_value = None
    branch.project.config.GetInt.return_value = None
    return branch


@pytest.mark.usefixtures("agent_session")
@pytest.mark.parametrize(
    "commits, warns, hint",
    (
        (1, False, "To upload, pass --yes."),
        (5, False, "To upload, pass --yes."),
        # --yes skips the warning about many commits, so that comes first.
        (
            6,
            True,
            "If you do mean to upload this many commits, pass --yes.",
        ),
    ),
)
def test_SingleBranch_in_agent_session(
    cmd: upload.Upload,
    capsys: pytest.CaptureFixture,
    commits: int,
    warns: bool,
    hint: str,
) -> None:
    """The confirmation stops the upload, after it shows what is ready."""
    opt, _ = cmd.OptionParser.parse_args([])
    branch = _ready_branch("topic", "p1", commits=commits)
    remote = branch.project.GetBranch.return_value.remote
    remote.review = "https://review.example.com"

    with mock.patch.object(
        cmd, "_UploadAndReport"
    ) as mock_upload, mock.patch.object(
        upload.logger, "warning"
    ) as mock_warning, mock.patch.object(
        builtins, "input"
    ) as ask, mock.patch.object(
        sys, "stdin"
    ) as stdin:
        with pytest.raises(error.NonInteractiveError):
            cmd._SingleBranch(opt, branch, _STUB_PEOPLE)

    mock_upload.assert_not_called()
    # Neither question is asked.
    stdin.readline.assert_not_called()
    ask.assert_not_called()
    assert mock_warning.called == warns
    captured = capsys.readouterr()
    plural = "" if commits == 1 else "s"
    assert f"  branch topic ({commits:2d} commit{plural}, " in captured.out
    assert "abc1230 Fix 0" in captured.out
    # Where to, as the question says that a person gets.
    assert captured.out.endswith("\nto https://review.example.com\n")
    assert "(y/N)?" not in captured.out
    assert captured.err == _stop(hint)


@pytest.mark.usefixtures("agent_session")
@pytest.mark.parametrize("argv", (["--yes"], ["-y"]))
@pytest.mark.parametrize("commits", (1, 6))
def test_SingleBranch_yes_in_agent_session(
    cmd: upload.Upload,
    capsys: pytest.CaptureFixture,
    argv: List[str],
    commits: int,
) -> None:
    """--yes answers both questions in an agent session as anywhere."""
    opt, _ = cmd.OptionParser.parse_args(argv)
    branch = _ready_branch("topic", "p1", commits=commits)

    with mock.patch.object(
        cmd, "_UploadAndReport"
    ) as mock_upload, mock.patch.object(
        upload.logger, "warning"
    ) as mock_warning:
        cmd._SingleBranch(opt, branch, _STUB_PEOPLE)

    mock_upload.assert_called_once_with(opt, [branch], _STUB_PEOPLE)
    mock_warning.assert_not_called()
    captured = capsys.readouterr()
    assert "(y/N)? <--yes>\n" in captured.out
    assert captured.err == ""


@pytest.mark.usefixtures("agent_session")
@pytest.mark.parametrize(
    "branches, warning",
    (
        (1, "ATTENTION: You are uploading an unusually high number of "),
        (2, "ATTENTION: One or more branches has an unusually high number "),
    ),
)
def test_VerifyPendingCommits_in_agent_session(
    capsys: pytest.CaptureFixture, branches: int, warning: str
) -> None:
    """The question about many commits stops the upload, after the warning."""
    ready = [_ready_branch(f"b{i}", "p1") for i in range(branches)]
    ready[-1].commits = ["commit"] * 6

    with mock.patch.object(
        upload.logger, "warning"
    ) as mock_warning, mock.patch.object(builtins, "input") as ask:
        with pytest.raises(error.NonInteractiveError):
            upload._VerifyPendingCommits(ready)

    ask.assert_not_called()
    assert mock_warning.call_args_list[0][0][0].startswith(warning)
    assert capsys.readouterr().err == _stop(
        "If you do mean to upload this many commits, pass --yes."
    )


@pytest.mark.usefixtures("agent_session")
@pytest.mark.parametrize(
    "autoupload, commits, uploads, raises",
    (
        # The setting answers the confirmation, as it does for everyone ...
        (True, 1, True, None),
        # ... but not the question about many commits ...
        (True, 6, False, error.NonInteractiveError),
        # ... and it may answer no.
        (False, 1, False, upload.UploadExitError),
    ),
)
def test_SingleBranch_autoupload_in_agent_session(
    cmd: upload.Upload,
    autoupload: bool,
    commits: int,
    uploads: bool,
    raises: Optional[Type[Exception]],
) -> None:
    """The review.URL.autoupload setting works in an agent session too."""
    opt, _ = cmd.OptionParser.parse_args([])
    branch = _ready_branch("topic", "p1", commits=commits)
    branch.project.config.GetBoolean.return_value = autoupload

    with mock.patch.object(
        cmd, "_UploadAndReport"
    ) as mock_upload, mock.patch.object(upload, "logger"):
        if raises:
            with pytest.raises(raises):
                cmd._SingleBranch(opt, branch, _STUB_PEOPLE)
        else:
            cmd._SingleBranch(opt, branch, _STUB_PEOPLE)

    assert mock_upload.called == uploads


@pytest.mark.usefixtures("agent_session")
@pytest.mark.parametrize(
    "argv, commits, warns",
    (
        ([], 5, False),
        ([], 6, True),
        (["-c"], 6, True),
        (["--branch=b1"], 6, True),
        # --yes skips the warning for an agent session as for anyone.
        (["-y"], 6, False),
    ),
)
def test_MultipleBranches_many_commits_in_agent_session(
    cmd: upload.Upload,
    capsys: pytest.CaptureFixture,
    argv: List[str],
    commits: int,
    warns: bool,
) -> None:
    """The stop at the editor has the warning about many commits too."""
    opt, _ = cmd.OptionParser.parse_args(argv)
    branch1 = _ready_branch("b1", "p1")
    branch2 = _ready_branch("b1", "p2", commits=commits)
    pending = [(branch1.project, [branch1]), (branch2.project, [branch2])]

    with mock.patch.object(
        upload.logger, "warning"
    ) as mock_warning, mock.patch.object(
        editor.Editor, "EditString"
    ) as mock_edit:
        with pytest.raises(error.NonInteractiveError):
            cmd._MultipleBranches(opt, pending, _STUB_PEOPLE)

    mock_edit.assert_not_called()
    assert mock_warning.called == warns
    if warns:
        assert mock_warning.call_args_list[0][0][0].startswith(
            "ATTENTION: One or more branches has an unusually high number "
        )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f" branch b1 ({commits:2d} commits, " in captured.err
    # The hint is about the branches either way.
    assert _stop("More than one branch is ready, and picking")[:-1] in (
        captured.err
    )


def _pending_branches() -> List[Tuple[mock.MagicMock, List[mock.MagicMock]]]:
    """Return branches ready for upload: two in one project, one in another."""
    branch1 = _ready_branch("b1", "p1")
    branch2 = _ready_branch("b2", "p1", commits=2)
    branch2.project = branch1.project
    branch3 = _ready_branch("b1", "p2")
    return [(branch1.project, [branch1, branch2]), (branch3.project, [branch3])]


# How _pending_branches() shows to whoever is to pick from them.
_READY = """\

project p1/:
 branch b1 ( 1 commit, 2026-08-26) to remote branch main:
        abc1230 Fix 0

 branch b2 ( 2 commits, 2026-08-26) to remote branch main:
        abc1230 Fix 0
        abc1231 Fix 1

project p2/:
 branch b1 ( 1 commit, 2026-08-26) to remote branch main:
        abc1230 Fix 0
"""


@pytest.mark.usefixtures("agent_session")
@pytest.mark.parametrize("argv", ([], ["-y"], ["-c"], ["--branch=b1"]))
def test_MultipleBranches_in_agent_session(
    cmd: upload.Upload, capsys: pytest.CaptureFixture, argv: List[str]
) -> None:
    """The editor to pick branches in stops the upload, after the list."""
    opt, _ = cmd.OptionParser.parse_args(argv)

    with mock.patch.object(
        cmd, "_UploadAndReport"
    ) as mock_upload, mock.patch.object(
        editor.Editor, "EditString"
    ) as mock_edit:
        with pytest.raises(error.NonInteractiveError):
            cmd._MultipleBranches(opt, _pending_branches(), _STUB_PEOPLE)

    mock_edit.assert_not_called()
    mock_upload.assert_not_called()
    captured = capsys.readouterr()
    # The list is part of what the stop says, so it goes where that goes.
    assert captured.out == ""
    assert captured.err == f"Branches ready for upload:\n{_READY}" + _stop(
        "More than one branch is ready, and picking from them takes an "
        "editor.  To upload without one, pass --yes with --current-branch or "
        "--branch=NAME, and the projects to upload."
    )


# How _pending_branches() shows in the editor of a person.
_SCRIPT = """\
# Uncomment the branches to upload:
#
# project p1/:
#  branch b1 ( 1 commit, 2026-08-26) to remote branch main:
#         abc1230 Fix 0
#
#  branch b2 ( 2 commits, 2026-08-26) to remote branch main:
#         abc1230 Fix 0
#         abc1231 Fix 1
#
# project p2/:
#  branch b1 ( 1 commit, 2026-08-26) to remote branch main:
#         abc1230 Fix 0
"""


def test_MultipleBranches_editor_script(
    cmd: upload.Upload, capsys: pytest.CaptureFixture
) -> None:
    """A person gets the list in the editor, commented out, and not printed."""
    opt, _ = cmd.OptionParser.parse_args([])

    with mock.patch.object(
        editor.Editor, "EditString", return_value=_SCRIPT
    ) as mock_edit:
        with pytest.raises(
            upload.UploadExitError, match="nothing uncommented for upload"
        ):
            cmd._MultipleBranches(opt, _pending_branches(), _STUB_PEOPLE)

    mock_edit.assert_called_once_with(_SCRIPT)
    assert capsys.readouterr().out == ""


def test_VerifyPendingCommits_output_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The warning comes after what is on stdout so far, even if buffered."""
    branch = _ready_branch("topic", "p1", commits=6)
    stdout = mock.Mock()
    monkeypatch.setattr(sys, "stdout", stdout)
    flushed = []

    with mock.patch.object(
        upload.logger,
        "warning",
        side_effect=lambda *args: flushed.append(stdout.flush.called),
    ), mock.patch.object(builtins, "input", return_value="yes"):
        assert upload._VerifyPendingCommits([branch])

    assert flushed and all(flushed)


@pytest.mark.usefixtures("agent_session")
@pytest.mark.parametrize(
    "argv",
    (
        ["-y", "-c"],
        ["--yes", "--current-branch"],
        ["-y", "--br=b1"],
        ["--yes", "--branch=b1"],
    ),
)
def test_MultipleBranches_no_editor_in_agent_session(
    cmd: upload.Upload, argv: List[str]
) -> None:
    """The options that do without the editor work in an agent session."""
    opt, _ = cmd.OptionParser.parse_args(argv)
    branch1 = _create_mock_branch("b1", project_relpath="p1")
    branch2 = _create_mock_branch("b1", project_relpath="p2")
    pending = [(branch1.project, [branch1]), (branch2.project, [branch2])]

    with mock.patch.object(
        cmd, "_UploadAndReport"
    ) as mock_upload, mock.patch.object(
        editor.Editor, "EditString"
    ) as mock_edit:
        cmd._MultipleBranches(opt, pending, _STUB_PEOPLE)

    mock_edit.assert_not_called()
    mock_upload.assert_called_once_with(opt, [branch1, branch2], _STUB_PEOPLE)


@pytest.mark.parametrize(
    "argv, expect_hint",
    [
        ([], True),
        (["--br=main-topic"], True),
        (["--br=wt-topic"], False),
        (["--cbr"], False),
    ],
)
def test_execute_logs_linked_worktree_hint_when_nothing_ready(
    cmd: upload.Upload,
    argv: List[str],
    expect_hint: bool,
) -> None:
    """Execute explains branch scoping when linked worktrees have no match."""
    proj = mock.MagicMock()
    proj.IsLinkedWorktree = True
    proj.use_git_worktrees = False
    proj.CurrentBranch = "wt-topic"
    proj.GetUploadableBranches.return_value = []
    proj.GetUploadableBranch.return_value = None
    proj.RelPath.return_value = "foo"
    proj.manifest.branch = "main"

    opt, args = cmd.OptionParser.parse_args([*argv, "--jobs=1"])
    cmd.CommonValidateOptions(opt, args)
    cmd.ValidateOptions(opt, args)

    with mock.patch.object(
        cmd, "GetProjects", return_value=[proj]
    ), mock.patch.object(upload.logger, "error") as mock_log:
        assert cmd.Execute(opt, args) == 1

    messages = [str(call.args[0]) for call in mock_log.call_args_list]
    has_hint = any("linked git worktrees only upload" in m for m in messages)
    assert has_hint is expect_hint
