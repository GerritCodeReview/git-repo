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

"""Hermetic E2E tests for linked git worktree support."""

import json
from pathlib import Path
import shutil
from typing import Tuple

import harness
import pytest


def _mount_linked_worktree(
    client: harness.RepoClient,
    project_relpath: str,
    tmp_path: Path,
    *,
    main_branch: str,
    wt_branch: str,
    base_rev: str,
    main_file: Tuple[str, str],
    wt_file: Tuple[str, str],
) -> Tuple[str, str]:
    """Put main checkout on |main_branch| and mount a linked worktree at path.

    Moves the original checkout aside and moves a real `git worktree add`
    checkout into `client.top / project_relpath`, mirroring a linked worktree
    bind-mounted over a repo project path.

    Returns:
        `(main_sha, wt_sha)` for the commits created on `main_branch` and
        `wt_branch`.
    """
    proj_dir = client.top / project_relpath
    safe_name = project_relpath.replace("/", "_")

    # Advance the main checkout onto its own branch and commit.
    client.git(project_relpath, "checkout", "-b", main_branch, base_rev)
    client.git(
        project_relpath, "config", f"branch.{main_branch}.remote", "origin"
    )
    client.git(
        project_relpath,
        "config",
        f"branch.{main_branch}.merge",
        "refs/heads/main",
    )
    (proj_dir / main_file[0]).write_text(main_file[1])
    client.git(project_relpath, "add", main_file[0])
    client.git(project_relpath, "commit", "-m", f"{main_branch} commit")
    main_sha = client.head(project_relpath)

    # Create a real linked worktree on a divergent branch and commit.
    wt_staging = tmp_path / f"wt_{safe_name}"
    client.git(
        project_relpath,
        "worktree",
        "add",
        "-b",
        wt_branch,
        str(wt_staging),
        base_rev,
    )
    harness.run_git(
        "config",
        f"branch.{wt_branch}.remote",
        "origin",
        cwd=wt_staging,
        env=client.env,
    )
    harness.run_git(
        "config",
        f"branch.{wt_branch}.merge",
        "refs/heads/main",
        cwd=wt_staging,
        env=client.env,
    )
    (wt_staging / wt_file[0]).write_text(wt_file[1])
    harness.run_git("add", wt_file[0], cwd=wt_staging, env=client.env)
    harness.run_git(
        "commit",
        "-m",
        f"{wt_branch} commit",
        cwd=wt_staging,
        env=client.env,
    )
    wt_sha = harness.run_git(
        "rev-parse", "HEAD", cwd=wt_staging, env=client.env
    )

    # Replace the project checkout with the linked worktree.
    saved_main = tmp_path / f"saved_main_{safe_name}"
    shutil.move(str(proj_dir), str(saved_main))
    shutil.move(str(wt_staging), str(proj_dir))

    dotgit = proj_dir / ".git"
    assert dotgit.is_file() and not dotgit.is_symlink()
    assert dotgit.read_text().startswith("gitdir:")
    return main_sha, wt_sha


def _project_gitdir(client: harness.RepoClient, project_relpath: str) -> Path:
    """Return the shared `.repo/projects/<path>.git` directory."""
    return client.repodir / "projects" / f"{project_relpath}.git"


@pytest.mark.parametrize("git_defaults", harness.GIT_DEFAULTS_PARAMS)
def test_read_commands_operate_on_linked_worktree(
    host: harness.GitHost, client: harness.RepoClient, tmp_path: Path
) -> None:
    """status, diff, branches, and info read per-worktree state."""
    foo = host.create_repo("platform/foo", {"shared.txt": "base\n"})
    host.create_repo("platform/bar", {"b.txt": "bar\n"})
    host.create_manifest(
        harness.manifest_xml(
            '<project name="platform/foo" path="foo" />',
            '<project name="platform/bar" path="bar" />',
        )
    )
    client.init(host.manifest_url)
    client.sync()

    base_sha = foo.rev_parse("main")
    main_sha, wt_sha = _mount_linked_worktree(
        client,
        "foo",
        tmp_path,
        main_branch="main-topic",
        wt_branch="wt-topic",
        base_rev=base_sha,
        main_file=("main_only.txt", "main content\n"),
        wt_file=("wt_only.txt", "wt content\n"),
    )
    assert wt_sha != main_sha

    # Dirty the linked worktree with staged, unstaged, and untracked changes.
    foo_dir = client.top / "foo"
    (foo_dir / "shared.txt").write_text("wt-dirty\n")
    (foo_dir / "staged.txt").write_text("staged\n")
    client.git("foo", "add", "staged.txt")
    (foo_dir / "untracked.txt").write_text("untracked\n")

    # repo status reports linked worktree branch, ahead count, and dirty files.
    status_out = client.run("status").stdout
    assert "branch wt-topic [ahead 1]" in status_out
    assert "main-topic" not in status_out
    assert "shared.txt" in status_out
    assert "staged.txt" in status_out
    assert "untracked.txt" in status_out

    # repo diff and diff -u diff against linked worktree HEAD.
    diff_out = client.run("diff", "foo").stdout
    assert "+wt-dirty" in diff_out
    assert "main content" not in diff_out

    diff_u_out = client.run("diff", "-u", "foo").stdout
    assert "a/foo/shared.txt" in diff_u_out
    assert "+wt-dirty" in diff_u_out

    # repo branches marks * only on the linked worktree's branch.
    branches_lines = client.run("branches").stdout.splitlines()
    wt_line = next(line for line in branches_lines if "wt-topic" in line)
    main_line = next(line for line in branches_lines if "main-topic" in line)
    assert wt_line.startswith("*")
    assert not main_line.startswith("*")

    # repo info (text & JSON) reports linked worktree's branch and revision.
    info_text = client.run("info", "foo").stdout
    assert "Current branch: wt-topic" in info_text
    assert f"Current revision: {wt_sha}" in info_text
    assert f"Current revision: {main_sha}" not in info_text

    info_json = json.loads(client.run("info", "--format=json", "foo").stdout)
    proj_info = info_json["projects"][0]
    assert proj_info["current_branch"] == "wt-topic"
    assert proj_info["current_revision"] == wt_sha

    # repo info -d -l walks HEAD of the linked worktree, not main checkout.
    info_diff = client.run("info", "-d", "-l", "foo").stdout
    assert "wt-topic commit" in info_diff
    assert "main-topic commit" not in info_diff

    # repo info -o -c shows only the linked worktree's current branch.
    info_overview = client.run("info", "-o", "-c", "foo").stdout
    assert "* wt-topic" in info_overview
    assert "wt-topic commit" in info_overview
    assert "main-topic" not in info_overview

    # Detached HEAD in linked worktree ignores main checkout's active branch.
    client.git("foo", "checkout", "--detach", "HEAD")
    detached_branches = client.run("branches").stdout.splitlines()
    assert not any(line.startswith("*") for line in detached_branches)

    detached_json = json.loads(
        client.run("info", "--format=json", "foo").stdout
    )
    detached_proj = detached_json["projects"][0]
    assert "current_branch" not in detached_proj
    assert detached_proj["current_revision"] == wt_sha

    detached_status = client.run("status", "foo").stdout
    assert "(*** NO BRANCH ***)" in detached_status


@pytest.mark.parametrize("git_defaults", harness.GIT_DEFAULTS_PARAMS)
def test_upload_and_pre_upload_hook_on_linked_worktree(
    host: harness.GitHost, client: harness.RepoClient, tmp_path: Path
) -> None:
    """repo upload and pre-upload hooks operate on the linked worktree."""
    foo = host.create_repo("platform/foo", {"shared.txt": "base\n"})
    harness.run_git(
        f"--git-dir={foo.path}", "config", "http.receivepack", "true"
    )

    hooks_repo = host.create_repo(
        "platform/hooks",
        {
            "pre-upload.py": (
                "def main(project_list, worktree_list, **kwargs):\n"
                "    raise AssertionError('main hook should not run')\n"
            )
        },
    )

    manifest_content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<manifest>\n"
        f'  <remote name="origin" fetch=".." review="{host.url}/" />\n'
        '  <default remote="origin" revision="main" />\n'
        '  <project name="platform/foo" path="foo" />\n'
        '  <project name="platform/hooks" path="hooks" />\n'
        '  <repo-hooks in-project="platform/hooks"'
        ' enabled-list="pre-upload" />\n'
        "</manifest>\n"
    )
    host.create_manifest(manifest_content)
    client.init(host.manifest_url)
    client.sync()

    main_sha, wt_sha = _mount_linked_worktree(
        client,
        "foo",
        tmp_path,
        main_branch="main-topic",
        wt_branch="wt-topic",
        base_rev=foo.rev_parse("main"),
        main_file=("main_only.txt", "main\n"),
        wt_file=("wt_only.txt", "wt\n"),
    )

    # Also check out the hooks project as a linked worktree with its own
    # pre-upload.py script that inspects the target worktree's HEAD and branch.
    hook_record = tmp_path / "hook_record.json"
    hook_script = (
        "import json\n"
        "import os\n"
        "from pathlib import Path\n"
        "import subprocess\n"
        "def main(project_list, worktree_list, **kwargs):\n"
        "    records = []\n"
        "    for proj, wt in zip(project_list, worktree_list):\n"
        "        branch = subprocess.check_output(\n"
        "            ['git', 'rev-parse', '--abbrev-ref', 'HEAD'],\n"
        "            cwd=wt, text=True,\n"
        "        ).strip()\n"
        "        head = subprocess.check_output(\n"
        "            ['git', 'rev-parse', 'HEAD'],\n"
        "            cwd=wt, text=True,\n"
        "        ).strip()\n"
        "        records.append({'project': proj, 'wt': wt,\n"
        "                        'branch': branch, 'head': head})\n"
        f"    Path({str(hook_record)!r}).write_text(json.dumps(records))\n"
        "    if os.environ.get('FAIL_PRE_UPLOAD') == '1':\n"
        "        raise SystemExit(1)\n"
    )
    _mount_linked_worktree(
        client,
        "hooks",
        tmp_path,
        main_branch="hooks-main",
        wt_branch="hooks-wt",
        base_rev=hooks_repo.rev_parse("main"),
        main_file=("unused.txt", "unused\n"),
        wt_file=("pre-upload.py", hook_script),
    )

    client.env["REPO_IGNORE_SSH_INFO"] = "1"

    # A failing pre-upload hook aborts upload before pushing anything.
    client.env["FAIL_PRE_UPLOAD"] = "1"
    fail_res = client.run(
        "upload", "--cbr", "--yes", "--verify", "foo", check=False
    )
    assert fail_res.returncode != 0
    assert "pre-upload" in fail_res.output
    assert "refs/for/main" not in foo.git("for-each-ref", "--format=%(refname)")

    # Dry-run runs the linked worktree's pre-upload hook against foo's worktree.
    client.env.pop("FAIL_PRE_UPLOAD", None)
    hook_record.unlink()
    client.run("upload", "--cbr", "--yes", "--verify", "-n", "foo")
    recorded = json.loads(hook_record.read_text())
    assert len(recorded) == 1
    assert recorded[0]["project"] == "platform/foo"
    assert Path(recorded[0]["wt"]).resolve() == (client.top / "foo").resolve()
    assert recorded[0]["branch"] == "wt-topic"
    assert recorded[0]["head"] == wt_sha

    # Explicit --br also selects wt-topic and runs the pre-upload hook.
    hook_record.unlink()
    client.run("upload", "--br=wt-topic", "--yes", "--verify", "-n", "foo")
    recorded_br = json.loads(hook_record.read_text())
    assert recorded_br[0]["branch"] == "wt-topic"
    assert recorded_br[0]["head"] == wt_sha

    # Real upload without --cbr scopes to the linked worktree's checked-out
    # branch and pushes wt-topic (ignoring unpublished main-topic).
    client.run("upload", "--yes", "--verify", "foo")
    assert foo.rev_parse("refs/for/main") == wt_sha
    assert foo.rev_parse("refs/for/main") != main_sha
    assert client.git("foo", "rev-parse", "refs/published/wt-topic") == wt_sha
    assert "refs/published/main-topic" not in client.git(
        "foo", "for-each-ref", "--format=%(refname)"
    )

    branches_lines = client.run("branches", "foo").stdout.splitlines()
    wt_line = next(line for line in branches_lines if "wt-topic" in line)
    assert wt_line.startswith("*P")

    # Once wt-topic is already published, unpublished main-topic is NOT
    # uploaded by default `repo upload --yes` or explicit `--br=main-topic`.
    for blocked_args in (
        ("upload", "--yes", "--verify", "foo"),
        ("upload", "--br=main-topic", "--yes", "--verify", "foo"),
    ):
        blocked = client.run(*blocked_args, check=False)
        assert blocked.returncode != 0
        assert "linked git worktrees only upload" in blocked.output
        assert foo.rev_parse("refs/for/main") == wt_sha

    # Detached HEAD also refuses to upload main checkout's unpublished branch.
    client.git("foo", "checkout", "--detach", "HEAD")
    detached_res = client.run("upload", "--yes", "--verify", "foo", check=False)
    assert detached_res.returncode != 0
    assert "linked git worktrees only upload" in detached_res.output
    assert foo.rev_parse("refs/for/main") == wt_sha

    # Re-attaching to wt-topic and committing uploads cleanly via --cbr.
    client.git("foo", "checkout", "wt-topic")
    (client.top / "foo" / "wt_only.txt").write_text("wt v2\n")
    client.git("foo", "add", "wt_only.txt")
    client.git("foo", "commit", "-m", "wt-topic commit 2")
    wt_sha_2 = client.head("foo")
    client.run("upload", "--cbr", "--yes", "--verify", "foo")
    assert foo.rev_parse("refs/for/main") == wt_sha_2
    assert client.git("foo", "rev-parse", "refs/published/wt-topic") == wt_sha_2


@pytest.mark.parametrize("git_defaults", harness.GIT_DEFAULTS_PARAMS)
def test_local_gitdirs_linked_worktree_read_and_guard(
    host: harness.GitHost, client: harness.RepoClient, tmp_path: Path
) -> None:
    """Linked worktrees work with --use-local-gitdirs for reads and guards."""
    foo = host.create_repo("platform/foo", {"shared.txt": "base\n"})
    host.create_manifest(
        harness.manifest_xml('<project name="platform/foo" path="foo" />')
    )
    client.init(host.manifest_url, "--use-local-gitdirs")
    client.sync()

    base_sha = foo.rev_parse("main")
    foo_dir = client.top / "foo"
    assert (foo_dir / ".git").is_dir()

    # Put main checkout on main-topic, move it aside, and create a real linked
    # worktree directly at client.top / "foo".
    client.git("foo", "checkout", "-b", "main-topic", base_sha)
    (foo_dir / "main_only.txt").write_text("main\n")
    client.git("foo", "add", "main_only.txt")
    client.git("foo", "commit", "-m", "main commit")

    main_dir = tmp_path / "main_foo"
    shutil.move(str(foo_dir), str(main_dir))
    harness.run_git(
        "worktree",
        "add",
        "-b",
        "wt-topic",
        str(foo_dir),
        base_sha,
        cwd=main_dir,
        env=client.env,
    )
    (foo_dir / "wt_only.txt").write_text("wt\n")
    client.git("foo", "add", "wt_only.txt")
    client.git("foo", "commit", "-m", "wt commit")
    wt_sha = client.head("foo")

    # Read commands report the linked worktree's branch and revision.
    assert "branch wt-topic" in client.run("status", "foo").stdout
    info_json = json.loads(client.run("info", "--format=json", "foo").stdout)
    assert info_json["projects"][0]["current_branch"] == "wt-topic"
    assert info_json["projects"][0]["current_revision"] == wt_sha

    # Guarded commands (including wipe / wipe --force) fail cleanly without
    # altering foo/.git or destroying main_dir/.git.
    dotgit_before = (foo_dir / ".git").read_text()
    for cmd in (
        ("sync", "--local-only"),
        ("abandon", "wt-topic"),
        ("prune",),
        ("wipe", "foo"),
        ("wipe", "--force", "foo"),
    ):
        res = client.run(*cmd, check=False)
        assert res.returncode != 0
        assert "linked git worktrees" in res.output
        assert "foo" in res.output
    assert (main_dir / ".git").is_dir()
    assert (foo_dir / ".git").is_file()
    assert (foo_dir / ".git").read_text() == dotgit_before
    assert (foo_dir / "wt_only.txt").read_text() == "wt\n"


@pytest.mark.parametrize("git_defaults", harness.GIT_DEFAULTS_PARAMS)
def test_checkout_enforces_worktree_lock_on_same_commit(
    host: harness.GitHost, client: harness.RepoClient, tmp_path: Path
) -> None:
    """repo checkout does not bypass Git's worktree lock on same-commit HEAD."""
    foo = host.create_repo("platform/foo", {"shared.txt": "base\n"})
    host.create_manifest(
        harness.manifest_xml('<project name="platform/foo" path="foo" />')
    )
    client.init(host.manifest_url)
    client.sync()

    base_sha = foo.rev_parse("main")
    _mount_linked_worktree(
        client,
        "foo",
        tmp_path,
        main_branch="main-topic",
        wt_branch="wt-topic",
        base_rev=base_sha,
        main_file=("main_only.txt", "main\n"),
        wt_file=("wt_only.txt", "wt\n"),
    )
    # Reset both branches to the exact same commit so CheckoutBranch would take
    # the SetHead fast-path if unguarded.
    foo_gitdir = _project_gitdir(client, "foo")
    harness.run_git(
        f"--git-dir={foo_gitdir}",
        "update-ref",
        "refs/heads/main-topic",
        base_sha,
        env=client.env,
    )
    client.git("foo", "reset", "--hard", base_sha)
    client.git("foo", "branch", "unused-topic", base_sha)

    res = client.run("checkout", "main-topic", "foo", check=False)
    assert res.returncode != 0
    assert client.git("foo", "rev-parse", "--abbrev-ref", "HEAD") == "wt-topic"
    assert (
        harness.run_git(
            f"--git-dir={foo_gitdir}",
            "symbolic-ref",
            "HEAD",
            env=client.env,
        )
        == "refs/heads/main-topic"
    )

    # Checking out an unused branch at the same commit still succeeds.
    client.run("checkout", "unused-topic", "foo")
    assert (
        client.git("foo", "rev-parse", "--abbrev-ref", "HEAD") == "unused-topic"
    )


@pytest.mark.parametrize("git_defaults", harness.GIT_DEFAULTS_PARAMS)
def test_sync_wipe_abandon_prune_rejected_on_linked_worktree(
    host: harness.GitHost, client: harness.RepoClient, tmp_path: Path
) -> None:
    """sync, wipe, abandon, and prune fail cleanly on linked worktrees."""
    foo = host.create_repo("platform/foo", {"shared.txt": "base\n"})
    bar = host.create_repo("platform/bar", {"b.txt": "1\n"})
    host.create_manifest(
        harness.manifest_xml(
            '<project name="platform/foo" path="foo" />',
            '<project name="platform/bar" path="bar" />',
        )
    )
    client.init(host.manifest_url)
    client.sync()

    base_sha = foo.rev_parse("main")
    _, wt_sha = _mount_linked_worktree(
        client,
        "foo",
        tmp_path,
        main_branch="main-topic",
        wt_branch="wt-topic",
        base_rev=base_sha,
        main_file=("main_only.txt", "main\n"),
        wt_file=("wt_only.txt", "wt\n"),
    )
    # Create an already-merged branch so prune would delete it if unguarded.
    client.git("foo", "branch", "merged-topic", base_sha)
    # Create a topic branch in the non-linked sibling project.
    client.run("start", "bar-topic", "bar")

    dotgit = client.top / "foo" / ".git"
    dotgit_before = dotgit.read_text()
    foo_gitdir = _project_gitdir(client, "foo")
    foo_objdir = client.repodir / "project-objects" / "platform" / "foo.git"
    manifests_dir = client.repodir / "manifests"
    manifests_head_before = harness.run_git(
        "rev-parse", "HEAD", cwd=manifests_dir, env=client.env
    )

    # Update upstream manifest to drop foo; full sync must fail BEFORE
    # mutating .repo/manifests or deleting foo.
    host.update_manifest(
        harness.manifest_xml('<project name="platform/bar" path="bar" />')
    )
    for sync_args in (
        (),
        ("--local-only",),
        ("--no-interleaved",),
        ("--network-only",),
    ):
        res = client.sync(*sync_args, check=False)
        assert res.returncode != 0
        assert "linked git worktrees" in res.output
        assert "foo" in res.output
        assert "main checkout" in res.output

    # Verify .repo/manifests, foo's .git file, and both HEADs were untouched.
    assert (
        harness.run_git("rev-parse", "HEAD", cwd=manifests_dir, env=client.env)
        == manifests_head_before
    )
    assert dotgit.is_file() and not dotgit.is_symlink()
    assert dotgit.read_text() == dotgit_before
    assert client.head("foo") == wt_sha
    assert (
        harness.run_git(
            f"--git-dir={foo_gitdir}",
            "symbolic-ref",
            "HEAD",
            env=client.env,
        )
        == "refs/heads/main-topic"
    )

    # Wipe (with and without --force) fails upfront without deleting foo or
    # shared .repo gitdir/objdir.
    for wipe_args in (("wipe", "foo"), ("wipe", "--force", "foo")):
        wipe_res = client.run(*wipe_args, check=False)
        assert wipe_res.returncode != 0
        assert "linked git worktrees" in wipe_res.output
        assert "foo" in wipe_res.output
        assert "then run" in wipe_res.output
        assert "or run" not in wipe_res.output
        assert "main checkout" in wipe_res.output
    assert foo_gitdir.is_dir()
    assert foo_objdir.is_dir()
    assert dotgit.is_file() and dotgit.read_text() == dotgit_before

    # Abandon (named branch and --all) fails upfront without deleting branches.
    for abandon_args in (("abandon", "wt-topic"), ("abandon", "--all")):
        res = client.run(*abandon_args, check=False)
        assert res.returncode != 0
        assert "linked git worktrees" in res.output
        assert "foo" in res.output
        assert "main checkout" in res.output

    foo_branches = set(
        client.git(
            "foo", "for-each-ref", "--format=%(refname:short)", "refs/heads/"
        ).splitlines()
    )
    assert {"main-topic", "wt-topic", "merged-topic"} <= foo_branches
    assert client.git("bar", "rev-parse", "--abbrev-ref", "HEAD") == "bar-topic"

    # Abandoning a branch in the non-linked sibling still succeeds.
    client.run("abandon", "bar-topic", "bar")
    assert client.is_detached("bar")

    # Prune fails upfront without deleting merged-topic or detaching main HEAD.
    prune_res = client.run("prune", check=False)
    assert prune_res.returncode != 0
    assert "linked git worktrees" in prune_res.output
    assert "foo" in prune_res.output
    assert "main checkout" in prune_res.output

    foo_branches_after = set(
        client.git(
            "foo", "for-each-ref", "--format=%(refname:short)", "refs/heads/"
        ).splitlines()
    )
    assert "merged-topic" in foo_branches_after
    assert client.git("foo", "rev-parse", "--abbrev-ref", "HEAD") == "wt-topic"
    assert (
        harness.run_git(
            f"--git-dir={foo_gitdir}",
            "symbolic-ref",
            "HEAD",
            env=client.env,
        )
        == "refs/heads/main-topic"
    )

    # Pruning the non-linked sibling still succeeds.
    client.run("prune", "bar")

    # Syncing the non-linked sibling while upstream dropped foo updates bar,
    # refuses to delete obsolete linked worktree foo in UpdateProjectList, and
    # preserves foo's files, .git pointer, and project.list entry.
    bar_latest = bar.commit({"b.txt": "2\n"})
    drop_res = client.sync("bar", check=False)
    assert drop_res.returncode != 0
    assert "linked git worktree" in drop_res.output
    assert client.head("bar") == bar_latest
    assert dotgit.is_file() and dotgit.read_text() == dotgit_before
    assert (client.top / "foo" / "wt_only.txt").read_text() == "wt\n"
    assert "foo" in (client.repodir / "project.list").read_text().splitlines()

    # Restore foo in the manifest and verify explicit sibling sync succeeds.
    host.update_manifest(
        harness.manifest_xml(
            '<project name="platform/foo" path="foo" />',
            '<project name="platform/bar" path="bar" />',
        )
    )
    bar_latest_2 = bar.commit({"b.txt": "3\n"})
    client.sync("bar")
    assert client.head("bar") == bar_latest_2
    assert dotgit.is_file() and dotgit.read_text() == dotgit_before


@pytest.mark.parametrize("git_defaults", harness.GIT_DEFAULTS_PARAMS)
def test_repo_managed_worktree_mode_unaffected(
    host: harness.GitHost, client: harness.RepoClient, tmp_path: Path
) -> None:
    """`repo init --worktree` keeps working, while bind-mounts are guarded."""
    foo = host.create_repo("platform/foo", {"f": "1\n"})
    host.create_manifest(
        harness.manifest_xml('<project name="platform/foo" path="foo" />')
    )
    client.init(host.manifest_url, "--worktree")
    client.sync()

    assert (client.top / "foo" / ".git").is_file()

    # Sync picks up new upstream commits.
    latest = foo.commit({"f": "2\n"})
    client.sync()
    assert client.head("foo") == latest

    # Abandon works on repo --worktree projects.
    client.run("start", "topic", "foo")
    client.run("abandon", "topic", "foo")
    assert client.is_detached("foo")

    # Prune works on repo --worktree projects.
    client.run("start", "merged", "foo")
    client.run("prune", "foo")
    assert client.is_detached("foo")

    # Wipe works on repo --worktree projects, and sync restores them.
    client.run("wipe", "foo")
    assert not (client.top / "foo").exists()
    client.sync()
    assert client.head("foo") == latest

    # Adding an external linked worktree on top of a repo --worktree project
    # blocks wipe until the external worktree is removed.
    ext_wt = tmp_path / "ext_from_repo_wt"
    client.git("foo", "worktree", "add", "-b", "ext-topic", str(ext_wt), latest)
    for wipe_args in (("wipe", "foo"), ("wipe", "--force", "foo")):
        wipe_res = client.run(*wipe_args, check=False)
        assert wipe_res.returncode != 0
        assert "active linked git worktrees" in wipe_res.output
        assert "foo" in wipe_res.output
    assert (client.top / "foo").is_dir()
    client.git("foo", "worktree", "remove", "--force", str(ext_wt))
    client.run("wipe", "foo")
    assert not (client.top / "foo").exists()
    client.sync()
    assert client.head("foo") == latest

    # Mounting an external linked worktree over a repo --worktree path is
    # still detected via the mismatched gitdir back-reference and rejected.
    _mount_linked_worktree(
        client,
        "foo",
        tmp_path,
        main_branch="main-topic",
        wt_branch="wt-topic",
        base_rev=latest,
        main_file=("main_only.txt", "main\n"),
        wt_file=("wt_only.txt", "wt\n"),
    )
    for cmd in (("sync", "--local-only"), ("wipe", "foo")):
        res = client.run(*cmd, check=False)
        assert res.returncode != 0
        assert "linked git worktrees" in res.output
        assert "foo" in res.output


@pytest.mark.parametrize("git_defaults", harness.GIT_DEFAULTS_PARAMS)
def test_sibling_sync_preserves_copyfile_from_linked_worktree(
    host: harness.GitHost, client: harness.RepoClient, tmp_path: Path
) -> None:
    """Syncing a sibling project does not overwrite a linked worktree's copy."""
    foo = host.create_repo("platform/foo", {"shared.txt": "base\n"})
    bar = host.create_repo("platform/bar", {"b.txt": "1\n"})
    host.create_manifest(
        harness.manifest_xml(
            '<project name="platform/foo" path="foo">\n'
            '    <copyfile src="shared.txt" dest="top_copy.txt" />\n'
            '    <linkfile src="shared.txt" dest="top_link.txt" />\n'
            "  </project>",
            '<project name="platform/bar" path="bar" />',
        )
    )
    client.init(host.manifest_url)
    client.sync()

    top_copy = client.top / "top_copy.txt"
    top_link = client.top / "top_link.txt"
    assert top_copy.read_text() == "base\n"
    assert top_link.is_symlink()

    base_sha = foo.rev_parse("main")
    _mount_linked_worktree(
        client,
        "foo",
        tmp_path,
        main_branch="main-topic",
        wt_branch="wt-topic",
        base_rev=base_sha,
        main_file=("main_only.txt", "main\n"),
        wt_file=("shared.txt", "wt modified\n"),
    )
    assert (client.top / "foo" / "shared.txt").read_text() == "wt modified\n"

    # Syncing the non-linked sibling must update bar while keeping foo's
    # top-level copyfile untouched and tracked in copy-link-files.json.
    bar_latest = bar.commit({"b.txt": "2\n"})
    client.sync("bar")
    assert client.head("bar") == bar_latest
    assert top_copy.read_text() == "base\n"
    assert top_link.is_symlink()
    recorded = json.loads((client.repodir / "copy-link-files.json").read_text())
    assert "top_copy.txt" in recorded["copyfile"]
    assert "top_link.txt" in recorded["linkfile"]


@pytest.mark.parametrize("git_defaults", harness.GIT_DEFAULTS_PARAMS)
def test_main_checkout_guards_stateless_sync_and_wipe_with_linked_worktree(
    host: harness.GitHost, client: harness.RepoClient, tmp_path: Path
) -> None:
    """Main checkout guards stateless prune and wipe when worktrees exist."""
    foo = host.create_repo("platform/foo", {"shared.txt": "v1\n"})
    host.create_manifest(
        harness.manifest_xml(
            '<project name="platform/foo" path="foo"'
            ' sync-strategy="stateless" />'
        )
    )
    client.init(host.manifest_url)
    client.sync()

    # Create a real linked worktree from the main checkout and make an amended
    # commit so the superseded commit is kept alive only by the reflog.
    wt_dir = tmp_path / "wt_foo"
    client.git("foo", "worktree", "add", "-b", "wt-topic", str(wt_dir), "HEAD")
    (wt_dir / "wt.txt").write_text("v1\n")
    harness.run_git("add", "wt.txt", cwd=wt_dir, env=client.env)
    harness.run_git("commit", "-m", "wt v1", cwd=wt_dir, env=client.env)
    old_wt_sha = harness.run_git(
        "rev-parse", "HEAD", cwd=wt_dir, env=client.env
    )
    (wt_dir / "wt.txt").write_text("v2\n")
    harness.run_git("add", "wt.txt", cwd=wt_dir, env=client.env)
    harness.run_git(
        "commit", "--amend", "-m", "wt v2", cwd=wt_dir, env=client.env
    )

    # Stateless sync from the main checkout updates main without running
    # reflog expire / gc --prune=now while the linked worktree exists.
    foo_v2 = foo.commit({"shared.txt": "v2\n"})
    client.sync()
    assert client.head("foo") == foo_v2
    assert (
        harness.run_git(
            "cat-file", "-t", old_wt_sha, cwd=wt_dir, env=client.env
        )
        == "commit"
    )
    assert harness.run_git("reflog", "show", "HEAD", cwd=wt_dir, env=client.env)

    # Wipe (with and without --force) from the main checkout refuses to delete
    # the project while the linked worktree is active.
    foo_gitdir = _project_gitdir(client, "foo")
    foo_objdir = client.repodir / "project-objects" / "platform" / "foo.git"
    for wipe_args in (("wipe", "foo"), ("wipe", "--force", "foo")):
        wipe_res = client.run(*wipe_args, check=False)
        assert wipe_res.returncode != 0
        assert "active linked git worktrees" in wipe_res.output
        assert "foo" in wipe_res.output
        assert "git worktree remove" in wipe_res.output
    assert foo_gitdir.is_dir()
    assert foo_objdir.is_dir()
    assert (wt_dir / ".git").is_file()

    # Removing the linked worktree restores both stateless prune and wipe.
    client.git("foo", "worktree", "remove", "--force", str(wt_dir))
    foo_v3 = foo.commit({"shared.txt": "v3\n"})
    client.sync()
    assert client.head("foo") == foo_v3
    assert client.git("foo", "reflog", "show", "--all") == ""

    client.run("wipe", "foo")
    assert not (client.top / "foo").exists()
    assert not foo_gitdir.exists()
    assert not foo_objdir.exists()
