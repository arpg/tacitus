- **Test runs no longer queue on one machine-wide lock.** Only the browser lane
  and the stress run take a slot from a small pool (one per 8 cores, 1 to 4,
  `HEAVY_LOCK_SLOTS` overrides); the rest of the wall takes none. The deploy
  hook's wall has a slot reserved for it. A waiting run names the holders each
  minute and exits 75 after `--max-wait` seconds (default 1200).
