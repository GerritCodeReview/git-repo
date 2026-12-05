# repo and AI coding agents

AI coding agents run repo the way people do, often on a terminal.  But nobody
is there to answer a question, to quit a pager or to read progress as it
happens, and progress gets in the way of the result that the agent is after.
So when an agent runs repo, repo adapts.  A command that an agent runs is said
to be in an *agent session*.

[TOC]

## How repo knows

A terminal does not tell an agent from a person, so repo reads the environment:

*   `REPO_NON_INTERACTIVE` is repo's own switch.  `1` puts a command in an
    agent session and `0` takes it out of one, whatever the other variables
    say.  It is for people, wrapper scripts and agent setups to set.  `true`,
    `yes` and `on` work like `1`, and `false`, `no` and `off` like `0`.  Any
    other value is ignored.
*   Otherwise, a command is in an agent session if `AI_AGENT` or
    `ANTIGRAVITY_AGENT` is set to anything but an empty value, `0`, `false`,
    `no` or `off`.  Agents set these themselves on the commands they run:
    `AI_AGENT` is the [variable proposed for all agents], which an agent sets to
    its name.  `ANTIGRAVITY_AGENT` is what Antigravity sets for now: repo will
    stop reading it once Antigravity sets `AI_AGENT`.

```sh
repo sync                         # An agent session if the agent says so.
REPO_NON_INTERACTIVE=0 repo sync  # Not an agent session.
REPO_NON_INTERACTIVE=1 repo sync  # An agent session, e.g. to try it by hand.
```

Commands inherit their environment, so a script that an agent runs is in the
agent session too.

## What repo does differently

The work a command does and the meaning of its options stay the same in an
agent session.  This is what changes:

### Plain output

repo redraws no progress lines, moves no cursor and uses no color, unless
`--color=always` or a color setting of `always` in the git config says
otherwise.  This is what repo prints for everyone when its output is not a
terminal or the terminal is a dumb one (`TERM=dumb`).  Wherever repo redraws
no lines, it also keeps the git that it runs from drawing progress as it
fetches, pushes and checks files out.

repo also runs git with `TERM=dumb`, so that git leaves out color and the
escape sequences that erase lines, as it does on a dumb terminal.  git and the
programs that it starts, such as git hooks, take the terminal for a dumb one
in every other way too.

### No pager

repo starts no pager, as nobody is there to page through the output or to quit
the pager.  That goes for `--paginate` too, as it does when stdin or stdout is
not a terminal.

### No questions

repo asks no questions, as nobody is there to answer them, and it never answers
one itself.  Where it would ask a person, it does one of two things:

*   **It stops**, if the command cannot go on without the answer.  It says what
    it did not do and what to do about that, such as the option to pass, and it
    exits with status 1:

    ```
    error: repo does not ask questions in an agent session, so nothing was initialized.
    hint: --config-name asks for a name and an email.  Leave it out, and set user.name and user.email with `git config --global` instead.
    ```

*   **It skips the question**, if the question is optional.  It says so in one
    line and carries on:

    ```
    note: skipped the color question, because repo does not ask questions in an agent session.
    ```

These lines go to stderr, and they all have the words `repo does not ask
questions in an agent session`.  A terminal makes no difference here: an agent
session gets them with and without one.

| Command                   | Question                 | In an agent session |
|---------------------------|--------------------------|---------------------|
| `repo init`               | Name, email and color    | Skips them          |
| `repo init --config-name` | Name and email           | Stops               |
| `repo sync`               | Run the post-sync hook?  | Skips the hook      |
| `repo upload`             | Run the pre-upload hook? | Stops               |
| `repo upload`             | Upload these commits?    | Stops               |
| `repo upload`             | This many commits?       | Stops               |
| `repo upload`             | Which branches? (editor) | Stops               |
| `repo gc`                 | Delete these projects?   | Stops               |
| `repo rebase -i`          | Which commits? (editor)  | Stops               |
| `repo stage -i`           | Which files?             | Stops               |
| A mistyped command        | Run a similar command?   | Stops               |
| Any, over HTTP            | User name and password?  | Stops               |

[Hooks] are scripts from the manifest, which repo only runs with approval.  In
an agent session that takes `--verify`, or an approval that a person gave
before and that still holds.  When `repo upload` stops, it says if the hook
changed since a person approved it, and it names the options to pass:
`--verify`, and `--no-verify` unless `--fix` rules that out.  `--ignore-hooks`
still lets it go on without the hook.

`repo upload` shows what is ready for upload before it stops, and warns if
that is unusually many commits.  `--yes` then uploads without either question,
as it does for everyone.  With several branches to pick from, it also takes
`--current-branch` or `--branch`, so that repo needs no editor to pick them in;
name the projects too.

`repo gc --yes` deletes without the confirmation.  repo asks whether to run a
similar command when more than one is close to a mistyped one, or when
`help.autocorrect` in the git config is `prompt`.  It asks for a user name and
a password when a server wants them over HTTP and they are not in a netrc
file.

### No questions from git or gcloud

The git that repo runs does not wait for a person either.  repo sets these for
it, whatever the environment has:

| Setting                 | What git does                                     |
|-------------------------|---------------------------------------------------|
| `GIT_TERMINAL_PROMPT=0` | Fails at once where it would ask for a user name or a password at the terminal.  A credential helper still works. |
| `GIT_PAGER=cat`         | Starts no pager.                                  |
| `GIT_EDITOR=false`      | Fails at once where it would open an editor.      |

repo runs `gcloud`, which reads a manifest at a `gs://` URL, with
`CLOUDSDK_CORE_DISABLE_PROMPTS=1`.

These settings are for the git and the gcloud that repo runs.  repo's own
[hooks], and the commands that `repo forall`, `repo.fetchcmd` and
`repo.reprojectcmd` run, get the environment as it is, and what they ask is
theirs to decide.  So is what a git hook asks, though it gets what repo sets
for git.

## Agent sessions in the logs

repo logs what it runs as [git trace2 events], where git is set up to log its
own with `trace2.eventTarget`.

*   A command that stops rather than ask has an `error` event that ends in
    `RepoExitError:NonInteractiveError`, whatever the question was.  A mistyped
    command is not in the logs: repo logs the commands that it starts, and none
    starts there.
*   To tell the commands of agents from those of people, name the environment
    variables that say who runs a command, such as `AI_AGENT`, in
    `trace2.envVars` in the git config.  git then logs them, each as a
    `def_param` event, for the git commands that repo runs.  The session IDs
    of those and of the repo command start with the same ID.


[git trace2 events]: https://git-scm.com/docs/api-trace2#_event_format
[Hooks]: ./repo-hooks.md
[variable proposed for all agents]: https://github.com/agentsmd/agents.md/issues/136
