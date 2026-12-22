- **On a Mac the assistant account can no longer connect to your Mac's own services or to addresses on your local network.**
  The one root step (`sudo bash deploy/apply-host.sh`) now loads the
  network policy on a Mac too, as pf rules for the assistant account:
  its TCP and UDP connections to this Mac (the web chat's port included),
  to local networks and to the tailnet are refused, while it still reaches
  the resolver, its own deck servers, the tool gateway and the internet. A
  job checks every minute that the policy is in effect, follows a network
  you join, turns pf back on when another program turned it off, and
  refuses every local range when the rules file cannot be trusted; the
  doctor and the status light show within a minute when it is not in
  effect. pf cannot hold back ping, multicast or a neighbour's IPv6
  link-local address, and the audit says so.
