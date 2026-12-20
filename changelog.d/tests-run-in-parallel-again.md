- **Test runs no longer queue on one machine-wide lock.** Only the browser lane
  and the stress run take a slot from a small pool (one per 8 cores, 1 to 4,
  `HEAVY_LOCK_SLOTS` overrides); the rest of the wall takes none. The deploy
  hook's wall has a slot reserved for it. A waiting run names the holders each
  minute and exits 75 after `--max-wait` seconds (default 1200).
- **A pull request now runs the wall and the stress run on GitHub.** The
  `ci` check is green only when the Linux wall and the stress run passed, so
  a contributor runs only the tests of the files they touch.
