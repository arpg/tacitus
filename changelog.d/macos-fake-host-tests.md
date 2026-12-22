- **The root step's fake-host tests pass on a Mac.** The stubs for the
  hardened services ran the system's `python3`, which is 3.9 on a Mac and
  cannot load the seed. They run the test's own interpreter now, and a
  new test names each host tool a step check runs and asserts it has a stub.
