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

import contextlib
import http.server
import json
from pathlib import Path
import threading
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Tuple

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
    # Whether repo says that it does not ask questions, where it has some.
    agent: bool = False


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
        agent=True,
    ),
    Where(
        "agent-AI_AGENT",
        True,
        {"AI_AGENT": "some-agent"},
        redraws=False,
        person=False,
        agent=True,
    ),
    Where(
        "agent-ANTIGRAVITY_AGENT",
        True,
        {"ANTIGRAVITY_AGENT": "1"},
        redraws=False,
        person=False,
        agent=True,
    ),
    Where(
        "agent-on-pipe",
        False,
        {"REPO_NON_INTERACTIVE": "1"},
        redraws=False,
        person=False,
        agent=True,
    ),
    Where(
        "agent-switched-off",
        True,
        {"REPO_NON_INTERACTIVE": "0", "AI_AGENT": "some-agent"},
        redraws=True,
        person=True,
    ),
]


def _where(*expectations: str, agents_only: bool = False) -> List[Any]:
    """Return pytest params of (tty, env, *`expectations`) for all of WHERE.

    With `agents_only`, that is all of the agent sessions in WHERE.
    """
    return [
        pytest.param(
            where.tty,
            where.env,
            *(getattr(where, x) for x in expectations),
            id=where.name,
            marks=[needs_pty] if where.tty else [],
        )
        for where in WHERE
        if where.agent or not agents_only
    ]


OUTPUTS = _where("redraws")
PEOPLE = _where("person")
QUESTIONS = _where("person", "agent")
AGENTS = _where("agent")
AGENT_SESSIONS = _where(agents_only=True)

# What repo says wherever it does not ask a question in an agent session.
NO_QUESTIONS = "repo does not ask questions in an agent session"


def _user_config(client: harness.RepoClient) -> str:
    """Return the path of the user-level git config of `client`."""
    return str(Path(client.env["HOME"]) / ".gitconfig")


def _unset_color(client: harness.RepoClient) -> None:
    """Drop the color setting of the user, which the harness turns off.

    That leaves `repo init` with one setup question: whether to enable color.
    """
    harness.run_git(
        "config", "--file", _user_config(client), "--unset", "color.ui"
    )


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
    # The user of the tests is all set up, so repo init has nothing to ask.
    assert NO_QUESTIONS not in init.output
    # The rest of the output is there either way.
    fetched = f"From {host.url_of('platform/foo')}\n"
    assert (fetched in sync.output) == bool(args)
    assert (client.top / "foo" / "f").read_text() == "foo"
    assert (client.top / "bar" / "f").read_text() == "bar"


@pytest.mark.parametrize("tty,env,redraws", OUTPUTS)
def test_slow_git_progress(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    env: Dict[str, str],
    redraws: bool,
) -> None:
    """git draws no progress of its own accord where redraws do not work.

    Without an option that asks for it, git still draws progress for what
    takes it a while, wherever its output goes and even if it is to be quiet:
    here, as a fast-forward merge checks the new manifest out.
    """
    host.create_repo("platform/foo", {"f": "foo"})
    host.create_repo("platform/bar", {"f": "bar"})
    foo = '<project name="platform/foo" path="foo" />'
    bar = '<project name="platform/bar" path="bar" />'
    host.create_manifest(harness.manifest_xml(foo))
    client.init(host.manifest_url)
    client.sync()
    host.update_manifest(harness.manifest_xml(foo, bar))
    client.env.update(env)
    # Everything takes git a while with this.
    client.env["GIT_PROGRESS_DELAY"] = "0"

    sync = client.sync(tty=tty)

    assert ("Updating files: " in sync.output) == redraws
    if not redraws:
        assert "\r" not in sync.output
    # A terminal has but one stream.
    assert tty or sync.stderr == ""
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


# What git gets from a person's environment, and what it gets in an agent
# session: see test_git_settings().
PERSON_GIT = "TERM=xterm GIT_TERMINAL_PROMPT=1 GIT_PAGER=less GIT_EDITOR=vi"
AGENT_GIT = "TERM=dumb GIT_TERMINAL_PROMPT=0 GIT_PAGER=cat GIT_EDITOR=false"


@pytest.mark.parametrize(
    "env,expected",
    [
        pytest.param({}, PERSON_GIT, id="person"),
        pytest.param(
            {"TERM": "dumb"},
            PERSON_GIT.replace("xterm", "dumb"),
            id="dumb-terminal",
        ),
        pytest.param(
            {"REPO_NON_INTERACTIVE": "1"},
            AGENT_GIT,
            id="agent-REPO_NON_INTERACTIVE",
        ),
        pytest.param(
            {"AI_AGENT": "some-agent"}, AGENT_GIT, id="agent-AI_AGENT"
        ),
        pytest.param(
            {"ANTIGRAVITY_AGENT": "1"}, AGENT_GIT, id="agent-ANTIGRAVITY_AGENT"
        ),
        pytest.param(
            {"REPO_NON_INTERACTIVE": "0", "AI_AGENT": "some-agent"},
            PERSON_GIT,
            id="agent-switched-off",
        ),
    ],
)
def test_git_settings(
    host: harness.GitHost,
    client: harness.RepoClient,
    env: Dict[str, str],
    expected: str,
) -> None:
    """In an agent session, the git that repo runs is set up for one too.

    repo tells git that the terminal is a dumb one, where git prints plain
    output, and not to wait for a person: no question, pager or editor.  A hook
    that git runs in a rebase shows what git was told.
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
    hook.write_bytes(
        b"#!/bin/sh\n"
        b'echo "git has TERM=$TERM GIT_TERMINAL_PROMPT=$GIT_TERMINAL_PROMPT"'
        b' "GIT_PAGER=$GIT_PAGER GIT_EDITOR=$GIT_EDITOR"\n'
    )
    hook.chmod(0o755)
    # What a person may have, in place of the settings of the harness.
    client.env.update(
        {"GIT_TERMINAL_PROMPT": "1", "GIT_PAGER": "less", "GIT_EDITOR": "vi"}
    )
    client.env.update(env)

    result = client.run("rebase", "foo")

    assert f"git has {expected}\n" in result.output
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


@pytest.mark.parametrize("tty,env,person,agent", QUESTIONS)
def test_init_questions(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    env: Dict[str, str],
    person: bool,
    agent: bool,
) -> None:
    """`repo init` only asks its setup questions of a person.

    They are optional, so in an agent session it says that it skipped them.
    """
    host.create_manifest(harness.manifest_xml())
    _unset_color(client)
    client.env.update(env)

    result = client.init(host.manifest_url, tty=tty, stdin="y\n")

    question = "Enable color display in this user account (y/N)? "
    assert (question in result.stdout) == person
    note = f"note: skipped the color question, because {NO_QUESTIONS}.\n"
    assert (note in result.output) == agent
    # A terminal has all of the output.  Apart, the note is not in stdout.
    assert tty or note not in result.stdout
    assert "repo has been initialized in " in result.stdout
    color = harness.run_git(
        "config", "--file", _user_config(client), "--default", "", "color.ui"
    )
    assert color == ("auto" if person else "")


@pytest.mark.parametrize("tty,env,person,agent", QUESTIONS)
def test_init_config_name(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    env: Dict[str, str],
    person: bool,
    agent: bool,
) -> None:
    """`repo init --config-name` asks who the user is, which takes a person.

    So it stops in an agent session, rather than go on without the answers.
    """
    host.create_manifest(harness.manifest_xml())
    client.env.update(env)

    result = client.init(
        host.manifest_url,
        "--config-name",
        check=False,
        tty=tty,
        stdin="A Person\nperson@example.com\ny\n",
    )

    stop = (
        f"error: {NO_QUESTIONS}, so nothing was initialized.\n"
        "hint: --config-name asks for a name and an email.  Leave it out, "
        "and set user.name and user.email with `git config --global` "
        "instead.\n"
    )
    assert (stop in result.output) == agent
    assert tty or stop not in result.stdout
    # The stop is all that there is to say about it.
    assert "NonInteractiveError" not in result.output
    assert result.returncode == (1 if agent else 0)
    assert (client.repodir / "manifests").exists() == (not agent)
    assert ("Your Name" in result.stdout) == person
    if person:
        name = client.git(".repo/manifests", "config", "user.name")
        assert name == "A Person"


def test_init_mirror(host: harness.GitHost, client: harness.RepoClient) -> None:
    """A mirror has no setup questions, so there is nothing to skip or stop."""
    host.create_manifest(harness.manifest_xml())
    _unset_color(client)
    client.env["REPO_NON_INTERACTIVE"] = "1"

    for args in (["--mirror", "--config-name"], ["--config-name"]):
        result = client.init(host.manifest_url, *args)

        assert "repo mirror has been initialized in " in result.stdout
        assert NO_QUESTIONS not in result.output


def _checkout_with_hook(
    host: harness.GitHost, client: harness.RepoClient, hook_type: str
) -> None:
    """Sync a checkout whose manifest has a hook that nobody approved yet."""
    hook = "def main(**kwargs):\n    print('the hook ran')\n"
    host.create_repo("hooks", {f"{hook_type}.py": hook})
    host.create_repo("platform/foo", {"f": "foo"})
    host.create_manifest(
        harness.manifest_xml(
            '<project name="hooks" path="hooks" />',
            '<project name="platform/foo" path="foo" />',
            f'<repo-hooks in-project="hooks" enabled-list="{hook_type}" />',
        )
    )
    client.init(host.manifest_url)
    client.sync()


@pytest.mark.parametrize("tty,env,person,agent", QUESTIONS)
def test_sync_hook(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    env: Dict[str, str],
    person: bool,
    agent: bool,
) -> None:
    """`repo sync` only asks a person to approve the post-sync hook.

    The hook is optional, so in an agent session it says that it skipped it.
    """
    _checkout_with_hook(host, client, "post-sync")
    client.env.update(env)

    result = client.sync(tty=tty, stdin="yes\n")

    question = "Do you want to allow this script to run (yes/always/NO)? "
    assert (question in result.stdout) == person
    assert ("the hook ran\n" in result.stdout) == person
    note = (
        f"note: skipped the post-sync hook from {host.manifest_url}, "
        f"because {NO_QUESTIONS}.\n"
    )
    assert (note in result.output) == agent
    assert tty or note not in result.stdout

    # An option means the same thing to everyone.
    result = client.sync("--verify", tty=tty)
    assert "the hook ran\n" in result.stdout
    assert NO_QUESTIONS not in result.output


@pytest.mark.parametrize("tty,env,person,agent", QUESTIONS)
def test_upload_hook(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    env: Dict[str, str],
    person: bool,
    agent: bool,
) -> None:
    """`repo upload` needs approval for the pre-upload hook to go on.

    Only a person is asked for it.  An agent session says which options
    decide instead.
    """
    _checkout_with_hook(host, client, "pre-upload")
    client.run("start", "topic", "foo")
    (client.top / "foo" / "f").write_text("changed")
    client.git("foo", "commit", "-q", "-a", "-m", "local change")
    client.env.update(env)

    result = client.run("upload", check=False, tty=tty, stdin="no\n")

    assert result.returncode == 1
    assert "the hook ran" not in result.output
    question = "Do you want to allow this script to run (yes/always/NO)? "
    assert (question in result.stdout) == person
    stop = (
        f"error: {NO_QUESTIONS}, so the pre-upload hook from "
        f"{host.manifest_url} was not approved.\n"
        "hint: Pass --verify to run the hook, or --no-verify to skip it.\n"
    )
    assert (stop in result.output) == agent
    assert tty or stop not in result.stdout
    assert "NonInteractiveError" not in result.output
    # What everyone else gets, which names one of the options.
    denied = "ERROR: You must allow the pre-upload hook or use --no-verify.\n"
    assert (denied in result.output) == (not agent)


# Where the manifests of the upload tests send changes for review.  No upload
# gets that far: the tests are about what repo asks before it uploads.
REVIEW_URL = "https://review.invalid"


def _checkout_for_upload(
    host: harness.GitHost,
    client: harness.RepoClient,
    projects: Tuple[str, ...] = ("foo",),
) -> None:
    """Sync `projects` & commit a change to upload in each of them."""
    for name in projects:
        host.create_repo(f"platform/{name}", {"f": name})
    host.create_manifest(
        harness.manifest_xml(
            *(
                f'<project name="platform/{name}" path="{name}" />'
                for name in projects
            ),
            review=REVIEW_URL,
        )
    )
    client.init(host.manifest_url)
    client.sync()
    client.run("start", "topic", "--all")
    for name in projects:
        (client.top / name / "f").write_text("changed")
        client.git(name, "commit", "-q", "-a", "-m", "local change")


def _upload_stop(hint: str) -> str:
    """Return what `repo upload` prints as it stops in an agent session."""
    return f"error: {NO_QUESTIONS}, so nothing was uploaded.\nhint: {hint}\n"


@pytest.mark.parametrize("tty,env,agent", AGENTS)
def test_upload_confirmation(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    env: Dict[str, str],
    agent: bool,
) -> None:
    """`repo upload` asks before it uploads, except in an agent session.

    Everyone else is asked with or without a terminal, as scripts may pipe
    the answer in.  An agent session says which option answers instead.
    """
    _checkout_for_upload(host, client)
    client.env.update(env)

    result = client.run("upload", check=False, tty=tty, stdin="n\n")

    assert result.returncode == 1
    # What would be uploaded shows either way.
    assert "Upload project foo/ to remote branch main:" in result.stdout
    assert (f"to {REVIEW_URL} (y/N)? " in result.stdout) == (not agent)
    # An agent session is told where to as well, without the question.
    assert (f"to {REVIEW_URL}\n" in result.stdout) == agent
    stop = _upload_stop("To upload, pass --yes.")
    assert (stop in result.output) == agent
    assert tty or stop not in result.stdout
    assert "NonInteractiveError" not in result.output
    assert ("upload aborted by user" in result.output) == (not agent)


@pytest.mark.parametrize("tty,env,agent", AGENTS)
def test_upload_many_commits(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    env: Dict[str, str],
    agent: bool,
) -> None:
    """`repo upload` asks again about a lot of commits; see above.

    An agent session gets the warning before it stops at the first question,
    as the option that answers that one skips the warning.
    """
    _checkout_for_upload(host, client)
    # Make one commit a lot.
    review = f"review.{REVIEW_URL}"
    client.git("foo", "config", f"{review}.uploadwarningthreshold", "0")
    client.env.update(env)

    # With both questions to ask, and then with this one only.
    for autoupload, stdin in ((None, "y\nno\n"), ("true", "no\n")):
        if autoupload:
            client.git("foo", "config", f"{review}.autoupload", autoupload)

        result = client.run("upload", check=False, tty=tty, stdin=stdin)

        assert result.returncode == 1
        # An agent session stops at the first question, where there is one,
        # and does not get to the second.
        asked = f"to {REVIEW_URL} (y/N)? " in result.stdout
        assert asked == (not agent and not autoupload)
        warning = (
            "ATTENTION: You are uploading an unusually high number of commits"
        )
        # Once: where a person is asked about it, or where an agent stops.
        assert result.output.count(warning) == 1
        question = "If you are sure you intend to do this, type 'yes': "
        assert (question in result.output) == (not agent)
        stop = _upload_stop(
            "If you do mean to upload this many commits, pass --yes."
        )
        assert (stop in result.output) == agent
        assert tty or stop not in result.stdout
        assert _upload_stop("To upload, pass --yes.") not in result.output
        assert "NonInteractiveError" not in result.output
        assert ("upload aborted by user" in result.output) == (not agent)


@pytest.mark.parametrize("tty,env,agent", AGENTS)
def test_upload_branches(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    env: Dict[str, str],
    agent: bool,
) -> None:
    """`repo upload` opens no editor to pick branches in an agent session.

    It lists them instead, as the editor would.
    """
    _checkout_for_upload(host, client, projects=("foo", "bar"))
    # Make the one commit of a project a lot.
    threshold = f"review.{REVIEW_URL}.uploadwarningthreshold"
    client.git("foo", "config", threshold, "0")
    client.env.update(env)

    result = client.run("upload", check=False, tty=tty)

    assert result.returncode == 1
    # The list goes where the stop goes.
    assert ("Branches ready for upload:\n" in result.output) == agent
    assert tty or "Branches ready for upload:" not in result.stdout
    for name in ("foo", "bar"):
        ready = f"\nproject {name}/:\n branch topic ( 1 commit, "
        assert (ready in result.output) == agent
    # A person gets this warning after they pick branches in the editor.
    warning = "ATTENTION: One or more branches has an unusually high number"
    assert (warning in result.output) == agent
    stop = _upload_stop(
        "More than one branch is ready, and picking from them takes an "
        "editor.  To upload without one, pass --yes with --current-branch or "
        "--branch=NAME, and the projects to upload."
    )
    assert (stop in result.output) == agent
    assert tty or stop not in result.stdout
    assert "NonInteractiveError" not in result.output
    # The editor of the tests leaves the list as it is: all commented out.
    assert ("nothing uncommented for upload" in result.output) == (not agent)


@pytest.mark.parametrize("tty,env,agent", AGENTS)
def test_gc_confirmation(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    env: Dict[str, str],
    agent: bool,
) -> None:
    """`repo gc` asks before it deletes, except in an agent session."""
    host.create_repo("platform/foo", {"f": "foo"})
    host.create_repo("platform/bar", {"f": "bar"})
    foo = '<project name="platform/foo" path="foo" />'
    bar = '<project name="platform/bar" path="bar" />'
    host.create_manifest(harness.manifest_xml(foo, bar))
    client.init(host.manifest_url)
    client.sync()
    # Leave the git data of a project behind for `repo gc` to find.
    host.update_manifest(harness.manifest_xml(foo))
    client.sync()
    unused = client.repodir / "project-objects" / "platform" / "bar.git"
    assert unused.exists()
    client.env.update(env)

    result = client.run("gc", check=False, tty=tty, stdin="n\n")

    assert result.returncode == 1
    # What would be deleted, and what that means, shows either way.
    assert str(unused) in result.stdout
    assert "will be destroyed!" in result.stdout
    assert ("Proceed? [y/N] " in result.output) == (not agent)
    stop = (
        f"error: {NO_QUESTIONS}, so nothing was deleted.\n"
        "hint: To delete these projects, pass --yes.\n"
    )
    assert (stop in result.output) == agent
    assert tty or stop not in result.stdout
    assert "NonInteractiveError" not in result.output
    assert unused.exists()

    # A dry run deletes nothing, so it has nothing to ask anyone.
    result = client.run("gc", "--dry-run", tty=tty)
    assert f"Would have deleted {unused}\n" in result.stdout
    assert NO_QUESTIONS not in result.output
    assert unused.exists()

    # An option means the same thing to everyone.
    result = client.run("gc", "--yes", tty=tty)
    assert NO_QUESTIONS not in result.output
    assert not unused.exists()


@pytest.mark.parametrize("tty,env,agent", AGENTS)
def test_mistyped_command(
    client: harness.RepoClient,
    host: harness.GitHost,
    tty: bool,
    env: Dict[str, str],
    agent: bool,
) -> None:
    """repo asks whether to run a similar command, except in agent sessions."""
    host.create_manifest(harness.manifest_xml())
    client.init(host.manifest_url)
    client.env.update(env)

    # More than one command is close to this, so repo asks.
    result = client.run("statu", check=False, tty=tty, stdin="n\n")

    assert result.returncode == 1
    assert ("Run 'status' instead [y/N]? " in result.output) == (not agent)
    stop = (
        f"error: {NO_QUESTIONS}, so no command was run.\n"
        "hint: 'statu' is not a repo command.  Similar commands: status, "
    )
    assert (stop in result.output) == agent
    assert tty or stop not in result.stdout
    assert "NonInteractiveError" not in result.output


@pytest.mark.parametrize("tty,env,agent", AGENTS)
@pytest.mark.parametrize(
    "args,stdin,consequence,hint",
    [
        pytest.param(
            ["stage", "--interactive"],
            "q\n",
            "nothing was staged",
            "--interactive takes a person.  Stage files with `git add` in "
            "the projects instead.",
            id="stage",
        ),
        pytest.param(
            # The change in the project is not committed.
            ["rebase", "--interactive", "--auto-stash"],
            None,
            "nothing was rebased",
            "--interactive opens an editor, which takes a person.  Leave it "
            "out to rebase without one.",
            id="rebase",
        ),
    ],
)
def test_interactive_option(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    env: Dict[str, str],
    agent: bool,
    args: List[str],
    stdin: Optional[str],
    consequence: str,
    hint: str,
) -> None:
    """An option that asks for an interactive session takes a person."""
    _checkout_with_change(host, client)
    client.run("start", "topic", "foo")
    client.env.update(env)

    result = client.run(*args, "foo", check=False, tty=tty, stdin=stdin)

    stop = f"error: {NO_QUESTIONS}, so {consequence}.\nhint: {hint}\n"
    assert (stop in result.output) == agent
    assert tty or stop not in result.stdout
    assert "NonInteractiveError" not in result.output
    assert result.returncode == (1 if agent else 0)


class _SignInHandler(http.server.BaseHTTPRequestHandler):
    """Answers every request by asking for a user name & a password."""

    def do_GET(self) -> None:
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="e2e"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        """Keep the requests out of the output of the tests."""


@contextlib.contextmanager
def _sign_in_server() -> Iterator[str]:
    """Run a local HTTP server that wants a sign-in, and yield a URL on it."""
    server = http.server.HTTPServer(("127.0.0.1", 0), _SignInHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/default.xml"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize("tty,env", AGENT_SESSIONS)
def test_http_sign_in(
    client: harness.RepoClient, tty: bool, env: Dict[str, str]
) -> None:
    """repo asks for no user name & password in an agent session.

    Anywhere else it asks for the password at the terminal of whoever runs the
    tests, whatever its input is, so this only runs agent sessions.
    """
    client.env.update(env)

    with _sign_in_server() as url:
        result = client.init(url, "--standalone-manifest", check=False, tty=tty)

    assert result.returncode == 1
    stop = (
        f"error: {NO_QUESTIONS}, so it could not sign in to 127.0.0.1.\n"
        "hint: A user name and a password are for a person to type.  repo "
        "also reads them from a netrc file.\n"
    )
    assert stop in result.output
    assert tty or stop not in result.stdout
    assert "NonInteractiveError" not in result.output
    assert "User: " not in result.output


def _trace2_sessions(logs: Path) -> Dict[str, List[Dict[str, Any]]]:
    """Return the trace2 events in the files of `logs`, by session ID."""
    sessions: Dict[str, List[Dict[str, Any]]] = {}
    for path in logs.iterdir():
        for line in path.read_text().splitlines():
            event = json.loads(line)
            sessions.setdefault(event["sid"], []).append(event)
    return sessions


@pytest.mark.parametrize(
    "args, logged",
    (
        pytest.param(["rebase", "--interactive"], True, id="command"),
        # repo logs the commands that it starts, and none starts here.
        pytest.param(["statu"], False, id="mistyped-command"),
    ),
)
def test_trace2_log(
    host: harness.GitHost,
    client: harness.RepoClient,
    tmp_path: Path,
    args: List[str],
    logged: bool,
) -> None:
    """The trace2 logs have what tells agent sessions apart.

    repo logs the one error name of all the stops at a question.  git logs
    the environment variables that it is set to, which can say who ran a
    command, for the git commands that repo runs.
    """
    host.create_manifest(harness.manifest_xml())
    client.init(host.manifest_url)
    logs = tmp_path / "trace2"
    logs.mkdir()
    # Where git & repo are to log, and what git is to log of the environment.
    for name, value in (("eventTarget", str(logs)), ("envVars", "AI_AGENT")):
        harness.run_git(
            "config", "--file", _user_config(client), f"trace2.{name}", value
        )
    client.env["AI_AGENT"] = "some-agent"

    result = client.run(*args, check=False)

    assert result.returncode == 1
    assert f"error: {NO_QUESTIONS}, so " in result.stderr
    sessions = _trace2_sessions(logs)
    # A session ID is the IDs of a process & of its ancestors, joined by "/".
    repo_sids = [x for x in sessions if x.split("/")[-1].startswith("repo-")]
    assert len(repo_sids) == int(logged)
    errors = [
        event["msg"]
        for sid in repo_sids
        for event in sessions[sid]
        if event["event"] == "error"
    ]
    assert errors == (
        ["RepoErrorEvent:RepoExitError:NonInteractiveError"] if logged else []
    )
    # git says who ran each of its commands, which the launcher & repo both
    # run, and which are all part of one session.
    git_sids = [x for x in sessions if x not in repo_sids]
    assert git_sids
    for sid in git_sids:
        agents = [
            event["value"]
            for event in sessions[sid]
            if event["event"] == "def_param" and event["param"] == "AI_AGENT"
        ]
        assert agents == ["some-agent"], sid
    assert len({x.split("/")[0] for x in sessions}) == 1
