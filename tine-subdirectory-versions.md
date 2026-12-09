# tine: version components for a project in a repository subdirectory

References: tine main at 925925da, the Buck2 fork at `~/upstream/buck2` 07c542a261. builder-ext pins tine
5a7596f; nothing in the code below changed between the two except f77aa523's tag prefixes, which 5a7596f has.

## Problem

`version = "auto"` and `"auto:<base>"` fail for a tine project that is not the root of its git repository,
such as infra.git's `builder-ext/`. Its generated `.buckconfig.local` says:

```
# no version components: not a git checkout
```

So builder-ext declares no version, and its images get the default `0` (`image/image.bzl:633`): the
extension is `aos-builder_0_all.sysext.raw` in every build. That blocks a versioned builder AMI ("Automated
builder AMIs" phase 2, `~/amutable/aos-builder-plan.md`), and made the booted-version glob in the ENG-836
linker fall through for it.

## Cause

`bin/tine.py` checks for `.git` in the project root, not for a repository around it:

- `version_components()`, line 591: `if not (root / ".git").exists(): return "not a git checkout"`.
- `git_ignored_paths()`, line 523: the same check, so a subdirectory project also gets no gitignored paths
  in `project.ignore`. Same cause, second symptom.

Fixing only the check uncovers two more bugs of the same kind, both anchoring paths at the repository's
top instead of the project's:

- `git_ignored_paths()` keeps the project's own configuration visible with `--exclude=!/.buckconfig`,
  `!/.buckconfig.local` and `!/.buckconfig.d`. Command line excludes anchor at the repository top, not at
  `git -C`'s directory. From a subdirectory, `.buckconfig.local` is then listed as ignored, goes into
  `project.ignore`, and Buck reads it as absent: no version components again, and no cache address.
  Reproduced with git 2.56.1: from `sub/`, `--exclude=!/.buckconfig.local` leaves `.buckconfig.local` in
  the output; `--exclude=!/sub/.buckconfig.local` removes it.
- `update_git_excludes()` (`tine init` in a project that has a `.gitignore`) writes the anchored
  `GITIGNORE` entries such as `/buck-out` into `.git/info/exclude`, where they anchor at the repository
  top and miss the project's `buck-out`.

## Findings

### Finding the repository

`git rev-parse --show-prefix` from the project root answers with the project's path in the repository,
`builder-ext/`, or an empty string at the top. Better than `root.relative_to(--show-toplevel)`: git
resolves symlinks in the top level path, so `relative_to` fails for a project reached through a symlinked
directory.

Outside any repository, every git command exits 128, the same as for a broken repository. Keep today's
probe instead, extended to the parents: a `.git` in the root or any parent directory. That walk also
finds a repository that does not own the project:

- A project in a directory its repository ignores. `ls-files --others --ignored --directory` then prints
  only `./`, which today's code turns into the ignore entry `.`, hiding the whole project from Buck.
- A dotfile repository in `$HOME` that tracks nothing below the project.

Both have no commit touching the project. That is the test for the version: no commit touching the
project means no version components, with the reason recorded. For the ignores, a lone `./` means none.

### Counting: `--first-parent`, for the counts and the commit

The rendered version is `<base>^<count>-<commit>`; base and count order it, the commit names what was
built (`image/version.bzl:_render`). So the counts must never decrease as main moves on, and the commit
must hold the project's tree as built.

Plain `rev-list --count HEAD -- <path>` uses git's default history simplification: a merge that is
TREESAME to one parent follows only that parent, and the commits on the other side drop out. Which
commits count then depends on HEAD, and the count can go *down*. Reproduced, with a branch that lands as
a merge while main changes and reverts something in the project:

```
*   Merge branch 'side'      default: 2   --first-parent: 4
|\
| * side-touch               adds sub/s
* | main-revert              sub/f back to 0
* | main-touch               sub/f = 1    default: 3   --first-parent: 3
|/
* base
```

The merge's `sub/` equals the side's, so git follows only the side and drops `main-touch` and
`main-revert`: 3 before the merge, 2 after it.

`--first-parent` counts the commits along main's own line that change the project against their first
parent; a merge that brings changes counts once, and the commits on its side don't. Main only grows at
the end of that line, so the counts never decrease. `log -1 --first-parent --format=%H -- .` walks the same
line to the newest commit that changes the project; everything after it on the line leaves the project's
tree alone, so that commit holds the tree as built (here the merge). One rule for counts and commit. On a
linear history, as "rebase & merge" leaves it, all of these agree with the plain count anyway.

The exception is a "foxtrot" push: someone merges main into a branch and pushes that to main, so the
branch's line becomes main's first-parent line. GitHub's merge button never does that; branch protection
rules it out.

Source: `git rev-list --help`, "History Simplification" and `--first-parent`.

### A root project stays unchanged

A project at the repository top keeps today's queries, byte for byte, which differ from the above:

- A pathspec `-- .` would drop commits that change nothing (`--allow-empty`, which every
  `TestVersionComponents` test uses).
- `--first-parent` without a pathspec would not: but it changes the counts of every project with merges.
  Amutable-OS has 753 commits and 597 on its first-parent line (65 merges), and versions `"auto"` without
  any `v*` tag (`BUCK:331`). Its nightlies would drop from `0.0.0^753-…` to `0.0.0^597-…`, below
  everything already published, and sysupdate would stop updating. Switching needs a tag cut together with
  the tine update; not now.

So the two kinds of projects count differently once a merge lands: all ancestors at the top, the
first-parent line below it.

### Inputs outside the project root: Buck refuses them already

No scan needed. The project root Buck sees is the subdirectory (the furthest `.buckconfig`), and Buck
reads every input relative to it:

- **Relative symlink escaping the root:** an error when Buck reads the path. `read_path_metadata` joins
  the link's directory and its target with `join_system_normalized`, which yields a
  `ForwardRelativePathBuf` and fails on a leading `..`: "Invalid symlink at `<path>`: `<target>`"
  (`app/buck2_common/src/io/fs.rs:328-358`, `app/buck2_fs/src/paths/forward_rel_path.rs:663-681`). This
  covers exactly the symlinks that are inputs (sources, globbed files, directories handed to an action):
  a symlink nothing reads is no input and needs no refusal. The integration test pins this down, since
  tine carries a Buck fork.
- **Absolute symlink:** Buck keeps it as an `ExternalSymlink` and hashes its target *string*, not what it
  points to (`fs.rs:333-334`, `app/buck2_common/src/external_symlink.rs`). That is the intended meaning in
  image trees, e.g. systemd `.wants/` links to `/usr/lib/...`, and the same for root projects. It is no
  input outside the project and needs no refusal; refusing it would break such trees.
- **Cells:** `[cells]` paths are `ProjectRelativePath`s, so a cell cannot sit outside the project root
  (`app/buck2_common/src/legacy_configs/cells.rs:600-608`).
- **Unchanged and out of scope:** `tine mount` (a declared, machine-local development override, already
  outside the version, see `test_mounting_does_not_make_version_dirty`) and buckconfig includes or
  `~/.buckconfig` (machine configuration, the same for root projects).

builder-ext's one symlink,
`tree/.../multi-user.target.wants/builder-setup.target -> ../builder-setup.target`, stays inside.

### Cost

The pathspec makes git compare trees per commit instead of counting the commit graph. On a warm cache,
without changed-path Bloom filters:

| repository             | commits (first-parent) | `rev-list --count HEAD` | `--first-parent HEAD -- <dir>` | `log -1 --first-parent -- <dir>` |
|------------------------|------------------------|-------------------------|--------------------------------|----------------------------------|
| infra.git, builder-ext | 215 (181)              |                         | 4 ms                           |                                  |
| systemd, src/boot      | 95176 (43988)          | 28 ms                   | 400 ms                         | 4 ms                             |

tine runs `height` and `count` (plus one count per tag prefix) on every command. Fine for infra.git; a
large monorepo pays almost half a second per count, which `git commit-graph write --reachable
--changed-paths` cuts down. Document that, don't engineer around it now.

### builder-ext specifics

`tine/` is a plain clone at the pin in `bin/tine`, gitignored by `builder-ext/.gitignore`. Once ignores
work, `project.ignore` lists `tine`, as it already does for Amutable-OS; Buck resolves ignores per cell, so
the `tine` cell keeps working. The pin lives in the tracked `builder-ext/tine.lock.json`, so a tine update
is a commit inside the project and moves the version, as it should.

## Design

### `git_prefix(directory) -> str | None`

The directory's path in the git checkout around it: `""` at the checkout's top, `"builder-ext/"` below it,
None if no `.git` is in the directory or a parent. Both callers use it:

- `version_components(root)`: None records "not a git checkout", as today.
- `collect_project_ignores(root)`: None means no gitignored paths, as today. With an explicit `gitdir` (the
  tine cell mounted as a submodule) the prefix is `""` by construction, and discovery is skipped, since the
  submodule's `core.worktree` can still name the original checkout.

`git_ignored_paths(directory, prefix, ...)` takes the prefix from its caller and checks nothing itself.
The `--exclude=!/...` negations get the prefix, escaped with the existing `glob_literal()`. An output of
just `./` means the repository ignores the whole directory: return `[]`.

Only the project root searches parent directories. A repository whose top is a Buck project captures any
`.buckconfig` below it (`project_root()` takes the furthest), and mounts and the tine cell are each the top
of their own checkout: mounts keep today's own-`.git` check and prefix `""`.

### Version components

| component | project at the repository top (unchanged) | subdirectory project (pathspec `.` from the project root) |
|-----------|-------------------------------------------|------------------------------------------------------------|
| `commit`  | `rev-parse HEAD`                          | `log -1 --first-parent --format=%H -- .`; empty: no version, reason recorded |
| `height`  | `rev-list --count HEAD`                   | `rev-list --count --first-parent HEAD -- .`                |
| base tag  | `describe --tags --match 'v[0-9]*'`       | the same, see below                                        |
| `count`   | `rev-list --count <tag>..HEAD`            | `rev-list --count --first-parent <tag>..HEAD -- .`         |
| `count-<prefix>` | `rev-list --count <tag>..HEAD`     | `rev-list --count --first-parent <tag>..HEAD -- .`         |
| `dirty`   | `status --porcelain -unormal`             | `status --porcelain -unormal -- .`                         |

One tuple of extra arguments for the history queries (`--first-parent`, `--`, `.`) and one for `status`
(`--`, `.`), both empty for a root project, keeps this a single code path.
`describe` takes no pathspec; tags are explicit, so the base needs none.

With HEAD as the commit, every infra.git commit would give builder-ext a new version and thus new images,
although nothing in it changed. The last commit touching the project is also what a reader checks out to
see the project as built.

### Tags: `v*`, as for a root project

A subdirectory project takes its base from `v*` tags like a root project. Nobody pushes tags to these
repositories today; CI tags only its own checkout, on exactly the commit it builds:

- `aos-run --repo <r> --subdir <d> --tag <tag>` (infra 9d0a4cf) runs `git -C checkout tag "$tag"` and
  builds in `checkout/<d>`, with `v<date>` tags, "for e.g. tine's `version = "auto"`".
- The build server's pipeline (infra origin/k8s-nightly, 960f3c8..4e7c4ad) tags its job's checkout
  `v<date>`, plus `<prefix>-v<date>-<pin>` for `nightly_tags` (f77aa523's prefixes). It builds only
  repository tops: `job_checkout` at the top, `bin/tine` there, `tine.lock.json` read there, no `--subdir`
  to `aos-run`; and 4e7c4ad fails `nightly_tags` on EC2 builders.

Such a tag sits at HEAD, so the scoped count is 0 and the version is the bare tag either way. A
directory-specific series (e.g. `<directory name>-v*`) would have broken `aos-run --subdir --tag`, which
tags `v*`. Revisit once tags are pushed permanently: then a `v*` tag in a repository with several projects
versions all of them, and `job_checkout`'s `git fetch --tags origin` brings such tags into CI builds too.

The image level `[tine] version-tag-prefixes` (e.g. `k8s`) works unchanged in a subdirectory project, with
scoped counts.

### `tine init`

`update_git_excludes()` prefixes the anchored `GITIGNORE` entries (`/buck-out` → `/builder-ext/buck-out`);
`**/buck-out` stays. Without a project `.gitignore`, `init` writes one into the project directory, where
`/` already anchors right.

## Caveats

- **Moving a project restarts its counts.** Pathspecs don't follow renames. After a move, cut a `v*` tag
  above the last version, or raise the declared base of `"auto:<base>"`. Document it.
- **Pushed `v*` tags apply to every project in the repository**, see "Tags". Document it.
- **Same `height` across projects.** Two projects in one repository count independently; nothing compares
  their versions, so that is fine.
- **Two ways of counting.** A merge counts once below the top and with all its commits at the top, see "A
  root project stays unchanged". Unifying them is a separate change that needs a tag in each project with
  merges. Document the difference.
- **Foxtrot pushes** can lower a subdirectory project's counts, see "Counting".
- **Unchanged:** the shallow checkout refusal (CI must fetch enough history either way), the nearest tag
  caveat, and the rendering in `image/version.bzl`.

## Implementation

One commit each, pausing for review after each. Subjects follow `bin:`/`tests:` with lowercase verbs.
tine is public: commits, code, tests and docs describe the case neutrally ("a project below the top of its
git repository") and never name infra.git, builder-ext or Amutable-OS.

Done, on the parked branch `subdirectory-versions`: 1+2 squashed (c6ac340b), 3 (240b62f5), 4 (see
`git log main..subdirectory-versions`). The integration test takes 6 s, and fails against main 925925da
with "version "auto" needs the version components".

1. **`bin: find the git checkout of a project in a subdirectory`**: `git_prefix()`;
   `git_ignored_paths()` uses it, anchors the negations at the prefix, and treats a lone `./` as nothing.
   Fixes the ignores, independent of versions. Tests in `bin/tine_test.py`, beside the existing
   `git_ignored_paths` tests (around line 3690): a project in `proj/` of a repository lists its ignored
   paths relative to itself, keeps its `.buckconfig.local` visible under a `/.buckconfig.local` rule in
   its `.gitignore`, lists nothing from outside; a project in an ignored directory gets `[]`.
2. **`bin: anchor tine init's git excludes at the project`**: `update_git_excludes()` prefixes anchored
   entries. Test beside `TestInit`.
3. **`bin: scope a subdirectory project's version to its directory`**: the table above; "no commit
   touches <prefix>" as a reason. `docs/user/images.md` "Image versioning" gets a
   paragraph on subdirectory projects (scope, merges, moving, cost), `docs/design/architecture.md:239`
   one sentence. Tests: a `SubdirectoryRepositoryTestCase` next to `RepositoryTestCase`, with real file
   changes instead of `--allow-empty`:
   - commits outside `proj/` move none of `commit`, `height`, `count`;
   - a commit inside moves `height` and `count` by one and becomes `commit`;
   - the merge scenario from "Counting" raises `height` by one and makes the merge `commit`;
   - uncommitted work outside `proj/` stays clean, inside sets `dirty`;
   - `proj/` without any commit records the reason;
   - a `v1.0` tag sets the base, and a commit outside `proj/` after it keeps `count` 0;
   - the existing `TestVersionComponents` stay as they are: they prove the root project is unchanged,
     since their empty commits would not count under a pathspec.
4. **`tests: build a project in a repository subdirectory`**: the integration test below, a
   `python.binary` in `tests/BUCK` (`deps = ["//:util"]`, like `rebuild-reproducibility`), and a
   `tools/ci.sh` group `subdirectory-project` beside `rebuild-reproducibility` and `remote-cache`.

### Integration test: `tests/subdirectory_project.py`

Builds the structure of infra.git's builder-ext from scratch in a temporary directory, with the code under
test, and checks what only a real Buck shows: that it finds the project, reads the generated block (not
ignored), and resolves a scoped version.

1. A repository with a `README` at its top and `proj/` holding `hello.txt`, an `escape -> ../README`
   symlink, and a `BUCK`:
   ```Starlark
   load("@tine//image:defs.bzl", "image")
   export_file(name = "hello", src = "hello.txt", labels = [image.resolve_version("hello", "auto")])
   export_file(name = "escape", src = "escape")
   ```
2. The tine cell at `proj/tine`: `git clone --shared` of the checkout under test (found with `buck audit
   cell tine --paths-only`, as `tools/dev.py:_cell_root` does), detached at `git stash create`, or HEAD
   for a clean checkout. That carries committed and modified tracked files; a new file needs `git add`.
   Then `proj/tine/bin/tine init` as in README, and `/tine/` appended to `proj/.gitignore` as builder-ext
   has it. Commit everything and tag `v1.0`, as `aos-run --tag` does.
3. Run `proj/tine/bin/tine buck ...` with git's global and system configuration isolated (as
   `isolate_git()` does) and without the outer command's `TINE_MOUNTS` and `BUCK*` variables, so the
   nested tine sees a fresh project rather than the namespace it runs in:
   - `uquery //:hello --output-attribute labels --json` gives `1.0`;
   - after a commit changing `README`: still `1.0`;
   - after a commit changing `proj/hello.txt`: `1.0^1-<its hash, 12 characters>`;
   - `build //:hello` succeeds;
   - `build //:escape` fails with "Invalid symlink".

## Verification

- `buck run tine//tools:check` green after each commit (lint plus `bin` unit tests).
- `buck run tine//tests:subdirectory-project`, and `tools/ci.sh subdirectory-project`.
- In infra.git: point `builder-ext/tine` at the branch, run `bin/tine buck audit config tine`, and check
  `version-*` keys appear, `project.ignore` lists `tine` and not `.buckconfig.local`, and `bin/tine buck
  build //:aos-builder` names the extension `aos-builder_0.0.0^<n>-<hash>_all.sysext.raw` once the image
  declares `version = "auto"` (an infra.git change, not part of this series).
