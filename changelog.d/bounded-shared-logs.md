- **Every log has a bound or is named a record.** The daily rotation now
  packs the bot's scheduling dumps a month old into one archive per month
  and a plugin's failed-run dumps with its day logs. Logs that a
  measurement, a backtest or an audit reads whole (the mediator's audit,
  the cost log, the outbound and closure logs) are never rotated; one
  past 50 MB is named in the daily log and the doctor's `logs: records`
  row warns. docs/SETUP.md, "Logs", lists every log with its bound.
