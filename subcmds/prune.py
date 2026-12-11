# Copyright (C) 2008 The Android Open Source Project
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

import itertools

import color
import command
import error
import project
import repo_logging


logger = repo_logging.RepoLogger(__file__)


class PruneError(error.RepoExitError):
    """Exit error when prune command fails."""


class Prune(command.PagedCommand):
    COMMON = True
    helpSummary = "Prune (delete) already merged topics"
    helpUsage = """
%prog [<project>...]
"""
    PARALLEL_JOBS = command.DEFAULT_LOCAL_JOBS

    @classmethod
    def _ExecuteOne(cls, project_idx):
        """Process one project."""
        project = cls.get_parallel_context()["projects"][project_idx]
        return project.PruneHeads()

    def Execute(self, opt, args):
        projects = self.GetProjects(
            args, all_manifests=not opt.this_manifest_only
        )
        linked = [p for p in projects if project.IsExternalLinkedWorktree(p)]
        if linked:
            paths = "\n".join(
                f" - {p.RelPath(local=opt.this_manifest_only)}" for p in linked
            )
            msg = (
                "error: repo prune does not support linked git worktrees; "
                f"found:\n{paths}\n"
                "Remove the linked worktree first "
                "(`git worktree remove <path>`) or run `repo prune` from the "
                "main checkout."
            )
            logger.error(msg)
            raise PruneError(msg)

        # NB: Should be able to refactor this module to display summary as
        # results come back from children.
        def _ProcessResults(_pool, _output, results):
            return list(itertools.chain.from_iterable(results))

        with self.ParallelContext():
            self.get_parallel_context()["projects"] = projects
            all_branches = self.ExecuteInParallel(
                opt.jobs,
                self._ExecuteOne,
                range(len(projects)),
                callback=_ProcessResults,
                ordered=True,
            )

        if not all_branches:
            return

        class Report(color.Coloring):
            def __init__(self, config):
                super().__init__(config, "status")
                self.project = self.printer("header", attr="bold")

        out = Report(all_branches[0].project.config)
        out.project("Pending Branches")
        out.nl()

        current_project = None

        for branch in all_branches:
            if current_project != branch.project:
                current_project = branch.project
                out.nl()
                out.project(
                    "project %s/"
                    % current_project.RelPath(local=opt.this_manifest_only)
                )
                out.nl()

            print(
                "%s %-33s "
                % (
                    branch.current and "*" or " ",
                    branch.name,
                ),
                end="",
            )

            if not branch.base_exists:
                print(f"(ignoring: tracking branch is gone: {branch.base})")
            else:
                commits = branch.commits
                date = branch.date
                print(
                    "(%2d commit%s, %s)"
                    % (len(commits), len(commits) != 1 and "s" or " ", date)
                )
