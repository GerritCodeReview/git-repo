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
import io
import os
from pathlib import Path
import shutil
import time
from typing import Optional
from unittest import mock

import pytest

import error
import event_log
import git_config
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


class _TtyStringIO(io.StringIO):
    """StringIO stream that reports itself as a TTY."""

    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize(
    "gcert_path,expected",
    [
        ("/usr/bin/gcert", True),
        ("/usr/local/bin/gcert", True),
        (None, False),
    ],
)
def test_is_google_corp_machine(
    gcert_path: Optional[str], expected: bool
) -> None:
    """Test Google corp machine detection via gcert on PATH."""
    with mock.patch.object(shutil, "which", return_value=gcert_path) as mock_w:
        assert main._IsGoogleCorpMachine() is expected
    mock_w.assert_called_once_with("gcert")


def test_is_in_abfs_workspace(tmp_path: Path) -> None:
    """Test .abfs.ws detection in current and ancestor directories."""
    outside = tmp_path / "regular" / "sub"
    outside.mkdir(parents=True)
    assert main._IsInAbfsWorkspace(str(outside)) is False

    ws_file_root = tmp_path / "ws_file"
    nested = ws_file_root / "a" / "b"
    nested.mkdir(parents=True)
    (ws_file_root / ".abfs.ws").write_text("", encoding="utf-8")
    assert main._IsInAbfsWorkspace(str(ws_file_root)) is True
    assert main._IsInAbfsWorkspace(str(nested)) is True

    ws_dir_root = tmp_path / "ws_dir"
    (ws_dir_root / ".abfs.ws").mkdir(parents=True)
    nested_dir = ws_dir_root / "sub"
    nested_dir.mkdir()
    assert main._IsInAbfsWorkspace(str(nested_dir)) is True


def test_is_in_abfs_workspace_getcwd_error() -> None:
    """Test _IsInAbfsWorkspace returns False when os.getcwd fails."""
    with mock.patch.object(os, "getcwd", side_effect=OSError("gone")):
        assert main._IsInAbfsWorkspace() is False


def test_maybe_show_abfs_banner_shows_first_three_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Test banner displays on the first 3 runs and stops afterward."""
    cfg_root = tmp_path / "cfg"
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setenv("REPO_CONFIG_DIR", str(cfg_root))
    monkeypatch.setattr(git_config.RepoConfig, "_ForUser", None)

    config_file = cfg_root / ".repoconfig" / "config"
    with mock.patch.object(main, "_IsGoogleCorpMachine", return_value=True):
        for expected_count in (1, 2, 3):
            stream = _TtyStringIO()
            shown = main._MaybeShowAbfsBanner(
                stream=stream, start_dir=str(work_dir)
            )
            assert shown is True
            output = stream.getvalue()
            assert "go/abfs" in output
            assert output == main._ABFS_BANNER
            assert (
                git_config.RepoConfig(configfile=config_file).GetInt(
                    "repo.abfsBannerCount"
                )
                == expected_count
            )

        # 4th and subsequent runs should not display the banner.
        stream = _TtyStringIO()
        assert (
            main._MaybeShowAbfsBanner(stream=stream, start_dir=str(work_dir))
            is False
        )
        assert stream.getvalue() == ""
        assert (
            git_config.RepoConfig(configfile=config_file).GetInt(
                "repo.abfsBannerCount"
            )
            == 3
        )


def test_maybe_show_abfs_banner_skips_non_googler(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Test banner is skipped outside Googler environments."""
    cfg_root = tmp_path / "cfg"
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setenv("REPO_CONFIG_DIR", str(cfg_root))
    monkeypatch.setattr(git_config.RepoConfig, "_ForUser", None)

    stream = _TtyStringIO()
    with mock.patch.object(main, "_IsGoogleCorpMachine", return_value=False):
        assert (
            main._MaybeShowAbfsBanner(stream=stream, start_dir=str(work_dir))
            is False
        )

    assert stream.getvalue() == ""
    assert not (cfg_root / ".repoconfig").exists()


def test_maybe_show_abfs_banner_skips_in_abfs_workspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Test banner is skipped inside an ABFS workspace without counting."""
    cfg_root = tmp_path / "cfg"
    abfs_ws = tmp_path / "abfs"
    abfs_sub = abfs_ws / "sub"
    abfs_sub.mkdir(parents=True)
    (abfs_ws / ".abfs.ws").write_text("", encoding="utf-8")
    regular_dir = tmp_path / "regular"
    regular_dir.mkdir()
    monkeypatch.setenv("REPO_CONFIG_DIR", str(cfg_root))
    monkeypatch.setattr(git_config.RepoConfig, "_ForUser", None)

    with mock.patch.object(main, "_IsGoogleCorpMachine", return_value=True):
        stream = _TtyStringIO()
        assert (
            main._MaybeShowAbfsBanner(stream=stream, start_dir=str(abfs_sub))
            is False
        )
        assert stream.getvalue() == ""
        assert not (cfg_root / ".repoconfig").exists()

        # Subsequent run outside ABFS still starts at count 1.
        stream = _TtyStringIO()
        assert (
            main._MaybeShowAbfsBanner(stream=stream, start_dir=str(regular_dir))
            is True
        )
        assert "go/abfs" in stream.getvalue()
        config_file = cfg_root / ".repoconfig" / "config"
        assert (
            git_config.RepoConfig(configfile=config_file).GetInt(
                "repo.abfsBannerCount"
            )
            == 1
        )


def test_maybe_show_abfs_banner_skips_non_tty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Test banner is skipped when stderr is not a TTY."""
    cfg_root = tmp_path / "cfg"
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setenv("REPO_CONFIG_DIR", str(cfg_root))
    monkeypatch.setattr(git_config.RepoConfig, "_ForUser", None)

    stream = io.StringIO()
    with mock.patch.object(main, "_IsGoogleCorpMachine", return_value=True):
        assert (
            main._MaybeShowAbfsBanner(stream=stream, start_dir=str(work_dir))
            is False
        )

    assert stream.getvalue() == ""
    assert not (cfg_root / ".repoconfig").exists()


def test_maybe_show_abfs_banner_invalid_config_value(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Test invalid repo.abfsBannerCount value resets count gracefully."""
    cfg_root = tmp_path / "cfg"
    config_file = cfg_root / ".repoconfig" / "config"
    git_config.RepoConfig(configfile=config_file).SetString(
        "repo.abfsBannerCount", "not-a-number"
    )
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setenv("REPO_CONFIG_DIR", str(cfg_root))
    monkeypatch.setattr(git_config.RepoConfig, "_ForUser", None)

    stream = _TtyStringIO()
    with mock.patch.object(main, "_IsGoogleCorpMachine", return_value=True):
        assert (
            main._MaybeShowAbfsBanner(stream=stream, start_dir=str(work_dir))
            is True
        )

    assert "go/abfs" in stream.getvalue()
    assert (
        git_config.RepoConfig(configfile=config_file).GetInt(
            "repo.abfsBannerCount"
        )
        == 1
    )


@pytest.mark.parametrize(
    "exc",
    [OSError("unreadable"), error.GitError("corrupt config")],
)
def test_maybe_show_abfs_banner_read_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, exc: Exception
) -> None:
    """Test errors while reading config fail silently without printing."""
    cfg_root = tmp_path / "cfg"
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setenv("REPO_CONFIG_DIR", str(cfg_root))
    monkeypatch.setattr(git_config.RepoConfig, "_ForUser", None)

    stream = _TtyStringIO()
    with mock.patch.object(main, "_IsGoogleCorpMachine", return_value=True):
        with mock.patch.object(
            git_config.RepoConfig, "GetInt", side_effect=exc
        ):
            assert (
                main._MaybeShowAbfsBanner(
                    stream=stream, start_dir=str(work_dir)
                )
                is False
            )

    assert stream.getvalue() == ""


@pytest.mark.parametrize(
    "exc",
    [OSError("read-only"), error.GitError("lock failed")],
)
def test_maybe_show_abfs_banner_write_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, exc: Exception
) -> None:
    """Test errors while persisting count fail silently without printing."""
    cfg_root = tmp_path / "cfg"
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setenv("REPO_CONFIG_DIR", str(cfg_root))
    monkeypatch.setattr(git_config.RepoConfig, "_ForUser", None)

    stream = _TtyStringIO()
    with mock.patch.object(main, "_IsGoogleCorpMachine", return_value=True):
        with mock.patch.object(
            git_config.RepoConfig, "SetInt", side_effect=exc
        ):
            assert (
                main._MaybeShowAbfsBanner(
                    stream=stream, start_dir=str(work_dir)
                )
                is False
            )

    assert stream.getvalue() == ""


def test_main_invokes_abfs_banner(tmp_path: Path) -> None:
    """Test _Main invokes _MaybeShowAbfsBanner before running commands."""
    repodir = tmp_path / ".repo"
    repodir.mkdir()
    with mock.patch.object(main, "_CheckWrapperVersion"):
        with mock.patch.object(main, "init_http"):
            with mock.patch.object(main, "_MaybeShowAbfsBanner") as mock_banner:
                with mock.patch.object(main._Repo, "_Run", return_value=0):
                    with pytest.raises(SystemExit) as exc_info:
                        main._Main(
                            [
                                f"--repo-dir={repodir}",
                                "--wrapper-version=2.74",
                                "--",
                                "status",
                            ]
                        )

    assert exc_info.value.code == 0
    mock_banner.assert_called_once_with()
