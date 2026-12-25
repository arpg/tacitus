- **Commands in the Docker install start faster.** The image holds
  Python's standard library compiled, so a script no longer compiles it
  again at each start. The project board also starts without a wait on a
  machine whose own name does not resolve.
