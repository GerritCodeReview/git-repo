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
from typing import Any, Dict, List, NamedTuple, Tuple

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


def _where(*expectations: str) -> List[Any]:
    """Return pytest params of (tty, env, *`expectations`) for all of WHERE."""
    return [
        pytest.param(
            where.tty,
            where.env,
            *(getattr(where, x) for x in expectations),
            id=where.name,
            marks=[needs_pty] if where.tty else [],
        )
        for where in WHERE
    ]


OUTPUTS = _where("redraws")
PEOPLE = _where("person")
QUESTIONS = _where("person", "agent")
AGENTS = _where("agent")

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
