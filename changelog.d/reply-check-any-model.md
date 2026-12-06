- **The reply check in project rooms works when Codex answers.** A room
  reply that states a status with no read behind it, or says something
  does not exist, goes back once for a read before it posts, now on
  Codex as well as Claude: a Codex turn's check runs on a new Codex
  thread with the message, the reply and the commands the turn ran. A
  check that fails or runs past five minutes posts the first reply, and
  the event, send and publish cards the first reply staged are kept out
  of the check's reach and still post. The weekly line on Home counts
  the checks of both. It stays off where `room_reply_check` is false in
  ea-config.json.
