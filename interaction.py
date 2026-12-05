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

"""What repo does instead of asking a question in an agent session.

Nobody is there to answer in an agent session, so repo asks nothing: see
docs/agent-sessions.md.  Code that is about to ask calls a function here first,
so that repo says the same thing in the same words wherever that happens.
Outside of an agent session these functions do nothing, and repo asks as it
always has.
"""

import sys

import error
import wrapper


# Why repo did not ask.  Every message has these words, for people and tools
# that look for them in what commands print.
REASON = "repo does not ask questions in an agent session"


def _print(message: str) -> None:
    """Print |message| to stderr, in order with the rest of the output."""
    # Not through RepoLogger: it colors errors & warnings and prints nothing
    # below them, and these lines are to be the same plain text everywhere,
    # for the people & tools that look for them.
    #
    # stdout & stderr may be buffered, e.g. when they are not a terminal.  Keep
    # what the command printed so far ahead of this, and this ahead of what
    # it prints next.
    sys.stdout.flush()
    print(message, file=sys.stderr, flush=True)


def require_person(consequence: str, *, hint: str) -> None:
    """Stop the command here if it is in an agent session.

    Call this right before a step that takes a person, such as a question that
    the command cannot do without the answer to.  repo never answers for the
    person.

    Args:
        consequence: What the command did not do as a result, e.g. "nothing was
            uploaded".
        hint: What to do about that, as a sentence, e.g. "To upload, pass
            --yes."

    Raises:
        NonInteractiveError: If the command is in an agent session.
    """
    if not wrapper.Wrapper().is_agent_session():
        return
    message = f"{REASON}, so {consequence}."
    _print(f"error: {message}\nhint: {hint}")
    raise error.NonInteractiveError(message)


def note_skipped(what: str) -> None:
    """Say that the command skipped |what|, if it is in an agent session.

    Call this where the command carries on without an answer, as the question
    is optional.

    Args:
        what: What the command went without, e.g. "the color question".
    """
    if not wrapper.Wrapper().is_agent_session():
        return
    _print(f"note: skipped {what}, because {REASON}.")
