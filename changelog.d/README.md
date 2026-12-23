# Changelog fragments

Don't edit `CHANGELOG.md` in a PR. Add one file here instead, named for the
issue it closes, holding the lines the PR would have put under
`## [Unreleased]`:

```
changelog.d/127-scores-ans.md
```

```markdown
### Fixed
- **A league's Scores no longer show `SCORES.ANS`** (#127). The league page
  showed it as a ninth tab, "Scores", alongside the eight rankings.
```

Headings are `### Added`, `### Changed`, `### Deprecated`, `### Removed`,
`### Fixed` and `### Security`. One fragment may use several.

Every PR adds its own file, so two open PRs never touch the same lines and
never conflict over the changelog.

At release, `tools/changelog.py release <version>` gathers the fragments into a
`## [<version>] - <date>` section of `CHANGELOG.md`, one heading each, and
deletes them. Commit both changes in the release commit.
`tools/changelog.py preview` shows what that section will say, and
`tools/changelog.py check` checks the fragments. CI runs the check as a test.

The order of a release:

1. **Release PR:** on a branch from fresh `main`, make the release commit:
   `tools/changelog.py release <version>`, then the version bump in
   `backend/core/version.py` and `frontend/package.json`, then
   `export_api_docs.py`. Open a PR for it, like any other change, and merge it
   once it's reviewed. Never push the release commit straight to `main`.
   **Just before merging**, fetch and check whether `main` gained fragments
   since the branch was cut (`git diff --name-only --diff-filter=A
   HEAD...origin/main -- changelog.d/`). If it did, remake the release commit on
   current `origin/main` (rerun the three steps above), push it, and have the
   PR reviewed again: otherwise those changes ship without their notes.
2. **Tag the merged commit** (`vX.Y.Z`) on freshly fetched `origin/main`, not
   the branch (the gate refuses a tag that isn't on main), and push the tag.
   First check that `git ls-tree --name-only <merged-sha>:changelog.d` lists
   only `README.md`; a leftover fragment means notes are missing from the
   release section, so fix them in a follow-up PR before tagging.
   It needn't wait for CI: the
   `release` workflow's gate waits for the commit's tests, then builds the
   frontend and runs **`tools/release.sh <tag>`**, which publishes the notes
   on gitea and GitHub. A tag whose tests fail gets neither, and `deploy.sh`
   won't deploy it.
3. By hand, `tools/release.sh <tag>` is only for a tag CI missed, or with
   `--dry-run` to preview. It reads the notes from the tag's `CHANGELOG.md`,
   not the working tree's, so the checkout can be on any branch or behind.
   It needs `GITEA_TOKEN` and `GH_TOKEN` (no more `gh`).
