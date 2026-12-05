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

"""E2E tests for how repo adapts to where it runs & to who runs it."""

from pathlib import Path
from typing import Any, Dict, List, NamedTuple

import harness
import pytest


needs_pty = pytest.mark.skipif(
    not harness.HAS_PTY, reason="pseudo-terminals are required"
)

# Starts the escape sequences for color & for erasing (part of) a line.
CSI = "\x1b["


class Where(NamedTuple):
    """Somewhere repo can run, and what it is to do there."""

    name: str
    # Whether stdin, stdout & stderr are a terminal, and what is in the
    # environment.
    tty: bool
    env: Dict[str, str]
    # Whether repo redraws lines & uses color by default.
    redraws: bool
    # Whether repo may wait for a person, e.g. to quit a pager.
    person: bool


WHERE = [
    Where("pipe", False, {}, redraws=False, person=False),
    Where("dumb-terminal", True, {"TERM": "dumb"}, redraws=False, person=True),
    Where("terminal", True, {}, redraws=True, person=True),
    # An AI coding agent runs repo: see docs/agent-sessions.md.
    Where(
        "agent-REPO_NON_INTERACTIVE",
        True,
        {"REPO_NON_INTERACTIVE": "1"},
        redraws=False,
        person=False,
    ),
    Where(
        "agent-AI_AGENT",
        True,
        {"AI_AGENT": "some-agent"},
        redraws=False,
        person=False,
    ),
    Where(
        "agent-ANTIGRAVITY_AGENT",
        True,
        {"ANTIGRAVITY_AGENT": "1"},
        redraws=False,
        person=False,
    ),
    Where(
        "agent-switched-off",
        True,
        {"REPO_NON_INTERACTIVE": "0", "AI_AGENT": "some-agent"},
        redraws=True,
        person=True,
    ),
]


def _where(expectation: str) -> List[Any]:
    """Return pytest params of (tty, env, `expectation`) for all of WHERE."""
    return [
        pytest.param(
            where.tty,
            where.env,
            getattr(where, expectation),
            id=where.name,
            marks=[needs_pty] if where.tty else [],
        )
        for where in WHERE
    ]


OUTPUTS = _where("redraws")
PEOPLE = _where("person")


def _user_config(client: harness.RepoClient) -> str:
    """Return the path of the user-level git config of `client`."""
    return str(Path(client.env["HOME"]) / ".gitconfig")


def _checkout_with_change(
    host: harness.GitHost, client: harness.RepoClient
) -> harness.ServerRepo:
    """Sync a project & modify a file in it, for `repo status` to report.

    Returns:
        The project's repo on the server.
    """
    foo = host.create_repo("platform/foo", {"f": "foo"})
    host.create_manifest(
        harness.manifest_xml('<project name="platform/foo" path="foo" />')
    )
    client.init(host.manifest_url)
    client.sync()
    (client.top / "foo" / "f").write_text("changed")
    # The harness turns color off for all the other tests.
    harness.run_git(
        "config", "--file", _user_config(client), "color.ui", "auto"
    )
    return foo


@pytest.mark.parametrize("tty,env,redraws", OUTPUTS)
@pytest.mark.parametrize("args", [[], ["--verbose"]])
def test_progress(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    env: Dict[str, str],
    redraws: bool,
    args: List[str],
) -> None:
    """repo, and the git it runs, only draw progress where redraws work."""
    host.create_repo("platform/foo", {"f": "foo"})
    host.create_repo("platform/bar", {"f": "bar"})
    host.create_manifest(
        harness.manifest_xml(
            '<project name="platform/foo" path="foo" />',
            '<project name="platform/bar" path="bar" />',
        )
    )
    client.env.update(env)
    # By default git only draws progress for what takes it a while.
    client.env["GIT_PROGRESS_DELAY"] = "0"

    init = client.init(host.manifest_url, *args, tty=tty)
    sync = client.sync(*args, tty=tty)

    if redraws:
        # git, which the launcher runs to get repo itself, and then repo.
        assert "\r" in init.output
        assert "\rSyncing: 100% (2/2), done in " in sync.output
        assert CSI in sync.output
    else:
        for result in (init, sync):
            assert "\r" not in result.output
            assert CSI not in result.output
    # The rest of the output is there either way.
    fetched = f"From {host.url_of('platform/foo')}\n"
    assert (fetched in sync.output) == bool(args)
    assert (client.top / "foo" / "f").read_text() == "foo"
    assert (client.top / "bar" / "f").read_text() == "bar"


@pytest.mark.parametrize("tty,env,shows_color", OUTPUTS)
def test_color(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    env: Dict[str, str],
    shows_color: bool,
) -> None:
    """By default, repo only uses color where it shows; a flag overrides."""
    _checkout_with_change(host, client)
    client.env.update(env)

    for args, expected in (
        ([], shows_color),
        (["--color=always"], True),
        (["--color=never"], False),
    ):
        result = client.run(*args, "status", tty=tty)
        assert "project foo/" in result.stdout
        assert (CSI in result.output) == expected, args

    # So does the user's git config.
    harness.run_git(
        "config", "--file", _user_config(client), "color.ui", "always"
    )
    assert CSI in client.run("status", tty=tty).output


@pytest.mark.parametrize(
    "env,term",
    [
        ({}, "xterm"),
        ({"TERM": "dumb"}, "dumb"),
        ({"REPO_NON_INTERACTIVE": "1"}, "dumb"),
        ({"AI_AGENT": "some-agent"}, "dumb"),
        ({"ANTIGRAVITY_AGENT": "1"}, "dumb"),
        ({"REPO_NON_INTERACTIVE": "0", "AI_AGENT": "some-agent"}, "xterm"),
    ],
)
def test_git_terminal(
    host: harness.GitHost,
    client: harness.RepoClient,
    env: Dict[str, str],
    term: str,
) -> None:
    """In an agent session, the git that repo runs prints plain output too.

    git does on a dumb terminal, so repo tells it that the terminal is one.  A
    hook that git runs in a rebase shows what git was told.
    """
    foo = _checkout_with_change(host, client)
    client.run("start", "topic", "foo")
    client.git("foo", "commit", "-q", "-a", "-m", "local change")
    foo.commit({"upstream": "new"})
    client.sync("-n")
    hook = (
        client.top
        / "foo"
        / client.git("foo", "rev-parse", "--git-path", "hooks/pre-rebase")
    )
    # Not write_text(), which would end the lines with `\r\n` on Windows.
    hook.write_bytes(b'#!/bin/sh\necho "git has TERM=$TERM"\n')
    hook.chmod(0o755)
    client.env.update(env)

    result = client.run("rebase", "foo")

    assert f"git has TERM={term}\n" in result.output
    assert (client.top / "foo" / "upstream").read_text() == "new"


@needs_pty
@pytest.mark.parametrize("term,shows_color", [("xterm", True), ("dumb", False)])
def test_color_in_pager(
    host: harness.GitHost,
    client: harness.RepoClient,
    term: str,
    shows_color: bool,
) -> None:
    """Output through repo's pager is colored for the pager's terminal."""
    _checkout_with_change(host, client)
    client.env["TERM"] = term
    client.env["GIT_PAGER"] = "sed -e s/^/paged:/"

    result = client.run("status", tty=True)

    lines = result.stdout.splitlines()
    assert lines and all(line.startswith("paged:") for line in lines)
    assert "project foo/" in result.stdout
    assert (CSI in result.output) == shows_color


@pytest.mark.parametrize("tty,env,person", PEOPLE)
def test_pager(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    env: Dict[str, str],
    person: bool,
) -> None:
    """repo only starts a pager for a person to read & quit it."""
    _checkout_with_change(host, client)
    client.env.update(env)
    client.env["GIT_PAGER"] = "sed -e s/^/paged:/"

    for args, expected in (
        # A command that pages its output, and one that is told to.
        (["status"], "project foo/"),
        (["--paginate", "list"], "foo : platform/foo"),
    ):
        result = client.run(*args, tty=tty)
        assert expected in result.stdout
        assert ("paged:" in result.stdout) == person, args
