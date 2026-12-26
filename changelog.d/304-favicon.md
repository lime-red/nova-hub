### Added
- **The hub has an icon** (#304): lime's NovaHub starburst, as `favicon.ico`
  (16, 32 and 48 px), `favicon.svg` (which follows the browser's light or dark
  scheme) and a 180 px `apple-touch-icon.png`, linked from the console's
  `index.html`. The hub serves these three names from the root of the build
  before the SPA catch-all, from a fixed list, so `/favicon.ico` no longer
  answers with `index.html`. Any other path still gets the SPA, and a missing
  icon is a 404.
