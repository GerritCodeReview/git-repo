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

"""Unittests for the project.py module."""

import contextlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Type
import unittest
from unittest import mock

import pytest
import utils_for_test

import error
import git_command
import git_config
import git_refs
import git_status
import git_trace2_event_log
import manifest_xml
import platform_utils
import project
import repo_trace
import wrapper


class FakeProject:
    """A fake for Project for basic functionality."""

    def __init__(self, worktree: str, gitdir: Optional[str] = None) -> None:
        self.worktree = worktree
        self.gitdir = (
            gitdir if gitdir is not None else os.path.join(worktree, ".git")
        )
        self.name = "fakeproject"
        self.work_git = project.Project._GitGetByExec(
            self, bare=False, gitdir=self.gitdir
        )
        self.bare_git = project.Project._GitGetByExec(
            self, bare=True, gitdir=self.gitdir
        )
        self.config = git_config.GitConfig.ForRepository(gitdir=self.gitdir)

    def RelPath(self, local: Optional[bool] = None) -> str:
        return self.name


class ReviewableBranchTests(unittest.TestCase):
    """Check ReviewableBranch behavior."""

    def test_smoke(self):
        """A quick run through everything."""
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = FakeProject(tempdir)

            # Generate some commits.
            with open(os.path.join(tempdir, "readme"), "w") as fp:
                fp.write("txt")
            fakeproj.work_git.add("readme")
            fakeproj.work_git.commit("-mAdd file")
            fakeproj.work_git.checkout("-b", "work")
            fakeproj.work_git.rm("-f", "readme")
            fakeproj.work_git.commit("-mDel file")

            # Start off with the normal details.
            rb = project.ReviewableBranch(
                fakeproj, fakeproj.config.GetBranch("work"), "main"
            )
            self.assertEqual("work", rb.name)
            self.assertEqual(1, len(rb.commits))
            self.assertIn("Del file", rb.commits[0])
            d = rb.unabbrev_commits
            self.assertEqual(1, len(d))
            short, long = next(iter(d.items()))
            self.assertTrue(long.startswith(short))
            self.assertTrue(rb.base_exists)
            self.assertEqual(["readme"], rb.modified_files)
            # Hard to assert anything useful about this.
            self.assertTrue(rb.date)

            # Now delete the tracking branch!
            fakeproj.work_git.branch("-D", "main")
            rb = project.ReviewableBranch(
                fakeproj, fakeproj.config.GetBranch("work"), "main"
            )
            self.assertEqual(0, len(rb.commits))
            self.assertFalse(rb.base_exists)
            # Hard to assert anything useful about this.
            self.assertTrue(rb.date)

    def test_upload_for_review_forwards_git_event_log(self) -> None:
        """Check UploadForReview passes git_event_log to project."""
        proj = mock.MagicMock(spec=project.Project)
        branch = mock.MagicMock()
        branch.name = "work"
        rb = project.ReviewableBranch(proj, branch, "main")
        mock_event_log = mock.MagicMock()

        rb.UploadForReview(people=([], []), git_event_log=mock_event_log)

        proj.UploadForReview.assert_called_once()
        _, kwargs = proj.UploadForReview.call_args
        self.assertEqual(kwargs.get("git_event_log"), mock_event_log)

    def test_upload_for_review_forwards_quiet(self) -> None:
        """Check ReviewableBranch.UploadForReview forwards quiet flag."""
        proj = mock.MagicMock(spec=project.Project)
        branch = mock.MagicMock()
        branch.name = "work"
        rb = project.ReviewableBranch(proj, branch, "main")

        rb.UploadForReview(people=([], []), quiet=True)

        proj.UploadForReview.assert_called_once()
        _, kwargs = proj.UploadForReview.call_args
        self.assertTrue(kwargs.get("quiet"))

    def test_current_comes_from_branch_snapshot(self) -> None:
        """Reviewable branches carry current state into report consumers."""
        branch = mock.MagicMock()
        branch.current = True

        rb = project.ReviewableBranch(mock.MagicMock(), branch, "main")

        self.assertTrue(rb.current)

    def test_ignore_remote_commits(self) -> None:
        """Check ignore_remote_commits excludes commits in refs/remotes/*."""
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = FakeProject(tempdir)

            with open(os.path.join(tempdir, "readme"), "w") as fp:
                fp.write("init")
            fakeproj.work_git.add("readme")
            fakeproj.work_git.commit("-mInit")

            # Create an upstream commit and record it under refs/remotes/.
            fakeproj.work_git.checkout("-b", "upstream")
            with open(os.path.join(tempdir, "upstream.txt"), "w") as fp:
                fp.write("upstream")
            fakeproj.work_git.add("upstream.txt")
            fakeproj.work_git.commit("-mUpstream change")
            fakeproj.work_git.update_ref(
                "refs/remotes/upstream/main", "refs/heads/upstream"
            )

            # Merge the remote branch into work on top of main.
            fakeproj.work_git.checkout("-b", "work", "main")
            fakeproj.work_git.merge(
                "--no-ff", "-mMerge upstream", "refs/remotes/upstream/main"
            )

            rb_default = project.ReviewableBranch(
                fakeproj, fakeproj.config.GetBranch("work"), "main"
            )
            self.assertEqual(2, len(rb_default.commits))
            self.assertEqual(2, len(rb_default.unabbrev_commits))

            rb_ignored = project.ReviewableBranch(
                fakeproj,
                fakeproj.config.GetBranch("work"),
                "main",
                ignore_remote_commits=True,
            )
            self.assertEqual(1, len(rb_ignored.commits))
            self.assertIn("Merge upstream", rb_ignored.commits[0])
            self.assertEqual(1, len(rb_ignored.unabbrev_commits))


class ProjectTests(unittest.TestCase):
    """Check Project behavior."""

    def test_encode_patchset_description(self):
        self.assertEqual(
            project.Project._encode_patchset_description("abcd00!! +"),
            "abcd00%21%21_%2b",
        )

    def test_find_gerrit_urls(self) -> None:
        """Check _FindGerritUrls extracts review URLs from stderr."""
        # Single CL URL from standard push output.
        stderr = (
            "remote:\n"
            "remote: Processing changes: new: 1, refs: 1, done\n"
            "remote:\n"
            "remote: SUCCESS\n"
            "remote:\n"
            "remote:   https://gerrit.example.com/c/git-repo/+/616581"
            " Add telemetry [NEW]\n"
            "remote:\n"
            "To sso://gerrit/git-repo\n"
            " * [new reference]   HEAD -> refs/for/main\n"
        )
        self.assertEqual(
            project.Project._FindGerritUrls(stderr),
            ["https://gerrit.example.com/c/git-repo/+/616581"],
        )

        # Project names containing slashes and nested paths.
        url1 = "https://example.com/c/platform/base/+/12345"
        url2 = "https://example.com/c/vendor/device/raviole/prebuilts/+/987654"
        stderr_nested = f"remote:   {url1}\nremote:   {url2} [NEW]\n"
        self.assertEqual(
            project.Project._FindGerritUrls(stderr_nested),
            [url1, url2],
        )

        # Multiple URLs on same line or custom ports / http schemas.
        stderr_custom = (
            "remote:   https://review.corp:8443/c/platform/manifest/+/4321\n"
            "remote:   http://localhost:8080/c/test-project/+/555\n"
        )
        self.assertEqual(
            project.Project._FindGerritUrls(stderr_custom),
            [
                "https://review.corp:8443/c/platform/manifest/+/4321",
                "http://localhost:8080/c/test-project/+/555",
            ],
        )

        # Non-matching outputs.
        self.assertEqual(project.Project._FindGerritUrls(None), [])
        self.assertEqual(project.Project._FindGerritUrls(""), [])
        self.assertEqual(
            project.Project._FindGerritUrls("Everything up-to-date\n"), []
        )
        self.assertEqual(
            project.Project._FindGerritUrls(
                "https://example.com/not/a/gerrit/url"
            ),
            [],
        )

    def _create_project_for_upload_test(
        self,
    ) -> Tuple[mock.MagicMock, mock.MagicMock]:
        proj = mock.MagicMock(spec=project.Project)
        proj.name = "test-project"
        proj.UserEmail = "test@example.com"
        proj.dest_branch = "refs/heads/main"
        proj.bare_git = mock.MagicMock()
        proj._FindGerritUrls = project.Project._FindGerritUrls

        mock_branch = mock.MagicMock()
        mock_branch.name = "test-branch"
        mock_branch.LocalMerge = "refs/heads/main"
        mock_branch.merge = "refs/heads/main"
        mock_branch.remote.review = "http://review.example.com"
        mock_branch.remote.name = "origin"
        mock_branch.remote.projectname = "test-project"
        mock_branch.remote.ReviewUrl.return_value = (
            "https://review.example.com/test-project"
        )

        proj.GetBranch.return_value = mock_branch
        return proj, mock_branch

    def test_upload_for_review_event_emission(self) -> None:
        """Check UploadForReview emits repo.uploadstate trace2 data events."""
        proj, _ = self._create_project_for_upload_test()

        with mock.patch.object(
            git_command, "GitCommand"
        ) as mock_git_cmd, mock.patch.object(
            project, "ReviewableBranch"
        ) as mock_rb_cls:
            mock_cmd = mock.MagicMock()
            mock_cmd.Wait.return_value = 0
            mock_cmd.stderr = (
                "remote:   https://example.com/c/test/+/123 [NEW]\n"
                "remote:   https://example.com/c/test/+/124 [NEW]\n"
            )
            mock_git_cmd.return_value = mock_cmd

            mock_rb = mock.MagicMock()
            mock_rb.modified_files = ["file1.txt", "file2.txt"]
            mock_rb_cls.return_value = mock_rb

            mock_event_log = mock.MagicMock()
            project.Project.UploadForReview(
                proj,
                branch="test-branch",
                dryrun=True,
                git_event_log=mock_event_log,
            )

            mock_event_log.LogDataConfigEvents.assert_called_once_with(
                {
                    "cls": (
                        "https://example.com/c/test/+/123,"
                        "https://example.com/c/test/+/124"
                    ),
                    "remote": "origin",
                    "branch": "test-branch",
                    "files": "file1.txt,file2.txt",
                },
                "repo.uploadstate",
            )

    def test_upload_for_review_event_emission_no_cls(self) -> None:
        """Check event emission when stderr contains no review URLs."""
        proj, _ = self._create_project_for_upload_test()

        with mock.patch.object(
            git_command, "GitCommand"
        ) as mock_git_cmd, mock.patch.object(
            project, "ReviewableBranch"
        ) as mock_rb_cls:
            mock_cmd = mock.MagicMock()
            mock_cmd.Wait.return_value = 0
            mock_cmd.stderr = "Everything up-to-date\n"
            mock_git_cmd.return_value = mock_cmd

            mock_rb = mock.MagicMock()
            mock_rb.modified_files = ["dummy.txt"]
            mock_rb_cls.return_value = mock_rb

            mock_event_log = mock.MagicMock()
            project.Project.UploadForReview(
                proj,
                branch="test-branch",
                dryrun=True,
                git_event_log=mock_event_log,
            )

            mock_event_log.LogDataConfigEvents.assert_called_once_with(
                {
                    "cls": "",
                    "remote": "origin",
                    "branch": "test-branch",
                    "files": "dummy.txt",
                },
                "repo.uploadstate",
            )

    def test_upload_for_review_no_event_log(self) -> None:
        """Check UploadForReview succeeds when git_event_log is None."""
        proj, _ = self._create_project_for_upload_test()

        with mock.patch.object(
            git_command, "GitCommand"
        ) as mock_git_cmd, mock.patch.object(
            project, "ReviewableBranch"
        ) as mock_rb_cls:
            mock_cmd = mock.MagicMock()
            mock_cmd.Wait.return_value = 0
            mock_cmd.stderr = "remote:   https://example.com/c/test/+/1\n"
            mock_git_cmd.return_value = mock_cmd

            mock_rb = mock.MagicMock()
            mock_rb.modified_files = ["file.txt"]
            mock_rb_cls.return_value = mock_rb

            project.Project.UploadForReview(
                proj,
                branch="test-branch",
                dryrun=True,
                git_event_log=None,
            )

    def test_upload_for_review_tracing_exception_handled(self) -> None:
        """Check exceptions during tracing are caught and do not fail upload."""
        proj, _ = self._create_project_for_upload_test()

        with mock.patch.object(
            git_command, "GitCommand"
        ) as mock_git_cmd, mock.patch.object(
            project, "ReviewableBranch"
        ) as mock_rb_cls, mock.patch.object(
            project, "logger"
        ) as mock_logger:
            mock_cmd = mock.MagicMock()
            mock_cmd.Wait.return_value = 0
            mock_cmd.stderr = "remote:   https://example.com/c/test/+/1\n"
            mock_git_cmd.return_value = mock_cmd

            mock_rb_cls.side_effect = Exception("failed to inspect branch")

            mock_event_log = mock.MagicMock()
            project.Project.UploadForReview(
                proj,
                branch="test-branch",
                dryrun=True,
                git_event_log=mock_event_log,
            )

            mock_logger.error.assert_called_once()
            mock_event_log.LogDataConfigEvents.assert_not_called()

    def test_upload_for_review_real_event_log(self) -> None:
        """Check integration with real git_trace2_event_log.EventLog."""
        proj, _ = self._create_project_for_upload_test()

        with mock.patch.object(
            git_command, "GitCommand"
        ) as mock_git_cmd, mock.patch.object(
            project, "ReviewableBranch"
        ) as mock_rb_cls:
            mock_cmd = mock.MagicMock()
            mock_cmd.Wait.return_value = 0
            mock_cmd.stderr = (
                "remote:   https://example.com/c/test/+/456 [NEW]\n"
            )
            mock_git_cmd.return_value = mock_cmd

            mock_rb = mock.MagicMock()
            mock_rb.modified_files = ["file1.py", "file2.py"]
            mock_rb_cls.return_value = mock_rb

            event_log = git_trace2_event_log.EventLog(env={})
            project.Project.UploadForReview(
                proj,
                branch="test-branch",
                dryrun=True,
                git_event_log=event_log,
            )

            data_events = [
                e for e in event_log._log if e.get("event") == "data"
            ]
            data_map = {e["key"]: e["value"] for e in data_events}
            self.assertEqual(
                data_map.get("repo.uploadstate/cls"),
                "https://example.com/c/test/+/456",
            )
            self.assertEqual(data_map.get("repo.uploadstate/remote"), "origin")
            self.assertEqual(
                data_map.get("repo.uploadstate/branch"), "test-branch"
            )
            self.assertEqual(
                data_map.get("repo.uploadstate/files"), "file1.py,file2.py"
            )

    def test_upload_for_review_progress_flag(self) -> None:
        """Check UploadForReview passes --no-progress iff quiet=True."""
        for quiet in (False, True):
            with self.subTest(quiet=quiet):
                proj, _ = self._create_project_for_upload_test()
                with mock.patch.object(
                    git_command, "GitCommand"
                ) as mock_git_cmd, mock.patch.object(
                    project, "ReviewableBranch"
                ):
                    mock_cmd = mock.MagicMock()
                    mock_cmd.Wait.return_value = 0
                    mock_cmd.stderr = ""
                    mock_git_cmd.return_value = mock_cmd

                    project.Project.UploadForReview(
                        proj,
                        branch="test-branch",
                        dryrun=True,
                        quiet=quiet,
                    )

                    mock_git_cmd.assert_called_once()
                    _, args, _ = mock_git_cmd.mock_calls[0]
                    cmd = args[1]
                    if quiet:
                        self.assertIn("--no-progress", cmd)
                    else:
                        self.assertNotIn("--no-progress", cmd)
                    self.assertNotIn("--progress", cmd)
                    self.assertNotIn("--quiet", cmd)

    def test_get_head_revision_id(self):
        """Check GetHeadRevisionId behavior."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)

            # Initially unborn HEAD should return None.
            self.assertIsNone(proj.GetHeadRevisionId())

            # Create a commit.
            with open(os.path.join(tempdir, "readme"), "w") as fp:
                fp.write("hello")
            proj.work_git.add("readme")
            proj.work_git.commit("-m", "initial commit")

            # HEAD should resolve to the commit SHA.
            commit_sha = proj.work_git.rev_parse("HEAD")
            self.assertEqual(commit_sha, proj.GetHeadRevisionId())

            # Even if worktree is detached.
            proj.work_git.checkout("HEAD~0")
            self.assertEqual(commit_sha, proj.GetHeadRevisionId())

    def test_resolve_commit_uses_end_of_options_when_supported(self) -> None:
        """Commit resolution separates user revisions from options."""
        proj = mock.MagicMock(name="project")
        proj.name = "project"
        git = project.Project._GitGetByExec(proj, bare=True, gitdir="gitdir")
        command = mock.MagicMock()
        command.stdout = "1" * 40 + "\n"
        command.Wait.return_value = 0

        with mock.patch.object(
            git_command, "git_require", return_value=True
        ), mock.patch.object(
            git_command, "GitCommand", return_value=command
        ) as cmd:
            self.assertEqual("1" * 40, git.ResolveCommit("topic"))

        cmd.assert_called_once_with(
            proj,
            [
                "rev-parse",
                "--verify",
                "--quiet",
                "--end-of-options",
                "topic^{commit}",
            ],
            bare=True,
            gitdir="gitdir",
            capture_stdout=True,
            capture_stderr=True,
            verify_command=True,
            log_as_error=False,
        )

    def test_resolve_commit_rejects_option_on_old_git(self) -> None:
        """Old Git never receives a revision that looks like an option."""
        proj = mock.MagicMock(name="project")
        proj.name = "project"
        git = project.Project._GitGetByExec(proj, bare=True, gitdir="gitdir")

        with mock.patch.object(git_command, "git_require", return_value=False):
            with self.assertRaises(error.GitError):
                git.ResolveCommit("--not-a-revision")

    def test_resolve_ref_does_not_peel(self) -> None:
        """Ref resolution verifies the name without peeling it to a commit."""
        proj = mock.MagicMock(name="project")
        proj.name = "project"
        git = project.Project._GitGetByExec(proj, bare=True, gitdir="gitdir")
        command = mock.MagicMock()
        command.stdout = "1" * 40 + "\n"
        command.Wait.return_value = 0

        with mock.patch.object(
            git_command, "git_require", return_value=True
        ), mock.patch.object(
            git_command, "GitCommand", return_value=command
        ) as cmd:
            self.assertEqual("1" * 40, git.ResolveRef("FETCH_HEAD"))

        cmd.assert_called_once_with(
            proj,
            [
                "rev-parse",
                "--verify",
                "--quiet",
                "--end-of-options",
                "FETCH_HEAD",
            ],
            bare=True,
            gitdir="gitdir",
            capture_stdout=True,
            capture_stderr=True,
            verify_command=True,
            log_as_error=False,
        )

        with mock.patch.object(git_command, "git_require", return_value=False):
            with self.assertRaises(error.GitError):
                git.ResolveRef("--not-a-revision")

    def test_get_branches_reuses_ref_snapshot_for_current_branch(self) -> None:
        """GetBranches derives the current branch from the loaded refs."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            proj.work_git = mock.MagicMock()
            proj.bare_ref = mock.MagicMock()
            proj.bare_ref.all = {
                "HEAD": "1" * 40,
                "refs/heads/topic": "1" * 40,
            }
            proj.bare_ref.head = "refs/heads/topic"

            branches = proj.GetBranches()

            self.assertTrue(branches["topic"].current)
            proj.work_git.GetHead.assert_not_called()

    def test_get_branches_reads_worktree_head_for_git_worktrees(self) -> None:
        """A shared repository HEAD is not a linked worktree's HEAD."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            proj.use_git_worktrees = True
            proj.work_git = mock.MagicMock()
            proj.work_git.GetHead.return_value = "refs/heads/worktree"
            proj.bare_ref = mock.MagicMock()
            proj.bare_ref.all = {
                "HEAD": "1" * 40,
                "refs/heads/common": "1" * 40,
                "refs/heads/worktree": "1" * 40,
            }
            proj.bare_ref.head = "refs/heads/common"

            branches = proj.GetBranches()

            self.assertFalse(branches["common"].current)
            self.assertTrue(branches["worktree"].current)
            proj.work_git.GetHead.assert_called_once_with()

    def test_get_branches_tolerates_unreadable_head(self) -> None:
        """An incomplete checkout still reports its local branches."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            proj.bare_ref = mock.MagicMock()
            proj.bare_ref.all = {"refs/heads/topic": "1" * 40}

            with mock.patch.object(
                proj,
                "_GetHead",
                side_effect=error.NoManifestException("HEAD", "unreadable"),
            ):
                branches = proj.GetBranches()

            self.assertFalse(branches["topic"].current)

    def test_get_head_returns_none_when_work_git_is_none(self) -> None:
        """Bare and mirror checkouts without work_git do not crash."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            proj.work_git = None

            self.assertIsNone(proj._GetHead())
            self.assertIsNone(proj.CurrentBranch)

    def test_current_branch_returns_none_when_get_head_returns_none(
        self,
    ) -> None:
        """CurrentBranch safely returns None when _GetHead returns None."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            with mock.patch.object(proj, "_GetHead", return_value=None):
                self.assertIsNone(proj.CurrentBranch)

    def test_prune_heads_reuses_refs_and_avoids_revision_walk(self) -> None:
        """Pruning uses snapshot OIDs to recognize an exact manifest HEAD."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            Path(tempdir, "tracked").write_text("initial")
            proj.work_git.add("tracked")
            proj.work_git.commit("-m", "initial")
            revision = proj.work_git.rev_parse("HEAD")
            proj.work_git.branch("merged")
            proj.work_git.checkout("-b", "unmerged")
            Path(tempdir, "tracked").write_text("topic")
            proj.work_git.commit("-am", "topic")
            proj.work_git.checkout("main")
            proj.work_git.config("branch.unmerged.remote", ".")
            proj.work_git.config("branch.unmerged.merge", "refs/heads/main")
            proj.revisionId = revision
            proj.bare_git = project.Project._GitGetByExec(
                proj, bare=True, gitdir=proj.gitdir
            )
            proj._revlist = mock.MagicMock(
                side_effect=AssertionError("unexpected revision walk")
            )

            kept = proj.PruneHeads()

            self.assertEqual(["unmerged"], [branch.name for branch in kept])
            self.assertEqual("", proj.bare_ref.get("refs/heads/merged"))
            proj._revlist.assert_not_called()

    def test_prune_heads_compares_peeled_tag_commit(self) -> None:
        """A branch at an annotated manifest tag can be pruned."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(
                tempdir, revisionExpr="refs/tags/release"
            )
            Path(tempdir, "tracked").write_text("initial")
            proj.work_git.add("tracked")
            proj.work_git.commit("-m", "initial")
            proj.work_git.tag("-a", "release", "-m", "release")
            proj.bare_git = project.Project._GitGetByExec(
                proj, bare=True, gitdir=proj.gitdir
            )

            kept = proj.PruneHeads()

            self.assertEqual([], kept)
            self.assertIsNone(proj.CurrentBranch)
            self.assertEqual("", proj.bare_ref.get("refs/heads/main"))

    def test_prune_heads_preserves_detached_head_when_current_branch_pruned(
        self,
    ) -> None:
        """Pruning current branch keeps HEAD detached at target commit."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            Path(tempdir, "tracked").write_text("initial")
            proj.work_git.add("tracked")
            proj.work_git.commit("-m", "initial")
            revision = proj.work_git.rev_parse("HEAD")
            proj.revisionId = revision
            proj.bare_git = project.Project._GitGetByExec(
                proj, bare=True, gitdir=proj.gitdir
            )
            proj.bare_ref.head

            kept = proj.PruneHeads()

            self.assertEqual([], kept)
            self.assertIsNone(proj.CurrentBranch)
            self.assertEqual("", proj.bare_ref.get("refs/heads/main"))
            self.assertEqual(revision, proj.bare_git.rev_parse("HEAD"))

    def test_prune_heads_with_git_worktrees_preserves_bare_head(self) -> None:
        """Worktree pruning does not detach the shared bare repository HEAD."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            Path(tempdir, "tracked").write_text("initial")
            proj.work_git.add("tracked")
            proj.work_git.commit("-m", "initial")
            revision = proj.work_git.rev_parse("HEAD")
            proj.revisionId = revision
            proj.use_git_worktrees = True
            proj.bare_git = mock.MagicMock()
            proj.bare_git.GetHead.return_value = "refs/heads/manifest"

            kept = proj.PruneHeads()

            self.assertEqual([], kept)
            proj.bare_git.SetHead.assert_called_once_with("refs/heads/manifest")
            proj.bare_git.DetachHead.assert_called_once_with(revision)

    def test_dirty_status_snapshot(self) -> None:
        """Dirty checks cover staged, unstaged, and optional untracked files."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            Path(tempdir, "tracked").write_text("initial")
            proj.work_git.add("tracked")
            proj.work_git.commit("-m", "initial")

            self.assertFalse(proj.IsDirty())

            Path(tempdir, "tracked").write_text("staged")
            proj.work_git.add("tracked")
            self.assertTrue(proj.IsDirty(consider_untracked=False))

            Path(tempdir, "tracked").write_text("unstaged")
            self.assertEqual(
                ["tracked", "tracked"], proj.UncommittedFiles(get_all=True)
            )

            proj.work_git.reset("--hard", "HEAD")
            Path(tempdir, "untracked").write_text("new")
            self.assertTrue(proj.IsDirty())
            self.assertFalse(proj.IsDirty(consider_untracked=False))

    def test_uncommitted_files_preserve_staged_rename_paths(self) -> None:
        """The snapshot returns both paths reported by legacy diff-index."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            Path(tempdir, "old").write_text("tracked")
            proj.work_git.add("old")
            proj.work_git.commit("-m", "initial")
            proj.work_git.mv("old", "new")

            self.assertEqual(["new", "old"], proj.UncommittedFiles())

    def test_quiet_divergent_status_uses_quick_snapshot(self) -> None:
        """Unknown quick counts do not force the legacy status pipeline."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            Path(tempdir, "base").write_text("base")
            proj.work_git.add("base")
            proj.work_git.commit("-m", "base")
            proj.work_git.checkout("-b", "topic")
            proj.work_git.config("branch.topic.remote", ".")
            proj.work_git.config("branch.topic.merge", "refs/heads/main")
            Path(tempdir, "topic").write_text("topic")
            proj.work_git.add("topic")
            proj.work_git.commit("-m", "topic")
            proj.work_git.checkout("main")
            Path(tempdir, "main").write_text("main")
            proj.work_git.add("main")
            proj.work_git.commit("-m", "main")
            proj.work_git.checkout("topic")
            proj._PrintWorkTreeStatusLegacy = mock.MagicMock(
                side_effect=AssertionError("unexpected legacy status")
            )

            with tempfile.TemporaryFile(mode="w+") as output:
                self.assertEqual(
                    "DIRTY",
                    proj.PrintWorkTreeStatus(output_redir=output, quiet=True),
                )

            proj._PrintWorkTreeStatusLegacy.assert_not_called()

    def test_quiet_legacy_dirty_status_skips_branch_lookup(self) -> None:
        """Old Git keeps the dirty fast return ahead of branch resolution."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            proj.work_git = mock.MagicMock()
            proj.work_git.DiffZ.side_effect = [
                {"tracked": mock.sentinel.change},
                {},
            ]
            proj.work_git.LsOthers.return_value = []

            with tempfile.TemporaryFile(mode="w+") as output:
                self.assertEqual(
                    "DIRTY",
                    proj._PrintWorkTreeStatusLegacy(
                        output_redir=output, quiet=True
                    ),
                )

            proj.work_git.GetHead.assert_not_called()

    def test_has_changes_includes_rebase_from_status_snapshot(self) -> None:
        """HasChanges keeps treating an in-progress rebase as a change."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            status = git_status.StatusSnapshot()
            proj._GetStatusSnapshot = mock.MagicMock(return_value=status)
            proj.IsRebaseInProgress = mock.MagicMock(return_value=True)

            self.assertTrue(proj.HasChanges)
            self.assertEqual(
                ["rebase in progress"], proj.UncommittedFiles(get_all=False)
            )

    def test_get_status_snapshot_handles_unsupported_status_error(self) -> None:
        """UnsupportedStatusError triggers the legacy status fallback."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            with mock.patch.object(
                git_status,
                "GetStatus",
                side_effect=git_status.UnsupportedStatusError,
            ):
                self.assertIsNone(proj._GetStatusSnapshot())

    def test_get_status_snapshot_missing_worktree_is_quiet(self) -> None:
        """A missing worktree skips git status without a warning."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            proj.worktree = os.path.join(tempdir, "missing")
            with mock.patch.object(git_status, "GetStatus") as mock_get_status:
                with mock.patch.object(project, "logger") as mock_logger:
                    self.assertIsNone(proj._GetStatusSnapshot())

            mock_get_status.assert_not_called()
            mock_logger.warning.assert_not_called()

    def test_dirty_or_stash_uses_status_stash_header(self) -> None:
        """A normal stash is detected without a second Git process."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            status = git_status.StatusSnapshot()
            status.stash_count = 1
            proj._GetStatusSnapshot = mock.MagicMock(return_value=status)
            proj.HasStash = mock.MagicMock()

            with mock.patch.object(
                git_command, "git_require", return_value=True
            ):
                self.assertTrue(proj._HasDirtyOrStash())

            proj.HasStash.assert_not_called()

    def test_dirty_or_stash_clean_no_stash_on_git_2_35(self) -> None:
        """A clean tree requires no second Git process on Git 2.35+."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            status = git_status.StatusSnapshot()
            proj._GetStatusSnapshot = mock.MagicMock(return_value=status)
            proj.HasStash = mock.MagicMock()

            with mock.patch.object(
                git_command, "git_require", return_value=True
            ):
                self.assertFalse(proj._HasDirtyOrStash())

            proj.HasStash.assert_not_called()

    def test_dirty_or_stash_before_2_35_checks_stash_ref(self) -> None:
        """Older porcelain v2 output is not assumed to contain stash data."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            status = git_status.StatusSnapshot()
            proj._GetStatusSnapshot = mock.MagicMock(return_value=status)
            proj.HasStash = mock.MagicMock(return_value=True)

            with mock.patch.object(
                git_command, "git_require", return_value=False
            ):
                self.assertTrue(proj._HasDirtyOrStash())

            proj._GetStatusSnapshot.assert_called_once_with(
                untracked_files="normal", show_stash=False
            )
            proj.HasStash.assert_called_once_with()

    def test_dirty_and_head_agree_across_status_paths(self) -> None:
        """Porcelain v2 and legacy plumbing report the same state."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)

            def check(expected: Tuple[bool, Optional[str]]) -> None:
                for use_status in (True, False):
                    with self.subTest(expected=expected, status=use_status):
                        with mock.patch.object(
                            git_command, "git_require", return_value=use_status
                        ):
                            self.assertEqual(expected, proj.GetDirtyAndHead())

            check((False, None))
            Path(tempdir, "untracked").write_text("new")
            check((True, None))

            Path(tempdir, "tracked").write_text("initial")
            proj.work_git.add("tracked")
            proj.work_git.commit("-m", "initial")
            head = proj.work_git.rev_parse("HEAD")
            check((True, head))
            os.remove(os.path.join(tempdir, "untracked"))
            check((False, head))

    def test_dirty_and_head_fallback_skips_second_snapshot(self) -> None:
        """A failed snapshot goes straight to the legacy plumbing."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            proj._GetStatusSnapshot = mock.MagicMock(return_value=None)
            proj._IsDirtyLegacy = mock.MagicMock(return_value=False)
            proj.work_git = mock.MagicMock()
            proj.work_git.rev_parse.return_value = "head"

            self.assertEqual((False, "head"), proj.GetDirtyAndHead())

            proj._GetStatusSnapshot.assert_called_once_with(
                untracked_files="normal", branch=True
            )
            proj._IsDirtyLegacy.assert_called_once_with(consider_untracked=True)
            proj.work_git.rev_parse.assert_called_once_with("HEAD")

    def test_dirty_or_stash_fallback_skips_second_snapshot(self) -> None:
        """A failed snapshot goes straight to the legacy dirty check."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            proj._GetStatusSnapshot = mock.MagicMock(return_value=None)
            proj._IsDirtyLegacy = mock.MagicMock(return_value=False)
            proj.HasStash = mock.MagicMock(return_value=False)

            with mock.patch.object(
                git_command, "git_require", return_value=True
            ):
                self.assertFalse(proj._HasDirtyOrStash())

            proj._GetStatusSnapshot.assert_called_once_with(
                untracked_files="normal", show_stash=True
            )
            proj._IsDirtyLegacy.assert_called_once_with(consider_untracked=True)

    def test_old_git_dirty_check_uses_legacy_plumbing(self) -> None:
        """Git clients before 2.11 retain the existing dirty-check path."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            proj.work_git = mock.MagicMock()
            proj.work_git.DiffZ.side_effect = [{}, {"tracked": mock.sentinel}]

            with mock.patch.object(
                git_command, "git_require", return_value=False
            ):
                self.assertTrue(proj.IsDirty())

            proj.work_git.update_index.assert_called_once_with(
                "-q",
                "--unmerged",
                "--ignore-missing",
                "--refresh",
                log_as_error=False,
            )
            self.assertEqual(2, proj.work_git.DiffZ.call_count)

    def test_fast_forward_always_rejects_merge_commits(self) -> None:
        """The fast-forward helper always passes --ff-only to Git."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            with mock.patch.object(
                git_command, "GitCommand", autospec=True
            ) as run_git:
                run_git.return_value.Wait.return_value = 0
                proj._FastForward("revision")
                run_git.assert_called_once_with(
                    proj, ["merge", "--no-stat", "--ff-only", "-q", "revision"]
                )

                run_git.reset_mock()
                proj._FastForward("revision", quiet=False)
                run_git.assert_called_once_with(
                    proj, ["merge", "--no-stat", "--ff-only", "revision"]
                )

                run_git.return_value.Wait.return_value = 1
                with self.assertRaises(error.GitError):
                    proj._FastForward("revision")

    @unittest.skipUnless(
        utils_for_test.supports_reftable(),
        "git reftable support is required for this test",
    )
    def test_get_head_unborn_reftable(self):
        with tempfile.TemporaryDirectory(prefix="repo-tests") as tempdir:
            subprocess.check_call(
                [
                    "git",
                    "-c",
                    "init.defaultRefFormat=reftable",
                    "init",
                    "-q",
                    tempdir,
                ]
            )
            fakeproj = FakeProject(tempdir)
            expected = subprocess.check_output(
                ["git", "-C", tempdir, "symbolic-ref", "-q", "HEAD"],
                encoding="utf-8",
            ).strip()
            self.assertEqual(expected, fakeproj.work_git.GetHead())

    def test_parse_head(self) -> None:
        """Verify _ParseHead parses refs, hashes, whitespace, and invalid
        refs.
        """
        with tempfile.TemporaryDirectory(prefix="repo-tests") as tempdir:
            fakeproj = FakeProject(tempdir)
            work_git = fakeproj.work_git

            # Standard symbolic ref
            self.assertEqual(
                work_git._ParseHead("ref: refs/heads/main\n"),
                "refs/heads/main",
            )

            # Tabs and extra whitespace
            self.assertEqual(
                work_git._ParseHead("ref:\t  refs/heads/branch  \r\n"),
                "refs/heads/branch",
            )

            # Reftables placeholder should return None
            self.assertIsNone(work_git._ParseHead("ref: refs/heads/.invalid\n"))

            # Empty or whitespace-only symbolic refs should return None
            self.assertIsNone(work_git._ParseHead("ref:\n"))
            self.assertIsNone(work_git._ParseHead("ref:   \t  \r\n"))

            # 40-character SHA-1
            sha1 = "0123456789abcdef0123456789abcdef01234567"
            self.assertEqual(work_git._ParseHead(f"{sha1}\n"), sha1)

            # Uppercase SHA-1 normalized to lowercase
            sha_upper = "4B825DC642CB6EB9A060E54BF8D69288FBEE4904"
            self.assertEqual(
                work_git._ParseHead(f"{sha_upper}\r\n"), sha_upper.lower()
            )

            # 64-character SHA-256
            sha256 = "0123456789abcdef" * 4
            self.assertEqual(work_git._ParseHead(f"{sha256}\n"), sha256)

            # 40-character string with invalid hex characters (e.g. 'g'-'z')
            invalid_sha = "0123456789abcdef0123456789abcdef0123456z"
            self.assertIsNone(work_git._ParseHead(f"{invalid_sha}\n"))

            # Empty or unparseable lines
            self.assertIsNone(work_git._ParseHead(""))
            self.assertIsNone(work_git._ParseHead("   \n"))
            self.assertIsNone(work_git._ParseHead("corrupted-not-a-hash"))

    def test_get_head_in_memory_fast_path(self) -> None:
        """Verify GetHead reads HEAD in-memory without spawning subprocesses."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as tempdir:
            fakeproj = FakeProject(tempdir)
            os.makedirs(fakeproj.gitdir, exist_ok=True)
            head_file = os.path.join(fakeproj.gitdir, "HEAD")

            # 1. Standard symbolic ref (on a branch)
            with open(head_file, "w", encoding="utf-8", newline="") as fp:
                fp.write("ref: refs/heads/feature-branch\n")

            with mock.patch.object(
                fakeproj.work_git, "symbolic_ref"
            ) as mock_sym, mock.patch.object(
                fakeproj.work_git, "rev_parse"
            ) as mock_parse:
                self.assertEqual(
                    fakeproj.work_git.GetHead(), "refs/heads/feature-branch"
                )
                mock_sym.assert_not_called()
                mock_parse.assert_not_called()

            # 2. Whitespace, tabs, and CRLF handling
            with open(head_file, "w", encoding="utf-8", newline="") as fp:
                fp.write("ref:\t refs/heads/feature-branch  \r\n")

            with mock.patch.object(
                fakeproj.work_git, "symbolic_ref"
            ) as mock_sym, mock.patch.object(
                fakeproj.work_git, "rev_parse"
            ) as mock_parse:
                self.assertEqual(
                    fakeproj.work_git.GetHead(), "refs/heads/feature-branch"
                )
                mock_sym.assert_not_called()
                mock_parse.assert_not_called()

            # 3. Detached HEAD with 40-character SHA-1
            fake_sha1 = "0123456789abcdef0123456789abcdef01234567"
            with open(head_file, "w", encoding="utf-8", newline="") as fp:
                fp.write(f"{fake_sha1}\n")

            with mock.patch.object(
                fakeproj.work_git, "symbolic_ref"
            ) as mock_sym, mock.patch.object(
                fakeproj.work_git, "rev_parse"
            ) as mock_parse:
                self.assertEqual(fakeproj.work_git.GetHead(), fake_sha1)
                mock_sym.assert_not_called()
                mock_parse.assert_not_called()

            # 4. Detached HEAD with 64-character SHA-256
            fake_sha256 = "0123456789abcdef" * 4
            with open(head_file, "w", encoding="utf-8", newline="") as fp:
                fp.write(f"{fake_sha256}\n")

            with mock.patch.object(
                fakeproj.work_git, "symbolic_ref"
            ) as mock_sym, mock.patch.object(
                fakeproj.work_git, "rev_parse"
            ) as mock_parse:
                self.assertEqual(fakeproj.work_git.GetHead(), fake_sha256)
                mock_sym.assert_not_called()
                mock_parse.assert_not_called()

            # 5. Uppercase SHA normalized to lowercase
            fake_upper = fake_sha1.upper()
            with open(head_file, "w", encoding="utf-8", newline="") as fp:
                fp.write(f"{fake_upper}\n")

            with mock.patch.object(
                fakeproj.work_git, "symbolic_ref"
            ) as mock_sym, mock.patch.object(
                fakeproj.work_git, "rev_parse"
            ) as mock_parse:
                self.assertEqual(fakeproj.work_git.GetHead(), fake_sha1)
                mock_sym.assert_not_called()
                mock_parse.assert_not_called()

    def test_get_head_symlink_and_fallback(self) -> None:
        """Verify GetHead handles symlinks and invalid files via fallback."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as tempdir:
            fakeproj = FakeProject(tempdir)
            os.makedirs(fakeproj.gitdir, exist_ok=True)
            head_file = os.path.join(fakeproj.gitdir, "HEAD")

            # Symlink HEAD should fall back to symbolic_ref
            platform_utils.symlink("refs/heads/main", head_file)
            with mock.patch.object(
                fakeproj.work_git,
                "symbolic_ref",
                return_value="refs/heads/main",
            ) as mock_sym:
                self.assertEqual(fakeproj.work_git.GetHead(), "refs/heads/main")
                mock_sym.assert_called_once()

    def test_get_head_worktree_corrupted_fallback(self) -> None:
        """Verify GetHead raises NoManifestException on corrupted worktrees."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as tempdir:
            dotgit = os.path.join(tempdir, ".git")
            with open(dotgit, "w", encoding="utf-8", newline="") as fp:
                fp.write("malformed without gitdir prefix\n")
            fakeproj = FakeProject(tempdir)
            with self.assertRaises(error.NoManifestException) as cm:
                fakeproj.work_git.GetHead()
            self.assertEqual(cm.exception.path, fakeproj.RelPath(local=False))

    def test_get_head_fallback_robustness(self) -> None:
        """Verify GetHead fallback handles CRLF, tabs, and lowercase hashes."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as tempdir:
            fakeproj = FakeProject(tempdir)
            os.makedirs(fakeproj.gitdir, exist_ok=True)
            head_file = os.path.join(fakeproj.gitdir, "HEAD")

            # 1. Fallback strips tabs, extra whitespace, and CRLF
            with open(head_file, "w", encoding="utf-8", newline="") as fp:
                fp.write("ref:\t  refs/heads/fallback-branch\r\n")

            with mock.patch.object(platform_utils, "islink", return_value=True):
                with mock.patch.object(
                    fakeproj.work_git,
                    "symbolic_ref",
                    side_effect=error.GitError("sym error"),
                ), mock.patch.object(
                    fakeproj.work_git,
                    "rev_parse",
                    side_effect=error.GitError("parse error"),
                ):
                    self.assertEqual(
                        fakeproj.work_git.GetHead(),
                        "refs/heads/fallback-branch",
                    )

            # 2. Fallback normalizes uppercase hashes to lowercase
            sha_upper = "4B825DC642CB6EB9A060E54BF8D69288FBEE4904"
            with open(head_file, "w", encoding="utf-8", newline="") as fp:
                fp.write(f"{sha_upper}\r\n")

            with mock.patch.object(platform_utils, "islink", return_value=True):
                with mock.patch.object(
                    fakeproj.work_git,
                    "symbolic_ref",
                    side_effect=error.GitError("sym error"),
                ), mock.patch.object(
                    fakeproj.work_git,
                    "rev_parse",
                    side_effect=error.GitError("parse error"),
                ):
                    self.assertEqual(
                        fakeproj.work_git.GetHead(), sha_upper.lower()
                    )

            # 3. Fallback raises NoManifestException with RelPath on .invalid
            with open(head_file, "w", encoding="utf-8", newline="") as fp:
                fp.write("ref: refs/heads/.invalid\r\n")

            with mock.patch.object(platform_utils, "islink", return_value=True):
                with mock.patch.object(
                    fakeproj.work_git,
                    "symbolic_ref",
                    side_effect=error.GitError("sym error"),
                ), mock.patch.object(
                    fakeproj.work_git,
                    "rev_parse",
                    side_effect=error.GitError("parse error"),
                ):
                    with self.assertRaises(error.NoManifestException) as cm:
                        fakeproj.work_git.GetHead()
                    self.assertEqual(
                        cm.exception.path, fakeproj.RelPath(local=False)
                    )

    def test_get_uploadable_branches_pruned_when_no_configured_branches(
        self,
    ) -> None:
        """Verify GetUploadableBranches returns [] without reading all refs when
        no branches are configured in .git/config."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as tempdir:
            proj = _create_mock_project(tempdir)
            with mock.patch.object(
                project.Project, "_allrefs", new_callable=mock.PropertyMock
            ) as mock_allrefs:
                res = proj.GetUploadableBranches()
                self.assertEqual(res, [])
                mock_allrefs.assert_not_called()

    def test_get_uploadable_branches_pruned_when_only_2part_branch_keys(
        self,
    ) -> None:
        """Verify GetUploadableBranches returns [] without reading all refs when
        config contains 2-part keys like branch.autosetupmerge."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as tempdir:
            proj = _create_mock_project(tempdir)
            with mock.patch.object(
                proj.config, "GetSubSections", return_value={""}
            ), mock.patch.object(
                project.Project, "_allrefs", new_callable=mock.PropertyMock
            ) as mock_allrefs:
                res = proj.GetUploadableBranches()
                self.assertEqual(res, [])
                mock_allrefs.assert_not_called()

    def test_get_uploadable_branches_selected_branch_pruned_when_not_configured(
        self,
    ) -> None:
        """Verify GetUploadableBranches(selected_branch) returns [] without
        reading all refs when selected branch has no LocalMerge."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as tempdir:
            proj = _create_mock_project(tempdir)
            fake_branch = mock.MagicMock()
            fake_branch.LocalMerge = None
            with mock.patch.object(
                proj, "GetBranch", return_value=fake_branch
            ), mock.patch.object(
                project.Project, "_allrefs", new_callable=mock.PropertyMock
            ) as mock_allrefs:
                res = proj.GetUploadableBranches("nonexistent-branch")
                self.assertEqual(res, [])
                mock_allrefs.assert_not_called()

    def test_get_uploadable_branches_selected_branch_already_published(
        self,
    ) -> None:
        """Verify GetUploadableBranches(selected_branch) returns [] when the
        branch tip matches refs/published/<branch>."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as tempdir:
            proj = _create_mock_project(tempdir)
            fake_branch = mock.MagicMock()
            fake_branch.LocalMerge = "refs/remotes/origin/main"
            fake_branch.name = "feature"

            sha1 = "0123456789abcdef0123456789abcdef01234567"

            def get_ref(name: str) -> str:
                if name in ("refs/heads/feature", "refs/published/feature"):
                    return sha1
                return ""

            with mock.patch.object(
                proj, "GetBranch", return_value=fake_branch
            ), mock.patch.object(
                proj.bare_ref, "get", side_effect=get_ref
            ), mock.patch.object(
                proj, "GetUploadableBranch"
            ) as mock_get_up:
                res = proj.GetUploadableBranches("feature")
                self.assertEqual(res, [])
                mock_get_up.assert_not_called()

    def test_get_uploadable_branches_selected_branch_uploadable(
        self,
    ) -> None:
        """Verify GetUploadableBranches(selected_branch) returns the uploadable
        branch when new commits exist."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as tempdir:
            proj = _create_mock_project(tempdir)
            fake_branch = mock.MagicMock()
            fake_branch.LocalMerge = "refs/remotes/origin/main"
            fake_branch.name = "feature"

            head_sha = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
            pub_sha = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
            mock_rb = mock.MagicMock()
            mock_rb.name = "feature"

            def get_ref(name: str) -> str:
                if name == "refs/heads/feature":
                    return head_sha
                if name == "refs/published/feature":
                    return pub_sha
                return ""

            with mock.patch.object(
                proj, "GetBranch", return_value=fake_branch
            ), mock.patch.object(
                proj.bare_ref, "get", side_effect=get_ref
            ), mock.patch.object(
                proj, "GetUploadableBranch", return_value=mock_rb
            ) as mock_get_up:
                res = proj.GetUploadableBranches("feature")
                self.assertEqual(res, [mock_rb])
                mock_get_up.assert_called_once_with(
                    "feature", ignore_remote_commits=False
                )

    def _get_derived_subproject_url(self, submodule_url):
        with tempfile.TemporaryDirectory(prefix="repo-tests") as tempdir:

            class FakeManifest:
                def __init__(self, topdir):
                    self.topdir = topdir
                    self.globalConfig = None
                    self.is_multimanifest = False
                    self.path_prefix = ""
                    self.paths = {}

                def GetSubprojectName(self, parent, path):
                    return path

                def GetSubprojectPaths(self, parent, name, path):
                    relpath = path
                    worktree = os.path.join(self.topdir, path)
                    gitdir = os.path.join(self.topdir, f"{path}.git")
                    objdir = os.path.join(self.topdir, f"{path}.obj")
                    os.makedirs(worktree, exist_ok=True)
                    os.makedirs(gitdir, exist_ok=True)
                    os.makedirs(objdir, exist_ok=True)
                    return relpath, worktree, gitdir, objdir

            manifest = FakeManifest(tempdir)
            worktree = os.path.join(tempdir, "parent")
            gitdir = os.path.join(tempdir, "parent.git")
            objdir = os.path.join(tempdir, "parent.obj")
            os.makedirs(worktree)
            os.makedirs(gitdir)
            os.makedirs(objdir)

            parent = project.Project(
                manifest=manifest,
                name="parent",
                remote=project.RemoteSpec(
                    "origin", url="https://example.com/platform/superproject"
                ),
                gitdir=gitdir,
                objdir=objdir,
                worktree=worktree,
                relpath="parent",
                revisionExpr="refs/heads/main",
                revisionId=None,
            )

            def fake_get_submodules(current):
                if current is parent:
                    return [("subrev", "child", submodule_url, "false")]
                return []

            with mock.patch.object(
                project.Project, "_GetSubmodules", autospec=True
            ) as get_submodules:
                get_submodules.side_effect = fake_get_submodules
                result = parent.GetDerivedSubprojects()

            self.assertEqual(1, len(result))
            return result[0].remote.url

    def test_derived_subproject_joins_only_git_relative_urls(self):
        tests = (
            (
                "./submodule",
                "https://example.com/platform/superproject/submodule",
            ),
            ("../sibling", "https://example.com/platform/sibling"),
        )
        for submodule_url, expected in tests:
            with self.subTest(submodule_url=submodule_url):
                self.assertEqual(
                    expected, self._get_derived_subproject_url(submodule_url)
                )

    def test_derived_subproject_leaves_dot_prefixed_names_unchanged(self):
        for submodule_url in (".foo", "..bar"):
            with self.subTest(submodule_url=submodule_url):
                self.assertEqual(
                    submodule_url,
                    self._get_derived_subproject_url(submodule_url),
                )

    def test_set_revision_object_id_lengths(self) -> None:
        """SetRevision only treats exact 40- or 64-char hex as immutable IDs."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)

            # SHA-1 (40 hex chars) is recorded as revisionId directly.
            sha1 = "a" * 40
            proj.SetRevision(sha1)
            self.assertEqual(proj.revisionId, sha1)

            # SHA-256 (64 hex chars) is recorded as revisionId directly.
            sha256 = "b" * 64
            proj.SetRevision(sha256)
            self.assertEqual(proj.revisionId, sha256)

            # Intermediate hex strings (41-63 chars) must not be treated
            # as commit IDs.
            for length in (41, 48, 63):
                proj.SetRevision("c" * length)
                self.assertIsNone(proj.revisionId)

    def test_remote_fetch_intermediate_hex_not_fetched_as_commit_id(
        self,
    ) -> None:
        """41-char hex revisions are not fetched as raw commit IDs on shallow
        fetch."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            proj.config.GetRemote("origin").ResetFetch()
            hex41 = "a" * 41
            proj.SetRevision(hex41)

            with mock.patch.object(git_command, "GitCommand") as mock_git:
                mock_cmd = mock.MagicMock()
                mock_cmd.Wait.return_value = 0
                mock_git.return_value = mock_cmd

                proj._RemoteFetch(depth=1, current_branch_only=True)

                fetch_args = mock_git.call_args[0][1]
                # When depth is set, commit IDs are passed directly to
                # git fetch.
                # Since 41 hex chars is not an ID, it must not appear as a
                # standalone argument.
                self.assertNotIn(hex41, fetch_args)
                # Instead, it is treated as a branch ref and formatted
                # as a refspec.
                self.assertIn(
                    f"+refs/heads/{hex41}:refs/remotes/origin/{hex41}",
                    fetch_args,
                )


class CopyLinkTestCase(unittest.TestCase):
    """TestCase for stub repo client checkouts.

    It'll have a layout like this:
      tempdir/          # self.tempdir
        checkout/       # self.topdir
          git-project/  # self.worktree

    Attributes:
      tempdir: A dedicated temporary directory.
      worktree: The top of the repo client checkout.
      topdir: The top of a project checkout.
    """

    def setUp(self):
        self.tempdirobj = tempfile.TemporaryDirectory(prefix="repo_tests")
        self.tempdir = self.tempdirobj.name
        self.topdir = os.path.join(self.tempdir, "checkout")
        self.worktree = os.path.join(self.topdir, "git-project")
        os.makedirs(self.topdir)
        os.makedirs(self.worktree)

    def tearDown(self):
        self.tempdirobj.cleanup()

    @staticmethod
    def touch(path):
        with open(path, "w"):
            pass

    def assertExists(self, path, msg=None):
        """Make sure |path| exists."""
        if os.path.exists(path):
            return

        if msg is None:
            msg = ["path is missing: %s" % path]
            while path != "/":
                path = os.path.dirname(path)
                if not path:
                    # If we're given something like "foo", abort once we get to
                    # "".
                    break
                result = os.path.exists(path)
                msg.append(f"\tos.path.exists({path}): {result}")
                if result:
                    msg.append("\tcontents: %r" % os.listdir(path))
                    break
            msg = "\n".join(msg)

        raise self.failureException(msg)


class CopyFile(CopyLinkTestCase):
    """Check _CopyFile handling."""

    def CopyFile(self, src, dest):
        return project._CopyFile(self.worktree, src, self.topdir, dest)

    def test_basic(self):
        """Basic test of copying a file from a project to the toplevel."""
        src = os.path.join(self.worktree, "foo.txt")
        self.touch(src)
        cf = self.CopyFile("foo.txt", "foo")
        cf._Copy()
        self.assertExists(os.path.join(self.topdir, "foo"))

    def test_src_subdir(self):
        """Copy a file from a subdir of a project."""
        src = os.path.join(self.worktree, "bar", "foo.txt")
        os.makedirs(os.path.dirname(src))
        self.touch(src)
        cf = self.CopyFile("bar/foo.txt", "new.txt")
        cf._Copy()
        self.assertExists(os.path.join(self.topdir, "new.txt"))

    def test_dest_subdir(self):
        """Copy a file to a subdir of a checkout."""
        src = os.path.join(self.worktree, "foo.txt")
        self.touch(src)
        cf = self.CopyFile("foo.txt", "sub/dir/new.txt")
        self.assertFalse(os.path.exists(os.path.join(self.topdir, "sub")))
        cf._Copy()
        self.assertExists(os.path.join(self.topdir, "sub", "dir", "new.txt"))

    def test_update(self):
        """Make sure changed files get copied again."""
        src = os.path.join(self.worktree, "foo.txt")
        dest = os.path.join(self.topdir, "bar")
        with open(src, "w") as f:
            f.write("1st")
        cf = self.CopyFile("foo.txt", "bar")
        cf._Copy()
        self.assertExists(dest)
        with open(dest) as f:
            self.assertEqual(f.read(), "1st")

        with open(src, "w") as f:
            f.write("2nd!")
        cf._Copy()
        with open(dest) as f:
            self.assertEqual(f.read(), "2nd!")

    def test_src_block_symlink(self):
        """Do not allow reading from a symlinked path."""
        src = os.path.join(self.worktree, "foo.txt")
        sym = os.path.join(self.worktree, "sym")
        self.touch(src)
        platform_utils.symlink("foo.txt", sym)
        self.assertExists(sym)
        cf = self.CopyFile("sym", "foo")
        self.assertRaises(error.ManifestInvalidPathError, cf._Copy)

    def test_src_block_symlink_traversal(self):
        """Do not allow reading through a symlink dir."""
        realfile = os.path.join(self.tempdir, "file.txt")
        self.touch(realfile)
        src = os.path.join(self.worktree, "bar", "file.txt")
        platform_utils.symlink(self.tempdir, os.path.join(self.worktree, "bar"))
        self.assertExists(src)
        cf = self.CopyFile("bar/file.txt", "foo")
        self.assertRaises(error.ManifestInvalidPathError, cf._Copy)

    def test_src_block_copy_from_dir(self):
        """Do not allow copying from a directory."""
        src = os.path.join(self.worktree, "dir")
        os.makedirs(src)
        cf = self.CopyFile("dir", "foo")
        self.assertRaises(error.ManifestInvalidPathError, cf._Copy)

    def test_dest_block_symlink(self):
        """Do not allow writing to a symlink."""
        src = os.path.join(self.worktree, "foo.txt")
        self.touch(src)
        platform_utils.symlink("dest", os.path.join(self.topdir, "sym"))
        cf = self.CopyFile("foo.txt", "sym")
        self.assertRaises(error.ManifestInvalidPathError, cf._Copy)

    def test_dest_block_symlink_traversal(self):
        """Do not allow writing through a symlink dir."""
        src = os.path.join(self.worktree, "foo.txt")
        self.touch(src)
        platform_utils.symlink(
            tempfile.gettempdir(), os.path.join(self.topdir, "sym")
        )
        cf = self.CopyFile("foo.txt", "sym/foo.txt")
        self.assertRaises(error.ManifestInvalidPathError, cf._Copy)

    def test_src_block_copy_to_dir(self):
        """Do not allow copying to a directory."""
        src = os.path.join(self.worktree, "foo.txt")
        self.touch(src)
        os.makedirs(os.path.join(self.topdir, "dir"))
        cf = self.CopyFile("foo.txt", "dir")
        self.assertRaises(error.ManifestInvalidPathError, cf._Copy)


class LinkFile(CopyLinkTestCase):
    """Check _LinkFile handling."""

    def LinkFile(self, src, dest):
        return project._LinkFile(self.worktree, src, self.topdir, dest)

    def test_basic(self):
        """Basic test of linking a file from a project into the toplevel."""
        src = os.path.join(self.worktree, "foo.txt")
        self.touch(src)
        lf = self.LinkFile("foo.txt", "foo")
        lf._Link()
        dest = os.path.join(self.topdir, "foo")
        self.assertExists(dest)
        self.assertTrue(os.path.islink(dest))
        self.assertEqual(
            os.path.join("git-project", "foo.txt"), os.readlink(dest)
        )

    def test_src_subdir(self):
        """Link to a file in a subdir of a project."""
        src = os.path.join(self.worktree, "bar", "foo.txt")
        os.makedirs(os.path.dirname(src))
        self.touch(src)
        lf = self.LinkFile("bar/foo.txt", "foo")
        lf._Link()
        self.assertExists(os.path.join(self.topdir, "foo"))

    def test_src_self(self):
        """Link to the project itself."""
        dest = os.path.join(self.topdir, "foo", "bar")
        lf = self.LinkFile(".", "foo/bar")
        lf._Link()
        self.assertExists(dest)
        self.assertEqual(os.path.join("..", "git-project"), os.readlink(dest))

    def test_dest_subdir(self):
        """Link a file to a subdir of a checkout."""
        src = os.path.join(self.worktree, "foo.txt")
        self.touch(src)
        lf = self.LinkFile("foo.txt", "sub/dir/foo/bar")
        self.assertFalse(os.path.exists(os.path.join(self.topdir, "sub")))
        lf._Link()
        self.assertExists(os.path.join(self.topdir, "sub", "dir", "foo", "bar"))

    def test_src_block_relative(self):
        """Do not allow relative symlinks."""
        BAD_SOURCES = (
            "./",
            "..",
            "../",
            "foo/.",
            "foo/./bar",
            "foo/..",
            "foo/../foo",
        )
        for src in BAD_SOURCES:
            lf = self.LinkFile(src, "foo")
            self.assertRaises(error.ManifestInvalidPathError, lf._Link)

    def test_update(self):
        """Make sure changed targets get updated."""
        dest = os.path.join(self.topdir, "sym")

        src = os.path.join(self.worktree, "foo.txt")
        self.touch(src)
        lf = self.LinkFile("foo.txt", "sym")
        lf._Link()
        self.assertEqual(
            os.path.join("git-project", "foo.txt"), os.readlink(dest)
        )

        # Point the symlink somewhere else.
        os.unlink(dest)
        platform_utils.symlink(self.tempdir, dest)
        lf._Link()
        self.assertEqual(
            os.path.join("git-project", "foo.txt"), os.readlink(dest)
        )

    def test_replace_empty_dir_with_symlink(self):
        """A linkfile should replace an empty real directory at the dest path.

        This is the common case: the old linkfiles inside the directory were
        already cleaned up by UpdateCopyLinkfileList, leaving an empty parent
        directory behind.
        """
        src_dir = os.path.join(self.worktree, "dot-llms")
        os.makedirs(src_dir)

        dest = os.path.join(self.topdir, "mydir")
        os.makedirs(dest)

        lf = self.LinkFile("dot-llms", "mydir")
        lf._Link()
        self.assertTrue(os.path.islink(dest))
        self.assertEqual(
            os.path.join("git-project", "dot-llms"), os.readlink(dest)
        )

    def test_nonempty_dir_not_clobbered(self):
        """A linkfile must not delete a non-empty directory.

        If the user created files in a directory that a new linkfile wants
        to replace, __linkIt should fail safely rather than deleting content.
        """
        src_dir = os.path.join(self.worktree, "dot-llms")
        os.makedirs(src_dir)

        dest = os.path.join(self.topdir, "mydir")
        os.makedirs(dest)
        user_file = os.path.join(dest, "user-notes.txt")
        self.touch(user_file)

        lf = self.LinkFile("dot-llms", "mydir")
        lf._Link()
        # The directory should NOT be replaced — user content is preserved.
        self.assertFalse(os.path.islink(dest))
        self.assertTrue(os.path.isdir(dest))
        self.assertTrue(os.path.exists(user_file))


class MigrateWorkTreeTests(unittest.TestCase):
    """Check _MigrateOldWorkTreeGitDir handling."""

    _SYMLINKS = {
        # go/keep-sorted start
        "config",
        "description",
        "hooks",
        "info",
        "logs",
        "objects",
        "packed-refs",
        "refs",
        "reftable",
        "rr-cache",
        "shallow",
        "svn",
        # go/keep-sorted end
    }
    _FILES = {
        "COMMIT_EDITMSG",
        "FETCH_HEAD",
        "HEAD",
        "index",
        "ORIG_HEAD",
        "unknown-file-should-be-migrated",
    }
    _CLEAN_FILES = {
        "a-vim-temp-file~",
        "#an-emacs-temp-file#",
    }

    @classmethod
    @contextlib.contextmanager
    def _simple_layout(cls):
        """Create a simple repo client checkout to test against."""
        with tempfile.TemporaryDirectory() as tempdir:
            tempdir = Path(tempdir)

            gitdir = tempdir / ".repo/projects/src/test.git"
            gitdir.mkdir(parents=True)
            cmd = ["git", "init", "--bare", str(gitdir)]
            subprocess.check_call(cmd)

            dotgit = tempdir / "src/test/.git"
            dotgit.mkdir(parents=True)
            for name in cls._SYMLINKS:
                (dotgit / name).symlink_to(
                    f"../../../.repo/projects/src/test.git/{name}"
                )
            for name in cls._FILES | cls._CLEAN_FILES:
                (dotgit / name).write_text(name)

            yield tempdir

    def test_standard(self):
        """Migrate a standard checkout that we expect."""
        with self._simple_layout() as tempdir:
            dotgit = tempdir / "src/test/.git"
            project.Project._MigrateOldWorkTreeGitDir(str(dotgit))

            # Make sure the dir was transformed into a symlink.
            self.assertTrue(dotgit.is_symlink())
            self.assertEqual(
                os.readlink(dotgit),
                os.path.normpath("../../.repo/projects/src/test.git"),
            )

            # Make sure files were moved over.
            gitdir = tempdir / ".repo/projects/src/test.git"
            for name in self._FILES:
                self.assertEqual(name, (gitdir / name).read_text())
            # Make sure files were removed.
            for name in self._CLEAN_FILES:
                self.assertFalse((gitdir / name).exists())

    def test_unknown(self):
        """A checkout with unknown files should abort."""
        with self._simple_layout() as tempdir:
            dotgit = tempdir / "src/test/.git"
            (tempdir / ".repo/projects/src/test.git/random-file").write_text(
                "one"
            )
            (dotgit / "random-file").write_text("two")
            with self.assertRaises(error.GitError):
                project.Project._MigrateOldWorkTreeGitDir(str(dotgit))

            # Make sure no content was actually changed.
            self.assertTrue(dotgit.is_dir())
            for name in self._FILES:
                self.assertTrue((dotgit / name).is_file())
            for name in self._CLEAN_FILES:
                self.assertTrue((dotgit / name).is_file())
            for name in self._SYMLINKS:
                self.assertTrue((dotgit / name).is_symlink())

    def test_reftable_anchor_with_refs_dir(self):
        """Migrate when reftable/ and refs/ are directories."""
        with self._simple_layout() as tempdir:
            dotgit = tempdir / "src/test/.git"
            (dotgit / "refs").unlink()
            (dotgit / "refs").mkdir()
            (dotgit / "refs" / "heads").write_text("dummy")

            (dotgit / "reftable").unlink()
            (dotgit / "reftable").mkdir()
            (dotgit / "reftable" / "tables.list").write_text("dummy")
            project.Project._MigrateOldWorkTreeGitDir(str(dotgit))

            self.assertTrue(dotgit.is_symlink())
            self.assertEqual(
                os.readlink(dotgit),
                os.path.normpath("../../.repo/projects/src/test.git"),
            )


class ManifestPropertiesFetchedCorrectly(unittest.TestCase):
    """Ensure properties are fetched properly."""

    def setUpManifest(self, tempdir):
        repodir = os.path.join(tempdir, ".repo")
        manifest_dir = os.path.join(repodir, "manifests")
        manifest_file = os.path.join(repodir, manifest_xml.MANIFEST_FILE_NAME)
        os.mkdir(repodir)
        os.mkdir(manifest_dir)
        manifest = manifest_xml.XmlManifest(repodir, manifest_file)

        return project.ManifestProject(
            manifest, "test/manifest", os.path.join(tempdir, ".git"), tempdir
        )

    def test_manifest_config_properties(self):
        """Test we are fetching the manifest config properties correctly."""

        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = self.setUpManifest(tempdir)

            # Set property using the expected Set method, then ensure
            # the porperty functions are using the correct Get methods.
            fakeproj.config.SetString(
                "manifest.standalone", "https://chicken/manifest.git"
            )
            self.assertEqual(
                fakeproj.standalone_manifest_url, "https://chicken/manifest.git"
            )

            fakeproj.config.SetString(
                "manifest.groups", "test-group, admin-group"
            )
            self.assertEqual(
                fakeproj.manifest_groups, "test-group, admin-group"
            )

            fakeproj.config.SetString("repo.reference", "mirror/ref")
            self.assertEqual(fakeproj.reference, "mirror/ref")

            fakeproj.config.SetBoolean("repo.dissociate", False)
            self.assertFalse(fakeproj.dissociate)

            fakeproj.config.SetBoolean("repo.archive", False)
            self.assertFalse(fakeproj.archive)

            fakeproj.config.SetBoolean("repo.mirror", False)
            self.assertFalse(fakeproj.mirror)

            fakeproj.config.SetBoolean("repo.worktree", False)
            self.assertFalse(fakeproj.use_worktree)

            fakeproj.config.SetBoolean("repo.uselocalgitdirs", False)
            self.assertFalse(fakeproj.use_local_gitdirs)

            fakeproj.config.SetBoolean("repo.clonebundle", False)
            self.assertFalse(fakeproj.clone_bundle)

            fakeproj.config.SetBoolean("repo.submodules", False)
            self.assertFalse(fakeproj.submodules)

            fakeproj.config.SetBoolean("repo.git-lfs", False)
            self.assertFalse(fakeproj.git_lfs)

            fakeproj.config.SetBoolean("repo.superproject", False)
            self.assertFalse(fakeproj.use_superproject)

            fakeproj.config.SetBoolean("repo.smartsync", False)
            self.assertFalse(fakeproj.smart_sync)

            self.assertIsNone(fakeproj.smart_sync_default)
            fakeproj.config.SetString("repo.smartsyncdefault", "Explicit")
            self.assertEqual(fakeproj.smart_sync_default, "explicit")
            fakeproj.config.SetString("repo.smartsyncdefault", None)
            self.assertIsNone(fakeproj.smart_sync_default)

            fakeproj.config.SetBoolean("repo.partialclone", False)
            self.assertFalse(fakeproj.partial_clone)

            fakeproj.config.SetString("repo.depth", "48")
            self.assertEqual(fakeproj.depth, 48)

            fakeproj.config.SetString("repo.depth", "invalid_depth")
            self.assertEqual(fakeproj.depth, None)

            self.assertIsNone(fakeproj.manifest_depth)
            fakeproj._ConfigureManifestDepth(2)
            self.assertEqual(fakeproj.manifest_depth, 2)
            self.assertEqual(fakeproj._GetCloneDepth(), 2)

            # None leaves the persisted setting untouched.
            fakeproj._ConfigureManifestDepth(None)
            self.assertEqual(fakeproj.manifest_depth, 2)

            # 0 explicitly configures a full manifest clone even if repo.depth
            # is set.
            fakeproj._ConfigureDepth(5)
            fakeproj._ConfigureManifestDepth(0)
            self.assertEqual(fakeproj.manifest_depth, 0)
            self.assertIsNone(fakeproj._GetCloneDepth())

            # Negative values clear repo.manifestdepth so repo.depth applies.
            fakeproj._ConfigureManifestDepth(-1)
            self.assertIsNone(fakeproj.manifest_depth)
            self.assertEqual(fakeproj._GetCloneDepth(), 5)
            fakeproj._ConfigureDepth(-1)
            self.assertIsNone(fakeproj._GetCloneDepth())

            fakeproj.config.SetString("repo.clonefilter", "blob:limit=10M")
            self.assertEqual(fakeproj.clone_filter, "blob:limit=10M")

            fakeproj.config.SetString(
                "repo.partialcloneexclude", "third_party/big_repo"
            )
            self.assertEqual(
                fakeproj.partial_clone_exclude, "third_party/big_repo"
            )

            fakeproj.config.SetString("manifest.platform", "auto")
            self.assertEqual(fakeproj.manifest_platform, "auto")

    def test_platform_arch_groups(self) -> None:
        """Test the arch groups selected by each --platform value."""
        linux = ["platform-linux-x86_64", "platform-linux-arm64"]
        every = [
            f"platform-{os_name}-{arch}"
            for os_name in ("linux", "darwin", "windows")
            for arch in ("x86_64", "arm64")
        ]
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = self.setUpManifest(tempdir)

            for selected, expected in (
                (None, ["platform-linux-arm64"]),
                ("auto", ["platform-linux-arm64"]),
                ("none", []),
                ("all", every),
                ("linux", linux),
                ("darwin-arm64", ["platform-darwin-arm64"]),
            ):
                fakeproj.config.SetString("manifest.platform", selected)
                with self.subTest(platform=selected), mock.patch(
                    "platform.system", return_value="Linux"
                ), mock.patch("platform.machine", return_value="aarch64"):
                    self.assertEqual(fakeproj.platform_arch_groups, expected)

            fakeproj.config.SetString("manifest.platform", "auto")
            with mock.patch("platform.machine", return_value=""):
                self.assertEqual(fakeproj.platform_arch_groups, [])

            # Mirrors only get platforms that are explicitly requested.
            fakeproj.config.SetBoolean("repo.mirror", True)
            self.assertEqual(fakeproj.platform_arch_groups, [])
            fakeproj.config.SetString("manifest.platform", "linux")
            self.assertEqual(fakeproj.platform_arch_groups, linux)

    def test_smart_sync_branch_config(self) -> None:
        """Test branch-scoped smart sync branch getters and setters."""
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = self.setUpManifest(tempdir)

            for branch, target in (
                ("main", "git_main-dev-warmup-abfs"),
                ("Main", "git_Main-warmup"),
                ("release/16", "git_r16-warmup"),
                ("16-release", "git_16-warmup"),
            ):
                fakeproj.SetSmartSyncBranch(branch, target)

            self.assertEqual(
                fakeproj.GetSmartSyncBranch("main"),
                "git_main-dev-warmup-abfs",
            )
            self.assertEqual(
                fakeproj.GetSmartSyncBranch("Main"), "git_Main-warmup"
            )
            self.assertEqual(
                fakeproj.GetSmartSyncBranch("release/16"), "git_r16-warmup"
            )
            self.assertEqual(
                fakeproj.GetSmartSyncBranch("16-release"), "git_16-warmup"
            )
            self.assertIsNone(fakeproj.GetSmartSyncBranch("other"))
            self.assertEqual(
                fakeproj.config.GetString("repo.release/16.smartsyncbranch"),
                "git_r16-warmup",
            )

            # Default lookup resolves the tracked manifest branch.
            fakeproj.work_git.checkout("-q", "-b", "default")
            b = fakeproj.GetBranch("default")
            b.merge = "refs/heads/release/16"
            b.Save()
            self.assertEqual(
                fakeproj.GetMergeBranch(heads_only=True), "release/16"
            )
            self.assertEqual(fakeproj.GetSmartSyncBranch(), "git_r16-warmup")

            # Empty string or None clears only that branch's setting.
            fakeproj.SetSmartSyncBranch("release/16", "")
            self.assertIsNone(fakeproj.GetSmartSyncBranch("release/16"))
            self.assertIsNone(fakeproj.GetSmartSyncBranch())
            self.assertEqual(
                fakeproj.GetSmartSyncBranch("main"),
                "git_main-dev-warmup-abfs",
            )
            fakeproj.SetSmartSyncBranch("main", None)
            self.assertIsNone(fakeproj.GetSmartSyncBranch("main"))

            # Non-branch refs (e.g. tags) are ignored by default lookup.
            b.merge = "refs/tags/v1.0"
            b.Save()
            self.assertIsNone(fakeproj.GetSmartSyncBranch())

    def test_check_immutable_revision_metaproject_skips_manifest_load(self):
        """MetaProjects must not parse manifest.xml during immutable check.

        During `repo init` the manifestProject's own Sync_NetworkHalf runs
        before manifest.xml has been linked into .repo/, so
        _CheckForImmutableRevision must not touch it.
        """

        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = self.setUpManifest(tempdir)
            manifest_path = os.path.join(
                tempdir, ".repo", manifest_xml.MANIFEST_FILE_NAME
            )
            self.assertFalse(os.path.exists(manifest_path))

            fakeproj.revisionExpr = "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
            fakeproj.upstream = "refs/heads/main"

            # Must return False without raising ManifestParseError, and
            # must leave the absent manifest.xml untouched.
            self.assertFalse(
                fakeproj._CheckForImmutableRevision(use_superproject=None)
            )
            self.assertFalse(os.path.exists(manifest_path))

    def test_get_upstream_fallback_metaproject_skips_manifest_load(
        self,
    ) -> None:
        """MetaProjects must not parse manifest.xml during upstream fallback."""
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = self.setUpManifest(tempdir)
            manifest_path = os.path.join(
                tempdir, ".repo", manifest_xml.MANIFEST_FILE_NAME
            )
            self.assertFalse(os.path.exists(manifest_path))

            self.assertIsNone(fakeproj._GetUpstreamFallback())
            self.assertFalse(os.path.exists(manifest_path))

    def test_sharing_project_has_shallow_metaproject_skips_manifest_load(
        self,
    ) -> None:
        """MetaProjects must not parse manifest.xml during sharing shallow
        check."""
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = self.setUpManifest(tempdir)
            manifest_path = os.path.join(
                tempdir, ".repo", manifest_xml.MANIFEST_FILE_NAME
            )
            self.assertFalse(os.path.exists(manifest_path))

            self.assertFalse(fakeproj._SharingProjectHasShallow())
            self.assertFalse(os.path.exists(manifest_path))

    def test_should_verify_upstream_metaproject_returns_false(
        self,
    ) -> None:
        """MetaProjects never verify upstream ancestry."""
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = self.setUpManifest(tempdir)
            fakeproj.revisionExpr = "4f8a3c0000000000000000000000000000000000"
            fakeproj.upstream = "refs/heads/main"
            self.assertFalse(
                fakeproj._ShouldVerifyUpstream(use_superproject=False)
            )

    def test_sync_use_local_gitdirs_worktree_conflict(self):
        """Test that --use-local-gitdirs conflicts with --worktree."""
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = self.setUpManifest(tempdir)

            class DummyManifest:
                is_submanifest = False

                def GetDefaultGroupsStr(self, with_platform=False):
                    return ""

            fakeproj.manifest = DummyManifest()

            result = fakeproj.Sync(use_local_gitdirs=True, worktree=True)
            self.assertFalse(result)

    def test_sync_use_local_gitdirs_archive_conflict(self):
        """Test that --use-local-gitdirs conflicts with --archive."""
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = self.setUpManifest(tempdir)

            class DummyManifest:
                is_submanifest = False

                def GetDefaultGroupsStr(self, with_platform=False):
                    return ""

            fakeproj.manifest = DummyManifest()

            result = fakeproj.Sync(use_local_gitdirs=True, archive=True)
            self.assertFalse(result)

    def test_sync_use_local_gitdirs_mirror_conflict(self):
        """Test that --use-local-gitdirs conflicts with --mirror."""
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = self.setUpManifest(tempdir)

            class DummyManifest:
                is_submanifest = False

                def GetDefaultGroupsStr(self, with_platform=False):
                    return ""

            fakeproj.manifest = DummyManifest()

            result = fakeproj.Sync(use_local_gitdirs=True, mirror=True)
            self.assertFalse(result)

    def test_delete_worktree_corrupted(self):
        """Test DeleteWorktree gracefully handles corrupted projects."""
        for use_git_worktrees in (False, True):
            with self.subTest(use_git_worktrees=use_git_worktrees):
                with utils_for_test.TempGitTree() as tempdir:
                    proj = _create_mock_project(tempdir)
                    os.makedirs(os.path.join(tempdir, "worktree"))
                    os.makedirs(os.path.join(tempdir, "gitdir"))
                    proj.worktree = os.path.join(tempdir, "worktree")
                    proj.gitdir = os.path.join(tempdir, "gitdir")
                    proj.use_git_worktrees = use_git_worktrees

                    with mock.patch.object(
                        proj,
                        "IsDirty",
                        side_effect=error.GitError("mock error"),
                    ):
                        with self.assertRaises(project.DeleteWorktreeError):
                            proj.DeleteWorktree(force=False)

                        self.assertTrue(proj.DeleteWorktree(force=True))
                        self.assertFalse(os.path.exists(proj.worktree))
                        self.assertFalse(os.path.exists(proj.gitdir))


_VAR_CMD: List[str] = ["var", "GIT_DEFAULT_BRANCH"]
_CONFIG_CMD: List[str] = ["config", "--get", "init.defaultBranch"]


@pytest.mark.parametrize(
    "supports_git_var, responses, expected_ref, expected_calls",
    (
        # git >= 2.35 answers `git var GIT_DEFAULT_BRANCH`.
        (
            True,
            {"var": (0, "jellybean\n")},
            "refs/heads/jellybean",
            [_VAR_CMD],
        ),
        # Older git: `git var` fails, so read init.defaultBranch instead.
        (
            False,
            {"config": (0, "custom\n")},
            "refs/heads/custom",
            [_CONFIG_CMD],
        ),
        # Nothing configured anywhere: git's historical built-in default.
        (
            False,
            {"config": (1, "")},
            "refs/heads/master",
            [_CONFIG_CMD],
        ),
    ),
    ids=("git_var", "old_git_reads_config", "unconfigured_defaults_to_master"),
)
def test_default_branch_fallback(
    supports_git_var: bool,
    responses: Dict[str, Tuple[int, str]],
    expected_ref: str,
    expected_calls: List[List[str]],
) -> None:
    """_DefaultBranchFallback resolves the default branch via git."""
    seen: List[List[str]] = []

    class FakeGitCommand:
        # Emulate git by returning the canned response for the subcommand.
        def __init__(
            self, project_: Optional[project.Project], cmdv: List[str], **kwargs
        ) -> None:
            self.returncode, self.stdout = responses[cmdv[0]]
            seen.append(cmdv)

        def Wait(self) -> int:
            return self.returncode

    # The result is memoized, so clear it before (to bypass any cached real
    # value) and after (so the mocked value doesn't leak to other tests).
    project._DefaultBranchFallback.cache_clear()
    try:
        with mock.patch.object(
            git_command, "git_require", return_value=supports_git_var
        ), mock.patch.object(git_command, "GitCommand", FakeGitCommand):
            assert project._DefaultBranchFallback() == expected_ref
        assert seen == expected_calls
    finally:
        project._DefaultBranchFallback.cache_clear()


def test_metaproject_has_changes_bounds_revision_walk() -> None:
    """MetaProject only asks whether one remote-only commit exists."""
    meta = mock.MagicMock()
    meta.remote = mock.sentinel.remote
    meta.revisionExpr = "refs/remotes/origin/main"
    meta.bare_ref.all = {"HEAD": "local"}
    meta.GetRevisionId.return_value = "remote"
    meta._GetHead.return_value = "local"
    meta._revlist.return_value = ["remote"]

    assert project.MetaProject.HasChanges.fget(meta)

    meta._revlist.assert_called_once_with("-1", "^HEAD", "remote")


@pytest.mark.parametrize(
    "project_cls,revision,expected",
    (
        (project.RepoProject, "refs/remotes/origin/current", False),
        (project.RepoProject, "refs/remotes/origin/newer", True),
        (project.RepoProject, "refs/remotes/origin/divergent", True),
        # A release rollback rewinds stable, and repo itself has to follow.
        (project.RepoProject, "refs/remotes/origin/older", True),
        # --repo-rev can pin repo to an annotated tag, which must be peeled.
        (project.RepoProject, "refs/tags/current-tag", False),
        # Other MetaProjects only update when the remote has new commits.
        (project.ManifestProject, "refs/remotes/origin/current", False),
        (project.ManifestProject, "refs/remotes/origin/newer", True),
        (project.ManifestProject, "refs/remotes/origin/divergent", True),
        (project.ManifestProject, "refs/remotes/origin/older", False),
    ),
    ids=lambda v: v.__name__ if isinstance(v, type) else None,
)
def test_metaproject_has_changes(
    project_cls: Type[project.MetaProject], revision: str, expected: bool
) -> None:
    """HasChanges compares the tracked revision with the checked out one."""
    with utils_for_test.TempGitTree() as tempdir:

        def git(*args: str) -> str:
            return subprocess.run(
                ["git", "-C", tempdir, *args],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        def commit(msg: str) -> str:
            git("commit", "-q", "--allow-empty", "-m", msg)
            return git("rev-parse", "HEAD")

        # older -> current -> newer, plus divergent branching off older.
        revs = {name: commit(name) for name in ("older", "current", "newer")}
        git("checkout", "-q", "--detach", revs["older"])
        revs["divergent"] = commit("divergent")
        git("checkout", "-q", "main")
        git("reset", "-q", "--hard", revs["current"])
        for name, rev in revs.items():
            git("update-ref", f"refs/remotes/origin/{name}", rev)
        git("tag", "-a", "-m", "current-tag", "current-tag", revs["current"])

        proj = _create_meta_project(tempdir, project_cls)
        proj.revisionExpr = revision

        assert proj.HasChanges is expected


@pytest.mark.parametrize(
    "project_cls,expected_sleep",
    (
        (project.ManifestProject, 4.0),
        # Repo waits longer for a briefly deleted stable branch to come back.
        (project.RepoProject, 10.0),
    ),
    ids=lambda v: v.__name__ if isinstance(v, type) else None,
)
def test_remote_fetch_retry_sleep(
    project_cls: Type[project.MetaProject], expected_sleep: float
) -> None:
    """A failed fetch waits RETRY_SLEEP_INITIAL_SEC before retrying."""
    with utils_for_test.TempGitTree() as tempdir:
        proj = _create_meta_project(tempdir, project_cls)
        proj.config.GetRemote("origin").ResetFetch()
        proj.revisionExpr = "refs/heads/stable"
        with mock.patch.object(git_command, "GitCommand") as mock_git:
            # What git does while stable is deleted.
            mock_git.return_value.Wait.return_value = 128
            mock_git.return_value.stdout = (
                "fatal: couldn't find remote ref refs/heads/stable\n"
            )
            with mock.patch.object(project.time, "sleep") as mock_sleep:
                assert not proj._RemoteFetch(output_redir=io.StringIO())

        assert mock_sleep.call_args_list == [mock.call(expected_sleep)]


# Whether git is asked to be quiet & for progress, given whether repo is to be
# quiet & verbose, and whether the output can redraw.
_FETCH_PROGRESS = (
    "quiet, verbose, can_redraw, expected",
    (
        (False, False, True, ["--quiet", "--progress"]),
        (False, True, True, ["--progress"]),
        (False, False, False, ["--quiet", "--no-progress"]),
        (False, True, False, ["--no-progress"]),
        (True, False, True, ["--quiet", "--no-progress"]),
    ),
)


@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize(*_FETCH_PROGRESS)
def test_remote_fetch_progress(
    quiet: bool,
    verbose: bool,
    can_redraw: bool,
    expected: List[str],
    captured: bool,
) -> None:
    """A fetch has git draw progress only straight to a stdout that redraws."""
    with utils_for_test.TempGitTree() as tempdir:
        proj = _create_mock_project(tempdir)
        proj.config.GetRemote("origin").ResetFetch()
        with mock.patch.object(
            git_command, "GitCommand"
        ) as mock_git, mock.patch.object(
            wrapper.Wrapper(), "can_redraw", return_value=can_redraw
        ) as mock_can_redraw:
            mock_git.return_value.Wait.return_value = 0
            mock_git.return_value.stdout = ""
            assert proj._RemoteFetch(
                quiet=quiet,
                verbose=verbose,
                output_redir=io.StringIO() if captured else None,
            )

    cmd = mock_git.call_args[0][1]
    flags = [x for x in cmd if x in ("--quiet", "--progress", "--no-progress")]
    if captured:
        # What is printed later cannot redraw anything.
        expected = [x.replace("--progress", "--no-progress") for x in expected]
    assert flags == expected
    if quiet or captured:
        mock_can_redraw.assert_not_called()
    else:
        # git's output is merged into stdout.
        mock_can_redraw.assert_called_once_with(sys.stdout)


@pytest.mark.parametrize(*_FETCH_PROGRESS)
def test_apply_clone_bundle_progress(
    quiet: bool, verbose: bool, can_redraw: bool, expected: List[str]
) -> None:
    """A fetch from a bundle has git draw progress only if stderr can redraw."""
    with utils_for_test.TempGitTree() as tempdir:
        proj = _create_mock_project(tempdir)
        proj.GetRemote = mock.Mock()
        proj.GetRemote.return_value.url = "http://localhost/project"
        proj.GetRemote.return_value.fetch = []
        proj._FetchBundle = mock.Mock(return_value=True)
        with mock.patch.object(
            git_command, "GitCommand"
        ) as mock_git, mock.patch.object(
            wrapper.Wrapper(), "can_redraw", return_value=can_redraw
        ) as mock_can_redraw:
            mock_git.return_value.Wait.return_value = 0
            assert proj._ApplyCloneBundle(
                initial=True, quiet=quiet, verbose=verbose
            )

    cmd = mock_git.call_args[0][1]
    assert cmd[: 1 + len(expected)] == ["fetch"] + expected
    if quiet:
        mock_can_redraw.assert_not_called()
    else:
        mock_can_redraw.assert_called_once_with(sys.stderr)


@pytest.mark.parametrize(
    "quiet, verbose, can_redraw, expected",
    (
        (False, True, True, False),
        (False, True, False, True),
        # Without verbose, nobody gets to see the meter as curl draws it.
        (False, False, True, True),
        (True, True, True, True),
    ),
)
def test_fetch_bundle_progress(
    tmp_path: Path,
    quiet: bool,
    verbose: bool,
    can_redraw: bool,
    expected: bool,
) -> None:
    """curl draws its progress meter only if stderr shows it & can redraw."""
    with utils_for_test.TempGitTree() as tempdir:
        proj = _create_mock_project(tempdir)
        with mock.patch.object(
            subprocess, "Popen", side_effect=OSError("no curl")
        ) as mock_popen, mock.patch.object(
            wrapper.Wrapper(), "can_redraw", return_value=can_redraw
        ) as mock_can_redraw:
            assert not proj._FetchBundle(
                "http://localhost/clone.bundle",
                str(tmp_path / "tmp"),
                str(tmp_path / "dst"),
                quiet,
                verbose,
            )

    cmd = mock_popen.call_args[0][0]
    assert cmd[0] == "curl"
    assert ("--silent" in cmd) == ("--show-error" in cmd) == expected
    if quiet or not verbose:
        mock_can_redraw.assert_not_called()
    else:
        mock_can_redraw.assert_called_once_with(sys.stderr)


@pytest.mark.parametrize(
    "can_redraw, expected",
    (
        (True, ["read-tree", "--reset", "-u", "-v", "HEAD"]),
        (False, ["read-tree", "--reset", "-u", "HEAD"]),
    ),
)
def test_read_tree_progress(can_redraw: bool, expected: List[str]) -> None:
    """A new work tree has git draw progress only if stderr can redraw."""
    with mock.patch.object(
        wrapper.Wrapper(), "can_redraw", return_value=can_redraw
    ) as mock_can_redraw:
        assert project._ReadTreeCommand() == expected
    mock_can_redraw.assert_called_once_with(sys.stderr)


@pytest.mark.parametrize(
    "can_redraw, expected",
    (
        (True, "\x1b[2K\rfoo/: note\n"),
        (False, "foo/: note\n"),
    ),
)
def test_sync_buffer_clears_progress_line(
    capsys: pytest.CaptureFixture, can_redraw: bool, expected: str
) -> None:
    """Messages only erase a progress line where one can be drawn."""
    proj = mock.Mock()
    proj.RelPath.return_value = "foo"
    syncbuf = project.SyncBuffer(mock.Mock())
    syncbuf.info(proj, "%s", "note")
    with mock.patch.object(
        wrapper.Wrapper(), "can_redraw", return_value=can_redraw
    ) as mock_can_redraw:
        assert syncbuf.Finish()

    assert capsys.readouterr().err == expected
    mock_can_redraw.assert_called_once_with(sys.stderr)


@pytest.mark.parametrize(
    "state,expect_failure",
    [
        ("clean", False),
        # -q makes git exit 0 here rather than 1, so the repeat is never
        # reached. That is the point of it: an ordinary modified tree must
        # not be reported as a failure.
        ("modified", False),
        ("locked", True),
    ],
)
def test_refresh_index_stat_cache(state: str, expect_failure: bool) -> None:
    """Refreshing tolerates local changes but reports a real failure."""
    with utils_for_test.TempGitTree() as tempdir:
        proj = _create_mock_project(tempdir)
        readme = Path(tempdir) / "readme"
        readme.write_text("hello")
        proj.work_git.add("readme")
        proj.work_git.commit("-m", "initial commit")

        if state == "modified":
            readme.write_text("different contents")
        elif state == "locked":
            # git only needs the lock when the index has to be rewritten, so
            # age the cached stat data while leaving the contents alone.
            os.utime(readme, (1, 1))
            (Path(proj.gitdir) / "index.lock").write_text("")

        if not expect_failure:
            proj._RefreshIndexStatCache()
            return

        with pytest.raises(error.GitError) as excinfo:
            proj._RefreshIndexStatCache()
        # Omitting -q is what lets git name the file it could not create.
        assert "index.lock" in str(excinfo.value)


@pytest.mark.parametrize(
    "repeat_rc,expect_raise",
    [
        # Whatever blocked the quiet attempt cleared in between, leaving the
        # repeat to report nothing worse than uncommitted changes.
        (1, False),
        (128, True),
    ],
)
def test_refresh_index_stat_cache_repeat(
    repeat_rc: int, expect_raise: bool
) -> None:
    """The repeat re-raises unless it failed with an ordinary exit 1."""
    proj = mock.MagicMock()
    proj.work_git.update_index.side_effect = [
        git_command.GitCommandError("quiet attempt failed", git_rc=128),
        git_command.GitCommandError("repeat failed", git_rc=repeat_rc),
    ]

    if expect_raise:
        with pytest.raises(git_command.GitCommandError):
            project.Project._RefreshIndexStatCache(proj)
    else:
        project.Project._RefreshIndexStatCache(proj)

    # The quiet attempt ran, then the repeat that explains it.
    assert proj.work_git.update_index.call_count == 2


def _create_mock_project(
    tempdir,
    use_local_gitdirs=False,
    fetch_cmd=None,
    reproject_cmd: Optional[str] = None,
    depth=None,
    gitdir=None,
    objdir=None,
    revisionExpr="main",
    sync_strategy=None,
):
    manifest = mock.MagicMock()
    manifest.manifestProject.use_local_gitdirs = use_local_gitdirs
    manifest.manifestProject.fetch_cmd = fetch_cmd
    manifest.manifestProject.reproject_cmd = reproject_cmd
    manifest.manifestProject.depth = depth
    manifest.manifestProject.dissociate = False
    manifest.manifestProject.clone_filter = None
    manifest.manifestProject.config.GetBoolean.return_value = False
    manifest.is_multimanifest = False
    manifest.IsMirror = False
    manifest.topdir = tempdir

    remote = mock.MagicMock()
    remote.name = "origin"
    remote.url = "http://example.com/repo"

    if gitdir is None:
        gitdir = os.path.join(tempdir, ".git")
    if objdir is None:
        objdir = os.path.join(tempdir, ".git")

    proj = project.Project(
        manifest=manifest,
        name="test-project",
        remote=remote,
        gitdir=gitdir,
        objdir=objdir,
        worktree=tempdir,
        relpath="test-project",
        revisionExpr=revisionExpr,
        revisionId=None,
        sync_strategy=sync_strategy,
    )

    proj.bare_git = mock.MagicMock()
    proj._LsRemote = mock.MagicMock(return_value="1234abcd\trefs/heads/main\n")
    manifest.GetProjectsWithName.return_value = [proj]

    return proj


class GetSubmoduleRevisions(unittest.TestCase):
    """Tests for Project.GetSubmoduleRevisions."""

    def test_gitlinks_are_keyed_by_their_path(self) -> None:
        with utils_for_test.TempGitTree() as tempdir:
            parent = _create_mock_project(tempdir)
            parent.GetRevisionId = mock.MagicMock(return_value="cafe1234")
            parent._GetSubmodules = mock.MagicMock(
                return_value=[("1234abcd", "sub", "http://example.com/sub", "")]
            )

            self.assertEqual(
                parent.GetSubmoduleRevisions(), {"sub": "1234abcd"}
            )

    def test_none_when_the_revision_is_not_fetched(self) -> None:
        with utils_for_test.TempGitTree() as tempdir:
            parent = _create_mock_project(tempdir)
            parent.GetRevisionId = mock.MagicMock(return_value="cafe1234")
            parent.bare_git.rev_list = mock.MagicMock(
                side_effect=error.GitError("missing object")
            )
            parent._GetSubmodules = mock.MagicMock()

            self.assertIsNone(parent.GetSubmoduleRevisions())
            parent._GetSubmodules.assert_not_called()

    def test_none_without_a_revision(self) -> None:
        with utils_for_test.TempGitTree() as tempdir:
            parent = _create_mock_project(tempdir)
            parent.GetRevisionId = mock.MagicMock(
                side_effect=error.ManifestInvalidRevisionError("no revision")
            )
            parent._GetSubmodules = mock.MagicMock()

            self.assertIsNone(parent.GetSubmoduleRevisions())
            parent._GetSubmodules.assert_not_called()


class StatelessSyncTests(unittest.TestCase):
    """Tests for stateless sync strategy."""

    def _get_project(self, tempdir):
        proj = _create_mock_project(
            tempdir, revisionExpr="1234abcd", sync_strategy="stateless"
        )
        proj._CheckForImmutableRevision = mock.MagicMock(return_value=False)
        proj.bare_git.rev_parse.return_value = "5678abcd"
        proj.bare_git.rev_list.return_value = ["0"]
        proj.IsDirty = mock.MagicMock(return_value=False)
        proj.GetBranches = mock.MagicMock(return_value=[])
        proj.DeleteWorktree = mock.MagicMock()
        proj._InitGitDir = mock.MagicMock()
        proj._RemoteFetch = mock.MagicMock(return_value=True)
        proj._InitRemote = mock.MagicMock()
        proj._InitMRef = mock.MagicMock()
        return proj

    def test_sync_network_half_stateless_prune_needed(self):
        """Test stateless sync queues prune when needed."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            res = proj.Sync_NetworkHalf()

            self.assertTrue(res.success)
            proj.DeleteWorktree.assert_not_called()
            self.assertTrue(proj.stateless_prune_needed)
            proj._RemoteFetch.assert_called_once()

    def test_sync_local_half_stateless_prune(self):
        """Test stateless GC pruning is queued in Sync_LocalHalf."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.stateless_prune_needed = True

            proj._Checkout = mock.MagicMock()
            proj._InitWorkTree = mock.MagicMock()
            proj.IsRebaseInProgress = mock.MagicMock(return_value=False)
            proj.IsCherryPickInProgress = mock.MagicMock(return_value=False)
            proj.bare_ref = mock.MagicMock()
            proj.bare_ref.all = {}
            proj.bare_ref.head = "5678abcd"
            proj.GetRevisionId = mock.MagicMock(return_value="1234abcd")
            proj._CopyAndLinkFiles = mock.MagicMock()

            proj.work_git = mock.MagicMock()
            syncbuf = project.SyncBuffer(proj.config)

            with mock.patch.object(git_command, "GitCommand") as mock_git_cmd:
                mock_cmd_instance = mock.MagicMock()
                mock_cmd_instance.Wait.return_value = 0
                mock_git_cmd.return_value = mock_cmd_instance

                proj.Sync_LocalHalf(syncbuf)
                syncbuf.Finish()

            self.assertEqual(mock_git_cmd.call_count, 2)
            mock_git_cmd.assert_any_call(
                proj, ["reflog", "expire", "--expire=all", "--all"], bare=True
            )
            mock_git_cmd.assert_any_call(
                proj,
                ["gc", "--prune=now"],
                bare=True,
                capture_stdout=True,
                capture_stderr=True,
            )

    def test_sync_local_half_no_upstream_propagates_force_checkout(self):
        """Test Sync_LocalHalf forwards force_checkout when detaching."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)

            proj._InitWorkTree = mock.MagicMock()
            proj.CleanPublishedCache = mock.MagicMock()
            proj.GetRevisionId = mock.MagicMock(return_value="1234abcd")
            proj._Checkout = mock.MagicMock()
            proj._CopyAndLinkFiles = mock.MagicMock()

            proj.work_git = mock.MagicMock()
            proj.work_git.GetHead.return_value = "refs/heads/topic"

            proj.bare_ref = mock.MagicMock()
            proj.bare_ref.all = {"refs/heads/topic": "5678abcd"}

            branch = mock.MagicMock()
            branch.name = "topic"
            branch.LocalMerge = False
            proj.GetBranch = mock.MagicMock(return_value=branch)

            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf, force_checkout=True)

            proj._Checkout.assert_called_once_with(
                "1234abcd", force_checkout=True, quiet=True
            )
            proj._CopyAndLinkFiles.assert_called_once_with()

    def test_sync_local_half_skips_unused_detached_history_walk(self) -> None:
        """Non-verbose detached sync does not enumerate discarded commits."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj._InitWorkTree = mock.MagicMock()
            proj.CleanPublishedCache = mock.MagicMock()
            proj.GetRevisionId = mock.MagicMock(return_value="new")
            proj._Checkout = mock.MagicMock()
            proj._CopyAndLinkFiles = mock.MagicMock()
            proj.IsRebaseInProgress = mock.MagicMock(return_value=False)
            proj.IsCherryPickInProgress = mock.MagicMock(return_value=False)
            proj._revlist = mock.MagicMock()
            proj.bare_ref = mock.MagicMock()
            proj.bare_ref.all = {"HEAD": "old"}
            proj.bare_ref.head = "old"
            proj.work_git = mock.MagicMock()
            proj.work_git.GetHead.return_value = "old"

            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf, verbose=False)

            proj._revlist.assert_not_called()
            proj._Checkout.assert_called_once_with(
                "new", force_checkout=False, quiet=True
            )

    def test_sync_local_half_verbose_detached_uses_count(self) -> None:
        """Verbose detached sync queries commit count with --count."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj._InitWorkTree = mock.MagicMock()
            proj.CleanPublishedCache = mock.MagicMock()
            proj.GetRevisionId = mock.MagicMock(return_value="new")
            proj._Checkout = mock.MagicMock()
            proj._CopyAndLinkFiles = mock.MagicMock()
            proj.IsRebaseInProgress = mock.MagicMock(return_value=False)
            proj.IsCherryPickInProgress = mock.MagicMock(return_value=False)
            proj._revlist = mock.MagicMock(return_value=["3"])
            proj.bare_ref = mock.MagicMock()
            proj.bare_ref.all = {"HEAD": "old"}
            proj.bare_ref.head = "old"
            proj.work_git = mock.MagicMock()
            proj.work_git.GetHead.return_value = "old"

            syncbuf = mock.MagicMock()
            syncbuf.detach_head = False
            proj.Sync_LocalHalf(syncbuf, verbose=True)

            proj._revlist.assert_called_once_with("--count", "^new", "HEAD")
            syncbuf.info.assert_called_once_with(
                proj, "discarding %d commits", 3
            )

    def test_sync_local_half_uses_count_and_limit_for_published_branch(
        self,
    ) -> None:
        """Published sync uses --count for gain and -1 for probe."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj._InitWorkTree = mock.MagicMock()
            proj.CleanPublishedCache = mock.MagicMock()
            proj.GetRevisionId = mock.MagicMock(return_value="new")
            proj._CopyAndLinkFiles = mock.MagicMock()
            proj.IsRebaseInProgress = mock.MagicMock(return_value=False)
            proj.IsCherryPickInProgress = mock.MagicMock(return_value=False)
            proj._revlist = mock.MagicMock(side_effect=[["2"], ["pub-sha"]])
            proj.bare_ref = mock.MagicMock()
            proj.bare_ref.all = {"refs/heads/topic": "old"}
            proj.bare_ref.head = "refs/heads/topic"
            proj.work_git = mock.MagicMock()
            proj.work_git.GetHead.return_value = "refs/heads/topic"
            proj.work_git.merge_base.side_effect = error.GitError("diverged")
            branch = mock.MagicMock()
            branch.name = "topic"
            branch.LocalMerge = "refs/remotes/origin/main"
            proj.GetBranch = mock.MagicMock(return_value=branch)
            proj.WasPublished = mock.MagicMock(return_value="pub-sha")

            syncbuf = mock.MagicMock()
            syncbuf.detach_head = False
            proj.Sync_LocalHalf(syncbuf, force_rebase=False)

            self.assertEqual(
                proj._revlist.call_args_list,
                [
                    mock.call("--count", "^HEAD", "new"),
                    mock.call("-1", "^new", "pub-sha"),
                ],
            )
            syncbuf.fail.assert_called_once()

    def test_sync_network_half_stateless_skips_if_stash(self):
        """Test stateless sync skips if stash exists."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj._HasDirtyOrStash = mock.MagicMock(return_value=True)

            res = proj.Sync_NetworkHalf()

            self.assertTrue(res.success)
            self.assertFalse(getattr(proj, "stateless_prune_needed", False))

    def test_sync_network_half_stateless_skips_without_worktree(self) -> None:
        """Test stateless sync doesn't prune a project with no worktree."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.worktree = os.path.join(tempdir, "missing")
            proj._HasDirtyOrStash = mock.MagicMock(return_value=False)

            res = proj.Sync_NetworkHalf()

            self.assertTrue(res.success)
            self.assertFalse(proj.stateless_prune_needed)
            proj._LsRemote.assert_not_called()
            proj._HasDirtyOrStash.assert_not_called()

    def test_ls_remote_runs_without_worktree(self) -> None:
        """Test ls-remote only needs the gitdir's remote config."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            proj.work_git.commit("--allow-empty", "-m", "initial")
            proj.work_git.config("remote.origin.url", tempdir)
            head = proj.work_git.rev_parse("HEAD")
            proj.worktree = os.path.join(tempdir, "missing")
            # _create_mock_project() stubs this out.
            del proj._LsRemote

            self.assertEqual(f"{head}\tHEAD\n", proj._LsRemote("HEAD"))

    def test_sync_network_half_stateless_skips_if_local_commits(self):
        """Test stateless sync skips if there are local-only commits."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.bare_git.rev_list.return_value = ["1"]

            res = proj.Sync_NetworkHalf()

            self.assertTrue(res.success)
            self.assertFalse(getattr(proj, "stateless_prune_needed", False))


class SyncOptimizationTests(unittest.TestCase):
    """Tests for sync optimization logic involving shallow clones."""

    def _get_project(
        self,
        tempdir: str,
        depth: Optional[int] = None,
        revisionExpr: Optional[str] = None,
    ) -> project.Project:
        if revisionExpr is None:
            revisionExpr = "0123456789abcdef0123456789abcdef01234567"
        proj = _create_mock_project(
            tempdir,
            depth=depth,
            gitdir=os.path.join(tempdir, "gitdir"),
            objdir=os.path.join(tempdir, "objdir"),
            revisionExpr=revisionExpr,
        )
        proj._CheckForImmutableRevision = mock.MagicMock(return_value=True)
        proj.DeleteWorktree = mock.MagicMock()
        proj._InitGitDir = mock.MagicMock()
        proj._InitRemote = mock.MagicMock()
        proj._InitMRef = mock.MagicMock()
        return proj

    def _create_sharing_project(self, tempdir, proj, share_objdir=True):
        """Create another project with the same name but a different gitdir.

        Args:
            share_objdir: a boolean, if True - the new project shares the same
                objdir, if False - the new project has a different objdir.
        """
        if share_objdir:
            other_objdir = proj.objdir
        else:
            other_objdir = os.path.join(tempdir, "other_objdir")
        other = project.Project(
            manifest=proj.manifest,
            name=proj.name,
            remote=proj.remote,
            gitdir=os.path.join(tempdir, "other_gitdir"),
            objdir=other_objdir,
            worktree=os.path.join(tempdir, "other_worktree"),
            relpath="other-test-project",
            revisionExpr=proj.revisionExpr,
            revisionId=None,
        )
        proj.manifest.GetProjectsWithName.return_value.append(other)
        return other

    def test_sync_network_half_shallow_missing_fetches(self):
        """Test Sync_NetworkHalf fetches if shallow file is missing."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, depth=1)
            # Ensure gitdir does not exist to simulate new project
            if os.path.exists(proj.gitdir):
                shutil.rmtree(proj.gitdir)
            shallow_path = os.path.join(proj.gitdir, "shallow")
            if os.path.exists(shallow_path):
                os.unlink(shallow_path)

            proj._RemoteFetch = mock.MagicMock(return_value=True)

            res = proj.Sync_NetworkHalf(optimized_fetch=True)

            self.assertTrue(res.success)
            proj._RemoteFetch.assert_called_once()

    def test_sync_network_half_shallow_exists_skips(self):
        """Test Sync_NetworkHalf skips fetch if shallow file exists."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, depth=1)
            os.makedirs(proj.gitdir, exist_ok=True)
            os.makedirs(proj.objdir, exist_ok=True)
            with open(os.path.join(proj.gitdir, "shallow"), "w") as f:
                f.write("")

            proj._RemoteFetch = mock.MagicMock()

            res = proj.Sync_NetworkHalf(optimized_fetch=True)

            self.assertTrue(res.success)
            proj._RemoteFetch.assert_not_called()

    def test_sync_network_half_sharing_project_shallow_missing_fetches(
        self,
    ):
        """Test Sync_NetworkHalf fetches when sharing project has shallow
        file but this project does not."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, depth=1)
            os.makedirs(proj.gitdir, exist_ok=True)
            os.makedirs(proj.objdir, exist_ok=True)

            other = self._create_sharing_project(tempdir, proj)
            os.makedirs(other.gitdir, exist_ok=True)
            with open(os.path.join(other.gitdir, "shallow"), "w") as f:
                f.write("")

            proj._RemoteFetch = mock.MagicMock(return_value=True)

            res = proj.Sync_NetworkHalf(optimized_fetch=True)

            self.assertTrue(res.success)
            proj._RemoteFetch.assert_called_once()

    def test_sync_network_half_different_objdir_shallow_exists_skips(self):
        """Test Sync_NetworkHalf skips when same-name project has shallow file
        but different objdir (like in a multi-manifest setup)."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, depth=1)
            os.makedirs(proj.gitdir, exist_ok=True)
            os.makedirs(proj.objdir, exist_ok=True)

            other = self._create_sharing_project(
                tempdir, proj, share_objdir=False
            )
            os.makedirs(other.gitdir, exist_ok=True)
            with open(os.path.join(other.gitdir, "shallow"), "w") as f:
                f.write("")

            proj._RemoteFetch = mock.MagicMock()

            res = proj.Sync_NetworkHalf(optimized_fetch=True)

            self.assertTrue(res.success)
            proj._RemoteFetch.assert_not_called()

    def test_sync_network_half_sharing_project_both_shallow_skips(self):
        """Test Sync_NetworkHalf skips when both this project and the sharing
        project have shallow files."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, depth=1)
            os.makedirs(proj.gitdir, exist_ok=True)
            os.makedirs(proj.objdir, exist_ok=True)
            with open(os.path.join(proj.gitdir, "shallow"), "w") as f:
                f.write("")

            other = self._create_sharing_project(tempdir, proj)
            os.makedirs(other.gitdir, exist_ok=True)
            with open(os.path.join(other.gitdir, "shallow"), "w") as f:
                f.write("")

            proj._RemoteFetch = mock.MagicMock()

            res = proj.Sync_NetworkHalf(optimized_fetch=True)

            self.assertTrue(res.success)
            proj._RemoteFetch.assert_not_called()

    def test_remote_fetch_shallow_missing_fetches(self):
        """Test _RemoteFetch fetches if shallow file is missing."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, depth=1)
            shallow_path = os.path.join(proj.gitdir, "shallow")
            if os.path.exists(shallow_path):
                os.unlink(shallow_path)

            with mock.patch.object(git_command, "GitCommand") as mock_git_cmd:
                mock_cmd_instance = mock.MagicMock()
                mock_cmd_instance.Wait.return_value = 0
                mock_git_cmd.return_value = mock_cmd_instance

                res = proj._RemoteFetch(
                    current_branch_only=True,
                    depth=1,
                    use_superproject=False,
                )

                self.assertTrue(res)
                mock_git_cmd.assert_called()

    def test_remote_fetch_shallow_exists_skips(self):
        """Test _RemoteFetch skips fetch if shallow file exists."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, depth=1)
            os.makedirs(proj.gitdir, exist_ok=True)
            os.makedirs(proj.objdir, exist_ok=True)
            with open(os.path.join(proj.gitdir, "shallow"), "w") as f:
                f.write("")

            with mock.patch.object(git_command, "GitCommand") as mock_git_cmd:
                res = proj._RemoteFetch(
                    current_branch_only=True,
                    depth=1,
                    use_superproject=False,
                )

                self.assertTrue(res)
                mock_git_cmd.assert_not_called()

    def test_remote_fetch_sharing_project_shallow_missing_fetches(self):
        """Test _RemoteFetch fetches when sharing project has shallow file
        but this project does not."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, depth=1)
            os.makedirs(proj.gitdir, exist_ok=True)
            os.makedirs(proj.objdir, exist_ok=True)

            other = self._create_sharing_project(tempdir, proj)
            os.makedirs(other.gitdir, exist_ok=True)
            with open(os.path.join(other.gitdir, "shallow"), "w") as f:
                f.write("")

            with mock.patch.object(git_command, "GitCommand") as mock_git_cmd:
                mock_cmd_instance = mock.MagicMock()
                mock_cmd_instance.Wait.return_value = 0
                mock_git_cmd.return_value = mock_cmd_instance

                res = proj._RemoteFetch(
                    current_branch_only=True,
                    depth=1,
                    use_superproject=False,
                )

                self.assertTrue(res)
                mock_git_cmd.assert_called()

    def test_remote_fetch_sharing_project_both_shallow_skips(self):
        """Test _RemoteFetch skips when both this project and the sharing
        project have shallow files."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, depth=1)
            os.makedirs(proj.gitdir, exist_ok=True)
            os.makedirs(proj.objdir, exist_ok=True)
            with open(os.path.join(proj.gitdir, "shallow"), "w") as f:
                f.write("")

            other = self._create_sharing_project(tempdir, proj)
            os.makedirs(other.gitdir, exist_ok=True)
            with open(os.path.join(other.gitdir, "shallow"), "w") as f:
                f.write("")

            with mock.patch.object(git_command, "GitCommand") as mock_git_cmd:
                res = proj._RemoteFetch(
                    current_branch_only=True,
                    depth=1,
                    use_superproject=False,
                )

                self.assertTrue(res)
                mock_git_cmd.assert_not_called()

    def test_check_immutable_revision_plain_project_upstream_ancestor(
        self,
    ) -> None:
        """Non-shallow projects verify upstream ancestry for immutable
        revisions."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            proj.bare_git = project.Project._GitGetByExec(
                proj, bare=True, gitdir=proj.gitdir
            )
            proj.upstream = "refs/heads/main"
            proj.work_git.config("remote.origin.url", "http://example.com/repo")
            proj.work_git.config(
                "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"
            )

            test_file = os.path.join(tempdir, "file.txt")
            with open(test_file, "w") as f:
                f.write("commit1")
            proj.work_git.add("file.txt")
            proj.work_git.commit("-m", "commit 1")
            commit1 = proj.work_git.rev_parse("HEAD")

            proj.work_git.update_ref("refs/remotes/origin/main", commit1)

            with open(test_file, "w") as f:
                f.write("commit2")
            proj.work_git.add("file.txt")
            proj.work_git.commit("-m", "commit 2")
            commit2 = proj.work_git.rev_parse("HEAD")

            # 1. When revision is commit1 and upstream tracking ref is at
            # commit2: commit1 is ancestor of origin/main -> True.
            proj.revisionExpr = commit1
            proj.work_git.update_ref("refs/remotes/origin/main", commit2)
            self.assertTrue(
                proj._CheckForImmutableRevision(use_superproject=False)
            )

            # 2. When revision is commit2 and upstream tracking ref is at
            # commit1 (behind): commit2 is NOT an ancestor -> False.
            proj.revisionExpr = commit2
            proj.work_git.update_ref("refs/remotes/origin/main", commit1)
            self.assertFalse(
                proj._CheckForImmutableRevision(use_superproject=False)
            )

            # 3. In shallow mode (depth passed), upstream ancestry is skipped:
            # commit2 exists in ODB, so shallow returns True even if upstream
            # is behind.
            self.assertTrue(
                proj._CheckForImmutableRevision(use_superproject=False, depth=1)
            )

            # 4. If gitdir has shallow file, shallow check also skips upstream
            # ancestry.
            shallow_file = os.path.join(proj.gitdir, "shallow")
            with open(shallow_file, "w") as f:
                f.write("")
            self.assertTrue(
                proj._CheckForImmutableRevision(use_superproject=False)
            )
            os.unlink(shallow_file)

            # 5. Tag revisions skip upstream ancestry verification: tag
            # commits are immutable and do not track an upstream branch.
            proj.revisionExpr = "refs/tags/v1.0"
            proj.work_git.tag("-a", "v1.0", "-m", "tag v1.0", commit2)
            self.assertTrue(
                proj._CheckForImmutableRevision(use_superproject=False)
            )

    def _make_linear_history(
        self, proj: project.Project, tempdir: str, count: int
    ) -> List[str]:
        """Creates `count` commits on HEAD and returns their ids in order."""
        test_file = os.path.join(tempdir, "file.txt")
        commits = []
        for i in range(count):
            with open(test_file, "w") as f:
                f.write(f"commit{i}")
            proj.work_git.add("file.txt")
            proj.work_git.commit("-m", f"commit {i}")
            commits.append(proj.work_git.rev_parse("HEAD"))
        return commits

    def _get_upstream_project(self, tempdir: str) -> project.Project:
        proj = _create_mock_project(tempdir)
        proj.bare_git = project.Project._GitGetByExec(
            proj, bare=True, gitdir=proj.gitdir
        )
        proj.upstream = "refs/heads/main"
        proj.work_git.config("remote.origin.url", "http://example.com/repo")
        proj.work_git.config(
            "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"
        )
        return proj

    def test_check_immutable_revision_read_only_by_default(
        self,
    ) -> None:
        """Default allow_prefetch=False does not mutate the tracking ref."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_upstream_project(tempdir)
            c1, c2, c3 = self._make_linear_history(proj, tempdir, 3)
            proj.work_git.update_ref("refs/remotes/origin/main", c1)
            proj.work_git.update_ref("refs/prefetch/remotes/origin/main", c3)
            proj.revisionExpr = c2

            self.assertFalse(
                proj._CheckForImmutableRevision(use_superproject=False)
            )
            self.assertEqual(
                proj.work_git.rev_parse("refs/remotes/origin/main"), c1
            )

    def test_check_immutable_revision_fast_forwards_from_prefetch(
        self,
    ) -> None:
        """A prefetched tip containing the revision replaces a fetch."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_upstream_project(tempdir)
            c1, c2, c3 = self._make_linear_history(proj, tempdir, 3)
            proj.work_git.update_ref("refs/remotes/origin/main", c1)
            proj.work_git.update_ref("refs/prefetch/remotes/origin/main", c3)
            proj.revisionExpr = c2

            self.assertTrue(
                proj._CheckForImmutableRevision(
                    use_superproject=False, allow_prefetch=True
                )
            )
            self.assertEqual(
                proj.work_git.rev_parse("refs/remotes/origin/main"), c3
            )

    def test_check_immutable_revision_prefetch_needs_upstream_ref(
        self,
    ) -> None:
        """Without a tracking ref, the prefetched tip is not used."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_upstream_project(tempdir)
            _, c2 = self._make_linear_history(proj, tempdir, 2)
            proj.work_git.update_ref("refs/prefetch/remotes/origin/main", c2)
            proj.revisionExpr = c2

            self.assertFalse(
                proj._CheckForImmutableRevision(
                    use_superproject=False, allow_prefetch=True
                )
            )
            self.assertNotIn(
                "refs/remotes/origin/main",
                proj.work_git.for_each_ref("--format=%(refname)"),
            )

    def test_check_immutable_revision_prefetch_without_revision_fetches(
        self,
    ) -> None:
        """A prefetched tip that does not contain the revision is ignored."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_upstream_project(tempdir)
            c1, c2, c3 = self._make_linear_history(proj, tempdir, 3)
            proj.work_git.update_ref("refs/remotes/origin/main", c1)
            proj.work_git.update_ref("refs/prefetch/remotes/origin/main", c2)
            proj.revisionExpr = c3

            self.assertFalse(
                proj._CheckForImmutableRevision(
                    use_superproject=False, allow_prefetch=True
                )
            )
            self.assertEqual(
                proj.work_git.rev_parse("refs/remotes/origin/main"), c1
            )

    def test_check_immutable_revision_prefetch_never_rewinds_upstream(
        self,
    ) -> None:
        """The tracking ref is not moved unless it is a fast-forward."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_upstream_project(tempdir)
            c1, c2 = self._make_linear_history(proj, tempdir, 2)
            # A side commit not on the tracking ref's history.
            proj.work_git.checkout("-q", "--detach", c1)
            with open(os.path.join(tempdir, "side.txt"), "w") as f:
                f.write("side")
            proj.work_git.add("side.txt")
            proj.work_git.commit("-m", "side")
            side = proj.work_git.rev_parse("HEAD")
            proj.work_git.update_ref("refs/remotes/origin/main", side)
            proj.work_git.update_ref("refs/prefetch/remotes/origin/main", c2)
            proj.revisionExpr = c2

            self.assertFalse(
                proj._CheckForImmutableRevision(
                    use_superproject=False, allow_prefetch=True
                )
            )
            self.assertEqual(
                proj.work_git.rev_parse("refs/remotes/origin/main"), side
            )

    def test_remote_fetch_skips_network_when_prefetch_contains_pin(
        self,
    ) -> None:
        """_RemoteFetch skips `git fetch` when the prefetch has the pin."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_upstream_project(tempdir)
            c1, c2, c3 = self._make_linear_history(proj, tempdir, 3)
            proj.work_git.update_ref("refs/remotes/origin/main", c1)
            proj.work_git.update_ref("refs/prefetch/remotes/origin/main", c3)
            proj.revisionExpr = c2

            with mock.patch.object(
                project.git_command,
                "GitCommand",
                wraps=project.git_command.GitCommand,
            ) as git_cmd:
                self.assertTrue(
                    proj._RemoteFetch(
                        current_branch_only=True, use_superproject=False
                    )
                )
            fetches = [
                c for c in git_cmd.call_args_list if "fetch" in c.args[1]
            ]
            self.assertEqual(fetches, [])
            self.assertEqual(
                proj.work_git.rev_parse("refs/remotes/origin/main"), c3
            )

    def test_sync_network_half_stale_upstream_fetches(self) -> None:
        """Sync_NetworkHalf does not skip fetch when upstream ref is behind."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir)
            proj.bare_git = project.Project._GitGetByExec(
                proj, bare=True, gitdir=proj.gitdir
            )
            proj.upstream = "refs/heads/main"
            proj.work_git.config("remote.origin.url", "http://example.com/repo")
            proj.work_git.config(
                "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"
            )

            test_file = os.path.join(tempdir, "file.txt")
            with open(test_file, "w") as f:
                f.write("commit1")
            proj.work_git.add("file.txt")
            proj.work_git.commit("-m", "commit 1")
            commit1 = proj.work_git.rev_parse("HEAD")

            with open(test_file, "w") as f:
                f.write("commit2")
            proj.work_git.add("file.txt")
            proj.work_git.commit("-m", "commit 2")
            commit2 = proj.work_git.rev_parse("HEAD")

            # Upstream ref is at commit1 (behind commit2).
            proj.work_git.update_ref("refs/remotes/origin/main", commit1)
            proj.revisionExpr = commit2

            proj._InitRemote = mock.MagicMock()
            proj._InitMRef = mock.MagicMock()
            proj._RemoteFetch = mock.MagicMock(
                return_value=project.SyncNetworkHalfResult(True)
            )

            res = proj.Sync_NetworkHalf(optimized_fetch=True)
            self.assertTrue(res.success)
            proj._RemoteFetch.assert_called_once()

    def test_should_verify_upstream(self) -> None:
        """Test _ShouldVerifyUpstream conditions."""
        sha = "4f8a3c0000000000000000000000000000000000"
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, revisionExpr=sha)
            proj.upstream = "refs/heads/main"

            # SHA revision with upstream on non-shallow project -> True.
            self.assertTrue(proj._ShouldVerifyUpstream(use_superproject=False))

            # Not a SHA (e.g. tag or branch name) -> False.
            proj.revisionExpr = "refs/tags/v1.0"
            self.assertFalse(proj._ShouldVerifyUpstream(use_superproject=False))

            # SHA revision but no upstream -> False.
            proj.revisionExpr = sha
            proj.upstream = None
            self.assertFalse(proj._ShouldVerifyUpstream(use_superproject=False))

            # Shallow with depth -> False.
            proj.upstream = "refs/heads/main"
            self.assertFalse(
                proj._ShouldVerifyUpstream(use_superproject=False, depth=1)
            )

            # Shallow with .git/shallow file -> False.
            os.makedirs(proj.gitdir, exist_ok=True)
            with open(os.path.join(proj.gitdir, "shallow"), "w") as f:
                f.write("")
            self.assertFalse(proj._ShouldVerifyUpstream(use_superproject=False))

    def test_is_shallow_and_has_shallow(self) -> None:
        """Test _HasShallow and _IsShallow helpers."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            self.assertFalse(proj._HasShallow())
            self.assertFalse(proj._IsShallow())

            # depth makes _IsShallow True.
            self.assertTrue(proj._IsShallow(depth=1))
            self.assertFalse(proj._HasShallow())

            # shallow file in gitdir makes both True.
            os.makedirs(proj.gitdir, exist_ok=True)
            with open(os.path.join(proj.gitdir, "shallow"), "w") as f:
                f.write("")
            self.assertTrue(proj._HasShallow())
            self.assertTrue(proj._IsShallow())

    def test_remote_fetch_sha1_dest_branch_not_fetched(self) -> None:
        """Test _RemoteFetch ignores dest-branch for SHA-1 revisions."""
        sha = "4f8a3c0000000000000000000000000000000000"
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, revisionExpr=sha)
            proj._CheckForImmutableRevision.return_value = False
            proj.upstream = None
            proj.dest_branch = "my-dest-branch"
            proj.manifest.default.upstreamExpr = None
            proj.manifest.default.revisionExpr = None

            mock_remote = mock.MagicMock()
            mock_remote.name = "origin"

            def _to_local(r: str) -> str:
                if r.startswith("refs/heads/"):
                    return "refs/remotes/origin/" + r[11:]
                return r

            mock_remote.ToLocal.side_effect = _to_local
            mock_remote.PreConnectFetch.return_value = True
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)

            with mock.patch.object(git_command, "GitCommand") as mock_git_cmd:
                mock_cmd_instance = mock.MagicMock()
                mock_cmd_instance.Wait.return_value = 0
                mock_git_cmd.return_value = mock_cmd_instance

                res = proj._RemoteFetch(current_branch_only=True)

                self.assertTrue(res)
                mock_git_cmd.assert_called_once()
                cmd_args = mock_git_cmd.call_args[0][1]
                self.assertIn("+refs/heads/*:refs/remotes/origin/*", cmd_args)
                self.assertNotIn(
                    "+refs/heads/my-dest-branch:"
                    "refs/remotes/origin/my-dest-branch",
                    cmd_args,
                )

    def test_remote_fetch_sha1_manifest_default_fallback(self) -> None:
        """Test _RemoteFetch upstream fallback from manifest defaults."""
        sha = "4f8a3c0000000000000000000000000000000000"
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, revisionExpr=sha)
            proj._CheckForImmutableRevision.side_effect = [False, True]
            proj.upstream = None
            proj.dest_branch = None
            proj.manifest.default.upstreamExpr = "manifest-upstream"

            mock_remote = mock.MagicMock()
            mock_remote.name = "origin"

            def _to_local(r: str) -> str:
                if r.startswith("refs/heads/"):
                    return "refs/remotes/origin/" + r[11:]
                return r

            mock_remote.ToLocal.side_effect = _to_local
            mock_remote.PreConnectFetch.return_value = True
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)

            with mock.patch.object(git_command, "GitCommand") as mock_git_cmd:
                mock_cmd_instance = mock.MagicMock()
                mock_cmd_instance.Wait.return_value = 0
                mock_git_cmd.return_value = mock_cmd_instance

                res = proj._RemoteFetch(current_branch_only=True)

                self.assertTrue(res)
                mock_git_cmd.assert_called_once()
                cmd_args = mock_git_cmd.call_args[0][1]
                self.assertIn(
                    "+refs/heads/manifest-upstream:"
                    "refs/remotes/origin/manifest-upstream",
                    cmd_args,
                )
                self.assertNotIn(
                    "+refs/heads/*:refs/remotes/origin/*", cmd_args
                )

    def test_remote_fetch_sha1_tag_not_fetched(self) -> None:
        """Test _RemoteFetch ignores tag defaults for SHA-1 revisions."""
        sha = "4f8a3c0000000000000000000000000000000000"
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, revisionExpr=sha)
            proj._CheckForImmutableRevision.return_value = False
            proj.upstream = None
            proj.dest_branch = None
            proj.manifest.default.upstreamExpr = None
            proj.manifest.default.revisionExpr = "refs/tags/v1.0"

            mock_remote = mock.MagicMock()
            mock_remote.name = "origin"

            def _to_local(r: str) -> str:
                if r.startswith("refs/heads/"):
                    return "refs/remotes/origin/" + r[11:]
                return r

            mock_remote.ToLocal.side_effect = _to_local
            mock_remote.PreConnectFetch.return_value = True
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)

            with mock.patch.object(git_command, "GitCommand") as mock_git_cmd:
                mock_cmd_instance = mock.MagicMock()
                mock_cmd_instance.Wait.return_value = 0
                mock_git_cmd.return_value = mock_cmd_instance

                res = proj._RemoteFetch(current_branch_only=True)

                self.assertTrue(res)
                mock_git_cmd.assert_called_once()
                cmd_args = mock_git_cmd.call_args[0][1]
                self.assertIn("+refs/heads/*:refs/remotes/origin/*", cmd_args)
                self.assertNotIn("tag", cmd_args)
                self.assertNotIn("v1.0", cmd_args)

    def test_remote_fetch_sha1_metaproject_without_manifest_xml(self) -> None:
        """Test MetaProject _RemoteFetch with SHA-1 fetches all branches."""
        sha = "4f8a3c0000000000000000000000000000000000"
        with utils_for_test.TempGitTree() as tempdir:
            repodir = os.path.join(tempdir, ".repo")
            manifest_dir = os.path.join(repodir, "manifests")
            manifest_file = os.path.join(
                repodir, manifest_xml.MANIFEST_FILE_NAME
            )
            os.mkdir(repodir)
            os.mkdir(manifest_dir)
            manifest = manifest_xml.XmlManifest(repodir, manifest_file)
            proj = project.ManifestProject(
                manifest,
                "test/manifest",
                os.path.join(tempdir, ".git"),
                tempdir,
            )
            manifest.manifestProject = proj
            _ = proj.depth
            proj.revisionExpr = sha
            proj.upstream = None
            proj._CheckForImmutableRevision = mock.MagicMock(return_value=False)

            mock_remote = mock.MagicMock()
            mock_remote.name = "origin"

            def _to_local(r: str) -> str:
                if r.startswith("refs/heads/"):
                    return "refs/remotes/origin/" + r[11:]
                return r

            mock_remote.ToLocal.side_effect = _to_local
            mock_remote.PreConnectFetch.return_value = True
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)

            with mock.patch.object(git_command, "GitCommand") as mock_git_cmd:
                mock_cmd_instance = mock.MagicMock()
                mock_cmd_instance.Wait.return_value = 0
                mock_git_cmd.return_value = mock_cmd_instance

                res = proj._RemoteFetch(current_branch_only=True)

                self.assertTrue(res)
                mock_git_cmd.assert_called_once()
                cmd_args = mock_git_cmd.call_args[0][1]
                self.assertIn("+refs/heads/*:refs/remotes/origin/*", cmd_args)

    def test_remote_fetch_sha1_none_manifest_default(self) -> None:
        """Test _GetUpstreamFallback when manifest.default is None."""
        sha = "4f8a3c0000000000000000000000000000000000"
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, revisionExpr=sha)
            proj.dest_branch = None
            proj.manifest.default = None
            self.assertIsNone(proj._GetUpstreamFallback())

    def test_get_upstream_fallback_ignores_dest_branch(self) -> None:
        """dest_branch alone yields no fallback upstream."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(
                tempdir,
                revisionExpr="0123456789abcdef0123456789abcdef01234567",
            )
            proj.dest_branch = "main"
            proj.manifest.default.upstreamExpr = None
            proj.manifest.default.revisionExpr = None
            self.assertIsNone(proj._GetUpstreamFallback())

    def test_get_upstream_fallback_ignores_tag(self) -> None:
        """A tag default is not returned as a fallback upstream."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(
                tempdir,
                revisionExpr="0123456789abcdef0123456789abcdef01234567",
            )
            proj.dest_branch = None
            proj.manifest.default.upstreamExpr = None
            proj.manifest.default.revisionExpr = "refs/tags/v1.0"
            self.assertIsNone(proj._GetUpstreamFallback())

    def test_get_upstream_fallback_uses_revision_branch(self) -> None:
        """A branch revision default is a valid fallback upstream."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(
                tempdir,
                revisionExpr="0123456789abcdef0123456789abcdef01234567",
            )
            proj.dest_branch = "dest-should-be-ignored"
            proj.manifest.default.upstreamExpr = None
            proj.manifest.default.revisionExpr = "main"
            self.assertEqual(proj._GetUpstreamFallback(), "main")

    def test_remote_fetch_sha1_missing_upstream_falls_back_to_all_heads(
        self,
    ) -> None:
        """A missing upstream remote branch falls back to fetching all heads."""
        sha = "4f8a3c0000000000000000000000000000000000"
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, revisionExpr=sha)
            proj._CheckForImmutableRevision = mock.MagicMock(return_value=False)
            proj.upstream = None
            proj.dest_branch = None
            proj.manifest.default.upstreamExpr = None
            proj.manifest.default.revisionExpr = "master"

            mock_remote = mock.MagicMock()
            mock_remote.name = "origin"

            def _to_local(r: str) -> str:
                if r.startswith("refs/heads/"):
                    return "refs/remotes/origin/" + r[11:]
                return r

            mock_remote.ToLocal.side_effect = _to_local
            mock_remote.PreConnectFetch.return_value = True
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)

            fetched_specs: List[List[str]] = []

            def _fake_git_command(
                _proj: Optional[project.Project],
                cmd: List[str],
                **kwargs,
            ) -> mock.MagicMock:
                fetched_specs.append(cmd)
                inst = mock.MagicMock()
                if "+refs/heads/master:refs/remotes/origin/master" in cmd:
                    inst.Wait.return_value = 128
                    inst.stdout = (
                        "fatal: couldn't find remote ref refs/heads/master\n"
                    )
                else:
                    inst.Wait.return_value = 0
                    inst.stdout = ""
                return inst

            with mock.patch.object(
                git_command, "GitCommand", side_effect=_fake_git_command
            ):
                res = proj._RemoteFetch(current_branch_only=True)

            self.assertTrue(res)
            self.assertTrue(
                any(
                    "+refs/heads/master:refs/remotes/origin/master" in c
                    for c in fetched_specs
                )
            )
            self.assertTrue(
                any(
                    "+refs/heads/*:refs/remotes/origin/*" in c
                    for c in fetched_specs
                )
            )


class GetEnvVarsTests(unittest.TestCase):
    """Tests for GetEnvVars project environment variable generation."""

    def _get_project(self, tempdir, revisionExpr="main"):
        proj = _create_mock_project(tempdir, revisionExpr=revisionExpr)
        proj.GetRevisionId = mock.MagicMock(return_value="1234abcd")
        return proj

    def test_get_env_vars_basic(self):
        """Test that all basic environment variables are set correctly."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.manifest.path_prefix = "sub-manifest"
            proj.upstream = "upstream-branch"
            proj.dest_branch = "dest-branch"

            env = proj.GetEnvVars(local=True)

            self.assertEqual(env["REPO_PROJECT"], "test-project")
            self.assertEqual(env["REPO_OUTERPATH"], "sub-manifest")
            self.assertEqual(env["REPO_INNERPATH"], "test-project")
            self.assertEqual(env["REPO_PATH"], "test-project")
            self.assertEqual(env["REPO_REMOTE"], "origin")
            self.assertEqual(env["REPO_LREV"], "1234abcd")
            self.assertEqual(env["REPO_RREV"], "main")
            self.assertEqual(env["REPO_UPSTREAM"], "upstream-branch")
            self.assertEqual(env["REPO_DEST_BRANCH"], "dest-branch")
            self.assertEqual(
                env["REPO_PROJECT_FETCH_URL"], "http://example.com/repo"
            )

    def test_get_env_vars_non_local(self):
        """Test environment variables generation with local=False."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.manifest.path_prefix = "sub-manifest"

            env = proj.GetEnvVars(local=False)

            # REPO_PATH should be relative to outermost manifest
            # (sub-manifest/test-project)
            self.assertEqual(env["REPO_PATH"], "sub-manifest/test-project")

    def test_get_env_vars_mirror(self):
        """Test environment variables generation in mirror mode."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.manifest.IsMirror = True

            env = proj.GetEnvVars()

            # In mirror mode, REPO_LREV should be empty, and GetRevisionId must
            # not be called
            self.assertEqual(env["REPO_LREV"], "")
            proj.GetRevisionId.assert_not_called()

    def test_get_env_vars_annotations(self):
        """Test that project annotations are added correctly."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)

            annotation1 = mock.MagicMock()
            annotation1.name = "key1"
            annotation1.value = "value1"

            annotation2 = mock.MagicMock()
            annotation2.name = "key2"
            annotation2.value = "value2"

            proj.annotations = [annotation1, annotation2]

            env = proj.GetEnvVars()

            self.assertEqual(env["REPO__key1"], "value1")
            self.assertEqual(env["REPO__key2"], "value2")

    def test_get_env_vars_invalid_revision_graceful(self):
        """Test that invalid revision error is handled gracefully."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.GetRevisionId.side_effect = error.ManifestInvalidRevisionError(
                "revision not found"
            )

            env = proj.GetEnvVars()

            self.assertEqual(env["REPO_LREV"], "")


def _create_meta_project(
    tempdir: str,
    project_cls: Type[project.MetaProject] = project.ManifestProject,
) -> project.MetaProject:
    """Return a |project_cls| for a new .repo/ under |tempdir|."""
    repodir = os.path.join(tempdir, ".repo")
    manifest_dir = os.path.join(repodir, "manifests")
    manifest_file = os.path.join(repodir, manifest_xml.MANIFEST_FILE_NAME)
    os.mkdir(repodir)
    os.mkdir(manifest_dir)
    manifest = manifest_xml.XmlManifest(repodir, manifest_file)

    return project_cls(
        manifest, "test/manifest", os.path.join(tempdir, ".git"), tempdir
    )


class FetchCmdTests(unittest.TestCase):
    """Tests for fetch_cmd feature."""

    def setUpManifest(self, tempdir):
        return _create_meta_project(tempdir)

    def _get_project(self, tempdir):
        proj = _create_mock_project(
            tempdir, use_local_gitdirs=True, fetch_cmd="echo hi"
        )
        proj.GetRevisionId = mock.MagicMock(return_value="1234abcd")
        # Every ID names a commit unless a test says otherwise.
        proj.bare_git.ResolveCommit.side_effect = lambda rev: rev
        # These tests supply ref values through bare_git, so give them a ref
        # snapshot that knows nothing and does not claim to be complete.
        proj.bare_ref = mock.MagicMock()
        proj.bare_ref.get.return_value = ""
        proj.bare_ref.is_files_authoritative = False
        return proj

    def test_fetch_cmd_execution_unpinned_branch(self) -> None:
        """Test fetch_cmd with an unpinned branch does not call ls-remote."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.revisionId = None
            proj.revisionExpr = "main"
            proj.bare_git.ResolveRef.return_value = "1234abcd"
            mock_remote = mock.MagicMock()
            mock_remote.ToLocal.return_value = "refs/remotes/origin/main"
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)

            with mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stderr="")
                res = proj._CustomFetch()

                self.assertTrue(res)
                mock_run.assert_called_once()
            proj._LsRemote.assert_not_called()
            args, kwargs = mock_run.call_args
            self.assertEqual(args[0], "echo hi")
            self.assertEqual(kwargs["shell"], True)
            self.assertEqual(kwargs["cwd"], tempdir)
            self.assertEqual(kwargs["env"]["REPO_TREV"], "")
            self.assertEqual(kwargs["env"]["REPO_RREV"], "main")
            self.assertEqual(
                kwargs["env"]["REPO_PROJECT_FETCH_URL"],
                "http://example.com/repo",
            )
            proj.bare_git.ResolveRef.assert_any_call("refs/remotes/origin/main")
            proj.bare_git.ResolveRef.assert_any_call("FETCH_HEAD")
            proj.bare_git.ResolveCommit.assert_not_called()

    def test_fetch_cmd_execution_pinned_revision_id(self) -> None:
        """Test fetch_cmd populates REPO_TREV when revisionId is set."""
        with utils_for_test.TempGitTree() as tempdir:
            sha = "0123456789abcdef0123456789abcdef01234567"
            proj = self._get_project(tempdir)
            proj.revisionId = sha
            proj.revisionExpr = "main"
            proj.bare_git.ResolveRef.return_value = sha
            mock_remote = mock.MagicMock()
            mock_remote.ToLocal.return_value = "refs/remotes/origin/main"
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)

            with mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stderr="")
                res = proj._CustomFetch()

            self.assertTrue(res)
            proj._LsRemote.assert_not_called()
            _, kwargs = mock_run.call_args
            self.assertEqual(kwargs["env"]["REPO_TREV"], sha)
            proj.bare_git.ResolveCommit.assert_not_called()

    def test_fetch_cmd_execution_pinned_revision_expr_sha(self) -> None:
        """Test fetch_cmd populates REPO_TREV when revisionExpr is a SHA."""
        with utils_for_test.TempGitTree() as tempdir:
            sha = "0123456789abcdef0123456789abcdef01234567"
            proj = self._get_project(tempdir)
            proj.revisionId = None
            proj.revisionExpr = sha
            proj.bare_git.ResolveRef.return_value = sha
            proj.GetRemote = mock.MagicMock()

            with mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stderr="")
                res = proj._CustomFetch()

            self.assertTrue(res)
            proj._LsRemote.assert_not_called()
            proj.GetRemote.assert_not_called()
            _, kwargs = mock_run.call_args
            self.assertEqual(kwargs["env"]["REPO_TREV"], sha)
            proj.bare_git.ResolveRef.assert_called_once_with("FETCH_HEAD")
            proj.bare_git.ResolveCommit.assert_not_called()

    def test_fetch_cmd_postcondition_fails_when_fetch_head_mismatches_ref(
        self,
    ) -> None:
        """Test _CustomFetch fails when FETCH_HEAD disagrees with the ref."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.revisionId = None
            proj.revisionExpr = "main"
            proj.bare_git.ResolveRef.side_effect = [
                "11111111" * 5,
                "22222222" * 5,
            ]
            mock_remote = mock.MagicMock()
            mock_remote.ToLocal.return_value = "refs/remotes/origin/main"
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)

            with mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stderr="")
                self.assertFalse(proj._CustomFetch())

    def test_fetch_cmd_postcondition_fails_when_ref_mismatches_pinned_trev(
        self,
    ) -> None:
        """Test _CustomFetch fails when the ref disagrees with REPO_TREV."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.revisionId = "11111111" * 5
            proj.revisionExpr = "main"
            proj.bare_git.ResolveRef.return_value = "22222222" * 5
            mock_remote = mock.MagicMock()
            mock_remote.ToLocal.return_value = "refs/remotes/origin/main"
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)

            with mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stderr="")
                self.assertFalse(proj._CustomFetch())

    def test_fetch_cmd_postcondition_fails_when_ref_missing(self) -> None:
        """Test _CustomFetch fails when tracking ref or FETCH_HEAD fails."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.revisionId = None
            proj.revisionExpr = "main"
            proj.bare_git.ResolveRef.side_effect = error.GitError("missing")
            mock_remote = mock.MagicMock()
            mock_remote.ToLocal.return_value = "refs/remotes/origin/main"
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)

            with mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stderr="")
                self.assertFalse(proj._CustomFetch())

    def test_fetch_cmd_postcondition_fails_when_fetch_head_missing(
        self,
    ) -> None:
        """Test _CustomFetch fails when FETCH_HEAD does not resolve."""
        with utils_for_test.TempGitTree() as tempdir:
            sha = "0123456789abcdef0123456789abcdef01234567"
            proj = self._get_project(tempdir)
            proj.revisionId = sha
            proj.revisionExpr = sha
            proj.bare_git.ResolveRef.side_effect = error.GitError("missing")

            with mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stderr="")
                self.assertFalse(proj._CustomFetch())

    def test_fetch_cmd_postcondition_peels_annotated_tag(self) -> None:
        """Test an annotated tag matches REPO_TREV once peeled."""
        with utils_for_test.TempGitTree() as tempdir:
            commit = "11111111" * 5
            tag = "aaaaaaaa" * 5
            proj = self._get_project(tempdir)
            proj.revisionId = commit
            proj.revisionExpr = "refs/tags/v1.0"
            proj.bare_git.ResolveRef.return_value = tag
            proj.bare_git.ResolveCommit.side_effect = {
                tag: commit,
                commit: commit,
            }.get
            mock_remote = mock.MagicMock()
            mock_remote.ToLocal.return_value = "refs/tags/v1.0"
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)

            with mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stderr="")
                self.assertTrue(proj._CustomFetch())

            proj.bare_git.ResolveRef.assert_any_call("refs/tags/v1.0")
            proj.bare_git.ResolveRef.assert_any_call("FETCH_HEAD")
            proj.bare_git.ResolveCommit.assert_any_call(tag)

    def test_fetch_cmd_postcondition_fails_when_tag_peels_elsewhere(
        self,
    ) -> None:
        """Test an annotated tag of another commit fails the postcondition."""
        with utils_for_test.TempGitTree() as tempdir:
            commit = "11111111" * 5
            other = "22222222" * 5
            tag = "aaaaaaaa" * 5
            proj = self._get_project(tempdir)
            proj.revisionId = commit
            proj.revisionExpr = "refs/tags/v1.0"
            proj.bare_git.ResolveRef.return_value = tag
            proj.bare_git.ResolveCommit.side_effect = {
                tag: other,
                commit: commit,
            }.get
            mock_remote = mock.MagicMock()
            mock_remote.ToLocal.return_value = "refs/tags/v1.0"
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)

            with mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stderr="")
                self.assertFalse(proj._CustomFetch())

    def test_fetch_cmd_refreshes_config_cache_when_modified(self) -> None:
        """Test _CustomFetch refreshes GitConfig and remotes on config edit."""
        with utils_for_test.TempGitTree() as tempdir:
            sha = "0123456789abcdef0123456789abcdef01234567"
            proj = self._get_project(tempdir)
            proj.config = git_config.GitConfig.ForRepository(
                gitdir=os.path.join(tempdir, ".git")
            )
            proj.config.SetString(
                "remote.origin.url", "http://example.com/repo"
            )
            proj.config.SetString("remote.origin.projectname", "test-project")
            proj.config.SetString(
                "remote.origin.fetch",
                "+refs/heads/legacy:refs/remotes/origin/legacy",
            )
            # Warm cached Remote before fetchcmd rewrites .git/config.
            self.assertEqual(
                proj.GetRemote().ToLocal("legacy"), "refs/remotes/origin/legacy"
            )
            proj.revisionId = sha
            proj.revisionExpr = "main"
            proj.bare_git.ResolveRef.return_value = sha

            def _edit_config(*_args: Any, **_kwargs: Any) -> mock.MagicMock:
                with open(proj.config.file, "w", encoding="utf-8") as fp:
                    fp.write(
                        '[remote "origin"]\n'
                        "\turl = http://example.com/repo\n"
                        "\tprojectname = test-project\n"
                        "\tfetch = +refs/heads/*:refs/remotes/origin/*\n"
                        "[custom]\n"
                        "\tinitialized = true\n"
                    )
                return mock.MagicMock(returncode=0, stderr="")

            with mock.patch.object(subprocess, "run", side_effect=_edit_config):
                self.assertTrue(proj._CustomFetch())

            self.assertTrue(proj.config.GetBoolean("custom.initialized"))
            self.assertEqual(
                proj.GetRemote().ToLocal("main"), "refs/remotes/origin/main"
            )
            fresh = git_config.GitConfig.ForRepository(
                gitdir=os.path.join(tempdir, ".git")
            )
            with mock.patch.object(
                fresh,
                "_ReadGit",
                side_effect=AssertionError("expected .repo_config.json hit"),
            ):
                self.assertTrue(fresh.GetBoolean("custom.initialized"))

            # Non-zero exit after modifying config still refreshes cache.
            def _fail_after_edit(*_args: Any, **_kwargs: Any) -> mock.MagicMock:
                with open(proj.config.file, "a", encoding="utf-8") as fp:
                    fp.write("[custom]\n\tfailedrun = true\n")
                return mock.MagicMock(returncode=2, stderr="boom")

            with mock.patch.object(
                subprocess, "run", side_effect=_fail_after_edit
            ):
                self.assertFalse(proj._CustomFetch())
            self.assertTrue(proj.config.GetBoolean("custom.failedrun"))

    def test_sync_fetch_cmd_requires_use_local_gitdirs(self):
        """Test that fetch_cmd requires use_local_gitdirs."""
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = self.setUpManifest(tempdir)

            class DummyManifest:
                is_submanifest = False

                def GetDefaultGroupsStr(self, with_platform=False):
                    return ""

            fakeproj.manifest = DummyManifest()

            fakeproj.config.SetString("repo.fetchcmd", "echo hi")
            fakeproj.config.SetBoolean("repo.uselocalgitdirs", False)

            result = fakeproj.Sync(use_local_gitdirs=False)
            self.assertFalse(result)

    def test_sync_network_half_skips_clone_bundle_with_fetch_cmd(self) -> None:
        """Test Sync_NetworkHalf skips clone.bundle when fetchcmd is set."""
        with tempfile.TemporaryDirectory() as tempdir:
            worktree = os.path.join(tempdir, "new-proj")
            gitdir = os.path.join(worktree, ".git")
            proj = _create_mock_project(
                worktree,
                use_local_gitdirs=True,
                fetch_cmd="echo hi",
                gitdir=gitdir,
                objdir=gitdir,
            )
            proj._InitGitDir = mock.MagicMock()
            proj._InitRemote = mock.MagicMock()
            proj._InitMRef = mock.MagicMock()
            proj._CustomFetch = mock.MagicMock(return_value=True)
            proj._ApplyCloneBundle = mock.MagicMock(return_value=True)

            res = proj.Sync_NetworkHalf(clone_bundle=True, is_new=True)

            self.assertIsNone(res.error)
            self.assertTrue(res.remote_fetched)
            proj._ApplyCloneBundle.assert_not_called()
            proj._CustomFetch.assert_called_once()

    def test_fetch_cmd_traces_execution(self) -> None:
        """Test _CustomFetch traces execution and propagates trace OSError."""
        with utils_for_test.TempGitTree() as tempdir:
            sha = "0123456789abcdef0123456789abcdef01234567"
            proj = self._get_project(tempdir)
            proj.revisionId = None
            proj.revisionExpr = "main"
            proj.bare_git.ResolveRef.return_value = sha
            mock_remote = mock.MagicMock()
            mock_remote.ToLocal.return_value = "refs/remotes/origin/main"
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)

            with mock.patch.object(
                repo_trace, "Trace"
            ) as mock_trace, mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stderr="")
                self.assertTrue(proj._CustomFetch())

            mock_trace.assert_called_once_with(
                "fetchcmd %s %s (REPO_PATH=%s REPO_TREV=%s)",
                proj.gitdir,
                "echo hi",
                proj.relpath,
                "",
            )

            proj.revisionId = sha
            with mock.patch.object(
                repo_trace, "Trace"
            ) as mock_trace, mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stderr="")
                self.assertTrue(proj._CustomFetch())

            mock_trace.assert_called_once_with(
                "fetchcmd %s %s (REPO_PATH=%s REPO_TREV=%s)",
                proj.gitdir,
                "echo hi",
                proj.relpath,
                sha,
            )

            with mock.patch.object(
                repo_trace, "Trace", side_effect=OSError("trace disk full")
            ), mock.patch.object(subprocess, "run") as mock_run:
                with self.assertRaises(OSError):
                    proj._CustomFetch()
                mock_run.assert_not_called()

    def test_use_fetch_cmd_property(self) -> None:
        """Test UseFetchCmd requires use_local_gitdirs and skips MetaProject."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            self.assertTrue(proj.UseFetchCmd)

            proj.manifest.manifestProject.use_local_gitdirs = False
            self.assertFalse(proj.UseFetchCmd)

            proj.manifest.manifestProject.use_local_gitdirs = True
            proj.manifest.manifestProject.fetch_cmd = None
            self.assertFalse(proj.UseFetchCmd)

            fakeproj = _create_meta_project(tempdir)
            fakeproj.config.SetString("repo.fetchcmd", "echo hi")
            fakeproj.config.SetBoolean("repo.uselocalgitdirs", True)
            self.assertFalse(fakeproj.UseFetchCmd)


class FetchCmdGitTests(unittest.TestCase):
    """Tests running the fetchcmd contract against real Git repositories."""

    @staticmethod
    def _git(cwd: str, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", cwd] + list(args),
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        ).stdout.rstrip("\n")

    def _make_project(
        self,
        topdir: str,
        fetch_cmd: str,
        revision_expr: str,
        revision_id: Optional[str],
    ) -> project.Project:
        """Return a project under |topdir| that fetches with |fetch_cmd|."""
        worktree = os.path.join(topdir, "proj")
        os.mkdir(worktree)
        self._git(worktree, "init", "-q")

        manifest = mock.MagicMock()
        manifest.manifestProject.use_local_gitdirs = True
        manifest.manifestProject.fetch_cmd = fetch_cmd
        manifest.UseLocalGitDirs = True
        manifest.IsMirror = False
        manifest.is_multimanifest = False
        manifest.topdir = topdir
        manifest.path_prefix = ""
        manifest.globalConfig = None

        remote_spec = mock.MagicMock()
        remote_spec.name = "origin"
        remote_spec.url = os.path.join(topdir, "remote")

        return project.Project(
            manifest=manifest,
            name="proj",
            remote=remote_spec,
            gitdir=os.path.join(worktree, ".git"),
            objdir=os.path.join(worktree, ".git"),
            worktree=worktree,
            relpath="proj",
            revisionExpr=revision_expr,
            revisionId=revision_id,
        )

    def test_postconditions_do_not_read_the_object_store(self) -> None:
        """Test fetchcmd may leave the target commit to materialize lazily."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as topdir:
            # The commit is not in the object store yet, as on a filesystem
            # that downloads objects when they are first read.
            commit = "1234abcd" * 5
            proj = self._make_project(
                topdir,
                f"echo {commit} > $REPO_PATH/.git/FETCH_HEAD",
                revision_expr=commit,
                revision_id=commit,
            )

            self.assertTrue(proj._CustomFetch())

    def test_postconditions_peel_an_annotated_tag(self) -> None:
        """Test a fetched annotated tag satisfies a pinned REPO_TREV."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as topdir:
            remote = os.path.join(topdir, "remote")
            os.mkdir(remote)
            self._git(remote, "init", "-q")
            with open(os.path.join(remote, "a.txt"), "w") as fp:
                fp.write("a\n")
            self._git(remote, "add", "a.txt")
            ident = [
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
            ]
            self._git(remote, *ident, "commit", "-q", "-m", "one")
            self._git(remote, *ident, "tag", "-a", "-m", "release", "v1.0")
            commit = self._git(remote, "rev-parse", "HEAD")
            proj = self._make_project(
                topdir,
                f"git -C $REPO_PATH fetch -q {remote} "
                "+refs/tags/v1.0:refs/tags/v1.0",
                revision_expr="refs/tags/v1.0",
                revision_id=commit,
            )

            self.assertTrue(proj._CustomFetch())
            # The ref and FETCH_HEAD name the tag object, not the commit.
            tag = self._git(proj.worktree, "rev-parse", "refs/tags/v1.0")
            self.assertNotEqual(tag, commit)
            self.assertEqual(
                self._git(proj.worktree, "rev-parse", "FETCH_HEAD"), tag
            )

    def test_postconditions_reject_a_tag_of_another_commit(self) -> None:
        """Test an annotated tag of another commit fails a pinned REPO_TREV."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as topdir:
            remote = os.path.join(topdir, "remote")
            os.mkdir(remote)
            self._git(remote, "init", "-q")
            ident = [
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
            ]
            self._git(
                remote, *ident, "commit", "-q", "--allow-empty", "-m", "1"
            )
            pinned = self._git(remote, "rev-parse", "HEAD")
            self._git(
                remote, *ident, "commit", "-q", "--allow-empty", "-m", "2"
            )
            self._git(remote, *ident, "tag", "-a", "-m", "release", "v1.0")
            proj = self._make_project(
                topdir,
                f"git -C $REPO_PATH fetch -q {remote} "
                "+refs/tags/v1.0:refs/tags/v1.0",
                revision_expr="refs/tags/v1.0",
                revision_id=pinned,
            )

            self.assertFalse(proj._CustomFetch())

    def test_custom_fetch_cold_and_warm_packed_zero_git_subprocesses(
        self,
    ) -> None:
        """Cold and warm packed-refs _CustomFetch run zero git subprocesses."""
        with tempfile.TemporaryDirectory(
            prefix="repo-tests"
        ) as topdir, mock.patch.dict(
            os.environ, {"GIT_DEFAULT_REF_FORMAT": "files"}, clear=False
        ):
            os.environ.pop("GIT_DIR", None)
            os.environ.pop("GIT_COMMON_DIR", None)
            c1 = "1111abcd" * 5
            c2 = "2222ef01" * 5
            hook = os.path.join(topdir, "fake_fetch.py")
            state = Path(topdir, "state.txt")
            lrev_out = Path(topdir, "lrev.txt")
            Path(hook).write_text(
                "import os, pathlib\n"
                "gitdir = pathlib.Path(os.environ['REPO_PATH'], '.git')\n"
                "pathlib.Path('lrev.txt').write_text(\n"
                "    os.environ.get('REPO_LREV', ''), encoding='utf-8'\n"
                ")\n"
                "mode, oid = pathlib.Path('state.txt').read_text().split(':')\n"
                "packed = gitdir / 'packed-refs'\n"
                "st = packed.stat() if packed.exists() else None\n"
                "if mode != 'skip_ref':\n"
                "    hdr = '# pack-refs with: peeled sorted \\n'\n"
                "    ref = f'{oid} refs/remotes/origin/main\\n'\n"
                "    packed.write_bytes((hdr + ref).encode())\n"
                "    if st is not None:\n"
                "        ns = (st.st_atime_ns, st.st_mtime_ns)\n"
                "        os.utime(packed, ns=ns)\n"
                "(gitdir / 'FETCH_HEAD').write_bytes(\n"
                "    f'{oid}\\tnot-for-merge\\tcommit\\n'.encode()\n"
                ")\n",
                encoding="utf-8",
            )
            state.write_text(f"write:{c1}", encoding="utf-8")

            proj = self._make_project(
                topdir,
                f'"{sys.executable}" fake_fetch.py',
                revision_expr="main",
                revision_id=None,
            )
            proj.config.SetString("remote.origin.url", "http://example.com/r")
            proj.config.SetString(
                "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"
            )
            seen_cmds: List[List[str]] = []

            class SpyGitCommand(git_command.GitCommand):
                def __init__(
                    self,
                    proj_arg: Any,
                    cmdv: List[str],
                    *args: Any,
                    **kwargs: Any,
                ) -> None:
                    seen_cmds.append(list(cmdv))
                    super().__init__(proj_arg, cmdv, *args, **kwargs)

            with mock.patch.object(git_command, "GitCommand", SpyGitCommand):
                # Cold unpinned fetch: tracking ref does not exist yet.
                self.assertTrue(proj._CustomFetch())
                self.assertEqual(seen_cmds, [])
                self.assertEqual(lrev_out.read_text(encoding="utf-8"), "")
                self.assertTrue(proj.bare_ref.is_loaded)
                self.assertEqual(proj.GetRevisionId(), c1)

                # Cold TryResolveRef hit resolves packed-refs without scanning.
                proj.bare_ref.Invalidate()
                self.assertEqual(proj.GetRevisionId(), c1)
                self.assertFalse(proj.bare_ref.is_loaded)
                self.assertEqual(seen_cmds, [])

                # Warm unpinned fetch: bare_ref is pre-loaded AND packed-refs
                # keeps identical size and mtime, requiring Invalidate().
                self.assertEqual(
                    proj.bare_ref.get("refs/remotes/origin/main"), c1
                )
                state.write_text(f"write:{c2}", encoding="utf-8")
                self.assertTrue(proj._CustomFetch())
                self.assertEqual(seen_cmds, [])
                self.assertEqual(lrev_out.read_text(encoding="utf-8"), c1)
                self.assertEqual(
                    proj.bare_ref.get("refs/remotes/origin/main"), c2
                )
                self.assertEqual(proj.GetRevisionId(), c2)

                # Authoritative missing tracking ref fails with zero git spawns.
                proj.revisionExpr = "missing"
                with self.assertRaises(error.ManifestInvalidRevisionError):
                    proj.GetRevisionId()
                state.write_text(f"skip_ref:{c2}", encoding="utf-8")
                self.assertFalse(proj._CustomFetch())
                self.assertEqual(seen_cmds, [])

                # Rev-parse syntax falls back to git instead of fast-failing.
                proj.revisionExpr = "main~1"
                with self.assertRaises(error.ManifestInvalidRevisionError):
                    proj.GetRevisionId()
                self.assertTrue(
                    any(cmd and cmd[0] == "rev-parse" for cmd in seen_cmds)
                )


class ReprojectCmdTests(unittest.TestCase):
    """Tests for the repo.reprojectcmd feature."""

    REVID = "1234abcd" * 5
    HEAD_ID = "5678abcd" * 5
    HEAD_TREE = "cafe0000" * 5
    OTHER_ID = "9abcdef0" * 5
    PUB_ID = "0fedcba9" * 5

    def _get_project(self, tempdir: str) -> project.Project:
        proj = _create_mock_project(
            tempdir, use_local_gitdirs=True, reproject_cmd="echo reproject"
        )
        proj.manifest.path_prefix = ""
        proj.GetRevisionId = mock.MagicMock(return_value=self.REVID)
        proj.IsRebaseInProgress = mock.MagicMock(return_value=False)
        proj.IsCherryPickInProgress = mock.MagicMock(return_value=False)
        proj.work_git = mock.MagicMock()
        proj.work_git.GetHead.return_value = self.HEAD_ID
        proj.work_git.rev_parse.return_value = self.HEAD_TREE
        proj.work_git.GetDotgitPath.side_effect = lambda subpath: os.path.join(
            tempdir, ".git", subpath
        )
        return proj

    @staticmethod
    def _z(*items: str) -> str:
        """Return |items| as NUL-delimited Git output."""
        return "".join(item + "\0" for item in items)

    @staticmethod
    def _git_command(
        staged: str = "", returncode: int = 0
    ) -> Callable[..., mock.MagicMock]:
        """Return a GitCommand stand-in answering the reproject queries.

        Args:
            staged: `git diff-index -z --cached` or `git ls-files -z` output.
            returncode: exit code of GitCommand.
        """

        real_git_command = git_command.GitCommand

        def make(
            project: project.Project, cmdv: List[str], **kwargs: Any
        ) -> Any:
            if cmdv and cmdv[0] == "config":
                return real_git_command(project, cmdv, **kwargs)
            cmd = mock.MagicMock()
            cmd.stderr = ""
            if cmdv[0] in ("diff-index", "ls-files"):
                cmd.stdout = staged
            else:
                cmd.stdout = ""
            cmd.Wait.return_value = returncode
            return cmd

        return make

    def _reproject(
        self, proj: project.Project, **outputs: Any
    ) -> mock.MagicMock:
        """Run _Reproject against mocked Git; return the subprocess mock."""
        with mock.patch.object(
            git_command, "GitCommand", side_effect=self._git_command(**outputs)
        ), mock.patch.object(subprocess, "run") as mock_run:
            mock_run.return_value = mock.MagicMock(returncode=0, stdout="")
            proj._Reproject(self.REVID)
        return mock_run

    def test_reproject_runs_the_command_with_project_env(self) -> None:
        """Test the command runs from the client root with REPO_TREV set."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            with mock.patch.object(
                git_command, "GitCommand", side_effect=self._git_command()
            ), mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stdout="")
                proj._Reproject(self.REVID)

            mock_run.assert_called_once()
            args, kwargs = mock_run.call_args
            self.assertEqual(args[0], "echo reproject")
            self.assertTrue(kwargs["shell"])
            self.assertEqual(kwargs["cwd"], tempdir)
            self.assertEqual(kwargs["env"]["REPO_TREV"], self.REVID)
            self.assertEqual(kwargs["env"]["REPO_PATH"], "test-project")

    def test_reproject_rejects_a_staged_change(self) -> None:
        """Test a staged change fails before the command runs."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            with self.assertRaises(project.LocalSyncFail) as e:
                self._reproject(proj, staged=self._z("lib/a.c"))
            self.assertIn(
                "reprojectcmd cannot run with staged changes", str(e.exception)
            )
            self.assertIn("lib/a.c", str(e.exception))

    def test_reproject_unborn_head_rejects_a_staged_change(self) -> None:
        """Test a staged change on unborn HEAD fails before command runs."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.work_git.rev_parse.side_effect = error.GitError("unborn")
            with self.assertRaises(project.LocalSyncFail) as e:
                self._reproject(proj, staged=self._z("lib/a.c"))
            self.assertIn(
                "reprojectcmd cannot run with staged changes", str(e.exception)
            )
            self.assertIn("lib/a.c", str(e.exception))

    def test_reproject_unborn_head_runs_clean(self) -> None:
        """Test a clean unborn HEAD allows the command to run."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.work_git.rev_parse.side_effect = error.GitError("unborn")
            mock_run = self._reproject(proj)
            mock_run.assert_called_once()
            self.assertEqual(
                [
                    mock.call(
                        "-q", "--verify", "HEAD^{tree}", log_as_error=False
                    ),
                    mock.call("-q", "--verify", "HEAD", log_as_error=False),
                    mock.call("-q", "--verify", "HEAD", log_as_error=False),
                ],
                proj.work_git.rev_parse.call_args_list,
            )

    def test_reproject_rejects_an_operation_in_progress(self) -> None:
        """Test an unfinished rebase fails the sync before the command runs."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.IsRebaseInProgress.return_value = True
            with mock.patch.object(subprocess, "run") as mock_run:
                with self.assertRaises(project.LocalSyncFail) as e:
                    proj._Reproject(self.REVID)
            self.assertIn("rebase in progress", str(e.exception))
            mock_run.assert_not_called()

    def test_reproject_surfaces_a_failed_command(self) -> None:
        """Test a non-zero exit fails the sync with the command's output."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            with mock.patch.object(
                git_command, "GitCommand", side_effect=self._git_command()
            ), mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(
                    returncode=3, stdout="disk on fire\n"
                )
                with self.assertRaises(project.LocalSyncFail) as e:
                    proj._Reproject(self.REVID)
            self.assertIn("exited with 3", str(e.exception))
            self.assertIn("disk on fire", str(e.exception))

    def test_reproject_rejects_a_moved_head_ref(self) -> None:
        """Test a command that wrote HEAD fails the sync."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.work_git.GetHead.side_effect = [self.HEAD_ID, self.REVID]
            with mock.patch.object(
                git_command, "GitCommand", side_effect=self._git_command()
            ), mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stdout="")
                with self.assertRaises(project.LocalSyncFail) as e:
                    proj._Reproject(self.REVID)
            self.assertIn("moved HEAD", str(e.exception))

    def test_reproject_rejects_a_moved_head_oid_on_branch(self) -> None:
        """Test a command that moved a branch pointer fails the sync."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.work_git.GetHead.return_value = "refs/heads/main"
            proj.work_git.rev_parse.side_effect = [
                "tree123",  # HEAD^{tree}
                self.HEAD_ID,  # HEAD before command
                self.REVID,  # HEAD after command
            ]
            with mock.patch.object(
                git_command, "GitCommand", side_effect=self._git_command()
            ), mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stdout="")
                with self.assertRaises(project.LocalSyncFail) as e:
                    proj._Reproject(self.REVID)
            self.assertIn("moved HEAD", str(e.exception))

    def test_reproject_does_not_read_target_tree(self) -> None:
        """Test _Reproject does not diff the index against REPO_TREV^{tree}."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            with mock.patch.object(
                git_command,
                "GitCommand",
                side_effect=self._git_command(),
            ) as mock_git_cmd, mock.patch.object(subprocess, "run") as mock_run:
                mock_run.return_value = mock.MagicMock(returncode=0, stdout="")
                proj._Reproject(self.REVID)

            self.assertEqual(mock_git_cmd.call_count, 1)
            cmdv = mock_git_cmd.call_args[0][1]
            self.assertEqual(
                cmdv,
                ["diff-index", "-z", "--cached", "--name-only", self.HEAD_TREE],
            )

    def _get_synced_project(
        self,
        tempdir: str,
        head: Optional[str],
        branch: Optional[str] = None,
        upstream_gain: Sequence[str] = (),
        local_changes: Sequence[str] = (),
    ) -> project.Project:
        """Return a project ready for Sync_LocalHalf with Git mocked out.

        Args:
            head: The commit HEAD is at, or None for an unborn branch.
            branch: The name of the checked out branch, or None if detached.
            upstream_gain: The commits the target has that HEAD lacks.
            local_changes: The "<sha> <email>" lines HEAD has that the target
                lacks.
        """
        proj = self._get_project(tempdir)
        for name in (
            "_InitWorkTree",
            "CleanPublishedCache",
            "_CopyAndLinkFiles",
            "_Reproject",
            "_Checkout",
            "_FastForward",
            "_ResetHard",
            "_Rebase",
        ):
            setattr(proj, name, mock.MagicMock())
        proj.IsDirty = mock.MagicMock(return_value=False)
        proj._userident_name = "Me"
        proj._userident_email = "me@example.com"

        proj.bare_ref = mock.MagicMock()
        if branch:
            proj.bare_ref.head = git_refs.R_HEADS + branch
            proj.bare_ref.all = (
                {git_refs.R_HEADS + branch: head} if head else {}
            )
            # A branch that does not track upstream; tests that need one
            # tracking upstream replace this with _tracking_branch().
            proj.GetBranch = mock.MagicMock(
                return_value=self._tracking_branch(branch, merge=None)
            )
        else:
            proj.bare_ref.head = head
            proj.bare_ref.all = {}

        def _revlist(*args: Any, **kwargs: Any) -> List[str]:
            if kwargs.get("format"):
                return list(local_changes)
            if project.not_rev(git_refs.HEAD) in args:
                if "--count" in args:
                    return [str(len(upstream_gain))]
                return list(upstream_gain)
            if self.PUB_ID in args:
                return [self.PUB_ID]
            return []

        proj._revlist = mock.MagicMock(side_effect=_revlist)
        return proj

    @staticmethod
    def _tracking_branch(
        name: str = "topic", merge: Optional[str] = "main"
    ) -> mock.MagicMock:
        """Return a branch tracking |merge| upstream, or nothing if None."""
        branch = mock.MagicMock()
        branch.name = name
        branch.merge = merge
        branch.LocalMerge = f"refs/remotes/origin/{merge}" if merge else None
        return branch

    def test_sync_local_half_materializes_a_fresh_project(self) -> None:
        """Test a project with an unborn HEAD is checked out by the command."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_synced_project(tempdir, head=None, branch="main")
            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf)

            self.assertTrue(syncbuf.Finish())
            proj._Reproject.assert_called_once_with(self.REVID, verbose=False)
            proj.work_git.DetachHead.assert_called_once_with(
                self.REVID,
                message=f"checkout: moving from main to {self.REVID}",
            )
            proj._Checkout.assert_not_called()
            proj._CopyAndLinkFiles.assert_called_once_with()

    def test_sync_local_half_detached_head_uses_the_command(self) -> None:
        """Test a detached HEAD is moved to the target by the command."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_synced_project(tempdir, head=self.HEAD_ID)
            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf)

            self.assertTrue(syncbuf.Finish())
            proj._Reproject.assert_called_once_with(self.REVID, verbose=False)
            proj.work_git.DetachHead.assert_called_once_with(
                self.REVID,
                message=f"checkout: moving from {self.HEAD_ID} to {self.REVID}",
            )
            proj._Checkout.assert_not_called()

    def test_sync_local_half_head_at_target_skips_the_command(self) -> None:
        """Test `repo sync -d` at the target only detaches HEAD."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_synced_project(
                tempdir, head=self.REVID, branch="topic"
            )
            syncbuf = project.SyncBuffer(proj.config, detach_head=True)
            proj.Sync_LocalHalf(syncbuf)

            self.assertTrue(syncbuf.Finish())
            proj._Reproject.assert_not_called()
            proj.work_git.DetachHead.assert_called_once()
            self.assertEqual(
                proj.work_git.DetachHead.call_args[0][0], self.REVID
            )

    def test_sync_local_half_command_failure_fails_the_project(self) -> None:
        """Test a failed command is reported and leaves the ref alone."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_synced_project(tempdir, head=self.HEAD_ID)
            proj._Reproject.side_effect = project.LocalSyncFail(
                "reprojectcmd exited with 1", project=proj.name
            )
            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf)

            self.assertFalse(syncbuf.Finish())
            self.assertEqual(len(syncbuf.errors), 1)
            self.assertIn("exited with 1", str(syncbuf.errors[0]))
            proj.work_git.DetachHead.assert_not_called()
            proj._CopyAndLinkFiles.assert_not_called()

    def test_sync_local_half_fast_forward_uses_the_command(self) -> None:
        """Test a branch behind the target is fast-forwarded by the command."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_synced_project(
                tempdir,
                head=self.HEAD_ID,
                branch="topic",
                upstream_gain=[self.REVID],
            )
            proj.GetBranch = mock.MagicMock(
                return_value=self._tracking_branch()
            )
            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf)

            self.assertTrue(syncbuf.Finish())
            proj._Reproject.assert_called_once_with(self.REVID, verbose=False)
            proj.work_git.UpdateRef.assert_called_once_with(
                git_refs.HEAD,
                self.REVID,
                old=self.HEAD_ID,
                message=f"merge {self.REVID}: Fast-forward",
            )
            proj._FastForward.assert_not_called()
            proj._CopyAndLinkFiles.assert_called_once_with()

    def test_sync_local_half_head_ahead_skips_the_command(self) -> None:
        """Test a published branch ahead of the target is left alone."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_synced_project(
                tempdir, head=self.HEAD_ID, branch="topic"
            )
            proj.GetBranch = mock.MagicMock(
                return_value=self._tracking_branch()
            )
            proj.work_git.merge_base.side_effect = error.GitError("no")
            proj.WasPublished = mock.MagicMock(return_value=self.PUB_ID)
            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf)

            self.assertTrue(syncbuf.Finish())
            proj._Reproject.assert_not_called()
            proj.work_git.UpdateRef.assert_not_called()
            proj._FastForward.assert_not_called()
            proj._CopyAndLinkFiles.assert_called_once_with()

    def test_sync_local_half_hard_reset_uses_the_command(self) -> None:
        """Test a branch whose commits upstream dropped is reset by it."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_synced_project(
                tempdir,
                head=self.HEAD_ID,
                branch="topic",
                upstream_gain=[self.REVID],
                local_changes=[f"{self.OTHER_ID} other@example.com"],
            )
            proj.GetBranch = mock.MagicMock(
                return_value=self._tracking_branch()
            )
            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf)

            self.assertTrue(syncbuf.Finish())
            proj._Reproject.assert_called_once_with(self.REVID, verbose=False)
            proj.work_git.UpdateRef.assert_called_once_with(
                git_refs.HEAD,
                self.REVID,
                old=self.HEAD_ID,
                message=f"reset: moving to {self.REVID}",
            )
            proj._ResetHard.assert_not_called()

    def test_sync_local_half_rebase_is_not_delegated(self) -> None:
        """Test a branch carrying the user's commits is rebased by Git."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_synced_project(
                tempdir,
                head=self.HEAD_ID,
                branch="topic",
                upstream_gain=[self.REVID],
                local_changes=[f"{self.OTHER_ID} me@example.com"],
            )
            proj.GetBranch = mock.MagicMock(
                return_value=self._tracking_branch()
            )
            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf)

            self.assertTrue(syncbuf.Finish())
            proj._Rebase.assert_called_once_with(
                upstream=f"{self.OTHER_ID}^1", onto=self.REVID
            )
            proj._Reproject.assert_not_called()
            proj.work_git.UpdateRef.assert_not_called()

    def test_sync_local_half_shallow_advance_skips_rebase_and_discard(
        self,
    ) -> None:
        """Shallow tracking branches reset cleanly without rebasing old base."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_synced_project(
                tempdir,
                head=self.HEAD_ID,
                branch="default",
                upstream_gain=[self.REVID],
            )
            proj.manifest.manifestProject.reproject_cmd = None
            proj.GetBranch = mock.MagicMock(
                return_value=self._tracking_branch(name="default", merge="main")
            )
            proj.work_git.merge_base.side_effect = error.GitError("shallow")
            proj.WasPublished = mock.MagicMock(return_value=None)
            proj._HasShallow = mock.MagicMock(return_value=True)
            proj._ReadShallowCommits = mock.MagicMock(
                return_value={self.HEAD_ID, self.REVID}
            )
            proj._pre_fetch_revid = self.HEAD_ID

            def _shallow_revlist(*args: Any, **kwargs: Any) -> List[str]:
                if kwargs.get("format"):
                    if project.not_rev(self.HEAD_ID) in args:
                        return []
                    return [f"{self.HEAD_ID} me@example.com"]
                if "--count" in args:
                    return ["1"]
                return [self.REVID]

            proj._revlist = mock.MagicMock(side_effect=_shallow_revlist)
            syncbuf = project.SyncBuffer(proj.config)
            syncbuf.out = io.StringIO()
            proj.Sync_LocalHalf(syncbuf)

            self.assertTrue(syncbuf.Finish())
            self.assertNotIn("discarding", syncbuf.out.getvalue())
            proj._Rebase.assert_not_called()
            proj._FastForward.assert_not_called()
            proj._ResetHard.assert_called_once_with(self.REVID)

    def test_sync_local_half_shallow_rebases_only_local_commits(self) -> None:
        """Shallow tracking branches still rebase genuine local commits."""
        local_id = "9999999999999999999999999999999999999999"
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_synced_project(
                tempdir,
                head=local_id,
                branch="topic",
                upstream_gain=[self.REVID],
            )
            proj.manifest.manifestProject.reproject_cmd = None
            proj.GetBranch = mock.MagicMock(
                return_value=self._tracking_branch(name="topic", merge="main")
            )
            proj.work_git.merge_base.side_effect = error.GitError("shallow")
            proj.WasPublished = mock.MagicMock(return_value=None)
            proj._HasShallow = mock.MagicMock(return_value=True)
            proj._ReadShallowCommits = mock.MagicMock(
                return_value={self.HEAD_ID, self.REVID}
            )
            proj._pre_fetch_revid = self.HEAD_ID

            def _shallow_revlist(*args: Any, **kwargs: Any) -> List[str]:
                if kwargs.get("format"):
                    if project.not_rev(self.HEAD_ID) in args:
                        return [f"{local_id} me@example.com"]
                    return [
                        f"{local_id} me@example.com",
                        f"{self.HEAD_ID} me@example.com",
                    ]
                if "--count" in args:
                    return ["1"]
                return [self.REVID]

            proj._revlist = mock.MagicMock(side_effect=_shallow_revlist)
            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf)

            self.assertTrue(syncbuf.Finish())
            proj._Rebase.assert_called_once_with(
                upstream=f"{local_id}^1", onto=self.REVID
            )
            proj._ResetHard.assert_not_called()

    def test_sync_local_half_rejects_a_nested_project(self) -> None:
        """Test a submodule or nested project fails before any checkout."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_synced_project(tempdir, head=self.HEAD_ID)
            proj.parent = mock.MagicMock()
            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf)

            self.assertFalse(syncbuf.Finish())
            self.assertIn("nested", str(syncbuf.errors[0]))
            proj._InitWorkTree.assert_not_called()
            proj._Reproject.assert_not_called()

    def test_sync_local_half_without_the_command_uses_git(self) -> None:
        """Test Git keeps doing the checkout when the command is not set."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_synced_project(tempdir, head=self.HEAD_ID)
            proj.manifest.manifestProject.reproject_cmd = None
            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf)

            self.assertTrue(syncbuf.Finish())
            proj._Checkout.assert_called_once_with(
                self.REVID, force_checkout=False, quiet=True
            )
            proj._Reproject.assert_not_called()
            proj.work_git.DetachHead.assert_not_called()

    def test_metaproject_never_uses_the_command(self) -> None:
        """Test .repo/manifests and .repo/repo are checked out by Git."""
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = _create_meta_project(tempdir)
            fakeproj.config.SetString("repo.reprojectcmd", "echo hi")
            fakeproj.config.SetBoolean("repo.uselocalgitdirs", True)
            self.assertFalse(fakeproj.UseReprojectCmd)

    def test_sync_reproject_cmd_requires_use_local_gitdirs(self) -> None:
        """Test that repo.reprojectcmd requires repo.uselocalgitdirs."""
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = _create_meta_project(tempdir)

            class DummyManifest:
                is_submanifest = False

                def GetDefaultGroupsStr(
                    self, with_platform: bool = False
                ) -> str:
                    return ""

            fakeproj.manifest = DummyManifest()

            fakeproj.config.SetString("repo.reprojectcmd", "echo hi")
            fakeproj.config.SetBoolean("repo.uselocalgitdirs", False)

            result = fakeproj.Sync(use_local_gitdirs=False)
            self.assertFalse(result)

    def test_get_revision_id_peels_tags_even_with_all_refs(self) -> None:
        """Test GetRevisionId resolves tags via ResolveCommit, not all_refs."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = _create_mock_project(tempdir, use_local_gitdirs=True)
            proj.revisionId = None
            mock_remote = mock.MagicMock()
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)
            proj.bare_git.ResolveCommit.return_value = self.REVID

            # Branch ref in all_refs returns cached commit SHA directly.
            proj.revisionExpr = "main"
            mock_remote.ToLocal.return_value = "refs/remotes/origin/main"
            all_refs = {
                "refs/remotes/origin/main": self.HEAD_ID,
                "refs/tags/v1.0": self.OTHER_ID,
            }
            self.assertEqual(proj.GetRevisionId(all_refs), self.HEAD_ID)
            proj.bare_git.ResolveCommit.assert_not_called()

            # Tag ref in all_refs may be an annotated tag object SHA, so it
            # must fall through to ResolveCommit to peel to a commit SHA.
            proj.revisionExpr = "refs/tags/v1.0"
            mock_remote.ToLocal.return_value = "refs/tags/v1.0"
            self.assertEqual(proj.GetRevisionId(all_refs), self.REVID)
            proj.bare_git.ResolveCommit.assert_called_once_with(
                "refs/tags/v1.0"
            )

            # GetCommitRevisionId skips _allrefs for tags and pinned revisionId.
            with mock.patch.object(
                project.Project, "_allrefs", new_callable=mock.PropertyMock
            ) as mock_allrefs:
                proj.bare_git.ResolveCommit.reset_mock()
                self.assertEqual(proj.GetCommitRevisionId(), self.REVID)
                mock_allrefs.assert_not_called()
                proj.bare_git.ResolveCommit.assert_called_once_with(
                    "refs/tags/v1.0"
                )

                proj.revisionId = self.HEAD_ID
                proj.bare_git.ResolveCommit.reset_mock()
                self.assertEqual(proj.GetCommitRevisionId(), self.HEAD_ID)
                mock_allrefs.assert_not_called()
                proj.bare_git.ResolveCommit.assert_not_called()

    def test_reproject_traces_execution(self) -> None:
        """Test _Reproject traces execution and propagates trace OSError."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            with mock.patch.object(repo_trace, "Trace") as mock_trace:
                self._reproject(proj)

            mock_trace.assert_called_once_with(
                "reprojectcmd %s %s (REPO_PATH=%s REPO_TREV=%s)",
                proj.gitdir,
                "echo reproject",
                proj.relpath,
                self.REVID,
            )

            with mock.patch.object(
                git_command, "GitCommand", side_effect=self._git_command()
            ), mock.patch.object(
                repo_trace, "Trace", side_effect=OSError("trace disk full")
            ), mock.patch.object(
                subprocess, "run"
            ) as mock_run:
                with self.assertRaises(OSError):
                    proj._Reproject(self.REVID)
                mock_run.assert_not_called()

    def test_reproject_refreshes_config_cache_even_on_failure(self) -> None:
        """Test _Reproject refreshes GitConfig even if reprojectcmd fails."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.config = git_config.GitConfig.ForRepository(
                gitdir=os.path.join(tempdir, ".git")
            )
            proj.config.SetBoolean("custom.reprojected", False)

            def _fail_after_edit(*_args: Any, **_kwargs: Any) -> mock.MagicMock:
                with open(proj.config.file, "w", encoding="utf-8") as fp:
                    fp.write("[custom]\n\treprojected = true\n")
                return mock.MagicMock(returncode=1, stdout="failed\n")

            with mock.patch.object(
                git_command, "GitCommand", side_effect=self._git_command()
            ), mock.patch.object(
                subprocess, "run", side_effect=_fail_after_edit
            ):
                with self.assertRaises(project.LocalSyncFail):
                    proj._Reproject(self.REVID)

            self.assertTrue(proj.config.GetBoolean("custom.reprojected"))

    def test_reproject_missing_head_tree_keeps_symmetric_head_oid(
        self,
    ) -> None:
        """Born HEAD with missing HEAD^{tree} still compares HEAD cleanly."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir)
            proj.work_git.GetHead.return_value = "refs/heads/main"

            def _rev_parse(*args: str, **_kwargs: Any) -> str:
                if "HEAD^{tree}" in args:
                    raise error.GitError("missing tree object")
                return self.HEAD_ID

            proj.work_git.rev_parse.side_effect = _rev_parse
            mock_run = self._reproject(proj)
            mock_run.assert_called_once()

    def test_get_revision_id_reuses_loaded_bare_ref(self) -> None:
        """Test GetRevisionId reuses warm bare_ref and peels tag revisions."""
        with utils_for_test.TempGitTree() as tempdir:
            subprocess.run(
                [
                    "git",
                    "-C",
                    tempdir,
                    "commit",
                    "--allow-empty",
                    "-q",
                    "-m",
                    "init",
                ],
                check=True,
            )
            commit_sha = subprocess.check_output(
                ["git", "-C", tempdir, "rev-parse", "HEAD"], text=True
            ).strip()
            subprocess.run(
                [
                    "git",
                    "-C",
                    tempdir,
                    "update-ref",
                    "refs/remotes/origin/main",
                    commit_sha,
                ],
                check=True,
            )
            subprocess.run(
                [
                    "git",
                    "-C",
                    tempdir,
                    "tag",
                    "-a",
                    "-m",
                    "tag v1.0",
                    "v1.0",
                    commit_sha,
                ],
                check=True,
            )
            tag_sha = subprocess.check_output(
                ["git", "-C", tempdir, "rev-parse", "refs/tags/v1.0"], text=True
            ).strip()
            subprocess.run(
                [
                    "git",
                    "-C",
                    tempdir,
                    "update-ref",
                    "refs/remotes/origin/tags/v1.0",
                    tag_sha,
                ],
                check=True,
            )

            proj = _create_mock_project(tempdir, use_local_gitdirs=True)
            proj.revisionId = None
            mock_remote = mock.MagicMock()
            proj.GetRemote = mock.MagicMock(return_value=mock_remote)
            proj.bare_git.ResolveCommit.return_value = commit_sha

            # Warm bare_ref via public API.
            self.assertEqual(
                proj.bare_ref.all["refs/remotes/origin/main"], commit_sha
            )

            proj.revisionExpr = "main"
            mock_remote.ToLocal.return_value = "refs/remotes/origin/main"
            self.assertEqual(proj.GetRevisionId(), commit_sha)
            proj.bare_git.ResolveCommit.assert_not_called()

            proj.revisionExpr = "refs/tags/v1.0"
            mock_remote.ToLocal.return_value = "refs/tags/v1.0"
            self.assertEqual(proj.GetRevisionId(), commit_sha)
            proj.bare_git.ResolveCommit.assert_called_once_with(
                "refs/tags/v1.0"
            )

            # Custom refspec mapping refs/tags/* elsewhere still peels tags.
            proj.bare_git.ResolveCommit.reset_mock()
            mock_remote.ToLocal.return_value = "refs/remotes/origin/tags/v1.0"
            self.assertEqual(proj.GetRevisionId(), commit_sha)
            proj.bare_git.ResolveCommit.assert_called_once_with(
                "refs/remotes/origin/tags/v1.0"
            )


class ReprojectCmdGitTests(unittest.TestCase):
    """Tests running the reprojectcmd contract against a real Git checkout."""

    READ_TREE = "git -C $REPO_PATH read-tree -m -u $REPO_TREV"

    @staticmethod
    def _git(cwd: str, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", cwd] + list(args),
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        ).stdout.rstrip("\n")

    def _make_client(
        self, topdir: str, reproject_cmd: Optional[str]
    ) -> Tuple[project.Project, str]:
        """Set up a fetched, never checked out project under |topdir|.

        Returns:
            The project and the commit its manifest revision names.
        """
        # A remote holding the history the project fetches.
        remote = os.path.join(topdir, "remote")
        os.mkdir(remote)
        self._git(remote, "init", "-q")
        self._git(remote, "symbolic-ref", "HEAD", "refs/heads/main")
        for msg, files in (
            ("one", {"one.txt": "one\n", "keep.txt": "keep\n"}),
            ("two", {"one.txt": "one, revised\n", "two.txt": "two\n"}),
        ):
            for name, content in files.items():
                with open(os.path.join(remote, name), "w") as fp:
                    fp.write(content)
                self._git(remote, "add", name)
            self._git(
                remote,
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "-q",
                "-m",
                msg,
            )
        revid = self._git(remote, "rev-parse", "HEAD")

        # The project as repo.fetchcmd leaves it: objects fetched, HEAD on an
        # unborn branch, nothing in the index or the worktree.
        worktree = os.path.join(topdir, "proj")
        os.mkdir(worktree)
        self._git(worktree, "init", "-q")
        self._git(worktree, "symbolic-ref", "HEAD", "refs/heads/main")
        self._git(worktree, "fetch", "-q", remote, "refs/heads/main")

        manifest = mock.MagicMock()
        manifest.manifestProject.use_local_gitdirs = True
        manifest.manifestProject.reproject_cmd = reproject_cmd
        manifest.UseLocalGitDirs = True
        manifest.IsMirror = False
        manifest.is_multimanifest = False
        manifest.topdir = topdir
        manifest.path_prefix = ""
        manifest.globalConfig = None

        remote_spec = mock.MagicMock()
        remote_spec.name = "origin"
        remote_spec.url = remote

        proj = project.Project(
            manifest=manifest,
            name="proj",
            remote=remote_spec,
            gitdir=os.path.join(worktree, ".git"),
            objdir=os.path.join(worktree, ".git"),
            worktree=worktree,
            relpath="proj",
            revisionExpr="main",
            revisionId=revid,
        )
        proj._Checkout = mock.MagicMock(
            side_effect=AssertionError("Git must not do the checkout")
        )
        return proj, revid

    def _sync(self, proj: project.Project) -> Tuple[bool, List[Any]]:
        """Run Sync_LocalHalf; return whether it succeeded and its errors."""
        syncbuf = project.SyncBuffer(proj.config)
        proj.Sync_LocalHalf(syncbuf)
        return syncbuf.Finish(), syncbuf.errors

    def _step_back(self, proj: project.Project, revid: str) -> str:
        """Put the project cleanly at the commit before |revid|, with Git."""
        parent = self._git(proj.worktree, "rev-parse", revid + "~1")
        self._git(proj.worktree, "update-ref", "--no-deref", "HEAD", parent)
        self._git(proj.worktree, "read-tree", "-u", "--reset", "HEAD")
        return parent

    def test_sync_local_half_checks_out_a_fresh_project(self) -> None:
        """Test the read-tree command materializes a project like Git would."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as topdir:
            marker = os.path.join(topdir, "ran")
            proj, revid = self._make_client(
                topdir, f"{self.READ_TREE} && touch {marker}"
            )
            worktree = proj.worktree

            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf)
            self.assertTrue(syncbuf.Finish(), syncbuf.errors)

            self.assertTrue(os.path.exists(marker))
            self.assertEqual(self._git(worktree, "rev-parse", "HEAD"), revid)
            with self.assertRaises(subprocess.CalledProcessError):
                self._git(worktree, "symbolic-ref", "-q", "HEAD")
            self.assertEqual(self._git(worktree, "status", "--porcelain"), "")
            with open(os.path.join(worktree, "one.txt")) as fp:
                self.assertEqual(fp.read(), "one, revised\n")
            with open(os.path.join(worktree, "two.txt")) as fp:
                self.assertEqual(fp.read(), "two\n")

            # Syncing again finds HEAD at the target and leaves it alone.
            os.remove(marker)
            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf)
            self.assertTrue(syncbuf.Finish(), syncbuf.errors)
            self.assertFalse(os.path.exists(marker))
            self.assertEqual(self._git(worktree, "rev-parse", "HEAD"), revid)

    def test_sync_local_half_leaves_an_untracked_file_in_the_way_alone(
        self,
    ) -> None:
        """Test an untracked file the target adds fails without any change."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as topdir:
            proj, revid = self._make_client(topdir, self.READ_TREE)
            worktree = proj.worktree
            with open(os.path.join(worktree, "two.txt"), "w") as fp:
                fp.write("mine\n")

            clean, errors = self._sync(proj)
            self.assertFalse(clean)
            self.assertIn("two.txt", str(errors[0]))

            self.assertEqual(
                self._git(worktree, "symbolic-ref", "HEAD"), "refs/heads/main"
            )
            self.assertEqual(sorted(os.listdir(worktree)), [".git", "two.txt"])
            with open(os.path.join(worktree, "two.txt")) as fp:
                self.assertEqual(fp.read(), "mine\n")

    def test_sync_local_half_keeps_local_changes_out_of_the_way(self) -> None:
        """Test edits and untracked files the target leaves alone survive."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as topdir:
            proj, revid = self._make_client(topdir, self.READ_TREE)
            worktree = proj.worktree
            self.assertTrue(self._sync(proj)[0])
            self._step_back(proj, revid)
            with open(os.path.join(worktree, "keep.txt"), "w") as fp:
                fp.write("edited\n")
            with open(os.path.join(worktree, "junk"), "w") as fp:
                fp.write("junk\n")

            clean, errors = self._sync(proj)
            self.assertTrue(clean, errors)

            self.assertEqual(self._git(worktree, "rev-parse", "HEAD"), revid)
            with open(os.path.join(worktree, "one.txt")) as fp:
                self.assertEqual(fp.read(), "one, revised\n")
            with open(os.path.join(worktree, "keep.txt")) as fp:
                self.assertEqual(fp.read(), "edited\n")
            self.assertEqual(
                self._git(worktree, "status", "--porcelain").splitlines(),
                [" M keep.txt", "?? junk"],
            )

    def test_sync_local_half_rejects_a_local_change_in_the_way(self) -> None:
        """Test an edit to a file the target changes fails without a change."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as topdir:
            proj, revid = self._make_client(topdir, self.READ_TREE)
            worktree = proj.worktree
            self.assertTrue(self._sync(proj)[0])
            parent = self._step_back(proj, revid)
            with open(os.path.join(worktree, "one.txt"), "w") as fp:
                fp.write("edited\n")

            clean, errors = self._sync(proj)
            self.assertFalse(clean)
            self.assertIn("one.txt", str(errors[0]))

            self.assertEqual(self._git(worktree, "rev-parse", "HEAD"), parent)
            with open(os.path.join(worktree, "one.txt")) as fp:
                self.assertEqual(fp.read(), "edited\n")
            self.assertNotIn("two.txt", os.listdir(worktree))

    def test_sync_local_half_rejects_a_command_that_moves_head(self) -> None:
        """Test a command that writes HEAD fails the postcondition."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as topdir:
            proj, revid = self._make_client(
                topdir,
                f"{self.READ_TREE} && git -C $REPO_PATH update-ref "
                "--no-deref HEAD $REPO_TREV",
            )
            syncbuf = project.SyncBuffer(proj.config)
            proj.Sync_LocalHalf(syncbuf)
            self.assertFalse(syncbuf.Finish())
            self.assertIn("moved HEAD", str(syncbuf.errors[0]))

    def test_sync_local_half_rejects_staged_changes(self) -> None:
        """Test a staged change fails before the command runs."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as topdir:
            proj, revid = self._make_client(topdir, self.READ_TREE)
            worktree = proj.worktree
            self.assertTrue(self._sync(proj)[0])
            self._step_back(proj, revid)
            with open(os.path.join(worktree, "keep.txt"), "w") as fp:
                fp.write("staged\n")
            self._git(worktree, "add", "keep.txt")

            clean, errors = self._sync(proj)
            self.assertFalse(clean)
            self.assertIn("staged changes", str(errors[0]))
            self.assertIn("keep.txt", str(errors[0]))

    def test_sync_local_half_rejects_a_command_that_moves_branch_tip(
        self,
    ) -> None:
        """Test a command that moves the branch commit fails postcondition."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as topdir:
            proj, revid = self._make_client(
                topdir,
                f"{self.READ_TREE} && git -C $REPO_PATH update-ref "
                "refs/heads/main $REPO_TREV",
            )
            clean, errors = self._sync(proj)
            self.assertFalse(clean)
            self.assertIn("moved HEAD", str(errors[0]))

    def test_sync_local_half_keeps_local_changes_on_tracking_branch(
        self,
    ) -> None:
        """Test benign edits survive fast-forward on a tracking branch."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as topdir:
            proj, revid = self._make_client(topdir, self.READ_TREE)
            worktree = proj.worktree
            self.assertTrue(self._sync(proj)[0])
            parent = self._step_back(proj, revid)
            self._git(worktree, "checkout", "-q", "-b", "main", parent)
            self._git(worktree, "config", "branch.main.remote", "origin")
            self._git(
                worktree, "config", "branch.main.merge", "refs/heads/main"
            )
            with open(os.path.join(worktree, "keep.txt"), "w") as fp:
                fp.write("edited\n")
            with open(os.path.join(worktree, "junk"), "w") as fp:
                fp.write("junk\n")

            clean, errors = self._sync(proj)
            self.assertTrue(clean, errors)

            self.assertEqual(self._git(worktree, "rev-parse", "HEAD"), revid)
            with open(os.path.join(worktree, "one.txt")) as fp:
                self.assertEqual(fp.read(), "one, revised\n")
            with open(os.path.join(worktree, "keep.txt")) as fp:
                self.assertEqual(fp.read(), "edited\n")
            self.assertEqual(
                self._git(worktree, "status", "--porcelain").splitlines(),
                [" M keep.txt", "?? junk"],
            )

    def test_sync_local_half_checks_out_an_annotated_tag(self) -> None:
        """Test Sync_LocalHalf peels an annotated tag to its commit SHA."""
        with tempfile.TemporaryDirectory(prefix="repo-tests") as topdir:
            marker = os.path.join(topdir, "ran")
            proj, revid = self._make_client(
                topdir, f"{self.READ_TREE} && touch {marker}"
            )
            remote = proj.remote.url
            worktree = proj.worktree
            self._git(
                remote,
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "tag",
                "-a",
                "-m",
                "release v1.0",
                "v1.0",
                "HEAD",
            )
            self._git(
                worktree, "fetch", "-q", remote, "refs/tags/v1.0:refs/tags/v1.0"
            )
            proj.revisionExpr = "refs/tags/v1.0"
            proj.revisionId = None

            clean, errors = self._sync(proj)
            self.assertTrue(clean, errors)
            self.assertTrue(os.path.exists(marker))
            self.assertEqual(self._git(worktree, "rev-parse", "HEAD"), revid)

            # Syncing a second time sees HEAD == revid and skips reprojectcmd.
            os.remove(marker)
            clean, errors = self._sync(proj)
            self.assertTrue(clean, errors)
            self.assertFalse(os.path.exists(marker))

    def test_sync_local_half_rejects_staged_changes_on_unborn_head(
        self,
    ) -> None:
        """Test real staged file on unborn HEAD is rejected before reproject."""
        with tempfile.TemporaryDirectory() as topdir:
            proj, _ = self._make_client(topdir, self.READ_TREE)
            staged_path = os.path.join(proj.worktree, "staged.txt")
            with open(staged_path, "w", encoding="utf-8") as fp:
                fp.write("staged\n")
            self._git(proj.worktree, "add", "staged.txt")

            clean, errors = self._sync(proj)
            self.assertFalse(clean)
            self.assertTrue(
                any("staged.txt" in str(err) for err in errors), errors
            )

    def test_reproject_unborn_empty_skips_redundant_git_checks(self) -> None:
        """Clean unborn files-backend checkout runs zero GitCommand checks."""
        with tempfile.TemporaryDirectory() as topdir, mock.patch.dict(
            os.environ, {"GIT_DEFAULT_REF_FORMAT": "files"}
        ):
            proj, revid = self._make_client(topdir, self.READ_TREE)
            seen_cmds: List[List[str]] = []

            class SpyGitCommand(git_command.GitCommand):
                def __init__(
                    self,
                    proj_arg: Any,
                    cmdv: List[str],
                    *args: Any,
                    **kwargs: Any,
                ) -> None:
                    seen_cmds.append(list(cmdv))
                    super().__init__(proj_arg, cmdv, *args, **kwargs)

            with mock.patch.object(git_command, "GitCommand", SpyGitCommand):
                proj._Reproject(revid)

            self.assertEqual([], seen_cmds)


class DownloadPatchSetTests(unittest.TestCase):
    """Tests for Project.DownloadPatchSet."""

    def setUp(self) -> None:
        self.proj = mock.MagicMock()
        self.proj.GetRevisionId.return_value = "base_rev_123"
        self.proj.bare_git.rev_parse.return_value = "commit_sha_456"
        mock_remote = mock.MagicMock()
        mock_remote.name = "origin"
        self.proj.GetRemote.return_value = mock_remote

    def test_download_patch_set_with_no_filter_and_no_tags(self) -> None:
        """Test DownloadPatchSet includes --no-filter and --no-tags."""
        with mock.patch.object(
            git_command, "git_require", return_value=True
        ) as mock_git_require:
            with mock.patch.object(git_command, "GitCommand") as mock_git_cmd:
                mock_cmd_instance = mock.MagicMock()
                mock_cmd_instance.Wait.return_value = 0
                mock_git_cmd.return_value = mock_cmd_instance

                dl = project.Project.DownloadPatchSet(self.proj, 12345, 2)

                mock_git_require.assert_called_once_with((2, 17, 0))
                mock_git_cmd.assert_called_once_with(
                    self.proj,
                    [
                        "fetch",
                        "--no-filter",
                        "--no-tags",
                        "origin",
                        "refs/changes/45/12345/2",
                    ],
                    bare=True,
                    verify_command=True,
                )
                self.assertEqual(dl.change_id, 12345)
                self.assertEqual(dl.ps_id, 2)
                self.assertEqual(dl.commit, "commit_sha_456")

    def test_download_patch_set_legacy_git_omits_no_filter(self) -> None:
        """Test DownloadPatchSet omits --no-filter on git < 2.17."""
        with mock.patch.object(git_command, "git_require", return_value=False):
            with mock.patch.object(git_command, "GitCommand") as mock_git_cmd:
                mock_cmd_instance = mock.MagicMock()
                mock_cmd_instance.Wait.return_value = 0
                mock_git_cmd.return_value = mock_cmd_instance

                dl = project.Project.DownloadPatchSet(self.proj, 54321, 1)

                mock_git_cmd.assert_called_once_with(
                    self.proj,
                    ["fetch", "--no-tags", "origin", "refs/changes/21/54321/1"],
                    bare=True,
                    verify_command=True,
                )
                self.assertEqual(dl.change_id, 54321)
                self.assertEqual(dl.ps_id, 1)


class InitGitDirConfigTests(unittest.TestCase):
    """Tests for _InitGitDir template handling."""

    def _make_uninitialized_project(
        self,
        topdir: str,
        global_config: Optional[git_config.GitConfig] = None,
        clone_depth: Optional[int] = None,
    ) -> project.Project:
        worktree = os.path.join(topdir, "proj")
        gitdir = os.path.join(worktree, ".git")
        manifest = mock.MagicMock()
        manifest.IsMirror = False
        manifest.EnableGitLfs = False
        manifest.is_multimanifest = False
        manifest.topdir = topdir
        manifest.path_prefix = ""
        manifest.globalConfig = global_config
        manifest.manifestProject.reference = ""
        manifest.manifestProject.depth = None
        manifest.manifestProject.config.Has.return_value = False

        remote_spec = project.RemoteSpec(
            "origin",
            url="https://example.com/platform/proj",
            review="https://review.example.com",
        )
        return project.Project(
            manifest=manifest,
            name="platform/proj",
            remote=remote_spec,
            gitdir=gitdir,
            objdir=gitdir,
            worktree=worktree,
            relpath="proj",
            revisionExpr="main",
            revisionId=None,
            clone_depth=clone_depth,
        )

    def test_init_git_dir_skips_default_templates(self) -> None:
        """Default init passes --template= and respects quiet flag."""
        with tempfile.TemporaryDirectory() as topdir, mock.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.path.join(topdir, "empty_gitconfig"),
            },
            clear=False,
        ):
            os.environ.pop("GIT_TEMPLATE_DIR", None)
            os.environ.pop("GIT_CONFIG_PARAMETERS", None)
            os.environ.pop("GIT_CONFIG_COUNT", None)
            proj = self._make_uninitialized_project(topdir, clone_depth=1)
            seen_cmds: List[List[str]] = []

            class SpyGitCommand(git_command.GitCommand):
                def __init__(
                    self,
                    proj_arg: Any,
                    cmdv: List[str],
                    *args: Any,
                    **kwargs: Any,
                ) -> None:
                    seen_cmds.append(list(cmdv))
                    super().__init__(proj_arg, cmdv, *args, **kwargs)

            with mock.patch.object(git_command, "GitCommand", SpyGitCommand):
                with proj.config.BatchWrites():
                    proj._InitGitDir(quiet=True)
                    proj._InitRemote()

            init_cmds = [cmd for cmd in seen_cmds if cmd and cmd[0] == "init"]
            self.assertEqual([["init", "-q", "--template="]], init_cmds)
            self.assertFalse(
                any("--replace-all" in cmd for cmd in seen_cmds),
                f"Expected BatchWrites to avoid --replace-all, got {seen_cmds}",
            )
            self.assertFalse(
                any("core.bare" in cmd for cmd in seen_cmds),
                f"Expected local init to avoid core.bare config spawns: "
                f"{seen_cmds}",
            )
            reloaded = git_config.GitConfig.ForRepository(gitdir=proj.gitdir)
            fresh = reloaded._ReadGit()
            self.assertEqual(["false"], fresh.get("core.bare"))
            self.assertEqual(
                ["git-lfs smudge --skip -- %f"], fresh.get("filter.lfs.smudge")
            )
            self.assertEqual(
                ["git-lfs filter-process --skip"],
                fresh.get("filter.lfs.process"),
            )
            self.assertEqual(["false"], fresh.get("maintenance.auto"))
            self.assertEqual(["0"], fresh.get("gc.auto"))

            # Empty GIT_TEMPLATE_DIR="" also disables templates; quiet=False
            # omits -q.
            seen_cmds.clear()
            os.environ["GIT_TEMPLATE_DIR"] = ""
            proj2 = self._make_uninitialized_project(
                os.path.join(topdir, "sub"), clone_depth=1
            )
            with mock.patch.object(git_command, "GitCommand", SpyGitCommand):
                proj2._InitGitDir(quiet=False)
            init_cmds2 = [cmd for cmd in seen_cmds if cmd and cmd[0] == "init"]
            self.assertEqual([["init", "--template="]], init_cmds2)

    def test_init_git_dir_preserves_custom_template_dir(self) -> None:
        """Custom init.templatedir runs git init -q and strips sample hooks."""
        with tempfile.TemporaryDirectory() as topdir:
            tpl_dir = os.path.join(topdir, "tpl")
            os.makedirs(os.path.join(tpl_dir, "hooks"))
            with open(
                os.path.join(tpl_dir, "hooks", "pre-commit.sample"),
                "w",
                encoding="utf-8",
            ) as fp:
                fp.write("#!/bin/sh\n")
            with open(
                os.path.join(tpl_dir, "hooks", "post-checkout"),
                "w",
                encoding="utf-8",
            ) as fp:
                fp.write("#!/bin/sh\n")

            global_cfg_file = os.path.join(topdir, "gitconfig")
            global_cfg = git_config.GitConfig(global_cfg_file)
            global_cfg.SetString("init.templatedir", tpl_dir)

            proj = self._make_uninitialized_project(topdir, global_config=None)
            seen_cmds: List[List[str]] = []

            class SpyGitCommand(git_command.GitCommand):
                def __init__(
                    self,
                    proj_arg: Any,
                    cmdv: List[str],
                    *args: Any,
                    **kwargs: Any,
                ) -> None:
                    seen_cmds.append(list(cmdv))
                    super().__init__(proj_arg, cmdv, *args, **kwargs)

            with mock.patch.dict(
                os.environ,
                {
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": global_cfg_file,
                },
                clear=False,
            ):
                os.environ.pop("GIT_TEMPLATE_DIR", None)
                with mock.patch.object(
                    git_command, "GitCommand", SpyGitCommand
                ):
                    proj._InitGitDir(quiet=True)

            init_cmds = [cmd for cmd in seen_cmds if cmd and cmd[0] == "init"]
            self.assertEqual([["init", "-q"]], init_cmds)
            hooks_dir = os.path.join(proj.gitdir, "hooks")
            self.assertFalse(
                os.path.exists(os.path.join(hooks_dir, "pre-commit.sample"))
            )
            self.assertTrue(
                os.path.exists(os.path.join(hooks_dir, "post-checkout"))
            )

    def test_warm_and_seed_init_template_cache(self) -> None:
        """Warming in parent and seeding in worker avoids re-querying git."""
        with tempfile.TemporaryDirectory() as topdir, mock.patch.dict(
            project._INIT_TEMPLATE_CACHE, {}, clear=True
        ), mock.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.path.join(topdir, "empty_gitconfig"),
            },
            clear=False,
        ):
            os.environ.pop("GIT_TEMPLATE_DIR", None)
            os.environ.pop("GIT_CONFIG_PARAMETERS", None)
            os.environ.pop("GIT_CONFIG_COUNT", None)
            seen_cmds: List[List[str]] = []

            class SpyGitCommand(git_command.GitCommand):
                def __init__(
                    self,
                    proj_arg: Any,
                    cmdv: List[str],
                    *args: Any,
                    **kwargs: Any,
                ) -> None:
                    seen_cmds.append(list(cmdv))
                    super().__init__(proj_arg, cmdv, *args, **kwargs)

            with mock.patch.object(git_command, "GitCommand", SpyGitCommand):
                entry = project.Project.WarmInitTemplateCache()

            self.assertFalse(entry[1])
            self.assertEqual(
                [["config", "--get", "init.templatedir"]], seen_cmds
            )

            # Simulate a fresh spawn/forkserver worker seeded via InitWorker.
            seen_cmds.clear()
            project._INIT_TEMPLATE_CACHE.clear()
            project.Project.SeedInitTemplateCache(entry)
            proj = self._make_uninitialized_project(topdir, clone_depth=1)
            with mock.patch.object(git_command, "GitCommand", SpyGitCommand):
                proj._InitGitDir(quiet=True)

            tpl_cmds = [cmd for cmd in seen_cmds if "init.templatedir" in cmd]
            init_cmds = [cmd for cmd in seen_cmds if cmd and cmd[0] == "init"]
            self.assertEqual([], tpl_cmds)
            self.assertEqual([["init", "-q", "--template="]], init_cmds)

            # Seeding True omits --template= without querying git config.
            seen_cmds.clear()
            project._INIT_TEMPLATE_CACHE.clear()
            project.Project.SeedInitTemplateCache((entry[0], True))
            proj2 = self._make_uninitialized_project(
                os.path.join(topdir, "sub"), clone_depth=1
            )
            with mock.patch.object(git_command, "GitCommand", SpyGitCommand):
                proj2._InitGitDir(quiet=True)

            tpl_cmds2 = [cmd for cmd in seen_cmds if "init.templatedir" in cmd]
            init_cmds2 = [cmd for cmd in seen_cmds if cmd and cmd[0] == "init"]
            self.assertEqual([], tpl_cmds2)
            self.assertEqual([["init", "-q"]], init_cmds2)


class SparseCheckoutTests(unittest.TestCase):
    """Check sparse-checkout handling."""

    @unittest.skipUnless(
        git_command.git_require((2, 25, 0)),
        "git 2.25.0+ is required for sparse-checkout",
    )
    def test_configure_sparse_checkout_with_list(self) -> None:
        """Test configuring sparse-checkout with list of paths."""
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = FakeProject(tempdir)

            sparse_paths = ["src/backend", "src/shared"]
            fakeproj._ConfigureSparseCheckout = (
                project.Project._ConfigureSparseCheckout.__get__(
                    fakeproj, FakeProject
                )
            )
            fakeproj._ConfigureSparseCheckout(sparse_paths)

            result = fakeproj.work_git.sparse_checkout("list")
            paths = result.strip().split("\n")
            self.assertIn("src/backend", paths)
            self.assertIn("src/shared", paths)

    @unittest.skipUnless(
        git_command.git_require((2, 25, 0)),
        "git 2.25.0+ is required for sparse-checkout",
    )
    def test_configure_sparse_checkout_delimits_paths(self) -> None:
        """Paths go after `--` so a leading dash isn't read as an option."""
        proj = mock.MagicMock()
        project.Project._ConfigureSparseCheckout(proj, ["src/main", "docs"])

        self.assertEqual(
            [
                mock.call("init", "--cone"),
                mock.call("set", "--", "src/main", "docs"),
            ],
            proj.work_git.sparse_checkout.call_args_list,
        )

    @unittest.skipUnless(
        git_command.git_require((2, 25, 0)),
        "git 2.25.0+ is required for sparse-checkout",
    )
    def test_sparse_checkout_filters_worktree(self) -> None:
        """Test that sparse-checkout filters files from worktree."""
        with utils_for_test.TempGitTree() as tempdir:
            fakeproj = FakeProject(tempdir)

            os.makedirs(os.path.join(tempdir, "src/main"))
            os.makedirs(os.path.join(tempdir, "src/tests"))
            os.makedirs(os.path.join(tempdir, "docs"))

            with open(os.path.join(tempdir, "src/main/app.py"), "w") as f:
                f.write("print('Hello')\n")
            with open(os.path.join(tempdir, "src/tests/test.py"), "w") as f:
                f.write("def test(): pass\n")
            with open(os.path.join(tempdir, "docs/guide.md"), "w") as f:
                f.write("# Guide\n")

            fakeproj.work_git.add(".")
            fakeproj.work_git.commit("-mInitial commit")

            fakeproj._ConfigureSparseCheckout = (
                project.Project._ConfigureSparseCheckout.__get__(
                    fakeproj, FakeProject
                )
            )
            fakeproj._ConfigureSparseCheckout(["src/main", "docs"])

            fakeproj.work_git.read_tree("-mu", "HEAD")

            self.assertTrue(
                os.path.exists(os.path.join(tempdir, "src/main/app.py"))
            )
            self.assertTrue(
                os.path.exists(os.path.join(tempdir, "docs/guide.md"))
            )
            self.assertFalse(
                os.path.exists(os.path.join(tempdir, "src/tests/test.py"))
            )

    def _setup_git_worktree_project(
        self, tempdir: str, wtdir: str, sparse_paths: List[str]
    ) -> FakeProject:
        """Build a project checked out from a real repo via `git worktree`."""
        srcproj = FakeProject(tempdir)

        os.makedirs(os.path.join(tempdir, "src/main"))
        os.makedirs(os.path.join(tempdir, "src/tests"))

        with open(os.path.join(tempdir, "src/main/app.py"), "w") as f:
            f.write("print('Hello')\n")
        with open(os.path.join(tempdir, "src/tests/test.py"), "w") as f:
            f.write("def test(): pass\n")
        with open(os.path.join(tempdir, "README"), "w") as f:
            f.write("readme\n")
        with open(os.path.join(tempdir, "src/version.txt"), "w") as f:
            f.write("1.0\n")

        srcproj.work_git.add(".")
        srcproj.work_git.commit("-mInitial commit")
        revid = srcproj.work_git.rev_parse("HEAD").strip()

        # Resolve symlinks (e.g. /var -> /private/var on macOS) so the
        # worktree<->gitdir relative paths git records stay valid.
        worktree = os.path.join(os.path.realpath(wtdir), "proj")
        wtproj = FakeProject(
            worktree,
            gitdir=os.path.join(os.path.realpath(tempdir), ".git"),
        )
        wtproj.sparse_paths = sparse_paths
        wtproj.GetRevisionId = lambda: revid
        wtproj._InitMRef = lambda: None
        wtproj._ConfigureSparseCheckout = (
            project.Project._ConfigureSparseCheckout.__get__(
                wtproj, FakeProject
            )
        )
        wtproj._InitGitWorktree = project.Project._InitGitWorktree.__get__(
            wtproj, FakeProject
        )
        return wtproj

    @unittest.skipUnless(
        git_command.git_require((2, 25, 0)),
        "git 2.25.0+ is required for sparse-checkout",
    )
    def test_init_git_worktree_applies_sparse_checkout(self) -> None:
        """Test that git-worktree checkouts honor sparse-path."""
        with utils_for_test.TempGitTree() as tempdir:
            with tempfile.TemporaryDirectory() as wtdir:
                wtproj = self._setup_git_worktree_project(
                    tempdir, wtdir, ["src/main"]
                )
                worktree = wtproj.worktree

                wtproj._InitGitWorktree()

                self.assertTrue(
                    os.path.exists(os.path.join(worktree, "src/main/app.py"))
                )
                self.assertFalse(
                    os.path.exists(os.path.join(worktree, "src/tests/test.py"))
                )
                # Cone mode also keeps the files directly in the top-level
                # directory and in each leading directory of a sparse-path.
                self.assertTrue(
                    os.path.exists(os.path.join(worktree, "README"))
                )
                self.assertTrue(
                    os.path.exists(os.path.join(worktree, "src/version.txt"))
                )

    @unittest.skipUnless(
        git_command.git_require((2, 25, 0)),
        "git 2.25.0+ is required for sparse-checkout",
    )
    def test_init_git_worktree_rolls_back_on_sparse_failure(self) -> None:
        """A failed sparse checkout leaves nothing for the next sync to trip
        over."""
        with utils_for_test.TempGitTree() as tempdir:
            with tempfile.TemporaryDirectory() as wtdir:
                wtproj = self._setup_git_worktree_project(
                    tempdir, wtdir, ["src/main"]
                )
                worktree = wtproj.worktree

                # Fail after `worktree add` has registered and locked the
                # worktree, which is what makes the cleanup non-trivial.
                wtproj._ConfigureSparseCheckout = mock.MagicMock(
                    side_effect=error.GitError("sparse-checkout failed")
                )
                # assertRaisesRegex, not assertRaises: `bare_git.worktree`
                # raises GitError too, so a bare check could not tell the
                # original failure from one thrown by the cleanup itself.
                with self.assertRaisesRegex(
                    error.GitError, "sparse-checkout failed"
                ):
                    wtproj._InitGitWorktree()

                # Nothing is left behind: no half-populated tree, and no
                # locked registration pointing at it.
                self.assertFalse(os.path.exists(worktree))
                self.assertNotIn(
                    worktree, wtproj.bare_git.worktree("list", "--porcelain")
                )

                # The whole point of rolling back: the next sync recovers on
                # its own, without the user cleaning up by hand.
                wtproj._ConfigureSparseCheckout = (
                    project.Project._ConfigureSparseCheckout.__get__(
                        wtproj, FakeProject
                    )
                )
                wtproj._InitGitWorktree()

                self.assertTrue(
                    os.path.exists(os.path.join(worktree, "src/main/app.py"))
                )
                self.assertFalse(
                    os.path.exists(os.path.join(worktree, "src/tests/test.py"))
                )

    @unittest.skipUnless(
        git_command.git_require((2, 25, 0)),
        "git 2.25.0+ is required for sparse-checkout",
    )
    def test_init_git_worktree_rolls_back_a_populated_worktree(self) -> None:
        """Rollback also handles a failure after files were written."""
        with utils_for_test.TempGitTree() as tempdir:
            with tempfile.TemporaryDirectory() as wtdir:
                wtproj = self._setup_git_worktree_project(
                    tempdir, wtdir, ["src/main"]
                )
                worktree = wtproj.worktree

                # Fail *after* dirtying the worktree.  This is the case
                # `worktree remove --force --force` exists for: a plain
                # remove refuses to discard a non-empty tree.
                def populate_then_fail(_paths: List[str]) -> None:
                    with open(os.path.join(worktree, "stray.txt"), "w") as fp:
                        fp.write("half written\n")
                    raise error.GitError("sparse-checkout failed")

                wtproj._ConfigureSparseCheckout = populate_then_fail
                with self.assertRaisesRegex(
                    error.GitError, "sparse-checkout failed"
                ):
                    wtproj._InitGitWorktree()

                self.assertFalse(os.path.exists(worktree))

    @unittest.skipUnless(
        git_command.git_require((2, 25, 0)),
        "git 2.25.0+ is required for sparse-checkout",
    )
    def test_init_git_worktree_rolls_back_on_interrupt(self) -> None:
        """Ctrl-C unwinds too, not just ordinary errors."""
        with utils_for_test.TempGitTree() as tempdir:
            with tempfile.TemporaryDirectory() as wtdir:
                wtproj = self._setup_git_worktree_project(
                    tempdir, wtdir, ["src/main"]
                )
                worktree = wtproj.worktree

                # A blob:none checkout can spend minutes fetching, so an
                # interrupt here is the likeliest failure of all -- and
                # KeyboardInterrupt is a BaseException, not an Exception.
                wtproj._ConfigureSparseCheckout = mock.MagicMock(
                    side_effect=KeyboardInterrupt()
                )
                with self.assertRaises(KeyboardInterrupt):
                    wtproj._InitGitWorktree()

                self.assertFalse(os.path.exists(worktree))

    @unittest.skipUnless(
        git_command.git_require((2, 25, 0)),
        "git 2.25.0+ is required for sparse-checkout",
    )
    def test_init_git_worktree_cleanup_failure_keeps_original_error(
        self,
    ) -> None:
        """A failing rollback warns but never hides why the sync failed."""
        with utils_for_test.TempGitTree() as tempdir:
            with tempfile.TemporaryDirectory() as wtdir:
                wtproj = self._setup_git_worktree_project(
                    tempdir, wtdir, ["src/main"]
                )
                wtproj._ConfigureSparseCheckout = mock.MagicMock(
                    side_effect=error.GitError("sparse-checkout failed")
                )

                real_worktree = wtproj.bare_git.worktree

                def failing_worktree(*args: str) -> str:
                    if args and args[0] == "remove":
                        raise error.GitError("worktree remove failed")
                    return real_worktree(*args)

                wtproj.bare_git.worktree = failing_worktree

                with mock.patch.object(project, "logger") as logger_mock:
                    # The original error survives, not the cleanup's.
                    with self.assertRaisesRegex(
                        error.GitError, "sparse-checkout failed"
                    ):
                        wtproj._InitGitWorktree()

                logger_mock.warning.assert_called_once()

    def _setup_work_tree_project(
        self, tempdir: str, wtdir: str, sparse_paths: List[str]
    ) -> FakeProject:
        """Build a project whose .git symlinks to an existing gitdir."""
        srcproj = FakeProject(tempdir)

        os.makedirs(os.path.join(tempdir, "src/main"))
        os.makedirs(os.path.join(tempdir, "src/tests"))
        with open(os.path.join(tempdir, "src/main/app.py"), "w") as f:
            f.write("print('Hello')\n")
        with open(os.path.join(tempdir, "src/tests/test.py"), "w") as f:
            f.write("def test(): pass\n")

        srcproj.work_git.add(".")
        srcproj.work_git.commit("-mInitial commit")
        revid = srcproj.work_git.rev_parse("HEAD").strip()

        # Resolve symlinks (e.g. /var -> /private/var on macOS) so the
        # worktree<->gitdir paths git records stay valid.
        worktree = os.path.join(os.path.realpath(wtdir), "proj")
        os.makedirs(worktree)
        gitdir = os.path.join(os.path.realpath(tempdir), ".git")

        proj = FakeProject(worktree, gitdir=gitdir)
        proj.sparse_paths = sparse_paths
        proj.parent = None
        proj.use_git_worktrees = False
        proj.manifest = mock.MagicMock()
        proj.GetRevisionId = lambda: revid
        proj._CopyAndLinkFiles = lambda: None
        proj._createDotGit = lambda dotgit: platform_utils.symlink(
            os.path.relpath(gitdir, worktree), dotgit
        )
        proj._ConfigureSparseCheckout = (
            project.Project._ConfigureSparseCheckout.__get__(proj, FakeProject)
        )
        proj._IsSparseCheckoutConfigured = (
            project.Project._IsSparseCheckoutConfigured.__get__(
                proj, FakeProject
            )
        )
        proj._InitWorkTree = project.Project._InitWorkTree.__get__(
            proj, FakeProject
        )
        return proj

    @unittest.skipUnless(
        git_command.git_require((2, 25, 0)),
        "git 2.25.0+ is required for sparse-checkout",
    )
    def test_init_work_tree_applies_sparse_checkout(self) -> None:
        """Test that plain (non-worktree) checkouts honor sparse-path."""
        with utils_for_test.TempGitTree() as tempdir:
            with tempfile.TemporaryDirectory() as wtdir:
                proj = self._setup_work_tree_project(
                    tempdir, wtdir, ["src/main"]
                )

                proj._InitWorkTree()

                self.assertTrue(
                    os.path.exists(
                        os.path.join(proj.worktree, "src/main/app.py")
                    )
                )
                self.assertFalse(
                    os.path.exists(
                        os.path.join(proj.worktree, "src/tests/test.py")
                    )
                )

    @unittest.skipUnless(
        git_command.git_require((2, 25, 0)),
        "git 2.25.0+ is required for sparse-checkout",
    )
    def test_init_work_tree_disables_stale_sparse_checkout(self) -> None:
        """Dropping sparse-path restores a full checkout on the next sync."""
        with utils_for_test.TempGitTree() as tempdir:
            with tempfile.TemporaryDirectory() as wtdir:
                proj = self._setup_work_tree_project(
                    tempdir, wtdir, ["src/main"]
                )
                proj._InitWorkTree()
                self.assertFalse(
                    os.path.exists(
                        os.path.join(proj.worktree, "src/tests/test.py")
                    )
                )

                # The manifest drops <sparse-path> and the user removes the
                # checkout and syncs again.  The gitdir -- and the sparse
                # state git recorded in it -- outlives the worktree.
                shutil.rmtree(proj.worktree)
                os.makedirs(proj.worktree)
                proj.sparse_paths = []
                self.assertTrue(proj._IsSparseCheckoutConfigured())

                proj._InitWorkTree()

                self.assertTrue(
                    os.path.exists(
                        os.path.join(proj.worktree, "src/tests/test.py")
                    )
                )
                self.assertTrue(
                    os.path.exists(
                        os.path.join(proj.worktree, "src/main/app.py")
                    )
                )

    # No skipUnless: the answer must be False on old git too, via the
    # version gate rather than the file check.
    def test_is_sparse_checkout_configured_tracks_the_pattern_file(
        self,
    ) -> None:
        """The probe follows the file git actually writes."""
        with utils_for_test.TempGitTree() as tempdir:
            with tempfile.TemporaryDirectory() as wtdir:
                proj = self._setup_work_tree_project(tempdir, wtdir, [])
                self.assertFalse(proj._IsSparseCheckoutConfigured())

                # Assert against the real path rather than just the False
                # case, so the probe cannot pass by always returning False.
                pattern_file = os.path.join(
                    proj.gitdir, "info", "sparse-checkout"
                )
                os.makedirs(os.path.dirname(pattern_file), exist_ok=True)
                with open(pattern_file, "w") as fp:
                    fp.write("/*\n")

                self.assertEqual(
                    git_command.git_require((2, 25, 0)),
                    proj._IsSparseCheckoutConfigured(),
                )

    def test_init_work_tree_removes_dotgit_on_sparse_failure(self) -> None:
        """Test that a sparse-checkout failure cleans up .git."""
        with utils_for_test.TempGitTree() as tempdir:
            with tempfile.TemporaryDirectory() as wtdir:
                proj = self._setup_work_tree_project(
                    tempdir, wtdir, ["src/main"]
                )
                proj._ConfigureSparseCheckout = mock.MagicMock(
                    side_effect=error.GitError("sparse-checkout failed")
                )

                with self.assertRaises(error.GitError):
                    proj._InitWorkTree()

                self.assertFalse(
                    os.path.lexists(os.path.join(proj.worktree, ".git"))
                )


class SparseCheckoutFetchFilterTests(unittest.TestCase):
    """Check the partial clone filter used for sparse-checkout projects."""

    def _get_project(
        self, tempdir: str, sparse_paths: List[str]
    ) -> project.Project:
        # Point objdir somewhere that does not exist yet: Sync_NetworkHalf
        # skips the clone bundle outright once the shared object dir is
        # present, which would mask what these tests are checking.
        proj = _create_mock_project(
            tempdir,
            revisionExpr="1234abcd",
            objdir=os.path.join(tempdir, "no-such-objdir"),
        )
        proj.sparse_paths = sparse_paths
        # Project config falls back to the (mocked) global config, which would
        # otherwise report every key, extensions.partialclone included, as set.
        proj.manifest.globalConfig.GetString.return_value = None
        proj._CheckForImmutableRevision = mock.MagicMock(return_value=False)
        proj.bare_git.rev_parse.return_value = "5678abcd"
        proj._InitGitDir = mock.MagicMock()
        proj._InitRemote = mock.MagicMock()
        proj._InitMRef = mock.MagicMock()
        proj._ApplyCloneBundle = mock.MagicMock(return_value=False)
        proj._RemoteFetch = mock.MagicMock(return_value=True)
        return proj

    def _fetch_filter(
        self, proj: project.Project, **kwargs: object
    ) -> Optional[str]:
        """Return the clone_filter Sync_NetworkHalf passes down to fetch."""
        res = proj.Sync_NetworkHalf(clone_bundle=False, **kwargs)
        self.assertTrue(res.success)
        proj._RemoteFetch.assert_called_once()
        return proj._RemoteFetch.call_args.kwargs["clone_filter"]

    def test_no_sparse_paths_keeps_no_filter(self) -> None:
        """A project without sparse-path is not filtered."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, [])
            self.assertIsNone(self._fetch_filter(proj))

    def test_sparse_paths_default_to_blob_none(self) -> None:
        """sparse-path implies a blob:none partial clone."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, ["src/main"])
            self.assertEqual("blob:none", self._fetch_filter(proj))

    def test_explicit_clone_filter_wins(self) -> None:
        """An explicit filter is not replaced by the default."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, ["src/main"])
            self.assertEqual(
                "blob:limit=1m",
                self._fetch_filter(proj, clone_filter="blob:limit=1m"),
            )

    def test_partial_clone_exclude_wins(self) -> None:
        """An excluded project is fetched in full despite sparse-path."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, ["src/main"])
            self.assertIsNone(
                self._fetch_filter(proj, partial_clone_exclude={proj.name})
            )

    def test_existing_full_checkout_keeps_no_filter(self) -> None:
        """An existing full checkout is not converted to a partial clone."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, ["src/main"])
            os.makedirs(proj.objdir)
            self.assertIsNone(self._fetch_filter(proj, is_new=True))

    def test_existing_partial_clone_keeps_blob_none(self) -> None:
        """An existing partial clone keeps the blob:none default."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, ["src/main"])
            os.makedirs(proj.objdir)
            proj.config.SetString("extensions.partialclone", "origin")
            self.assertEqual("blob:none", self._fetch_filter(proj, is_new=True))

    def test_mirror_keeps_no_filter(self) -> None:
        """Mirrors are never given the implied filter."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, ["src/main"])
            proj.manifest.IsMirror = True
            self.assertIsNone(self._fetch_filter(proj))

    def _bundle_applied(self, proj: project.Project, **kwargs: object) -> bool:
        """Return whether Sync_NetworkHalf reached for the clone bundle."""
        res = proj.Sync_NetworkHalf(clone_bundle=True, **kwargs)
        self.assertTrue(res.success)
        return proj._ApplyCloneBundle.called

    def test_no_sparse_paths_keeps_clone_bundle(self) -> None:
        """A project without sparse-path still uses the clone bundle."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, [])
            self.assertTrue(self._bundle_applied(proj))

    def test_sparse_paths_skip_clone_bundle(self) -> None:
        """The bundle is unfiltered, so the blob:none default drops it."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, ["src/main"])
            self.assertFalse(self._bundle_applied(proj))

    def test_explicit_clone_filter_keeps_clone_bundle(self) -> None:
        """Only the implied filter drops the bundle, not an explicit one."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, ["src/main"])
            self.assertTrue(
                self._bundle_applied(proj, clone_filter="blob:limit=1m")
            )

    def test_partial_clone_exclude_restores_clone_bundle(self) -> None:
        """An excluded project gets its bundle back despite sparse-path."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, ["src/main"])
            self.assertTrue(
                self._bundle_applied(proj, partial_clone_exclude={proj.name})
            )


@pytest.mark.parametrize(
    "current_branch, merge, expected_all, expected_heads_only",
    [
        ("default", "refs/heads/main", "main", "main"),
        ("default", "refs/heads/android/main", "android/main", "android/main"),
        # `repo init -b` with a tag, change, or commit SHA keeps the ref for
        # `m/<branch>`, but is not tracking a remote branch under `refs/heads/`.
        ("default", "refs/tags/v1.0", "refs/tags/v1.0", None),
        (
            "default",
            "refs/changes/23/655123/1",
            "refs/changes/23/655123/1",
            None,
        ),
        (
            "default",
            "1234567890abcdef1234567890abcdef12345678",
            "1234567890abcdef1234567890abcdef12345678",
            None,
        ),
        ("default", "main", "main", None),
        # A local branch without an upstream.
        ("default", None, None, None),
        ("default", "", None, None),
        ("default", "refs/heads/", None, None),
        # A detached HEAD or empty branch name.
        (None, "refs/heads/main", None, None),
        (None, None, None, None),
        ("", "refs/heads/main", None, None),
    ],
)
def test_manifest_project_get_merge_branch(
    current_branch: Optional[str],
    merge: Optional[str],
    expected_all: Optional[str],
    expected_heads_only: Optional[str],
) -> None:
    """Check ManifestProject.GetMergeBranch with and without heads_only."""
    mp = mock.MagicMock(CurrentBranch=current_branch)
    mp.GetBranch.return_value.merge = merge
    assert (
        project.ManifestProject.GetMergeBranch(mp, heads_only=False)
        == expected_all
    )
    assert (
        project.ManifestProject.GetMergeBranch(mp, heads_only=True)
        == expected_heads_only
    )
    if current_branch:
        assert mp.GetBranch.call_args_list == [
            mock.call(current_branch),
            mock.call(current_branch),
        ]
    else:
        mp.GetBranch.assert_not_called()


@pytest.mark.parametrize(
    "git_cmds, expected_current, expected_all, expected_heads_only",
    [
        (
            [["config", "branch.main.merge", "refs/heads/android-main"]],
            "main",
            "android-main",
            "android-main",
        ),
        (
            [["config", "branch.main.merge", "refs/tags/v1.0"]],
            "main",
            "refs/tags/v1.0",
            None,
        ),
        (
            [
                [
                    "config",
                    "branch.main.merge",
                    "1234567890abcdef1234567890abcdef12345678",
                ]
            ],
            "main",
            "1234567890abcdef1234567890abcdef12345678",
            None,
        ),
        ([], "main", None, None),
        (
            [
                ["config", "branch.main.merge", "refs/heads/android-main"],
                ["checkout", "-q", "--detach"],
            ],
            None,
            None,
            None,
        ),
    ],
)
def test_manifest_project_get_merge_branch_checkout(
    tmp_path: Path,
    git_cmds: List[List[str]],
    expected_current: Optional[str],
    expected_all: Optional[str],
    expected_heads_only: Optional[str],
) -> None:
    """Check GetMergeBranch and XmlManifest.branch on a real checkout."""
    repodir = tmp_path / ".repo"
    manifests = repodir / "manifests"
    manifests_git = repodir / "manifests.git"
    manifests.mkdir(parents=True)
    utils_for_test.init_git_tree(manifests)
    (manifests / "default.xml").write_text("<manifest />\n")
    shutil.move(str(manifests / ".git"), str(manifests_git))
    (manifests / ".git").write_text("gitdir: ../manifests.git\n")
    for args in [
        ["add", "default.xml"],
        ["commit", "-q", "-m", "init"],
    ] + git_cmds:
        subprocess.run(["git", "-C", str(manifests), *args], check=True)

    manifest_file = repodir / manifest_xml.MANIFEST_FILE_NAME
    manifest = manifest_xml.XmlManifest(str(repodir), str(manifest_file))
    manifest.Link("default.xml")
    mp = manifest.manifestProject

    assert mp.CurrentBranch == expected_current
    assert mp.GetMergeBranch() == expected_all
    assert mp.GetMergeBranch(heads_only=True) == expected_heads_only
    assert manifest.branch == expected_all


class CloneDepthPartialCloneTagsTests(unittest.TestCase):
    """Check tag syncing and depth filters on depth-configured projects."""

    def _get_project(
        self,
        tempdir: str,
        clone_depth: Optional[int] = 1,
        manifest_depth: Optional[int] = None,
        sync_tags: Optional[bool] = None,
    ) -> project.Project:
        proj = _create_mock_project(
            tempdir,
            revisionExpr="refs/heads/main",
            depth=manifest_depth,
        )
        proj.clone_depth = clone_depth
        if sync_tags is None:
            sync_tags = not bool(clone_depth or manifest_depth)
        proj.sync_tags = sync_tags
        proj.manifest.globalConfig.GetString.return_value = None
        proj._InitGitDir = mock.MagicMock()
        proj._InitRemote = mock.MagicMock()
        proj._InitMRef = mock.MagicMock()
        proj._ApplyCloneBundle = mock.MagicMock(return_value=False)
        proj._RemoteFetch = mock.MagicMock(return_value=True)
        return proj

    def _sync_kwargs(
        self, proj: project.Project, **kwargs: object
    ) -> Dict[str, Any]:
        proj._RemoteFetch.reset_mock()
        res = proj.Sync_NetworkHalf(clone_bundle=False, **kwargs)
        self.assertTrue(res.success)
        proj._RemoteFetch.assert_called_once()
        return proj._RemoteFetch.call_args.kwargs

    def test_clone_filter_for_depth_keeps_filter_and_no_tags_across_syncs(
        self,
    ) -> None:
        """clone_filter_for_depth keeps filter and --no-tags across syncs."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, clone_depth=1)
            for is_new in (True, False):
                fetch_kwargs = self._sync_kwargs(
                    proj,
                    is_new=is_new,
                    clone_filter_for_depth="blob:none",
                )
                self.assertIsNone(fetch_kwargs["depth"])
                self.assertEqual("blob:none", fetch_kwargs["clone_filter"])
                self.assertFalse(fetch_kwargs["tags"])

    def test_explicit_sync_tags_and_cli_tags_override_clone_depth_default(
        self,
    ) -> None:
        """Explicit sync-tags="true" or --tags fetches tags."""
        with utils_for_test.TempGitTree() as tempdir:
            opt_in_proj = self._get_project(
                tempdir, clone_depth=2, sync_tags=True
            )
            fetch_kwargs = self._sync_kwargs(
                opt_in_proj,
                is_new=False,
                clone_filter_for_depth="blob:none",
            )
            self.assertTrue(fetch_kwargs["tags"])

            cli_proj = self._get_project(tempdir, clone_depth=2)
            cli_kwargs = self._sync_kwargs(
                cli_proj,
                is_new=True,
                tags=True,
                clone_filter_for_depth="blob:none",
            )
            self.assertTrue(cli_kwargs["tags"])

    def test_partial_clone_without_depth_keeps_tags(self) -> None:
        """Regular partial-clone projects without depth still get tags."""
        with utils_for_test.TempGitTree() as tempdir:
            proj = self._get_project(tempdir, clone_depth=None)
            fetch_kwargs = self._sync_kwargs(
                proj,
                is_new=True,
                clone_filter="blob:none",
            )
            self.assertTrue(fetch_kwargs["tags"])

    def test_derived_shallow_submodule_defaults_sync_tags_false(self) -> None:
        """Derived submodules with shallow=true default sync_tags to False."""
        with utils_for_test.TempGitTree() as tempdir:
            parent = _create_mock_project(tempdir, revisionExpr="main")
            parent.sync_tags = True
            parent.manifest.IsMirror = False
            parent.manifest.paths = {}
            parent.manifest.GetSubprojectName.side_effect = [
                "proj/sub1",
                "proj/sub2",
            ]
            parent.manifest.GetSubprojectPaths.side_effect = [
                (
                    "proj/sub1",
                    f"{tempdir}/sub1",
                    f"{tempdir}/s1.git",
                    f"{tempdir}/s1.git",
                ),
                (
                    "proj/sub2",
                    f"{tempdir}/sub2",
                    f"{tempdir}/s2.git",
                    f"{tempdir}/s2.git",
                ),
            ]
            with mock.patch.object(
                project.Project,
                "_GetSubmodules",
                return_value=[
                    ("a" * 40, "sub1", "https://example.com/s1", "true"),
                    ("b" * 40, "sub2", "https://example.com/s2", ""),
                ],
            ):
                subs = parent.GetDerivedSubprojects()
            self.assertEqual(2, len(subs))
            self.assertEqual(1, subs[0].clone_depth)
            self.assertFalse(subs[0].sync_tags)
            self.assertIsNone(subs[1].clone_depth)
            self.assertTrue(subs[1].sync_tags)

            parent.manifest.default.sync_tags = True
            parent.manifest.GetSubprojectName.side_effect = ["proj/sub1"]
            parent.manifest.GetSubprojectPaths.side_effect = [
                (
                    "proj/sub1",
                    f"{tempdir}/sub1",
                    f"{tempdir}/s1.git",
                    f"{tempdir}/s1.git",
                ),
            ]
            with mock.patch.object(
                project.Project,
                "_GetSubmodules",
                return_value=[
                    ("a" * 40, "sub1", "https://example.com/s1", "true"),
                ],
            ):
                subs_default_on = parent.GetDerivedSubprojects()
            self.assertEqual(1, len(subs_default_on))
            self.assertTrue(subs_default_on[0].sync_tags)

    def test_meta_projects_depth_and_tags(self) -> None:
        """RepoProject never uses depth; ManifestProject skips tags on depth."""
        with utils_for_test.TempGitTree() as tempdir:
            manifest = mock.MagicMock()
            manifest.IsMirror = False
            manifest.CloneBundle = False
            manifest.manifestProject.depth = 1
            manifest.globalConfig.GetString.return_value = None

            repo_proj = project.RepoProject(
                manifest,
                "repo",
                os.path.join(tempdir, ".git"),
                tempdir,
            )
            repo_proj.relpath = "custom/repo"
            repo_proj._InitGitDir = mock.MagicMock()
            repo_proj._InitRemote = mock.MagicMock()
            repo_proj._InitMRef = mock.MagicMock()
            repo_proj._RemoteFetch = mock.MagicMock(return_value=True)

            repo_kwargs = self._sync_kwargs(
                repo_proj,
                is_new=True,
                clone_filter_for_depth="blob:none",
            )
            self.assertIsNone(repo_kwargs["depth"])
            self.assertIsNone(repo_kwargs["clone_filter"])
            self.assertTrue(repo_kwargs["tags"])

            manifest_proj = project.ManifestProject(
                manifest,
                "manifests",
                os.path.join(tempdir, ".git"),
                tempdir,
            )
            manifest_proj._ConfigureDepth(1)
            manifest_proj._InitGitDir = mock.MagicMock()
            manifest_proj._InitRemote = mock.MagicMock()
            manifest_proj._InitMRef = mock.MagicMock()
            manifest_proj._RemoteFetch = mock.MagicMock(return_value=True)

            mp_kwargs = self._sync_kwargs(
                manifest_proj,
                is_new=True,
                clone_filter_for_depth="blob:none",
            )
            self.assertIsNone(mp_kwargs["depth"])
            self.assertEqual("blob:none", mp_kwargs["clone_filter"])
            self.assertFalse(mp_kwargs["tags"])

            mp_opt_in = self._sync_kwargs(
                manifest_proj,
                is_new=True,
                tags=True,
                clone_filter_for_depth="blob:none",
            )
            self.assertTrue(mp_opt_in["tags"])


class LinkedWorktreeTests(unittest.TestCase):
    """Tests for linked git worktree detection and per-worktree state."""

    def _run_git(self, cwd: str, *args: str) -> str:
        """Run git in |cwd| with isolated user identity and return stdout."""
        env = os.environ.copy()
        env.update(
            {
                "GIT_AUTHOR_NAME": "Test User",
                "GIT_AUTHOR_EMAIL": "test@example.com",
                "GIT_COMMITTER_NAME": "Test User",
                "GIT_COMMITTER_EMAIL": "test@example.com",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
            }
        )
        res = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        return res.stdout.strip()

    def _make_linked_worktree_env(
        self, root: str
    ) -> Tuple[project.Project, str, str, str, str]:
        """Create a main checkout and a divergent linked worktree project."""
        main_dir = os.path.join(root, "main")
        wt_dir = os.path.join(root, "wt")
        os.makedirs(main_dir)
        self._run_git(main_dir, "init", "-b", "main")
        Path(main_dir, "shared.txt").write_text("base\n")
        self._run_git(main_dir, "add", "shared.txt")
        self._run_git(main_dir, "commit", "-m", "base commit")
        base_sha = self._run_git(main_dir, "rev-parse", "HEAD")

        # Put a remote tracking ref at the base commit for upload tests.
        self._run_git(
            main_dir, "update-ref", "refs/remotes/origin/main", base_sha
        )

        # Advance main checkout onto a separate branch.
        self._run_git(main_dir, "checkout", "-b", "main-topic")
        Path(main_dir, "main_only.txt").write_text("main\n")
        self._run_git(main_dir, "add", "main_only.txt")
        self._run_git(main_dir, "commit", "-m", "main topic commit")
        main_sha = self._run_git(main_dir, "rev-parse", "HEAD")

        # Create a linked worktree on a different branch and commit.
        self._run_git(
            main_dir, "worktree", "add", "-b", "wt-topic", wt_dir, base_sha
        )
        Path(wt_dir, "wt_only.txt").write_text("worktree\n")
        self._run_git(wt_dir, "add", "wt_only.txt")
        self._run_git(wt_dir, "commit", "-m", "worktree topic commit")
        wt_sha = self._run_git(wt_dir, "rev-parse", "HEAD")

        gitdir = os.path.join(main_dir, ".git")
        manifest = mock.MagicMock()
        manifest.IsMirror = False
        manifest.is_multimanifest = False
        manifest.topdir = root
        manifest.globalConfig = git_config.GitConfig.ForUser()
        manifest.manifestProject.use_local_gitdirs = False
        manifest.manifestProject.reproject_cmd = None
        manifest.manifestProject.config.GetBoolean.return_value = False

        remote = mock.MagicMock()
        remote.name = "origin"
        remote.url = "http://example.com/repo"
        remote.review = "http://review.example.com"
        remote.ToLocal.side_effect = lambda rev: (
            f"refs/remotes/origin/{rev}"
            if not rev.startswith("refs/")
            else rev.replace("refs/heads/", "refs/remotes/origin/", 1)
        )

        proj = project.Project(
            manifest=manifest,
            name="test-project",
            remote=remote,
            gitdir=gitdir,
            objdir=gitdir,
            worktree=wt_dir,
            relpath="wt",
            revisionExpr="refs/heads/main",
            revisionId=None,
            use_git_worktrees=False,
        )
        manifest.GetProjectsWithName.return_value = [proj]
        return proj, main_dir, wt_dir, main_sha, wt_sha

    def test_is_linked_worktree_detection(self) -> None:
        """Verify IsLinkedWorktree distinguishes linked worktrees."""
        with tempfile.TemporaryDirectory() as root:
            proj, main_dir, wt_dir, _, wt_sha = self._make_linked_worktree_env(
                root
            )

            # Real linked worktree points under <gitdir>/worktrees/<name>.
            self.assertTrue(proj.IsLinkedWorktree)
            self.assertTrue(proj._HeadInWorktreeAdminDir)

            # Relative gitdir: path to the linked worktree admin dir also works.
            wt_admin = proj._GetWorktreeGitDir()
            self.assertIsNotNone(wt_admin)
            assert wt_admin is not None
            rel_wt = os.path.join(root, "wt_rel")
            os.makedirs(rel_wt)
            Path(rel_wt, ".git").write_text(
                f"gitdir: {os.path.relpath(wt_admin, rel_wt)}\n"
            )
            rel_proj = _create_mock_project(
                rel_wt,
                gitdir=os.path.join(main_dir, ".git"),
                objdir=os.path.join(main_dir, ".git"),
            )
            self.assertTrue(rel_proj.IsLinkedWorktree)
            self.assertEqual(rel_proj.CurrentBranch, "wt-topic")
            self.assertEqual(rel_proj.GetHeadRevisionId(), wt_sha)

            # Symlinked .git pointing to a regular gitdir: pointer file is not
            # treated as a linked worktree.
            sym_file_wt = os.path.join(root, "sym_file_wt")
            os.makedirs(sym_file_wt)
            os.symlink(
                os.path.join(wt_dir, ".git"), os.path.join(sym_file_wt, ".git")
            )
            sym_file_proj = _create_mock_project(
                sym_file_wt,
                gitdir=os.path.join(main_dir, ".git"),
                objdir=os.path.join(main_dir, ".git"),
            )
            self.assertFalse(sym_file_proj.IsLinkedWorktree)

            # Normal checkout with .git directory is not a linked worktree.
            main_proj = _create_mock_project(
                main_dir,
                gitdir=os.path.join(main_dir, ".git"),
                objdir=os.path.join(main_dir, ".git"),
            )
            self.assertFalse(main_proj.IsLinkedWorktree)
            self.assertFalse(main_proj._HeadInWorktreeAdminDir)

            # Symlinked .git pointing to gitdir (standard repo layout).
            sym_wt = os.path.join(root, "sym_wt")
            os.makedirs(sym_wt)
            os.symlink(
                os.path.join(main_dir, ".git"), os.path.join(sym_wt, ".git")
            )
            sym_proj = _create_mock_project(
                sym_wt,
                gitdir=os.path.join(main_dir, ".git"),
                objdir=os.path.join(main_dir, ".git"),
            )
            self.assertFalse(sym_proj.IsLinkedWorktree)

            # Submodule .git file pointing directly to self.gitdir (even via
            # a symlinked path) is not a linked worktree.
            sub_wt = os.path.join(root, "sub_wt")
            os.makedirs(sub_wt)
            root_link = os.path.join(root, "root_link")
            os.symlink(main_dir, root_link)
            Path(sub_wt, ".git").write_text(
                f"gitdir: {os.path.join(root_link, '.git')}\n"
            )
            sub_proj = _create_mock_project(
                sub_wt,
                gitdir=os.path.join(main_dir, ".git"),
                objdir=os.path.join(main_dir, ".git"),
            )
            self.assertFalse(sub_proj.IsLinkedWorktree)

            # Submodule .git file pointing to a separate module gitdir without
            # a commondir file (e.g. .gitmodules name != path) is NOT a linked
            # worktree.
            sub_mod_gitdir = os.path.join(
                main_dir, ".git", "modules", "custom_name"
            )
            os.makedirs(sub_mod_gitdir)
            sub_renamed_wt = os.path.join(root, "sub_renamed_wt")
            os.makedirs(sub_renamed_wt)
            Path(sub_renamed_wt, ".git").write_text(
                f"gitdir: {os.path.relpath(sub_mod_gitdir, sub_renamed_wt)}\n"
            )
            sub_renamed_proj = _create_mock_project(
                sub_renamed_wt,
                gitdir=os.path.join(main_dir, ".git", "modules", "sub_path"),
                objdir=os.path.join(main_dir, ".git", "modules", "sub_path"),
            )
            self.assertFalse(sub_renamed_proj.IsLinkedWorktree)

            # Malformed or empty .git files return False safely.
            for bad_content in (
                b"not a gitdir\n",
                b"gitdir:\n",
                b"gitdir:   \n",
                b"\xff\xfeinvalid\n",
            ):
                bad_wt = tempfile.mkdtemp(dir=root)
                Path(bad_wt, ".git").write_bytes(bad_content)
                bad_proj = _create_mock_project(
                    bad_wt,
                    gitdir=os.path.join(main_dir, ".git"),
                    objdir=os.path.join(main_dir, ".git"),
                )
                self.assertFalse(bad_proj.IsLinkedWorktree)

            # Mirror project without worktree returns False.
            proj.worktree = None
            self.assertFalse(proj.IsLinkedWorktree)

    def test_linked_worktree_reads_worktree_head_when_bare_ref_loaded(
        self,
    ) -> None:
        """Loaded bare_ref HEAD from main checkout is ignored in a worktree."""
        with tempfile.TemporaryDirectory() as root:
            proj, _, _, main_sha, wt_sha = self._make_linked_worktree_env(root)

            # Force bare_ref to load the shared repo's refs (including main's
            # HEAD pointing at main-topic).
            _ = proj.bare_ref.all
            self.assertTrue(proj.bare_ref.is_loaded)
            self.assertEqual(proj.bare_ref.head, "refs/heads/main-topic")

            self.assertEqual(proj._GetHead(), "refs/heads/wt-topic")
            self.assertEqual(proj.CurrentBranch, "wt-topic")
            self.assertEqual(proj.GetHeadRevisionId(), wt_sha)
            self.assertNotEqual(wt_sha, main_sha)

            branches = proj.GetBranches()
            self.assertTrue(branches["wt-topic"].current)
            self.assertFalse(branches["main-topic"].current)

    def test_linked_worktree_detached_head_ignores_main_branch(self) -> None:
        """Detached linked worktree reports None even if main has a branch."""
        with tempfile.TemporaryDirectory() as root:
            proj, _, wt_dir, _, wt_sha = self._make_linked_worktree_env(root)
            self._run_git(wt_dir, "checkout", "--detach", "HEAD")

            _ = proj.bare_ref.all
            self.assertEqual(proj.bare_ref.head, "refs/heads/main-topic")

            self.assertIsNone(proj.CurrentBranch)
            self.assertEqual(proj.GetHeadRevisionId(), wt_sha)
            branches = proj.GetBranches()
            self.assertFalse(branches["wt-topic"].current)
            self.assertFalse(branches["main-topic"].current)

    def test_linked_worktree_status_diff_and_rebase_isolation(self) -> None:
        """Status, diff, and rebase checks operate on the linked worktree."""
        with tempfile.TemporaryDirectory() as root:
            proj, main_dir, wt_dir, _, _ = self._make_linked_worktree_env(root)

            # Dirty both checkouts with distinct changes.
            Path(main_dir, "shared.txt").write_text("main-edit\n")
            Path(main_dir, "main_untracked.txt").write_text("main\n")
            Path(wt_dir, "shared.txt").write_text("wt-edit\n")
            Path(wt_dir, "wt_untracked.txt").write_text("wt\n")

            # Porcelain v2 status.
            buf = io.StringIO()
            state = proj.PrintWorkTreeStatus(output_redir=buf)
            out = buf.getvalue()
            self.assertEqual(state, "DIRTY")
            self.assertIn("branch wt-topic", out)
            self.assertIn("shared.txt", out)
            self.assertIn("wt_untracked.txt", out)
            self.assertNotIn("main-topic", out)
            self.assertNotIn("main_untracked.txt", out)

            # Legacy status fallback with bare_ref already loaded.
            _ = proj.bare_ref.all
            buf_legacy = io.StringIO()
            with mock.patch.object(
                proj, "_GetStatusSnapshot", return_value=None
            ):
                state_legacy = proj.PrintWorkTreeStatus(output_redir=buf_legacy)
            out_legacy = buf_legacy.getvalue()
            self.assertEqual(state_legacy, "DIRTY")
            self.assertIn("branch wt-topic", out_legacy)
            self.assertIn("wt_untracked.txt", out_legacy)
            self.assertNotIn("main-topic", out_legacy)
            self.assertNotIn("main_untracked.txt", out_legacy)

            # Diff compares linked worktree against linked worktree HEAD.
            diff_buf = io.StringIO()
            self.assertTrue(proj.PrintWorkTreeDiff(output_redir=diff_buf))
            diff_out = diff_buf.getvalue()
            self.assertIn("+wt-edit", diff_out)
            self.assertNotIn("+main-edit", diff_out)

            # Rebase state lives in the worktree admin dir, not shared gitdir.
            main_rebase = os.path.join(main_dir, ".git", "rebase-merge")
            os.makedirs(main_rebase)
            self.assertFalse(proj.IsRebaseInProgress())

            wt_rebase = proj.work_git.GetDotgitPath("rebase-merge")
            os.makedirs(wt_rebase)
            self.assertTrue(proj.IsRebaseInProgress())

    def test_linked_worktree_uploadable_branches_scoped_to_current_branch(
        self,
    ) -> None:
        """GetUploadableBranches scopes external linked worktrees to HEAD."""
        with tempfile.TemporaryDirectory() as root:
            proj, main_dir, wt_dir, _, wt_sha = self._make_linked_worktree_env(
                root
            )
            self._run_git(
                main_dir, "config", "remote.origin.url", "http://example.com"
            )
            self._run_git(
                main_dir,
                "config",
                "remote.origin.fetch",
                "+refs/heads/*:refs/remotes/origin/*",
            )
            for branch in ("main-topic", "wt-topic"):
                self._run_git(
                    main_dir, "config", f"branch.{branch}.remote", "origin"
                )
                self._run_git(
                    main_dir,
                    "config",
                    f"branch.{branch}.merge",
                    "refs/heads/main",
                )
            proj.config.ClearCache()

            # External linked worktree only discovers its checked-out branch.
            all_ready = proj.GetUploadableBranches()
            self.assertEqual([rb.name for rb in all_ready], ["wt-topic"])
            self.assertTrue(all_ready[0].current)

            wt_only = proj.GetUploadableBranches(selected_branch="wt-topic")
            self.assertEqual([rb.name for rb in wt_only], ["wt-topic"])
            self.assertTrue(wt_only[0].current)

            # Requesting main checkout's branch returns nothing.
            self.assertEqual(
                proj.GetUploadableBranches(selected_branch="main-topic"), []
            )

            # Once wt-topic is published, unpublished main-topic is not picked.
            self._run_git(
                main_dir, "update-ref", "refs/published/wt-topic", wt_sha
            )
            proj.bare_ref = git_refs.GitRefs(proj.gitdir)
            self.assertEqual(proj.GetUploadableBranches(), [])

            # Detached HEAD also ignores main checkout's unpublished branch.
            self._run_git(wt_dir, "checkout", "--detach", "HEAD")
            self.assertEqual(proj.GetUploadableBranches(), [])
            self._run_git(wt_dir, "checkout", "wt-topic")
            self._run_git(
                main_dir, "update-ref", "-d", "refs/published/wt-topic"
            )
            proj.bare_ref = git_refs.GitRefs(proj.gitdir)

            # Repo-managed --worktree keeps standard multi-branch discovery.
            proj.use_git_worktrees = True
            repo_wt_ready = {rb.name: rb for rb in proj.GetUploadableBranches()}
            self.assertIn("wt-topic", repo_wt_ready)
            self.assertIn("main-topic", repo_wt_ready)
            self.assertTrue(repo_wt_ready["wt-topic"].current)
            self.assertFalse(repo_wt_ready["main-topic"].current)

    def test_should_stateless_prune_skips_linked_worktree(self) -> None:
        """Stateless prune skips linked worktrees and their main checkouts."""
        with tempfile.TemporaryDirectory() as root:
            proj, main_dir, wt_dir, _, _ = self._make_linked_worktree_env(root)
            proj.revisionExpr = "refs/heads/main"
            with mock.patch.object(proj, "_LsRemote") as mock_ls_remote:
                self.assertFalse(proj._ShouldStatelessPrune())
            mock_ls_remote.assert_not_called()

            # Main checkout also skips stateless prune while linked worktrees
            # exist under <gitdir>/worktrees/.
            main_proj = _create_mock_project(
                main_dir,
                gitdir=os.path.join(main_dir, ".git"),
                objdir=os.path.join(main_dir, ".git"),
            )
            main_proj.revisionExpr = "refs/heads/main"
            self.assertFalse(main_proj.IsLinkedWorktree)
            self.assertTrue(main_proj.HasLinkedWorktrees)
            with mock.patch.object(main_proj, "_LsRemote") as mock_ls_remote:
                self.assertFalse(main_proj._ShouldStatelessPrune())
            mock_ls_remote.assert_not_called()

            # Removing the linked worktree clears HasLinkedWorktrees (and an
            # empty worktrees directory is not treated as an active worktree).
            self._run_git(main_dir, "worktree", "remove", "--force", wt_dir)
            self.assertFalse(main_proj.HasLinkedWorktrees)
            os.makedirs(
                os.path.join(main_dir, ".git", "worktrees"), exist_ok=True
            )
            self.assertFalse(main_proj.HasLinkedWorktrees)

    def test_get_head_short_circuits_when_bare_ref_unloaded(self) -> None:
        """_GetHead and GetHeadRevisionId avoid .git probe until loaded."""
        with tempfile.TemporaryDirectory() as root:
            proj, _, _, _, wt_sha = self._make_linked_worktree_env(root)
            self.assertFalse(proj.bare_ref.is_loaded)
            with mock.patch.object(
                proj, "_GetWorktreeGitDir", side_effect=AssertionError("called")
            ):
                self.assertEqual(proj._GetHead(), "refs/heads/wt-topic")
                self.assertEqual(proj.GetHeadRevisionId(), wt_sha)

    def test_checkout_branch_enforces_worktree_lock_on_same_commit(
        self,
    ) -> None:
        """CheckoutBranch does not bypass Git's worktree lock on equal SHAs."""
        with tempfile.TemporaryDirectory() as root:
            proj, main_dir, wt_dir, _, _ = self._make_linked_worktree_env(root)
            base_sha = self._run_git(main_dir, "rev-parse", "main")
            # Put both checkouts on distinct branches at the exact same commit.
            self._run_git(main_dir, "reset", "--hard", base_sha)
            self._run_git(wt_dir, "reset", "--hard", base_sha)
            self._run_git(main_dir, "branch", "unused-topic", base_sha)

            # Linked worktree cannot switch onto main checkout's active branch.
            with self.assertRaises(error.GitError):
                proj.CheckoutBranch("main-topic")
            self.assertEqual(proj.CurrentBranch, "wt-topic")
            self.assertEqual(
                self._run_git(main_dir, "symbolic-ref", "HEAD"),
                "refs/heads/main-topic",
            )

            # Main checkout cannot switch onto the linked worktree's branch.
            main_proj = _create_mock_project(
                main_dir,
                gitdir=os.path.join(main_dir, ".git"),
                objdir=os.path.join(main_dir, ".git"),
            )
            with self.assertRaises(error.GitError):
                main_proj.CheckoutBranch("wt-topic")
            self.assertEqual(main_proj.CurrentBranch, "main-topic")
            self.assertEqual(proj.CurrentBranch, "wt-topic")

            # Checking out an unused branch at the same commit still works.
            self.assertTrue(proj.CheckoutBranch("unused-topic"))
            self.assertEqual(proj.CurrentBranch, "unused-topic")

    def test_resolve_pointers_preserve_symlinks_before_dotdot(self) -> None:
        """Relative gitdir/commondir pointers resolve symlinks before `..`."""
        with tempfile.TemporaryDirectory() as root:
            real_base = os.path.join(root, "real", "nested")
            main_git = os.path.join(real_base, "main", ".git")
            wt_admin = os.path.join(main_git, "worktrees", "wt")
            wt_real = os.path.join(real_base, "wt")
            os.makedirs(wt_admin)
            os.makedirs(wt_real)
            Path(wt_admin, "commondir").write_text("../..\n")
            Path(wt_real, ".git").write_text(
                "gitdir: ../main/.git/worktrees/wt\n"
            )

            # Symlink to wt_real at a shallower level so lexical `normpath`
            # would collapse `wt_link/..` to `root` instead of `real_base`.
            wt_link = os.path.join(root, "wt_link")
            os.symlink(wt_real, wt_link)
            self.assertEqual(
                project.ResolveDotGitPointer(os.path.join(wt_link, ".git")),
                os.path.realpath(wt_admin),
            )

            # Symlink to wt_admin at a shallower level so lexical `normpath`
            # would misresolve `../..` in commondir.
            admin_link = os.path.join(root, "admin_link")
            os.symlink(wt_admin, admin_link)
            self.assertEqual(
                project.ResolveWorktreeCommonDir(admin_link),
                os.path.realpath(main_git),
            )

    def test_init_worktree_preserves_linked_worktree_dotgit(self) -> None:
        """_InitWorkTree preserves valid linked worktree .git pointer files."""
        with tempfile.TemporaryDirectory() as root:
            proj, _, wt_dir, _, _ = self._make_linked_worktree_env(root)
            proj.manifest.UseLocalGitDirs = True
            dotgit = os.path.join(wt_dir, ".git")
            dotgit_before = Path(dotgit).read_text()

            proj._InitWorkTree()

            self.assertTrue(os.path.isfile(dotgit))
            self.assertFalse(os.path.islink(dotgit))
            self.assertEqual(Path(dotgit).read_text(), dotgit_before)

    def test_is_external_linked_worktree(self) -> None:
        """IsExternalLinkedWorktree handles repo --worktree, mounts, mocks."""
        with tempfile.TemporaryDirectory() as root:
            proj, main_dir, wt_dir, _, _ = self._make_linked_worktree_env(root)
            self.assertTrue(project.IsExternalLinkedWorktree(proj))

            proj.use_git_worktrees = True
            self.assertFalse(project.IsExternalLinkedWorktree(proj))

            # A bind-mounted external worktree over a use_git_worktrees path has
            # a mismatched gitdir back-pointer and is still detected.
            mounted_dir = os.path.join(root, "mounted_wt")
            shutil.move(wt_dir, mounted_dir)
            mounted_proj = _create_mock_project(
                mounted_dir,
                gitdir=os.path.join(main_dir, ".git"),
                objdir=os.path.join(main_dir, ".git"),
            )
            mounted_proj.use_git_worktrees = True
            self.assertTrue(project.IsExternalLinkedWorktree(mounted_proj))

            main_proj = _create_mock_project(
                main_dir,
                gitdir=os.path.join(main_dir, ".git"),
                objdir=os.path.join(main_dir, ".git"),
            )
            self.assertFalse(project.IsExternalLinkedWorktree(main_proj))
            self.assertFalse(project.IsExternalLinkedWorktree(mock.MagicMock()))

            # Setting only IsLinkedWorktree=True on a mock is treated as
            # external without needing use_git_worktrees explicitly set.
            linked_mock = mock.MagicMock()
            linked_mock.IsLinkedWorktree = True
            self.assertTrue(project.IsExternalLinkedWorktree(linked_mock))

    def test_unreadable_or_empty_worktree_backref_fails_closed(self) -> None:
        """Missing or empty worktree gitdir back-references fail closed."""
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            repodir = root_path / ".repo"
            common_gitdir = repodir / "worktrees" / "proj.git"
            wt_admin = common_gitdir / "worktrees" / "wt"
            wt_admin.mkdir(parents=True)
            (wt_admin / "commondir").write_text("../..\n")

            wt_dir = root_path / "proj"
            wt_dir.mkdir()
            (wt_dir / ".git").write_text(f"gitdir: {wt_admin}\n")

            proj = _create_mock_project(
                str(wt_dir),
                gitdir=str(common_gitdir),
                objdir=str(common_gitdir),
            )
            proj.use_git_worktrees = True

            # Missing <worktree_gitdir>/gitdir fails closed in all callers.
            self.assertFalse(
                project.IsWorktreeBackRefMatching(str(wt_dir), str(wt_admin))
            )
            self.assertFalse(
                project.IsRepoManagedWorktree(str(wt_dir), str(repodir))
            )
            self.assertTrue(project.IsExternalLinkedWorktree(proj))
            self.assertTrue(project.HasExternalLinkedWorktrees(proj))

            # Empty <worktree_gitdir>/gitdir also fails closed in all callers.
            (wt_admin / "gitdir").write_text("   \n")
            self.assertFalse(
                project.IsWorktreeBackRefMatching(str(wt_dir), str(wt_admin))
            )
            self.assertFalse(
                project.IsRepoManagedWorktree(str(wt_dir), str(repodir))
            )
            self.assertTrue(project.IsExternalLinkedWorktree(proj))
            self.assertTrue(project.HasExternalLinkedWorktrees(proj))

            # Valid matching back-ref confirms repo-managed worktree.
            (wt_admin / "gitdir").write_text(f"{wt_dir / '.git'}\n")
            self.assertTrue(
                project.IsWorktreeBackRefMatching(str(wt_dir), str(wt_admin))
            )
            self.assertTrue(
                project.IsRepoManagedWorktree(str(wt_dir), str(repodir))
            )
            self.assertFalse(project.IsExternalLinkedWorktree(proj))
            self.assertFalse(project.HasExternalLinkedWorktrees(proj))

    def test_upload_for_review_rejects_other_branch_on_linked_worktree(
        self,
    ) -> None:
        """UploadForReview refuses non-current branches on linked worktrees."""
        with tempfile.TemporaryDirectory() as root:
            proj, _, _, _, _ = self._make_linked_worktree_env(root)
            with self.assertRaises(error.UploadError) as cm:
                proj.UploadForReview(branch="main-topic")
            self.assertIn("main-topic", str(cm.exception))
            self.assertIn("linked git worktree", str(cm.exception))
            self.assertIn("main checkout", str(cm.exception))

    def test_delete_worktree_fails_on_linked_worktree(self) -> None:
        """DeleteWorktree refuses to delete an external linked worktree."""
        with tempfile.TemporaryDirectory() as root:
            proj, main_dir, wt_dir, _, wt_sha = self._make_linked_worktree_env(
                root
            )
            dotgit = os.path.join(wt_dir, ".git")
            dotgit_before = Path(dotgit).read_text()

            for force in (False, True):
                with self.assertRaises(project.DeleteWorktreeError) as cm:
                    proj.DeleteWorktree(force=force)
                msg = str(cm.exception)
                self.assertIn("linked git worktree", msg)
                self.assertIn("then run", msg)
                self.assertNotIn("or run", msg)
                self.assertIn("main checkout", msg)

            self.assertTrue(os.path.isdir(os.path.join(main_dir, ".git")))
            self.assertTrue(os.path.isfile(dotgit))
            self.assertEqual(Path(dotgit).read_text(), dotgit_before)
            self.assertEqual(proj.GetHeadRevisionId(), wt_sha)

    def test_delete_worktree_fails_on_main_checkout_with_linked_worktrees(
        self,
    ) -> None:
        """DeleteWorktree refuses to delete a main checkout with worktrees."""
        with tempfile.TemporaryDirectory() as root:
            _, main_dir, wt_dir, _, _ = self._make_linked_worktree_env(root)
            main_proj = _create_mock_project(
                main_dir,
                gitdir=os.path.join(main_dir, ".git"),
                objdir=os.path.join(main_dir, ".git"),
            )
            self.assertFalse(project.IsExternalLinkedWorktree(main_proj))
            self.assertTrue(project.HasExternalLinkedWorktrees(main_proj))

            for force in (False, True):
                with self.assertRaises(project.DeleteWorktreeError) as cm:
                    main_proj.DeleteWorktree(force=force)
                msg = str(cm.exception)
                self.assertIn("active linked git worktrees", msg)
                self.assertIn("git worktree remove", msg)

            self.assertTrue(os.path.isdir(os.path.join(main_dir, ".git")))
            self.assertTrue(os.path.isfile(os.path.join(wt_dir, ".git")))

            # Removing the linked worktree allows DeleteWorktree to proceed.
            self._run_git(main_dir, "worktree", "remove", "--force", wt_dir)
            self.assertFalse(project.HasExternalLinkedWorktrees(main_proj))
            self.assertTrue(main_proj.DeleteWorktree(force=True))
            self.assertFalse(os.path.exists(os.path.join(main_dir, ".git")))

    def test_copy_and_link_files_skips_external_linked_worktree(self) -> None:
        """_CopyAndLinkFiles does not overwrite topdir files from worktree."""
        with tempfile.TemporaryDirectory() as root:
            proj, _, wt_dir, _, _ = self._make_linked_worktree_env(root)
            topdir = os.path.join(root, "top")
            os.makedirs(topdir)
            top_copy = os.path.join(topdir, "top.txt")
            Path(top_copy).write_text("main content\n")
            Path(os.path.join(wt_dir, "wt_only.txt")).write_text("wt content\n")

            proj.AddCopyFile("wt_only.txt", "top.txt", topdir)
            proj.AddLinkFile("wt_only.txt", "top.link", topdir)
            proj._CopyAndLinkFiles()

            self.assertEqual(Path(top_copy).read_text(), "main content\n")
            self.assertFalse(os.path.lexists(os.path.join(topdir, "top.link")))

    def test_sync_local_half_fails_on_linked_worktree(self) -> None:
        """Sync_LocalHalf refuses to mutate an external linked worktree."""
        with tempfile.TemporaryDirectory() as root:
            proj, _, wt_dir, _, wt_sha = self._make_linked_worktree_env(root)
            dotgit = os.path.join(wt_dir, ".git")
            dotgit_before = Path(dotgit).read_text()
            syncbuf = mock.MagicMock()

            proj.Sync_LocalHalf(syncbuf)

            syncbuf.fail.assert_called_once()
            _, err = syncbuf.fail.call_args[0]
            self.assertIsInstance(err, project.LocalSyncFail)
            self.assertIn("linked git worktree", str(err))
            self.assertIn("main checkout", str(err))
            # Worktree .git file and HEAD must remain untouched.
            self.assertTrue(os.path.isfile(dotgit))
            self.assertFalse(os.path.islink(dotgit))
            self.assertEqual(Path(dotgit).read_text(), dotgit_before)
            self.assertEqual(proj.GetHeadRevisionId(), wt_sha)

    def test_abandon_branch_fails_on_linked_worktree(self) -> None:
        """AbandonBranch refuses to delete branches in a linked worktree."""
        with tempfile.TemporaryDirectory() as root:
            proj, _, _, _, wt_sha = self._make_linked_worktree_env(root)

            with self.assertRaises(error.GitError) as cm:
                proj.AbandonBranch("wt-topic")
            self.assertIn("linked git worktree", str(cm.exception))
            self.assertIn("main checkout", str(cm.exception))
            self.assertEqual(proj.CurrentBranch, "wt-topic")
            self.assertEqual(proj.GetHeadRevisionId(), wt_sha)
            self.assertIn("wt-topic", proj.GetBranches())

    def test_prune_heads_fails_on_linked_worktree(self) -> None:
        """PruneHeads refuses to prune or detach HEAD in a linked worktree."""
        with tempfile.TemporaryDirectory() as root:
            proj, main_dir, _, main_sha, wt_sha = (
                self._make_linked_worktree_env(root)
            )
            base_sha = self._run_git(main_dir, "rev-parse", "main")
            self._run_git(main_dir, "branch", "merged-topic", base_sha)

            with self.assertRaises(error.GitError) as cm:
                proj.PruneHeads()
            self.assertIn("linked git worktree", str(cm.exception))
            self.assertIn("main checkout", str(cm.exception))
            # Merged branch and both checkouts' HEADs remain intact.
            self.assertIn("merged-topic", proj.GetBranches())
            self.assertEqual(proj.CurrentBranch, "wt-topic")
            self.assertEqual(proj.GetHeadRevisionId(), wt_sha)
            self.assertEqual(
                self._run_git(main_dir, "symbolic-ref", "HEAD"),
                "refs/heads/main-topic",
            )
            self.assertEqual(
                self._run_git(main_dir, "rev-parse", "HEAD"), main_sha
            )
