- **Tacitus now checks itself every ten minutes on every kind of
  install, and tells you when something stopped.** A stopped assistant, a
  briefing that did not come and a sign-in that ended show on the status
  light, or as a message on Slack. If you set up phone alerts, a stopped
  assistant also reaches your phone. One problem gives one alert a day. The
  first day of a new install stays quiet while you sign in. In Docker the
  check starts by itself with this version; with Slack alone, it does not
  see a stopped assistant yet. On a Linux computer or a Mac, an update does
  not add the check: run `./scripts/install/setup.sh --install-cron` once. If
  you keep a `~/crontab.master`, then also run `crontab -l >
  ~/crontab.master`. If your own schedule already runs the check, your line
  stays and no second one is added.
