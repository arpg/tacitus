- **The Docker install works with Codex alone, with Claude alone or with
  both.** `docker compose run --rm setup` asks which AI does the work, as the
  normal install does, and signs ea-bot in with a link and a code. Codex
  needs one line in the settings file `.env` first. Setup and each start
  check that Codex keeps its own limits; when they do not hold, no Codex work
  starts and setup says what to change (docs/docker.md, Codex). When the
  Codex sign-in ends, `connect Codex` in the chat signs in again from your
  phone, as on the normal install.
