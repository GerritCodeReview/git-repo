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

"""Unittests for the git_command.py module."""

import io
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Callable, Dict, Iterator, List, Optional
import unittest
from unittest import mock

import pytest

import git_command
import wrapper


class GitCommandTest(unittest.TestCase):
    """Tests the GitCommand class (via git_command.git)."""

    def setUp(self):
        def realpath_mock(val):
            return val

        mock.patch.object(
            os.path, "realpath", side_effect=realpath_mock
        ).start()

    def tearDown(self):
        mock.patch.stopall()

    def test_alternative_setting_when_matching(self):
        r = git_command._build_env(
            objdir=os.path.join("zap", "objects"), gitdir="zap"
        )

        self.assertIsNone(r.get("GIT_ALTERNATE_OBJECT_DIRECTORIES"))
        self.assertEqual(
            r.get("GIT_OBJECT_DIRECTORY"), os.path.join("zap", "objects")
        )

    def test_alternative_setting_when_different(self):
        r = git_command._build_env(
            objdir=os.path.join("wow", "objects"), gitdir="zap"
        )

        self.assertEqual(
            r.get("GIT_ALTERNATE_OBJECT_DIRECTORIES"),
            os.path.join("zap", "objects"),
        )
        self.assertEqual(
            r.get("GIT_OBJECT_DIRECTORY"), os.path.join("wow", "objects")
        )


class GitCommandStreamLogsTest(unittest.TestCase):
    """Tests the GitCommand class stderr log streaming cases."""

    def setUp(self):
        _ = git_command.user_agent.git
        self.mock_process = mock.MagicMock()
        self.mock_process.communicate.return_value = (None, None)
        self.mock_process.wait.return_value = 0

        self.mock_popen = mock.MagicMock()
        self.mock_popen.return_value = self.mock_process
        mock.patch.object(subprocess, "Popen", self.mock_popen).start()

    def tearDown(self):
        mock.patch.stopall()

    def test_does_not_stream_logs_when_input_is_set(self):
        git_command.GitCommand(None, ["status"], input="foo")

        self.mock_popen.assert_called_once_with(
            ["git", "status"],
            cwd=None,
            env=mock.ANY,
            encoding="utf-8",
            errors="backslashreplace",
            stdin=subprocess.PIPE,
            stdout=None,
            stderr=None,
        )
        self.mock_process.communicate.assert_called_once_with(input="foo")
        self.mock_process.stderr.read1.assert_not_called()

    def test_does_not_stream_logs_when_stdout_is_set(self):
        git_command.GitCommand(None, ["status"], capture_stdout=True)

        self.mock_popen.assert_called_once_with(
            ["git", "status"],
            cwd=None,
            env=mock.ANY,
            encoding="utf-8",
            errors="backslashreplace",
            stdin=None,
            stdout=subprocess.PIPE,
            stderr=None,
        )
        self.mock_process.communicate.assert_called_once_with(input=None)
        self.mock_process.stderr.read1.assert_not_called()

    def test_does_not_stream_logs_when_stderr_is_set(self):
        git_command.GitCommand(None, ["status"], capture_stderr=True)

        self.mock_popen.assert_called_once_with(
            ["git", "status"],
            cwd=None,
            env=mock.ANY,
            encoding="utf-8",
            errors="backslashreplace",
            stdin=None,
            stdout=None,
            stderr=subprocess.PIPE,
        )
        self.mock_process.communicate.assert_called_once_with(input=None)
        self.mock_process.stderr.read1.assert_not_called()

    def test_does_not_stream_logs_when_merge_output_is_set(self):
        git_command.GitCommand(None, ["status"], merge_output=True)

        self.mock_popen.assert_called_once_with(
            ["git", "status"],
            cwd=None,
            env=mock.ANY,
            encoding="utf-8",
            errors="backslashreplace",
            stdin=None,
            stdout=None,
            stderr=subprocess.STDOUT,
        )
        self.mock_process.communicate.assert_called_once_with(input=None)
        self.mock_process.stderr.read1.assert_not_called()

    @mock.patch.object(sys, "stderr")
    def test_streams_stderr_when_no_stream_is_set(self, mock_stderr):
        mock_stderr.isatty.return_value = False
        logs = "\n".join(
            [
                "Enumerating objects: 5, done.",
                "Counting objects: 100% (5/5), done.",
                "Writing objects: 100% (3/3), 330 bytes | 330 KiB/s, done.",
                "remote: Processing changes: refs: 1, new: 1, done ",
                "remote: SUCCESS",
            ]
        )
        self.mock_process.stderr = io.BufferedReader(
            io.BytesIO(bytes(logs, "utf-8"))
        )

        cmd = git_command.GitCommand(None, ["push"])

        self.mock_popen.assert_called_once_with(
            ["git", "push", "--no-progress"],
            cwd=None,
            env=mock.ANY,
            stdin=None,
            stdout=None,
            stderr=subprocess.PIPE,
        )
        self.mock_process.communicate.assert_not_called()
        mock_stderr.write.assert_called_once_with(logs)
        self.assertEqual(cmd.stderr, logs)


# What a person may have in their environment, for git to use.
_PERSON_ENV = {
    "TERM": "xterm",
    "GIT_TERMINAL_PROMPT": "1",
    "GIT_PAGER": "less",
    "GIT_EDITOR": "vi",
}


@pytest.mark.parametrize(
    "agent, disable_editor, expected",
    (
        (False, False, _PERSON_ENV),
        (False, True, dict(_PERSON_ENV, GIT_EDITOR=":")),
        # git must not redraw its output or wait for a person either.
        (
            True,
            False,
            {
                "TERM": "dumb",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_PAGER": "cat",
                "GIT_EDITOR": "false",
            },
        ),
        # A command that is to go on without an editor still does.
        (
            True,
            True,
            {
                "TERM": "dumb",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_PAGER": "cat",
                "GIT_EDITOR": ":",
            },
        ),
    ),
)
def test_build_env_agent_session(
    monkeypatch: pytest.MonkeyPatch,
    agent: bool,
    disable_editor: bool,
    expected: Dict[str, str],
) -> None:
    """In an agent session, git gets the settings for one."""
    for name, value in _PERSON_ENV.items():
        monkeypatch.setenv(name, value)
    if agent:
        monkeypatch.setenv("REPO_NON_INTERACTIVE", "1")

    env = git_command._build_env(disable_editor=disable_editor)

    assert {name: env[name] for name in _PERSON_ENV} == expected


@pytest.mark.parametrize(
    "cmdv, kwargs, can_redraw, expected, draws",
    (
        # repo tells git whether to draw progress ...
        (["push"], {}, True, ["push", "--progress"], True),
        (["push"], {}, False, ["push", "--no-progress"], False),
        (["fetch", "x"], {}, True, ["fetch", "--progress", "x"], True),
        (["fetch", "x"], {}, False, ["fetch", "--no-progress", "x"], False),
        (["clone", "url"], {}, True, ["clone", "--progress", "url"], True),
        (["clone", "url"], {}, False, ["clone", "--no-progress", "url"], False),
        # ... which is for the stream that git's stderr goes to ...
        (
            ["push"],
            {"capture_stdout": True},
            True,
            ["push", "--progress"],
            True,
        ),
        (["push"], {"merge_output": True}, True, ["push", "--progress"], True),
        (
            ["push"],
            {"merge_output": True},
            False,
            ["push", "--no-progress"],
            False,
        ),
        # ... but not if repo captures it ...
        (
            ["push"],
            {"capture_stderr": True},
            True,
            ["push", "--no-progress"],
            False,
        ),
        (
            ["push"],
            {"merge_output": True, "capture_stdout": True},
            True,
            ["push", "--no-progress"],
            False,
        ),
        # ... unless the caller already did ...
        (["push", "--progress"], {}, False, ["push", "--progress"], True),
        (["push", "--no-progress"], {}, True, ["push", "--no-progress"], False),
        # ... or wants git to be quiet ...
        (["fetch", "--quiet"], {}, True, ["fetch", "--quiet"], True),
        (["fetch", "-q"], {}, False, ["fetch", "-q"], False),
        # ... or the command has no such option.
        (["status"], {}, True, ["status"], True),
        (["status"], {}, False, ["status"], False),
        (["status"], {"capture_stderr": True}, True, ["status"], False),
    ),
)
@pytest.mark.parametrize("user_delay", (None, "0"))
def test_progress_flag(
    monkeypatch: pytest.MonkeyPatch,
    cmdv: List[str],
    kwargs: Dict[str, bool],
    can_redraw: bool,
    expected: List[str],
    draws: bool,
    user_delay: Optional[str],
) -> None:
    """git draws progress only where it is shown at once & can redraw."""
    if user_delay is None:
        monkeypatch.delenv("GIT_PROGRESS_DELAY", raising=False)
    else:
        monkeypatch.setenv("GIT_PROGRESS_DELAY", user_delay)
    _ = git_command.user_agent.git
    process = mock.MagicMock()
    process.stderr = io.BufferedReader(io.BytesIO(b""))
    process.communicate.return_value = (None, None)
    process.wait.return_value = 0
    with mock.patch.object(
        subprocess, "Popen", return_value=process
    ) as popen, mock.patch.object(
        wrapper.Wrapper(), "can_redraw", return_value=can_redraw
    ) as mock_can_redraw:
        git_command.GitCommand(None, cmdv, **kwargs)
    assert popen.call_args[0][0] == ["git"] + expected
    merged = kwargs.get("merge_output")
    captured = kwargs.get("capture_stdout" if merged else "capture_stderr")
    if captured or "--progress" in cmdv or "--no-progress" in cmdv:
        mock_can_redraw.assert_not_called()
    else:
        mock_can_redraw.assert_called_once_with(
            sys.stdout if merged else sys.stderr
        )
    # The progress that git draws without an option, for what takes a while,
    # never starts where it is not to draw any.  Elsewhere, the delay that
    # the user set stays.
    delay = popen.call_args[1]["env"].get("GIT_PROGRESS_DELAY")
    assert delay == (user_delay if draws else "2147483647")


class GitCommandCaptureBytesTest(unittest.TestCase):
    """Tests the GitCommand class byte capture cases."""

    def setUp(self) -> None:
        _ = git_command.user_agent.git
        self.mock_process = mock.MagicMock()
        self.mock_process.communicate.return_value = (None, None)
        self.mock_process.wait.return_value = 0

        self.mock_popen = mock.MagicMock()
        self.mock_popen.return_value = self.mock_process
        mock.patch.object(subprocess, "Popen", self.mock_popen).start()

    def tearDown(self) -> None:
        mock.patch.stopall()

    def test_captures_stdout_as_bytes(self) -> None:
        self.mock_process.communicate.return_value = (b"\xff\x00", b"error\r\n")

        cmd = git_command.GitCommand(
            None,
            ["status"],
            capture_stdout=True,
            capture_stdout_bytes=True,
            capture_stderr=True,
        )

        self.mock_popen.assert_called_once_with(
            ["git", "status"],
            cwd=None,
            env=mock.ANY,
            stdin=None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.assertEqual(cmd.stdout, b"\xff\x00")
        self.assertEqual(cmd.stderr, "error\n")

    def test_capture_stdout_bytes_auto_enables_capture_stdout(self) -> None:
        self.mock_process.communicate.return_value = (b"output", b"")

        cmd = git_command.GitCommand(
            None,
            ["status"],
            capture_stdout_bytes=True,
        )

        self.mock_popen.assert_called_once_with(
            ["git", "status"],
            cwd=None,
            env=mock.ANY,
            stdin=None,
            stdout=subprocess.PIPE,
            stderr=None,
        )
        self.assertEqual(cmd.stdout, b"output")

    def test_capture_stdout_bytes_with_merge_output_raises(self) -> None:
        with self.assertRaises(ValueError):
            git_command.GitCommand(
                None,
                ["status"],
                capture_stdout_bytes=True,
                merge_output=True,
            )

    def test_captures_stdout_as_bytes_encodes_str_input(self) -> None:
        self.mock_process.communicate.return_value = (b"output", b"")

        git_command.GitCommand(
            None,
            ["status"],
            input="hello world",
            capture_stdout_bytes=True,
        )

        self.mock_process.communicate.assert_called_once_with(
            input=b"hello world"
        )

    def test_captures_stdout_as_bytes_encodes_surrogate_input(self) -> None:
        self.mock_process.communicate.return_value = (b"output", b"")

        git_command.GitCommand(
            None,
            ["status"],
            input="file_\udcff.txt",
            capture_stdout_bytes=True,
        )

        self.mock_process.communicate.assert_called_once_with(
            input=b"file_\xff.txt"
        )

    def test_captures_stdout_as_bytes_passes_bytes_input(self) -> None:
        self.mock_process.communicate.return_value = (b"output", b"")

        git_command.GitCommand(
            None,
            ["status"],
            input=b"raw_\xff.txt",
            capture_stdout_bytes=True,
        )

        self.mock_process.communicate.assert_called_once_with(
            input=b"raw_\xff.txt"
        )

    def test_verify_command_truncates_nul_delimited_stdout(self) -> None:
        cmd = git_command.GitCommand(
            None,
            ["status"],
            capture_stdout_bytes=True,
        )
        cmd.rc = 1
        cmd.stdout = b"first_file\0second_file\0third_file"
        cmd.stderr = "stderr"
        with self.assertRaises(git_command.GitCommandError) as cm:
            cmd.VerifyCommand()
        self.assertEqual(cm.exception.git_stdout, "first_file")

    def test_verify_command_decodes_bytes_stdout(self) -> None:
        cmd = git_command.GitCommand(
            None,
            ["status"],
            capture_stdout_bytes=True,
        )
        cmd.rc = 1
        cmd.stdout = b"error\xff\nline2"
        cmd.stderr = "stderr"
        with self.assertRaises(git_command.GitCommandError) as cm:
            cmd.VerifyCommand()
        self.assertEqual(cm.exception.git_stdout, "error\\xff")


class GitCallUnitTest(unittest.TestCase):
    """Tests the _GitCall class (via git_command.git)."""

    def test_valid_branch_name_uses_branch_mode(self) -> None:
        """Branch validation applies Git's branch-specific restrictions."""
        command = mock.MagicMock()
        command.Wait.return_value = 1
        with mock.patch.object(
            git_command, "GitCommand", return_value=command
        ) as check:
            self.assertFalse(git_command.IsValidBranchName("-topic"))

        check.assert_called_once_with(
            None,
            ["check-ref-format", "--branch", "-topic"],
            capture_stdout=True,
            capture_stderr=True,
            add_event_log=False,
            log_as_error=False,
        )

    def test_version_tuple(self):
        """Check git.version_tuple() handling."""
        ver = git_command.git.version_tuple()
        self.assertIsNotNone(ver)

        # We don't dive too deep into the values here to avoid having to update
        # whenever git versions change.  We do check relative to this min
        # version as this is what `repo` itself requires via MIN_GIT_VERSION.
        MIN_GIT_VERSION = (2, 10, 2)
        self.assertTrue(isinstance(ver.major, int))
        self.assertTrue(isinstance(ver.minor, int))
        self.assertTrue(isinstance(ver.micro, int))

        self.assertGreater(ver.major, MIN_GIT_VERSION[0] - 1)
        self.assertGreaterEqual(ver.micro, 0)
        self.assertGreaterEqual(ver.major, 0)

        self.assertGreaterEqual(ver, MIN_GIT_VERSION)
        self.assertLess(ver, (9999, 9999, 9999))

        self.assertNotEqual("", ver.full)


class UserAgentUnitTest(unittest.TestCase):
    """Tests the UserAgent function."""

    def test_smoke_os(self):
        """Make sure UA OS setting returns something useful."""
        os_name = git_command.user_agent.os
        # We can't dive too deep because of OS/tool differences, but we can
        # check the general form.
        m = re.match(r"^[^ ]+$", os_name)
        self.assertIsNotNone(m)

    @pytest.mark.skip_cq("TODO(b/266734831): Find out why this fails in CQ")
    def test_smoke_repo(self):
        """Make sure repo UA returns something useful."""
        ua = git_command.user_agent.repo
        # We can't dive too deep because of OS/tool differences, but we can
        # check the general form.
        m = re.match(r"^git-repo/[^ ]+ ([^ ]+) git/[^ ]+ Python/[0-9.]+", ua)
        self.assertIsNotNone(m)

    @pytest.mark.skip_cq("TODO(b/266734831): Find out why this fails in CQ")
    def test_smoke_git(self):
        """Make sure git UA returns something useful."""
        ua = git_command.user_agent.git
        # We can't dive too deep because of OS/tool differences, but we can
        # check the general form.
        m = re.match(r"^git/[^ ]+ ([^ ]+) git-repo/[^ ]+", ua)
        self.assertIsNotNone(m)


class GitRequireTests(unittest.TestCase):
    """Test the git_require helper."""

    def setUp(self):
        self.wrapper = wrapper.Wrapper()
        ver = self.wrapper.GitVersion(1, 2, 3, 4)
        mock.patch.object(
            git_command.git, "version_tuple", return_value=ver
        ).start()

    def tearDown(self):
        mock.patch.stopall()

    def test_older_nonfatal(self):
        """Test non-fatal require calls with old versions."""
        self.assertFalse(git_command.git_require((2,)))
        self.assertFalse(git_command.git_require((1, 3)))
        self.assertFalse(git_command.git_require((1, 2, 4)))
        self.assertFalse(git_command.git_require((1, 2, 3, 5)))

    def test_newer_nonfatal(self):
        """Test non-fatal require calls with newer versions."""
        self.assertTrue(git_command.git_require((0,)))
        self.assertTrue(git_command.git_require((1, 0)))
        self.assertTrue(git_command.git_require((1, 2, 0)))
        self.assertTrue(git_command.git_require((1, 2, 3, 0)))

    def test_equal_nonfatal(self):
        """Test require calls with equal values."""
        self.assertTrue(git_command.git_require((1, 2, 3, 4), fail=False))
        self.assertTrue(git_command.git_require((1, 2, 3, 4), fail=True))

    def test_older_fatal(self):
        """Test fatal require calls with old versions."""
        with self.assertRaises(git_command.GitRequireError) as e:
            git_command.git_require((2,), fail=True)
        self.assertNotEqual(0, e.exception.exit_code)

    def test_older_fatal_msg(self):
        """Test fatal require calls with old versions and message."""
        with self.assertRaises(git_command.GitRequireError) as e:
            git_command.git_require((2,), fail=True, msg="so sad")
        self.assertNotEqual(0, e.exception.exit_code)


class GitCommandErrorTest(unittest.TestCase):
    """Test for the GitCommandError class."""

    def test_augument_stderr(self):
        self.assertEqual(
            git_command.GitCommandError(
                git_stderr="couldn't find remote ref refs/heads/foo"
            ).suggestion,
            "Check if the provided ref exists in the remote.",
        )

        self.assertEqual(
            git_command.GitCommandError(
                git_stderr="'foobar' does not appear to be a git repository"
            ).suggestion,
            "Are you running this repo command outside of a repo workspace?",
        )


@pytest.fixture
def trace2_config(
    monkeypatch: pytest.MonkeyPatch, tmp_home_dir: Path
) -> Iterator[Callable[[str], int]]:
    """Yield a function that sets the git config of the user for a test.

    That is all the git config that there is for the test: the system & the
    environment of whoever runs the tests may have trace2 settings as well.
    """
    for name in (
        "GIT_CONFIG",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_PARAMETERS",
        # LUCI's git wrapper replaces HOME with this.
        "INFRA_GIT_WRAPPER_HOME",
        "XDG_CONFIG_HOME",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    git_command._GetTrace2Config.cache_clear()
    yield (tmp_home_dir / ".gitconfig").write_text
    git_command._GetTrace2Config.cache_clear()


@pytest.mark.parametrize(
    "gitconfig, target, env_vars",
    (
        pytest.param("", None, [], id="none"),
        pytest.param(
            "[trace2]\n\tnormalTarget = /nowhere/normal\n",
            None,
            [],
            id="other",
        ),
        pytest.param(
            "[trace2]\n\teventTarget = /nowhere/logs\n",
            "/nowhere/logs",
            [],
            id="target",
        ),
        pytest.param(
            "[trace2]\n\teventTarget =\n\tenvVars =\n", None, [], id="empty"
        ),
        pytest.param(
            "[trace2]\n\tenvVars = ONE\n", None, ["ONE"], id="env-vars"
        ),
        pytest.param(
            "[trace2]\n\teventTarget = af_unix:/nowhere/a path\n"
            "\tenvVars = ONE, TWO,,THREE ,\n",
            "af_unix:/nowhere/a path",
            ["ONE", "TWO", "THREE"],
            id="both",
        ),
        # The last setting of a name counts.
        pytest.param(
            "[trace2]\n\teventTarget = /nowhere/first\n\tenvVars = ONE\n"
            "[trace2]\n\teventTarget = /nowhere/last\n\tenvVars = TWO\n",
            "/nowhere/last",
            ["TWO"],
            id="twice",
        ),
    ),
)
def test_trace2_config(
    trace2_config: Callable[[str], int],
    gitconfig: str,
    target: Optional[str],
    env_vars: List[str],
) -> None:
    """The trace2 settings that repo acts on come from the git config."""
    trace2_config(gitconfig)

    with mock.patch.object(
        git_command, "GitCommand", wraps=git_command.GitCommand
    ) as git:
        assert git_command.GetEventTargetPath() == target
        assert git_command.GetTrace2EnvVars() == env_vars

    # One git process gets both settings.
    assert git.call_count == 1


@pytest.mark.usefixtures("trace2_config")
@pytest.mark.parametrize(
    "retval, stdout, target, is_error",
    (
        pytest.param(
            0, "trace2.eventtarget\n/nowhere/logs\0", "/nowhere/logs", False
        ),
        # A setting without a value, which only the environment can pass on,
        # counts like any other: the last one of a name does.
        pytest.param(
            0,
            "trace2.eventtarget\n/nowhere/logs\0trace2.eventtarget\0",
            None,
            False,
        ),
        # What git config exits with if no setting matches.
        pytest.param(1, "", None, False),
        pytest.param(128, "", None, True),
    ),
    ids=("setting", "no-value", "no-settings", "failure"),
)
def test_trace2_config_git_result(
    retval: int, stdout: str, target: Optional[str], is_error: bool
) -> None:
    """What git config prints & exits with decides the trace2 settings.

    A git config that fails is an error, and one without settings is not.
    """
    with mock.patch.object(git_command, "GitCommand") as git, mock.patch.object(
        git_command.logger, "error"
    ) as log_error:
        git.return_value.Wait.return_value = retval
        git.return_value.stdout = stdout
        git.return_value.stderr = "fatal: bad config"
        assert git_command.GetEventTargetPath() == target
        assert git_command.GetTrace2EnvVars() == []

    assert log_error.call_count == int(is_error)


@pytest.mark.parametrize(
    "local_config",
    (
        "[trace2]\n\teventTarget = /nowhere/local\n\tenvVars = LOCAL\n",
        "not a git config [\n",
    ),
    ids=("settings", "corrupt"),
)
def test_trace2_config_ignores_repository(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    trace2_config: Callable[[str], int],
    local_config: str,
) -> None:
    """Like git, repo takes no trace2 settings from the repository it is in.

    The files of a checkout are not to decide what gets logged, or where to.
    """
    trace2_config("[trace2]\n\teventTarget = /nowhere/user\n\tenvVars = USER\n")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    with open(tmp_path / ".git" / "config", "a") as f:
        f.write(local_config)
    monkeypatch.chdir(tmp_path)

    assert git_command.GetEventTargetPath() == "/nowhere/user"
    assert git_command.GetTrace2EnvVars() == ["USER"]
