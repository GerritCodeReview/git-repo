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

"""Tests for the main repo script and subcommand routing."""

import builtins
from pathlib import Path
import time
from typing import Optional
from unittest import mock

import pytest

import error
import event_log
import main
import manifest_xml


@pytest.fixture(name="repo")
def fixture_repo():
    repo = main._Repo("repodir")
    # Overriding the command list here ensures that we are only testing
    # against a fixed set of commands, reducing fragility to new
    # subcommands being added to the main repo tool.
    repo.commands = {"start": None, "sync": None, "smart": None}
    return repo


@pytest.fixture(name="mock_config")
def fixture_mock_config():
    return mock.MagicMock()


@mock.patch.object(time, "sleep")
def test_autocorrect_delay(mock_sleep, repo, mock_config):
    """Test autocorrect with positive delay."""
    mock_config.GetString.return_value = "10"

    res = repo._autocorrect_command_name("tart", mock_config)

    mock_config.GetString.assert_called_with("help.autocorrect")
    mock_sleep.assert_called_with(1.0)
    assert res == "start"


@mock.patch.object(time, "sleep")
def test_autocorrect_delay_one(mock_sleep, repo, mock_config):
    """Test autocorrect with '1' (0.1s delay, not immediate)."""
    mock_config.GetString.return_value = "1"

    res = repo._autocorrect_command_name("tart", mock_config)

    mock_sleep.assert_called_with(0.1)
    assert res == "start"


@mock.patch.object(time, "sleep", side_effect=KeyboardInterrupt())
def test_autocorrect_delay_interrupt(mock_sleep, repo, mock_config):
    """Test autocorrect handles KeyboardInterrupt during delay."""
    mock_config.GetString.return_value = "10"

    res = repo._autocorrect_command_name("tart", mock_config)

    mock_sleep.assert_called_with(1.0)
    assert res is None


@mock.patch.object(time, "sleep")
def test_autocorrect_immediate(mock_sleep, repo, mock_config):
    """Test autocorrect with immediate/negative delay."""
    # Test numeric negative.
    mock_config.GetString.return_value = "-1"
    res = repo._autocorrect_command_name("tart", mock_config)
    mock_sleep.assert_not_called()
    assert res == "start"

    # Test string boolean "true".
    mock_config.GetString.return_value = "true"
    res = repo._autocorrect_command_name("tart", mock_config)
    mock_sleep.assert_not_called()
    assert res == "start"

    # Test string boolean "yes".
    mock_config.GetString.return_value = "YES"
    res = repo._autocorrect_command_name("tart", mock_config)
    mock_sleep.assert_not_called()
    assert res == "start"

    # Test string boolean "immediate".
    mock_config.GetString.return_value = "Immediate"
    res = repo._autocorrect_command_name("tart", mock_config)
    mock_sleep.assert_not_called()
    assert res == "start"


def test_autocorrect_zero_or_show(repo, mock_config):
    """Test autocorrect with zero delay (suggestions only)."""
    # Test numeric zero.
    mock_config.GetString.return_value = "0"
    res = repo._autocorrect_command_name("tart", mock_config)
    assert res is None

    # Test string boolean "false".
    mock_config.GetString.return_value = "False"
    res = repo._autocorrect_command_name("tart", mock_config)
    assert res is None

    # Test string boolean "show".
    mock_config.GetString.return_value = "show"
    res = repo._autocorrect_command_name("tart", mock_config)
    assert res is None


def test_autocorrect_never(repo, mock_config):
    """Test autocorrect with 'never'."""
    mock_config.GetString.return_value = "never"
    res = repo._autocorrect_command_name("tart", mock_config)
    assert res is None


@mock.patch.object(builtins, "input", return_value="y")
def test_autocorrect_prompt_yes(mock_input, repo, mock_config):
    """Test autocorrect with prompt and user answers yes."""
    mock_config.GetString.return_value = "prompt"

    res = repo._autocorrect_command_name("tart", mock_config)

    assert res == "start"


@mock.patch.object(builtins, "input", return_value="n")
def test_autocorrect_prompt_no(mock_input, repo, mock_config):
    """Test autocorrect with prompt and user answers no."""
    mock_config.GetString.return_value = "prompt"

    res = repo._autocorrect_command_name("tart", mock_config)

    assert res is None


@mock.patch.object(builtins, "input", return_value="y")
def test_autocorrect_multiple_candidates(mock_input, repo, mock_config):
    """Test autocorrect with multiple matches forces a prompt."""
    mock_config.GetString.return_value = "10"  # Normally just delay

    # 'snart' matches both 'start' and 'smart' with > 0.7 ratio
    res = repo._autocorrect_command_name("snart", mock_config)

    # Because there are multiple candidates, it should prompt
    mock_input.assert_called_once()
    assert res == "start"


@mock.patch.object(builtins, "input", side_effect=KeyboardInterrupt())
def test_autocorrect_prompt_interrupt(mock_input, repo, mock_config):
    """Test autocorrect with prompt and user interrupts."""
    mock_config.GetString.return_value = "prompt"

    res = repo._autocorrect_command_name("tart", mock_config)

    assert res is None


def test_event_log_disabled_skips_add_and_git_hash() -> None:
    """Test disabled EventLog returns None and skips GetCommitRevisionId."""
    log = event_log.EventLog(enabled=False)
    project = mock.MagicMock()

    assert log.Add("sync", event_log.TASK_COMMAND, 1.0) is None
    assert (
        log.AddSync(project, event_log.TASK_SYNC_NETWORK, 1.0, 2.0, True)
        is None
    )
    project.GetCommitRevisionId.assert_not_called()


@mock.patch.object(manifest_xml, "RepoClient")
def test_run_long_gates_event_log_on_flag(
    mock_client_cls: mock.MagicMock, tmp_path: Path
) -> None:
    """Test _RunLong enables cmd.event_log only when --event-log is set."""
    client = mock_client_cls.return_value
    client.manifest.IsMirror = False
    client.manifest.manifestProject.config.DumpConfigDict.return_value = {}
    repo = main._Repo("repodir")

    for log_path, expected in (
        (None, False),
        (str(tmp_path / "events.log"), True),
    ):
        cmd = mock.MagicMock()
        cmd.event_log = event_log.EventLog(enabled=False)
        cmd.manifest = client.manifest
        cmd.MULTI_MANIFEST_SUPPORT = True
        cmd.OptionParser.parse_args.return_value = (mock.MagicMock(), [])
        cmd.ReadEnvironmentOptions.side_effect = lambda copts: copts
        cmd.Execute.return_value = 0
        repo.commands = {"sync": mock.Mock(return_value=cmd)}
        gopts = mock.MagicMock(
            color=None,
            submanifest_path="",
            pager=False,
            time=False,
            event_log=log_path,
            git_trace2_event_log=None,
        )

        assert repo._RunLong("sync", gopts, [], mock.MagicMock()) == 0
        assert cmd.event_log.enabled is expected
        assert bool(log_path and Path(log_path).exists()) is expected


@pytest.mark.usefixtures("agent_session")
@pytest.mark.parametrize(
    "setting, name, similar",
    (
        ("prompt", "tart", "Similar command: start."),
        # With more than one similar command, repo always asks.
        ("10", "snart", "Similar commands: start, smart."),
    ),
)
def test_autocorrect_prompt_in_agent_session(
    capsys: pytest.CaptureFixture,
    repo: main._Repo,
    mock_config: mock.MagicMock,
    setting: str,
    name: str,
    similar: str,
) -> None:
    """Nobody is asked whether to run a similar command in an agent session."""
    mock_config.GetString.return_value = setting

    with mock.patch.object(builtins, "input") as mock_input:
        with pytest.raises(error.NonInteractiveError):
            repo._autocorrect_command_name(name, mock_config)

    mock_input.assert_not_called()
    assert capsys.readouterr().err == (
        "error: repo does not ask questions in an agent session, so no "
        "command was run.\n"
        f"hint: '{name}' is not a repo command.  {similar}\n"
    )


@pytest.mark.usefixtures("agent_session")
@pytest.mark.parametrize(
    "setting, expected", (("immediate", "start"), ("show", None))
)
def test_autocorrect_no_prompt_in_agent_session(
    repo: main._Repo,
    mock_config: mock.MagicMock,
    setting: str,
    expected: Optional[str],
) -> None:
    """The settings that ask nothing work in an agent session as anywhere."""
    mock_config.GetString.return_value = setting

    assert repo._autocorrect_command_name("tart", mock_config) == expected


@pytest.mark.parametrize(
    "agent, known_user, asks, stops",
    (
        (False, None, True, False),
        (False, "user", False, False),
        (True, None, False, True),
        # What a netrc file has needs no person.
        (True, "user", False, False),
    ),
)
def test_add_password_from_user_input(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    agent: bool,
    known_user: Optional[str],
    asks: bool,
    stops: bool,
) -> None:
    """Only a person is asked for a user name & a password."""
    if agent:
        monkeypatch.setenv("REPO_NON_INTERACTIVE", "1")
    handler = mock.Mock()
    handler.passwd.find_user_password.return_value = (known_user, "secret")
    req = mock.Mock()
    req.get_full_url.return_value = "https://user:pw@example.com/a?token=1"

    with mock.patch.object(
        builtins, "input", return_value="typed"
    ) as mock_input, mock.patch.object(
        main.getpass, "getpass", return_value="typed"
    ) as mock_getpass:
        if stops:
            with pytest.raises(error.NonInteractiveError):
                main._AddPasswordFromUserInput(handler, "Unauthorized", req)
        else:
            main._AddPasswordFromUserInput(handler, "Unauthorized", req)

    assert mock_input.called == asks
    assert mock_getpass.called == asks
    assert handler.passwd.add_password.called == asks
    captured = capsys.readouterr()
    # What the server said comes with the questions only.
    assert captured.out == ("Unauthorized\n" if asks else "")
    assert captured.err == (
        "error: repo does not ask questions in an agent session, so it could "
        "not sign in to example.com.\n"
        "hint: A user name and a password are for a person to type.  repo "
        "also reads them from a netrc file.\n"
        if stops
        else ""
    )
