- **The reply check in project rooms says what it caught and what it
  cost.** Home's weekly line now has a second line under last week's
  closing line: how many room replies Tacitus double-checked, how many
  it changed after a fresh look, and the share of the chat's model cost
  the checks took. Two check patterns that never changed a reply no
  longer trigger, and the check leaves alone a reply that Codex or the
  local model wrote, since its second pass could not see that reply.
  `reply_check_report.py` prints the full numbers, week by week, with a
  backtest of the trigger set.
