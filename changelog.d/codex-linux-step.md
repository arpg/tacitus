- **The Codex step on Linux gives the assistant a complete Codex.** `bash
  deploy/enable-codex.sh` now makes the folder where Codex puts its answer.
  Without that folder, on a new install, Codex could start no work. It also
  copies Codex's package in its own layout, so that Codex finds the search
  program it brings (`rg`). A new Codex that does not start leaves the one the
  assistant had. If you use Codex on Linux, run the step once more.
- **On a Mac, the Codex step's answer also decides who sorts your mail.** Your
  own Codex sorts mail only when it is the very program that passed the step's
  last check. Else Claude sorts the mail. After each update of Codex, run the
  step again. If you use Codex on a Mac, run `bash
  deploy/enable-codex.sh` once more: until then Claude sorts the mail. The
  mail mediator's sandbox keeps the record of the check read-only. An update
  alone does not change the sandbox: run `sudo bash deploy/apply-host.sh`
  once.
