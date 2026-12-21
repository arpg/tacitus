- **On a Mac the assistant account can no longer reach your Mac's own services or your local network.**
  The one root step (`sudo bash deploy/apply-host.sh`) now loads the
  network policy on a Mac too, as pf rules for the assistant account
  only: its connections to this Mac (the web chat's port included) and to
  local networks and the tailnet are refused, while it still reaches the
  resolver, its own deck servers, the tool gateway and the internet. A job
  loads the rules again at every boot and every five minutes, turns pf
  back on when another program turned it off, and refuses every local
  range when the rules file cannot be trusted. The boundary audit probes
  it and the doctor reports it. pf cannot match ICMP or IPv6 link-local
  addresses, and the audit says so.
