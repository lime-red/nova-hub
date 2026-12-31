### Fixed
- **Approving an application no longer grants the hub's own BBS index**
  (#374). A board granted `[hub] bbs_index` was left out of the generated
  nodelist without a word. Approval now refuses it, and the review never
  suggests it, including for a board that already held it in another league.
  Adding or editing a member on the league page refuses it too.
