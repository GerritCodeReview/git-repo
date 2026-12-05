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

"""Event logging in the git trace2 EVENT format."""

import os

import git_command
import git_trace2_event_log_base


class EventLog(git_trace2_event_log_base.BaseEventLog):
    """Event log that records events that occurred during a repo invocation.

    Events are written to the log as a consecutive JSON entries, one per line.
    Entries follow the git trace2 EVENT format.

    Each entry contains the following common keys:
    - event: The event name
    - sid: session-id - Unique string to allow process instance to be
          identified.
    - thread: The thread name.
    - time: is the UTC time of the event.

    Valid 'event' names and event specific fields are documented here:
    https://git-scm.com/docs/api-trace2#_event_format
    """

    def __init__(self, **kwargs):
        super().__init__(
            repo_source_version=git_command.RepoSourceVersion(), **kwargs
        )

    def DefParamEnvEvents(self) -> None:
        """Append 'def_param' events for environment variables to the log.

        This appends one event for each of the variables that git records too:
        the ones named in its 'trace2.envvars' setting that are set and not
        empty.  They tell apart who or what ran a command, e.g. a person or an
        AI coding agent.
        """
        names = git_command.GetTrace2EnvVars()
        env = {x: os.environ[x] for x in names if os.environ.get(x)}
        self.LogConfigEvents(env, "def_param")

    def Write(self, path=None, **kwargs):
        if path is None:
            path = self._GetEventTargetPath()
        return super().Write(path=path, **kwargs)

    def _GetEventTargetPath(self):
        return git_command.GetEventTargetPath()
