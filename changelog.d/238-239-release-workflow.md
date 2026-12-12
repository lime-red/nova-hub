### Changed
- **A release tag is gated on its tests, and its notes publish themselves**
  (#239, #238). Pushing `vX.Y.Z` now runs a single `release` workflow, which
  replaces `frontend-dist`:
  - **gate**: checks the tag is on main and matches `backend/core/version.py`
    and `frontend/package.json`, then waits for `tests / unit` and
    `tests / frontend` to pass on its commit (`deploy/ci/gate.py`).
  - **frontend**: builds and publishes the SPA, as before, but only once the
    gate is open. A failing tag gets no build, and `deploy.sh` won't deploy
    a tag without one.
  - **notes**: `tools/release.sh` publishes the changelog section on gitea and
    GitHub. It now uses GitHub's API with `GH_TOKEN` instead of `gh`, waits
    for the push mirror to carry the tag, and reports each side's refusal.
