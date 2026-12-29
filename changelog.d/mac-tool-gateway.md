- **On a Mac, your own model can answer chat messages.** If you run your
  own model, `sudo bash deploy/enable-tool-gateway.sh` now sets up the
  service it needs on a Mac too. The service listens on this computer only
  and updates restart it. `--status` says if it runs and `--rollback`
  removes it. The project board stays on Linux; on a Mac, use Home in the
  web app.
- **An answer now says when your own model did not give it.** When your own
  model does not answer a message, Claude or Codex answers instead, and the
  line under the answer says "(your own model did not answer)".
