- **Priority alerts come only for people on your list and mail you
  flagged, and each says why.** Over eight months of the maintainer's own
  alerts, about one in ten was answered within a day, and "reminder"
  fired most and was almost never answered. `priority_alerts.mode` in
  `ea-config.json` chooses: `people` (the default), `all` (also the
  sender's importance mark and words such as "urgent" and "deadline";
  "reminder" and "asap" are gone) or `off`. An alert opens with its
  reason ("from someone on your list", "you flagged it").
  `python3 preprocessor/priority_alerts.py report` measures each trigger
  on your own alerts.
- **The system's own notices stop counting as unread once nothing is left
  to do.** A priority alert stops counting once its mail is answered,
  archived or closed; a "could not run" line once a later run of the
  same job works; an alert for the status light once the light runs
  again; any of them after three days. A check you must read still
  counts until you read it. A run that could not do its work now counts
  as a failed run, so three in a row show on the status light.
  `python3 preprocessor/system_notices.py cleanup` shows the old notices
  it would mark read; `--apply` marks them.
