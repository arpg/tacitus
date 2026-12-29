- **The daily safety check compares the installed parts with the version that is live.**
  The mail gate and the lists of refused commands are compared with the
  release that runs, also on an install that updates itself. The gate's
  update command, `enable-graph-gate.sh --update`, installs that same
  version; `--update --from-checkout` installs the commit of your
  checkout, to step back. An install you deploy yourself works as before.
