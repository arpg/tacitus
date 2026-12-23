- **On Linux the mail mediator is kept from one more kind of socket of yours, and the check of its sandbox says what stays open.**
  A socket with no path (a display that asks a local user for no cookie)
  is refused where your computer's AppArmor holds such a rule. The root
  step asks the kernel and writes the rule only where it works, and the
  profile records the answer. When the step gets no answer, the doctor
  warns and asks for the step again. The boundary audit and the doctor now end
  the mediator's line with what its level does not close: files and
  sockets of yours in `/tmp` or your home under names its lists do not
  have. An install hardened before this shows a warning until
  `sudo bash deploy/harden-permissions.sh` runs once; it restarts the
  chat bot and the mail mediator.
- **The mail mediator no longer leaves finished processes behind.** On a
  computer with systemd 257 or later the mediator has a process list of
  its own, where a program left behind by a tool it stopped stayed in
  the list until a restart. A small first process now clears each one.
- **A setting only you can turn on is read the same everywhere.** A read
  of your copy of the policy switches never writes it. The mail mediator
  reads that file where it cannot write it, and a read there could take
  every switch as off. Each scheduled run copies a switch your copy does
  not name yet, also while Tacitus is paused; until then such a switch
  counts as off, and `policy_switches.py show` lists the ones that wait.
