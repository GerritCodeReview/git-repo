# Copyright (C) 2020 The Android Open Source Project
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

"""Unittests for the subcmds/init.py module."""

from typing import List, Optional, Tuple
from unittest import mock

import pytest

import error
import interaction
from subcmds import init


@pytest.mark.parametrize(
    "argv",
    (
        [],
        ["-s"],
        ["--smart-sync"],
        ["--no-smart-sync"],
        ["--head"],
        ["--smart-sync-branch=git_main-warmup"],
        ["--smart-sync-branch="],
        ["--manifest-depth=0"],
        ["--manifest-depth=1"],
    ),
)
def test_cli_parser_good(argv: List[str]) -> None:
    """Check valid command line options."""
    cmd = init.Init()
    opts, args = cmd.OptionParser.parse_args(argv)
    cmd.ValidateOptions(opts, args)


@pytest.mark.parametrize(
    "argv,expected",
    (
        ([], None),
        (["--smart-sync-branch=git_main-warmup"], "git_main-warmup"),
        (["--smart-sync-branch="], ""),
    ),
)
def test_cli_smart_sync_branch_value(
    argv: List[str], expected: Optional[str]
) -> None:
    """Check --smart-sync-branch parsed values."""
    cmd = init.Init()
    opts, args = cmd.OptionParser.parse_args(argv)
    cmd.ValidateOptions(opts, args)
    assert opts.smart_sync_branch == expected


@pytest.mark.parametrize(
    "argv,expected",
    (
        ([], None),
        (["--manifest-depth=0"], 0),
        (["--manifest-depth=2"], 2),
    ),
)
def test_manifest_depth_option(
    argv: List[str], expected: Optional[int]
) -> None:
    """Check --manifest-depth defaults to None so re-init preserves config."""
    cmd = init.Init()
    opts, _ = cmd.OptionParser.parse_args(argv)
    assert opts.manifest_depth == expected


@pytest.mark.parametrize(
    "argv",
    (
        # Too many arguments.
        ["url", "asdf"],
        # Conflicting options.
        ["--mirror", "--archive"],
        ["--standalone-manifest", "--smart-sync-branch=git_main-warmup"],
        ["--standalone-manifest", "--smart-sync-branch="],
    ),
)
def test_cli_parser_bad(argv: List[str]) -> None:
    """Check invalid command line options."""
    cmd = init.Init()
    opts, args = cmd.OptionParser.parse_args(argv)
    with pytest.raises(SystemExit):
        cmd.ValidateOptions(opts, args)


@pytest.mark.parametrize(
    "settings, expected",
    (
        ((), "the name, email and color questions"),
        (("user.name",), "the name, email and color questions"),
        (("user.email", "color.ui"), "the name and email questions"),
        (("user.name", "user.email"), "the color question"),
        (("user.name", "user.email", "color.status"), None),
    ),
)
def test_note_skipped_questions(
    settings: Tuple[str, ...], expected: Optional[str]
) -> None:
    """The note names the questions that a person would get, if any."""
    # The checkout has the identity, and the user the color settings.
    manifest = mock.Mock()
    manifest.manifestProject.config.Has.side_effect = [
        x for x in settings if x.startswith("user.")
    ].__contains__
    client = mock.Mock()
    client.globalConfig.Has.side_effect = [
        x for x in settings if x.startswith("color.")
    ].__contains__
    cmd = init.Init(client=client, manifest=manifest)

    with mock.patch.object(interaction, "note_skipped") as note_skipped:
        cmd._NoteSkippedQuestions()

    assert note_skipped.mock_calls == (
        [mock.call(expected)] if expected else []
    )


@pytest.mark.parametrize(
    "existing_checkout, consequence",
    (
        (False, "nothing was initialized"),
        (True, "nothing was changed"),
    ),
)
def test_config_name_in_agent_session(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    existing_checkout: bool,
    consequence: str,
) -> None:
    """--config-name asks questions, so it stops before it does anything."""
    monkeypatch.setenv("REPO_NON_INTERACTIVE", "1")
    # Anything else that the command goes on to use would make a mock fail.
    manifest = mock.Mock(
        spec_set=["IsMirror", "manifestProject"],
        IsMirror=False,
        manifestProject=mock.Mock(
            spec_set=["Exists"], Exists=existing_checkout
        ),
    )
    cmd = init.Init(manifest=manifest)
    opts, args = cmd.OptionParser.parse_args(["--config-name"])

    with pytest.raises(error.NonInteractiveError):
        cmd.Execute(opts, args)

    assert capsys.readouterr().err == (
        "error: repo does not ask questions in an agent session, so "
        f"{consequence}.\n"
        "hint: --config-name asks for a name and an email.  Leave it out, "
        "and set user.name and user.email with `git config --global` "
        "instead.\n"
    )
