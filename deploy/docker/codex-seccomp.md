# codex-seccomp.json

The system calls a program may make in the containers that run AI turns,
where a person uses Codex (deploy/docker/codex.yaml). Every other container
keeps Docker's own list.

| | |
|---|---|
| Source | Docker's default list, `seccomp/default.json` of https://github.com/moby/profiles |
| Version | tag `seccomp/v0.3.0` |
| SHA-256 of that file | `6416b47770785a41ac59073cdc77d9fe98517df2799dc83ef207e622de3053f6` |
| License | Apache License 2.0, the Moby authors |

The file is that list, unchanged, with three rules at its end:

| Call | When |
|---|---|
| `clone` | only to start a program in a new user namespace |
| `unshare` | only for a new user namespace and nothing beside it |
| `mount`, `umount2`, `pivot_root` | always; the kernel still asks for rights that a program here has only inside its own namespace |

bwrap, which Codex ships, makes the sandbox around each command with these
five calls. Without any one of them it stops, and Codex runs no command.
`clone3` and `setns` are not needed and stay as Docker has them.

`tests/test_docker_stack.py` says that nothing else differs: it takes the
three rules off and compares the sum above. To take a later version, get its
`default.json`, add the three rules, write the new tag and sum here and in
the test, then run `bash tests/install/docker-smoke.sh codex`.
