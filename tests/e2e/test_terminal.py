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

"""E2E tests for how repo adapts its output to where it goes."""

from pathlib import Path
from typing import Dict, List, Optional

import harness
import pytest


needs_pty = pytest.mark.skipif(
    not harness.HAS_PTY, reason="pseudo-terminals are required"
)

# Starts the escape sequences for color & for erasing (part of) a line.
CSI = "\x1b["

# Where repo can run, as (on a terminal, with these environment variables), and
# whether it is to redraw lines & use color by default there.
OUTPUTS = [
    pytest.param(False, {}, False, id="pipe"),
    pytest.param(
        True, {"TERM": "dumb"}, False, id="dumb-terminal", marks=needs_pty
    ),
    pytest.param(True, {}, True, id="terminal", marks=needs_pty),
]


def _checkout_with_change(
    host: harness.GitHost, client: harness.RepoClient
) -> None:
    """Sync a project & modify a file in it, for `repo status` to report."""
    host.create_repo("platform/foo", {"f": "foo"})
    host.create_manifest(
        harness.manifest_xml('<project name="platform/foo" path="foo" />')
    )
    client.init(host.manifest_url)
    client.sync()
    (client.top / "foo" / "f").write_text("changed")
    # The harness turns color off for all the other tests.
    gitconfig = Path(client.env["HOME"]) / ".gitconfig"
    harness.run_git("config", "--file", str(gitconfig), "color.ui", "auto")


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
@pytest.mark.parametrize("flag", [None, "always", "never"])
def test_color(
    host: harness.GitHost,
    client: harness.RepoClient,
    tty: bool,
    env: Dict[str, str],
    shows_color: bool,
    flag: Optional[str],
) -> None:
    """By default, repo only uses color where it shows; a flag overrides."""
    _checkout_with_change(host, client)
    client.env.update(env)

    args = [] if flag is None else [f"--color={flag}"]
    result = client.run(*args, "status", tty=tty)

    assert "project foo/" in result.stdout
    expected = shows_color if flag is None else flag == "always"
    assert (CSI in result.output) == expected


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
