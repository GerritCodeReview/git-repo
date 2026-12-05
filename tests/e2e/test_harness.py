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

"""Tests for the E2E harness helpers themselves."""

import http.client
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Mapping, Optional, Tuple
import urllib.parse

import harness
import pytest

import wrapper


def _http_request(
    server: harness.GitHttpServer, method: str, path: str
) -> Tuple[int, bytes]:
    """Send a request to `server` & return the response status & body."""
    url = urllib.parse.urlsplit(server.url)
    assert url.hostname is not None
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=30)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


@pytest.mark.parametrize(
    "key,value",
    [
        ("core.bare", "true"),
        ('url.C:\\src\\#1;"x".insteadOf', 'C:\\dst\\ #2;"y"'),
        ("alias.multi", "a\nb"),
    ],
)
def test_write_config(tmp_path: Path, key: str, value: str) -> None:
    """Subsections & values round-trip through git's config parser."""
    path = tmp_path / "config"
    harness.write_config(path, {key: value})
    got = harness.run_git("config", "--file", str(path), "--get", key)
    assert got == value


@pytest.mark.parametrize(
    "files",
    [
        {"foo/bar": "x", "foo": None},
        {"foo": None, "foo/bar": "x"},
    ],
)
def test_commit_replace_file_with_dir(
    tmp_path: Path, files: Mapping[str, harness.FileContent]
) -> None:
    """Deletions apply before additions regardless of dict order."""
    repo = harness.ServerRepo.create(tmp_path / "repo.git", "unused")
    repo.commit({"foo": "file"})
    repo.commit(files)
    assert repo.git("ls-tree", "-r", "--name-only", "main") == "foo/bar"


def test_snapshot_worktree_host_excludes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The developer's global excludes apply despite the isolated HOME."""
    host_home = tmp_path / "host-home"
    host_home.mkdir()
    excludes = host_home / "excludes"
    excludes.write_text("venv/\n")
    # Set excludesFile explicitly so a system-wide one can't take precedence.
    harness.write_config(
        host_home / ".gitconfig", {"core.excludesFile": excludes.as_posix()}
    )
    monkeypatch.setattr(harness, "HOST_ENVIRON", {"HOME": str(host_home)})
    root = tmp_path / "checkout"
    harness.run_git("init", "--quiet", str(root))
    (root / ".gitignore").write_text("*.pyc\n")
    (root / "main.py").write_text("")
    (root / "main.pyc").write_text("")
    (root / "venv").mkdir()
    (root / "venv" / "lib.py").write_text("")
    assert sorted(harness._snapshot_worktree(root)) == [".gitignore", "main.py"]


@pytest.mark.parametrize(
    "chunked,expect_continue",
    [(False, False), (True, False), (True, True)],
)
def test_http_post_body(
    git_server: harness.GitHttpServer, chunked: bool, expect_continue: bool
) -> None:
    """POST bodies reach git http-backend however curl encodes them."""
    name = f"post-{int(chunked)}{int(expect_continue)}.git"
    repo = harness.ServerRepo.create(git_server.root / name, "unused")
    commit = repo.commit({"file": "x"})
    # A protocol v2 ls-refs request: a command pkt-line & a flush-pkt.
    body = b"0014command=ls-refs\n0000"
    headers = {
        "Content-Type": "application/x-git-upload-pack-request",
        "Git-Protocol": "version=2",
    }
    if expect_continue:
        headers["Expect"] = "100-continue"
    url = urllib.parse.urlsplit(git_server.url)
    assert url.hostname is not None
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=30)
    try:
        # http.client skips any interim `100 Continue` response.
        conn.request(
            "POST",
            f"/{name}/git-upload-pack",
            body=iter([body[:10], body[10:]]) if chunked else body,
            headers=headers,
            encode_chunked=chunked,
        )
        resp = conn.getresponse()
        assert resp.status == 200
        assert f"{commit} refs/heads/main".encode() in resp.read()
    finally:
        conn.close()


def test_static_files(git_server: harness.GitHttpServer) -> None:
    """Published files are served as-is, and nothing outside of them."""
    host = harness.GitHost(git_server, "static-files")
    host.create_repo("repo", {"f": "x"})
    url = host.publish_file("dir/default.xml", "<manifest />\n")
    path = urllib.parse.urlsplit(url).path
    assert _http_request(git_server, "GET", path) == (200, b"<manifest />\n")

    # Publishing again replaces the file.
    assert host.publish_file("dir/default.xml", b"v2") == url
    assert _http_request(git_server, "GET", path) == (200, b"v2")

    static = f"/{host.prefix}/{harness.STATIC_DIR}"
    for bad_path in (
        f"{static}/missing.xml",
        f"{static}/dir",
        f"{static}/../repo.git/config",
        f"{static}/%2e%2e/repo.git/config",
        f"{static}//etc/passwd",
    ):
        assert _http_request(git_server, "GET", bad_path)[0] == 404, bad_path
    assert _http_request(git_server, "POST", path)[0] == 404


def test_offline(git_server: harness.GitHttpServer) -> None:
    """Requests fail while a namespace is offline, and work again after."""
    host = harness.GitHost(git_server, "offline")
    repo = host.create_repo("platform/repo", {"f": "x"})
    other = harness.GitHost(git_server, "online")
    other_repo = other.create_repo("repo", {"f": "x"})

    with host.offline():
        with pytest.raises(AssertionError, match="503"):
            harness.run_git("ls-remote", repo.url)
        # Other namespaces are unaffected.
        assert "refs/heads/main" in harness.run_git("ls-remote", other_repo.url)
    assert {r.status for r in host.requests()} == {503}

    # The outage ends even if the context exits with an exception.
    with pytest.raises(RuntimeError):
        with host.offline():
            raise RuntimeError("boom")
    assert "refs/heads/main" in harness.run_git("ls-remote", repo.url)


def test_requested_repos(git_server: harness.GitHttpServer) -> None:
    """`requested_repos()` & `watch_requests()` track repo requests."""
    host = harness.GitHost(git_server, "requested")
    nested = host.create_repo("platform/nested", {"f": "x"})
    top = host.create_repo("top", {"f": "x"})
    host.publish_file("file.xml", "x")

    harness.run_git("ls-remote", nested.url)
    with host.watch_requests() as watched:
        harness.run_git("ls-remote", top.url)
        _http_request(git_server, "GET", f"/{host.prefix}/top/clone.bundle")
        _http_request(git_server, "GET", f"/{host.prefix}/_static/file.xml")

    assert host.requested_repos() == {"platform/nested", "top"}
    assert host.requested_repos(watched) == {"top"}
    assert host.requests_for("platform/nested", watched) == []


def test_client_config(tmp_path: Path) -> None:
    """`RepoClient.config()` tells unset keys apart from errors."""
    # Don't let git find a repo above tmp_path (e.g. with --basetemp).
    env = dict(harness.clean_environ(), GIT_CEILING_DIRECTORIES=str(tmp_path))
    client = harness.RepoClient(tmp_path / "client", harness.LAUNCHER, env, "")
    repo = client.top / "repo"
    harness.run_git("init", "-q", str(repo))
    harness.run_git("config", "-f", str(repo / ".git/config"), "a.key", "val")
    (client.top / "not-a-repo").mkdir()

    assert client.config("repo", "a.key") == "val"
    assert client.config("repo", "a.unset") is None
    with pytest.raises(AssertionError, match="failed in not-a-repo"):
        client.config("not-a-repo", "a.key")


@pytest.mark.parametrize(
    "name,host_value,expected",
    [
        ("TERM", "dumb", "xterm"),
        ("GIT_PAGER", "less", "cat"),
        ("PAGER", "more", None),
        ("LESS", "-R", None),
        ("GIT_EDITOR", "vi", ":"),
        ("VISUAL", "vi", None),
        ("EDITOR", "vi", None),
        ("COLUMNS", "200", None),
        ("LINES", "50", None),
    ],
)
def test_clean_environ_terminal(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    host_value: str,
    expected: Optional[str],
) -> None:
    """The developer's terminal, pager & editor do not reach the commands."""
    monkeypatch.setenv(name, host_value)
    assert harness.clean_environ().get(name) == expected


def test_clean_environ_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Commands are not in an agent session just as an agent runs the tests."""
    # The launcher has the list.  It is loaded here, as the test runs, and
    # not as the tests are collected.
    names = ("REPO_NON_INTERACTIVE",) + wrapper.Wrapper().AGENT_ENV_VARS
    for name in names:
        monkeypatch.setenv(name, "1")

    env = harness.clean_environ()

    assert [x for x in names if x in env] == []


needs_pty = pytest.mark.skipif(
    not harness.HAS_PTY, reason="pseudo-terminals are required"
)


def _python_on_terminal(
    tmp_path: Path, script: str, stdin: bytes = b""
) -> Tuple[int, bytes]:
    """Run the Python `script` with `harness.run_on_terminal`."""
    return harness.run_on_terminal(
        [sys.executable, "-c", script],
        tmp_path,
        harness.clean_environ(),
        stdin=stdin,
    )


@needs_pty
@pytest.mark.parametrize(
    "script,stdin,expected",
    [
        pytest.param(
            "import os; print([os.isatty(fd) for fd in range(3)])",
            b"",
            (0, b"[True, True, True]\r\n"),
            id="all-streams-are-terminals",
        ),
        pytest.param(
            "import sys;"
            "print('out1', flush=True);"
            "print('err', file=sys.stderr, flush=True);"
            "print('out2')",
            b"",
            (0, b"out1\r\nerr\r\nout2\r\n"),
            id="stdout-and-stderr-in-order",
        ),
        pytest.param(
            "print(input('name? ').upper())",
            b"repo\n",
            (0, b"name? REPO\r\n"),
            id="typed-input-is-not-echoed",
        ),
        pytest.param(
            # More than a terminal buffers, ended by Ctrl-D (end of file).
            "import sys; print(sum(len(line) for line in sys.stdin))",
            (b"x" * 99 + b"\n") * 500 + b"\x04",
            (0, b"50000\r\n"),
            id="long-input",
        ),
        pytest.param(
            "import os; print(os.get_terminal_size())",
            b"",
            (0, b"os.terminal_size(columns=80, lines=24)\r\n"),
            id="has-a-size",
        ),
        pytest.param(
            "import os\n"
            "try:\n"
            "    os.open('/dev/tty', os.O_RDWR)\n"
            "except OSError:\n"
            "    print('no /dev/tty')\n",
            b"",
            (0, b"no /dev/tty\r\n"),
            id="no-controlling-terminal",
        ),
        pytest.param(
            "import os, time;"
            "print('bye', flush=True);"
            "os.closerange(0, 3);"
            "time.sleep(0.5);"
            "os._exit(3)",
            b"",
            (3, b"bye\r\n"),
            id="exits-after-closing-the-terminal",
        ),
        pytest.param(
            "print('bye')",
            b"unread\n" * 10000,
            (0, b"bye\r\n"),
            id="exits-without-reading-input",
        ),
    ],
)
def test_run_on_terminal(
    tmp_path: Path,
    script: str,
    stdin: bytes,
    expected: Tuple[int, bytes],
) -> None:
    """Commands see a terminal & the harness sees what it displayed."""
    assert _python_on_terminal(tmp_path, script, stdin) == expected


@needs_pty
@pytest.mark.parametrize(
    "script,expected",
    [
        pytest.param("input('name? ')", b"name? ", id="waits-for-input"),
        pytest.param(
            "import time\n"
            "while True:\n"
            "    print('x', end='', flush=True)\n"
            "    time.sleep(0.01)\n",
            b"xxx",
            id="keeps-printing",
        ),
        pytest.param(
            "import os, time;"
            "print('bye', flush=True);"
            "os.closerange(0, 3);"
            "time.sleep(60)",
            b"bye\r\n",
            id="closed-the-terminal",
        ),
    ],
)
def test_run_on_terminal_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    script: str,
    expected: bytes,
) -> None:
    """A command that does not exit is killed, however it spends its time."""
    monkeypatch.setattr(harness, "COMMAND_TIMEOUT", 2)
    script = f"import os; print(os.getpid(), flush=True)\n{script}"
    with pytest.raises(subprocess.TimeoutExpired) as excinfo:
        _python_on_terminal(tmp_path, script)
    pid, _, output = excinfo.value.output.partition(b"\r\n")
    assert output.startswith(expected)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid), 0)


@needs_pty
def test_run_on_terminal_background_process(tmp_path: Path) -> None:
    """A process that outlives the command does not block the harness.

    It is in a session of its own, as a daemon is, so the harness does not kill
    it with the rest of what the command started, and it has the terminal open.
    """
    script = (
        "import subprocess, sys;"
        "child = subprocess.Popen("
        "    [sys.executable, '-c', 'import time; time.sleep(60)'],"
        "    start_new_session=True);"
        "print(child.pid)"
    )
    start = time.monotonic()
    returncode, output = _python_on_terminal(tmp_path, script)
    elapsed = time.monotonic() - start
    os.kill(int(output), signal.SIGKILL)
    assert returncode == 0
    assert elapsed < 30


# Keeps the FIFO named on its command line open for as long as it lives, and
# prints a line once it has it open.
_HOLD_FIFO = (
    "import sys, time\n"
    "with open(sys.argv[1], 'w'):\n"
    "    print('open', flush=True)\n"
    "    time.sleep(60)\n"
)


def _has_no_writer(fifo: int, timeout: float = 10) -> bool:
    """Whether no process has a FIFO open for writing, within `timeout`.

    `fifo` is the non-blocking read end.  A process that is killed closes the
    FIFO at once, even before anything reaps the process.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            # The end of the file: no process is left to write more.
            return os.read(fifo, 1) == b""
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)


@needs_pty
@pytest.mark.parametrize(
    "times_out",
    [
        pytest.param(
            False,
            marks=pytest.mark.skipif(
                not hasattr(os, "waitid"),
                reason="cannot tell that a command exited without reaping it",
            ),
            id="command-exits",
        ),
        pytest.param(True, id="command-times-out"),
    ],
)
def test_run_on_terminal_kills_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, times_out: bool
) -> None:
    """Nothing that a command leaves running in its process group survives."""
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    # The command only goes on once its child has the FIFO open.
    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen(\n"
        f"    [sys.executable, '-c', {_HOLD_FIFO!r}, {str(fifo)!r}],\n"
        "    stdout=subprocess.PIPE,\n"
        ")\n"
        "child.stdout.readline()\n"
    )
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    try:
        if times_out:
            monkeypatch.setattr(harness, "COMMAND_TIMEOUT", 2)
            with pytest.raises(subprocess.TimeoutExpired):
                _python_on_terminal(tmp_path, f"{script}time.sleep(60)\n")
        else:
            assert _python_on_terminal(tmp_path, script)[0] == 0
        assert _has_no_writer(reader)
    finally:
        os.close(reader)


def _user_config(client: harness.RepoClient, *args: str) -> str:
    """Run `git config` on the user-level config of `client`."""
    gitconfig = Path(client.env["HOME"]) / ".gitconfig"
    return harness.run_git("config", "--file", str(gitconfig), *args)


@needs_pty
@pytest.mark.parametrize(
    "answer,expected",
    [
        ("y", "auto"),
        ("n", ""),
    ],
)
def test_run_tty(
    host: harness.GitHost,
    client: harness.RepoClient,
    answer: str,
    expected: str,
) -> None:
    """`RepoClient.run(tty=True)` runs repo on a terminal.

    `repo init` only asks its setup questions on a terminal: here, whether to
    enable color, as the user has an identity but no color setting.
    """
    host.create_manifest(harness.manifest_xml())
    _user_config(client, "--unset", "color.ui")
    question = "Enable color display in this user account (y/N)? "

    result = client.init(host.manifest_url, stdin=f"{answer}\n")
    assert question not in result.output

    result = client.init(host.manifest_url, tty=True, stdin=f"{answer}\n")
    assert question in result.stdout
    assert "\r\n" not in result.stdout
    assert result.stderr == ""
    assert (
        _user_config(client, "--default", "", "--get", "color.ui") == expected
    )


@pytest.mark.parametrize("tty", [pytest.param(True, marks=needs_pty), False])
@pytest.mark.parametrize(
    "answer,returncode",
    [
        ("y", 0),
        ("n", 1),
    ],
)
def test_run_stdin(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    answer: str,
    returncode: int,
) -> None:
    """`RepoClient.run(stdin=...)` answers repo, typed or piped.

    repo asks before it runs a command in place of a misspelled one, with or
    without a terminal.
    """
    host.create_manifest(harness.manifest_xml())
    client.init(host.manifest_url)
    _user_config(client, "help.autocorrect", "prompt")

    result = client.run("versoin", tty=tty, stdin=f"{answer}\n", check=False)
    assert "Run 'version' instead [y/N]? " in result.output
    assert result.returncode == returncode
    assert ("repo launcher version" in result.output) == (answer == "y")
