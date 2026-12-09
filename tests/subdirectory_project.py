# SPDX-FileCopyrightText: Amutable GmbH <https://amutable.com/>
# SPDX-License-Identifier: MPL-2.0

"""Build a project that sits in a subdirectory of its git repository.

    buck run tine//tests:subdirectory-project

Lays out a repository from scratch, with the project in `proj/` and a clone of this tine checkout as its
cell in `proj/tine/`, which the repository ignores. Then checks what only a real Buck shows: that it takes
`proj/` for the project, reads the configuration that `bin/tine` generates there rather than ignoring it,
renders a version that only the project's own commits move, and refuses a symlink out of the project.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from util import buck_output, fail

BUCK = """\
load("@tine//image:defs.bzl", "image")

export_file(name = "hello", src = "hello.txt", labels = [image.resolve_version("hello", "auto")])

export_file(name = "escape", src = "escape")
"""

# Without the outer `tine buck run`'s variables, the nested bin/tine resolves Buck and sets up the mounts
# itself, as it does for a developer. The host's git configuration stays out, and commits get an author.
ENVIRONMENT = {
    name: value
    for name, value in os.environ.items()
    if name not in ("BUCK2_BINARY", "BUCK2_ARG0", "TINE_MOUNTS")
} | {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def git(directory: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(directory), *arguments],
        check=True,
        env=ENVIRONMENT,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout.strip()


def commit_change(repository: Path, path: str) -> str:
    """Commit a change to `path`, relative to the top of `repository`, and return the commit."""
    with (repository / path).open("a") as stream:
        stream.write("changed\n")
    git(repository, "commit", "--quiet", "--all", "--message", f"change {path}")
    return git(repository, "rev-parse", "HEAD")


def tine(project: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    print("+ tine", " ".join(arguments), file=sys.stderr, flush=True)
    return subprocess.run(
        [str(project / "tine" / "bin" / "tine"), *arguments],
        cwd=project,
        env=ENVIRONMENT,
        capture_output=True,
        text=True,
    )


def tine_output(project: Path, *arguments: str) -> str:
    proc = tine(project, *arguments)
    if proc.returncode != 0:
        print(proc.stderr, end="", file=sys.stderr)
        fail(f"tine {' '.join(arguments)} exited with {proc.returncode}")
    return proc.stdout.strip()


def expect_version(project: Path, expected: str, when: str) -> None:
    output = tine_output(project, "buck", "uquery", "//:hello", "--output-attribute", "labels", "--json")
    ((_, attributes),) = json.loads(output).items()
    if attributes["labels"] != [expected]:
        fail(f"{when}: expected the version {expected!r}, got {attributes['labels']}")


def main() -> None:
    cell = Path(buck_output("audit", "cell", "tine", "--paths-only"))
    with tempfile.TemporaryDirectory(prefix="tine-subdirectory-project.") as scratch:
        repository = Path(scratch)
        project = repository / "proj"
        git(repository, "init", "--quiet", "--initial-branch=main")
        (repository / "README").write_text("A repository with a tine project in proj/.\n")
        project.mkdir()
        (project / "hello.txt").write_text("hello\n")
        (project / "escape").symlink_to("../README")
        (project / "BUCK").write_text(BUCK)

        # A clone, as a project keeps its tine checkout, of what this checkout holds, including uncommitted
        # changes to tracked files. `stash create` makes a commit of them without touching the checkout,
        # and says nothing for a clean one.
        commit = git(cell, "stash", "create") or git(cell, "rev-parse", "HEAD")
        git(repository, "clone", "--quiet", "--shared", "--no-checkout", str(cell), str(project / "tine"))
        git(project / "tine", "checkout", "--quiet", "--detach", commit)
        tine_output(project, "init")
        with (project / ".gitignore").open("a") as stream:
            stream.write("/tine/\n")
        git(repository, "add", ".")
        git(repository, "commit", "--quiet", "--message", "Add the project")
        git(repository, "tag", "v1.0")

        if not Path(tine_output(project, "buck", "root", "--kind", "project")).samefile(project):
            fail(f"Buck does not take {project} for the project")
        expect_version(project, "1.0", "at the tag")
        commit_change(repository, "README")
        expect_version(project, "1.0", "after a commit outside the project")
        head = commit_change(repository, "proj/hello.txt")
        expect_version(project, f"1.0^1-{head[:12]}", "after a commit in the project")

        tine_output(project, "buck", "build", "//:hello")
        escape = tine(project, "buck", "build", "//:escape")
        if escape.returncode == 0 or "Invalid symlink" not in escape.stderr:
            print(escape.stderr, end="", file=sys.stderr)
            fail("Buck built a source that is a symlink out of the project")
    print("=== the project in a subdirectory builds and versions as its own", file=sys.stderr)


if __name__ == "__main__":
    main()
