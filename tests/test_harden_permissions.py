"""The deploy hook and the harden script keep the services off ea-bot's tree.

Gaps closed: the services load their environment from a crh-owned file and
run their code and interpreter from crh-owned paths (/opt, private home),
never from /home/ea-bot, whose parent ea-bot owns. The deploy hook mirrors
the committed tree into the crh-owned live path on every commit.
"""
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOOK = (REPO / ".githooks" / "post-commit").read_text()
HARDEN = (REPO / "deploy" / "harden-permissions.sh").read_text()


def test_hook_mirrors_the_committed_tree_into_the_crh_owned_live_path():
    assert 'LIVE_DIR="/opt/ea-system"' in HOOK
    # the live tree comes from `git archive` of the committer's repo, never
    # from ea-bot's copy
    assert 'rsync -a --delete --exclude ".git" "$EXPORT_DIR/" "$LIVE_DIR/"' in HOOK
    assert '"$DEPLOY_DIR/" "$LIVE_DIR/"' not in HOOK
    assert 'archive --format=tar HEAD' in HARDEN and '"$EXPORT/" "$LIVE/"' in HARDEN
    assert '"$EABOT_TREE/" "$LIVE/"' not in HARDEN
    # a failed live sync must stop the deploy, like a failed fetch
    seg = HOOK[HOOK.index("LIVE SYNC FAILED"):]
    assert "exit 1" in seg[:120]
    # the live tree has no .git, so the deploy leaves the commit beside the code
    assert 'rev-parse --short HEAD > "$LIVE_DIR/.deployed-commit"' in HOOK
    assert 'rev-parse --short HEAD > "$LIVE/.deployed-commit"' in HARDEN
    assert 'git -C "$EABOT_TREE"' not in HARDEN


def test_harden_moves_both_services_off_ea_bot_tree():
    assert HARDEN.startswith("#!/usr/bin/env bash")
    assert 'if [ "$(id -u)" -ne 0 ]' in HARDEN          # must run as root
    # code + interpreter come from crh-owned paths, never /home/ea-bot
    assert "LIVE=/opt/ea-system" in HARDEN
    assert "VENV_PY=" in HARDEN and "systemctl show -p ExecStart --value ea-chat-bot" in HARDEN
    for unit in ("ea-chat-bot.service.d", "ea-mail-mediator.service.d"):
        assert unit in HARDEN
    # ExecStart is reset then repointed at the live tree for both units; the
    # updater's own unit (docs/updates.md) runs from the live tree too
    assert HARDEN.count("ExecStart=\n") == 2
    assert HARDEN.count("ExecStart=$VENV_PY $LIVE/") == 3
    assert "ExecStart=$VENV_PY $LIVE/scripts/update.py run" in HARDEN
    # the bot's environment file is crh-owned, and the ea-bot .env is dropped
    assert "BOT_ENV=\"$OWNER_HOME/.ea-private/bot.env\"" in HARDEN
    assert "EnvironmentFile=\n" in HARDEN and "EnvironmentFile=$BOT_ENV" in HARDEN
    assert 'chown "$OWNER":"$OWNER" "$BOT_ENV"; chmod 600 "$BOT_ENV"' in HARDEN
    # no service is left pointing into ea-bot's tree for code or interpreter
    assert "$EABOT_TREE/ea-chat-bot.py" in HARDEN  # references, does not RUN from ea-bot tree
    assert "OWNER=\"${SUDO_USER:-}\"" in HARDEN  # owner-agnostic
    # it verifies the result and is reversible
    assert "systemctl is-active" in HARDEN and "revert:" in HARDEN


SANDBOX_SH = REPO / "deploy" / "mediator-sandbox.sh"
ENABLE = (REPO / "deploy" / "enable-mail-mediation.sh").read_text()


def _sandbox_lines(systemd: str = "255") -> list[str]:
    import os
    import subprocess
    out = subprocess.run(
        ["bash", "-c", f'. "{SANDBOX_SH}"; mediator_sandbox /home/owner /home/ea-bot'],
        capture_output=True, text=True, check=True,
        env=dict(os.environ, MEDIATOR_SYSTEMD_VERSION=systemd)).stdout
    return [ln for ln in out.splitlines() if ln.strip()]


def test_mediator_unit_runs_in_a_sandbox_both_installers_share():
    lines = _sandbox_lines()
    keys = {ln.split("=", 1)[0] for ln in lines}
    assert "ProtectSystem=strict" in lines and "ProtectHome=read-only" in lines
    writable = [p.lstrip("-") for ln in lines if ln.startswith("ReadWritePaths=")
                for p in ln.split("=", 1)[1].split()]
    for need in ("/home/ea-bot", "/tmp", "/home/owner/.ea-private",
                 "/home/owner/.ea-mediator-staging"):
        assert need in writable, need
    # nothing inside ea-bot's home is named: systemd follows a symlink there
    assert not [p for p in writable if p.startswith("/home/ea-bot/")]
    # no other path under the owner's home is writable
    assert not [p for p in writable if p.startswith("/home/owner")
                and p not in ("/home/owner/.ea-private", "/home/owner/.ea-mediator-staging")]
    hidden, session, daemons = [ln for ln in lines if ln.startswith("InaccessiblePaths=")]
    # The owner's session sockets (#941): the folders that hold them are
    # hidden whole, so a session's folder made again later stays hidden.
    # (A made-up home that exists, as in the Docker image, adds its owner's
    # tmux folder: test_the_owners_tmux_folder_is_hidden_by_the_uid_that_owns_the_home.)
    session = session.split("=", 1)[1].split()
    assert session[:4] == ["-/run/user", "-/run/screen", "-/tmp/.X11-unix", "-/tmp/.ICE-unix"]
    assert not [w for w in session[4:] if not w.startswith("-/tmp/tmux-")], session
    # Daemons that act as root for whoever connects, which a group of the
    # owner's may open (systemd's User= gives the unit every group).
    for path in ("/run/docker.sock", "/run/containerd", "/run/podman", "/run/libvirt", "/run/incus",
                 "/var/lib/lxd/unix.socket", "/var/snap/lxd/common/lxd/unix.socket", "/var/lib/incus/unix.socket"):
        assert f"-{path}" in daemons.split("=", 1)[1].split(), path
    assert all(w.startswith("-/") for w in daemons.split("=", 1)[1].split()), daemons
    for name in (".ssh", ".gnupg", ".aws", ".config/gh", ".netrc", ".docker", ".kube", ".claude",
                 ".mozilla", ".local/share/keyrings", ".cache/ibus"):
        assert f"-/home/owner/{name}" in hidden.split("=", 1)[1].split(), name
    # What owner processes outside the sandbox load from the owner-private
    # directory is a read-only mount: the services' env files, the chat
    # settings, the plugin lock and the plugins, the card stores.
    (readonly,) = [ln for ln in lines if ln.startswith("ReadOnlyPaths=")]
    for name in ("bot.env", "secrets.env", "chat.json", "plugins.lock.json", "plugins-policy.json", "button-payloads.json",
                 "draft-confirmations.json", "webchat.sqlite", "webchat-owner-ids.json", "webchat-serve.sock"):
        assert f"-/home/owner/.ea-private/{name}" in readonly.split("=", 1)[1].split(), name
    # What the mediator writes itself is not read-only to it: its
    # consume-token verb rewrites the plugin card tokens, and an owner
    # plugin's verbs keep their state in the plugin's own folder.
    for name in ("plugin-card-tokens.json", "plugins"):
        assert f"-/home/owner/.ea-private/{name}" not in readonly.split("=", 1)[1].split(), name
    # sudo -u ea-bot carries the resident-side file copies, and no_new_privs
    # stops sudo; /tmp is an allowed root the resident must see
    for off in ("NoNewPrivileges", "PrivateTmp", "SystemCallFilter", "PrivateDevices",
                "RestrictSUIDSGID", "RestrictNamespaces", "ProtectKernelModules",
                "LockPersonality", "MemoryDenyWriteExecute", "RestrictAddressFamilies",
                "RemoveIPC", "CapabilityBoundingSet", "ProcSubset"):
        assert off not in keys, off
    # Other users' processes are hidden (a unit without the profile);
    # /proc/net/tcp, which the deck route check reads, stays
    # (ProcSubset=pid would take it away).
    assert "ProtectProc=invisible" in lines
    # both installers source the one file and write its lines into the unit,
    # with the AppArmor profile named when it loaded
    assert '. "$REPO_DIR/deploy/mediator-sandbox.sh"' in HARDEN
    assert '$(mediator_sandbox "$OWNER_HOME" "$EABOT_HOME" "$1" "${2:-}")' in HARDEN
    assert 'mediator_apparmor_install "$OWNER_HOME" && MEDIATOR_AA=apparmor' in HARDEN
    assert 'mediator_sandbox_report "$MEDIATOR_AA"' in HARDEN and 'mediator_sandbox_report "$aa"' in ENABLE
    assert 'write_mediator_dropin "$MEDIATOR_AA"' in HARDEN
    assert 'mediator_sandbox_dirs "$OWNER" "$OWNER_HOME"' in HARDEN
    assert '. "$SRC/deploy/mediator-sandbox.sh"' in ENABLE
    assert '$(mediator_sandbox "$REAL_HOME" "$EA_BOT_HOME" "$aa")' in ENABLE
    assert 'mediator_apparmor_install "$REAL_HOME" && aa=apparmor' in ENABLE
    assert 'mediator_sandbox_dirs "$REAL_USER" "$REAL_HOME"' in ENABLE
    # the harden run checks the sandbox took effect
    assert "systemctl show -p ProtectSystem --value" in HARDEN


# ── the mediator's AppArmor profile (#925) ───────────────────────────
# A read-only mount of a file goes when an owner process rewrites the file
# by rename (the kernel's vfs_rename drops every mount on the replaced
# file), so the guard on what owner processes outside the sandbox trust
# also holds by path, under a profile. tests/test_mediator_guard_live.py
# runs both on a real unit on a disposable runner.

def _sandbox_call(call: str) -> str:
    import os
    import subprocess
    return subprocess.run(["bash", "-c", f'. "{SANDBOX_SH}"; {call}'],
                          capture_output=True, text=True, check=True,
                          env=dict(os.environ, MEDIATOR_SYSTEMD_VERSION="255")).stdout


def _lists() -> tuple[list[str], list[str]]:
    import re
    text = SANDBOX_SH.read_text()
    words = [re.search(rf'^{k}="([^"]*)"', text, re.M).group(1).split() for k in ("PRIVATE_READONLY", "HIDDEN")]
    return words[0], words[1]


def test_the_unit_gets_a_process_list_of_its_own_where_systemd_has_one():
    """PrivatePIDs= came with systemd 257 (#941): with it no other process
    has a /proc entry the mediator can open. An older systemd warns at
    every load of a line it does not know, so the line is written only for
    one that knows it, and the step's report says which this host got."""
    import os
    import subprocess
    for version, want in (("259 (259.9-0made-up)", True), ("257", True), ("256", False), ("249", False),
                          ("258~rc1", True)):
        lines = _sandbox_lines(version)
        assert ("PrivatePIDs=yes" in lines) == want, version
        assert lines[-1].startswith("AppArmorProfile="), lines[-1]

    def report(version: str, arg: str = "") -> str:
        return subprocess.run(["bash", "-c", f'. "{SANDBOX_SH}"; mediator_sandbox_report {arg}'],
                              capture_output=True, text=True, check=True,
                              env=dict(os.environ, MEDIATOR_SYSTEMD_VERSION=version)).stdout
    assert "its own (PrivatePIDs=yes, systemd 259)" in report("259")
    old = report("252")
    assert "systemd 252 has no PrivatePIDs=" in old and "stays reachable to it through /proc" in old
    assert "(an ssh agent, a new tmux) answers it, and so does one with an abstract address" in old
    with_profile = report("255", "apparmor")
    assert "its AppArmor profile refuses it a look into another process" in with_profile
    assert "stays reachable" not in with_profile
    # What no host closes is said on every host, with the profile or not.
    for text in (old, with_profile, report("259")):
        assert "still open to the mediator on every host: a file or socket of yours in /tmp or your home" in text
    # No systemd to ask (a made-up PATH): no line for it, and no error.
    r = subprocess.run(["bash", "-c", f'. "{SANDBOX_SH}"; PATH=/nonexistent mediator_systemd_version'],
                       capture_output=True, text=True)
    assert r.stdout == "0", (r.stdout, r.stderr)


def test_the_lines_a_newer_step_added_can_be_left_out_one_kind_at_a_time():
    """mediator_settle looks for the line that stops a mediator by leaving
    out the process list of its own, the hidden session and daemon
    folders, or both. Nothing else changes with them."""
    import os
    import subprocess

    def lines(without: str) -> list[str]:
        out = subprocess.run(["bash", "-c", f'. "{SANDBOX_SH}"; mediator_sandbox /home/owner /home/ea-bot apparmor "$0"',
                              without], capture_output=True, text=True, check=True,
                             env=dict(os.environ, MEDIATOR_SYSTEMD_VERSION="259")).stdout
        return [ln for ln in out.splitlines() if ln.strip()]
    whole = lines("")
    assert "PrivatePIDs=yes" in whole and len([ln for ln in whole if ln.startswith("InaccessiblePaths=")]) == 3
    assert lines("pids") == [ln for ln in whole if ln != "PrivatePIDs=yes"]
    kept = [ln for ln in whole if not ln.startswith(("InaccessiblePaths=-/run/user", "InaccessiblePaths=-/run/docker.sock"))]
    assert lines("hide") == kept and "InaccessiblePaths=-/home/owner/.ssh" in " ".join(kept)
    assert lines("pids hide") == [ln for ln in kept if ln != "PrivatePIDs=yes"]
    for name in ("ProtectSystem=strict", "ProtectHome=read-only", "AppArmorProfile=ea-mail-mediator"):
        assert name in lines("pids hide"), name


def test_the_owners_tmux_folder_is_hidden_by_the_uid_that_owns_the_home(tmp_path):
    import os
    import subprocess
    import sys
    import pytest
    if not sys.platform.startswith("linux"):
        pytest.skip("the unit is Linux's; its stat is asked for the uid")
    out = subprocess.run(["bash", "-c", f'. "{SANDBOX_SH}"; mediator_sandbox "$0" /home/ea-bot', str(tmp_path)],
                         capture_output=True, text=True, check=True,
                         env=dict(os.environ, MEDIATOR_SYSTEMD_VERSION="255")).stdout
    assert f" -/tmp/.ICE-unix -/tmp/tmux-{os.stat(tmp_path).st_uid}\n" in out


def test_the_unit_names_the_profile_only_when_it_loaded():
    with_aa = [ln for ln in _sandbox_call("mediator_sandbox /home/owner /home/ea-bot apparmor").splitlines() if ln]
    without = [ln for ln in _sandbox_call("mediator_sandbox /home/owner /home/ea-bot").splitlines() if ln]
    assert "AppArmorProfile=ea-mail-mediator" in with_aa
    # Without it the line clears a profile an earlier unit file named, so a
    # drop-in never points the unit at a profile the kernel lacks.
    assert "AppArmorProfile=" in without and not [ln for ln in without if ln.startswith("AppArmorProfile=e")]
    # Under the profile no process may look into another, and the kernel
    # hides from a process each /proc entry it may not look into: with
    # ProtectProc= too, the mediator's own programs would not see one
    # another there. So that line is the unit's only without the profile.
    # With it the line says "default", which undoes what a unit file written
    # without the profile set (a drop-in keeps a value it does not name).
    assert "ProtectProc=invisible" in without and "ProtectProc=default" in with_aa
    assert "ProtectProc=invisible" not in with_aa
    assert [ln for ln in with_aa if not ln.startswith(("AppArmorProfile", "ProtectProc"))] == \
        [ln for ln in without if not ln.startswith(("AppArmorProfile", "ProtectProc"))]


def test_the_profile_refuses_every_guarded_name_by_path_and_hides_the_credential_stores():
    readonly, hidden = _lists()
    for abi in ("4.0", "3.0"):
        prof = _sandbox_call(f"mediator_apparmor_profile /home/owner {abi}")
        assert prof.splitlines()[3] == f"abi <abi/{abi}>,"
        assert "profile ea-mail-mediator flags=(attach_disconnected) {" in prof
        assert ("\n  allow all,\n" in prof) == (abi == "4.0")
        for w in readonly:
            assert f'  deny "/home/owner/.ea-private/{w}{{,/,/**}}" wl,\n' in prof, w
        for w in hidden:
            assert f'  deny "/home/owner/{w}{{,/,/**}}" rwl,\n' in prof, w
        assert '  deny "/home/owner/.ea-private/" w,\n' in prof
    assert _sandbox_call("mediator_apparmor_profile /home/owner") == _sandbox_call("mediator_apparmor_profile /home/owner 4.0")
    prof = _sandbox_call("mediator_apparmor_profile /home/owner")
    # Under the owner-private directory it denies nothing else: the mediator
    # writes its own files there (the card tokens, the plugins' state).
    priv_rules = [ln for ln in prof.splitlines() if '"/home/owner/.ea-private/' in ln]
    assert len(priv_rules) == len(readonly) + 1
    for mine in ("plugin-card-tokens.json", "plugins{", "logs"):
        assert f'/.ea-private/{mine}' not in prof, mine


def test_the_profile_has_no_way_out_and_no_way_to_rename_its_files():
    """A path rule matches the name a process uses, so the profile also
    stops a change of what is mounted where (a bind mount would give the
    files a name no rule covers), a change of profile and policy loads."""
    for abi in ("4.0", "3.0"):
        prof = _sandbox_call(f"mediator_apparmor_profile /home/owner {abi}")
        for rule in ("deny change_profile,", "deny capability mac_admin,", "deny capability mac_override,",
                     "deny mount,", "deny remount,", "deny umount,", "deny pivot_root,"):
            assert f"\n  {rule}\n" in prof, rule
        rules = [ln.split("#")[0].strip() for ln in prof.splitlines()]
        assert "attach_disconnected" in prof
        # no rule's permissions start a program unconfined
        assert not [ln for ln in rules if "ux" in ln.rsplit(" ", 1)[-1].lower() or "unconfined" in ln]
        # A user namespace: refused where the parser has the rule; where it
        # has none, the capability every change of mounts needs is, which
        # holds inside a namespace of the process's own too.
        assert ("deny userns," in rules) == (abi == "4.0")
        assert ("deny capability sys_admin," in rules) == (abi == "3.0")
        # The older form allows class by class, and never a mount or a
        # look into another process.
        allowed = [ln for ln in rules if ln and not ln.startswith(("deny", "abi", "profile", "}"))]
        if abi == "3.0":
            assert allowed == ["capability,", "network,", "file,", "signal,", "dbus,", "unix,",
                               "ptrace (readby, tracedby),"]
        else:
            assert allowed == ["allow all,"]


def test_the_profile_closes_the_two_ways_past_the_mounts():
    """#941: no look into another process (its /proc root and cwd links
    lead out of the mediator's mounts), and no connect to the owner's
    session sockets, by path or as the session bus. Being looked at stays
    allowed: the boundary audit reads the mediator's mounts through its
    /proc entry. The plain form names no unix socket by its address; the
    rule on abstract addresses is a form of its own
    (test_the_profile_can_carry_one_rule_on_abstract_addresses)."""
    for abi in ("4.0", "3.0"):
        prof = _sandbox_call(f"mediator_apparmor_profile /home/owner {abi}")
        rules = [ln.strip() for ln in prof.splitlines()]
        assert "deny ptrace (read, trace)," in rules
        assert not [ln for ln in rules if ln.startswith("deny ptrace") and ("readby" in ln or "tracedby" in ln)]
        assert "deny ptrace," not in rules
        for glob in ("/run/user/**", "/run/screen/**", "/tmp/tmux-*/**", "/tmp/ssh-*/**", "/tmp/gpg-*/**",
                     "/tmp/keyring-*/**", "/tmp/dbus-*", "/tmp/.X11-unix/**", "/tmp/.ICE-unix/**",
                     "/tmp/codex-daemon-*/**"):
            assert f'deny "{glob}" rw,' in rules, glob
        # The control sockets of daemons that act as root for whoever
        # connects, which a group of the owner's may open.
        daemons = ("/run/docker.sock", "/run/containerd/**", "/run/podman/**", "/run/libvirt/**", "/run/incus/**",
                   "/var/lib/incus/unix.socket*", "/var/lib/lxd/unix.socket*",
                   "/var/snap/lxd/common/lxd{,-user}/unix.socket*")
        for glob in daemons:
            assert f'deny "{glob}" rw,' in rules, glob
        assert "deny dbus bus=session," in rules
        assert not [ln for ln in rules if ln.startswith(("deny unix", "deny network"))]
        # the display's cookie files are hidden with the credential stores
        # and so is the input method's bus folder in the home
        for name in (".Xauthority", ".ICEauthority", ".cache/ibus"):
            assert f'deny "/home/owner/{name}{{,/,/**}}" rwl,' in rules, name
        # Nothing of the resident's or of the mediator's own is in the list:
        # a file it delivers to /tmp or the resident's home stays writable.
        socket_rules = [ln for ln in rules if ln.startswith('deny "/') and ln.endswith(" rw,")]
        mine = ('deny "/run/user/', 'deny "/run/screen/', 'deny "/tmp/', 'deny "/run/docker', 'deny "/run/containerd/',
                'deny "/run/crio/', 'deny "/run/podman/', 'deny "/run/libvirt/', 'deny "/run/incus/',
                'deny "/var/lib/incus/unix.socket', 'deny "/var/lib/lxd/unix.socket', 'deny "/var/snap/lxd/')
        assert socket_rules and all(ln.startswith(mine) for ln in socket_rules), socket_rules
        # What the mediator's own work connects to stays out of the list.
        for needed in ("/run/systemd", "/run/dbus", "/run/tailscale", "/run/ea-gate", "/run/sudo", "/dev/log"):
            assert not [ln for ln in socket_rules if needed in ln], needed
        assert not [ln for ln in socket_rules if ln in ('deny "/tmp/**" rw,', 'deny "/tmp/*" rw,')]


def test_the_profile_can_carry_one_rule_on_abstract_addresses(tmp_path):
    """A socket with an abstract address has no path, so no path rule
    reaches it. With its fourth argument the profile, in either form,
    carries one rule that refuses a connect and a datagram to every such
    address and logs each refusal; nothing else changes. The root step
    writes that form only where this host's kernel holds the rule, and
    the step's report reads which form is on disk."""
    import os
    import subprocess
    rule = '  audit deny unix (connect, send) peer=(addr="@**"),'
    for abi in ("4.0", "3.0"):
        plain = _sandbox_call(f"mediator_apparmor_profile /home/owner {abi}").splitlines()
        with_rule = _sandbox_call(f'mediator_apparmor_profile /home/owner {abi} "" abstract').splitlines()
        assert rule not in plain and with_rule.count(rule) == 1
        assert not [ln for ln in plain if "unix (" in ln]
        added = [ln for ln in with_rule if ln not in plain]
        assert added[-1] == rule and all(ln.startswith("  #") for ln in added[:-1]), added
        assert [ln for ln in with_rule if ln not in added] == plain
        assert with_rule[with_rule.index(rule) - 4].strip() == "deny dbus bus=session,"
        # the trial name and the rule together, as the step loads it to ask
        trial = _sandbox_call(f"mediator_apparmor_profile /home/owner {abi} ea-mail-mediator-check abstract")
        assert "profile ea-mail-mediator-check flags=(attach_disconnected) {" in trial and rule in trial
        # Without the rule the profile says, in a comment in its place,
        # whether the step asked this kernel; no rule changes with it.
        for state, said in (("unheld", "the root step asked, and under this kernel"),
                            ("unusable", "does not take the rule, or with it refuses a socket"),
                            ("unanswered", "asked this kernel and got no answer"),
                            ("unasked", "the root step had no aa-exec to ask this kernel with")):
            noted = _sandbox_call(f'mediator_apparmor_profile /home/owner {abi} "" {state}').splitlines()
            (line,) = [ln for ln in noted if ln not in plain]
            assert line.startswith("  # No rule on sockets with an abstract address: ") and said in line
            assert [ln for ln in noted if ln != line] == plain

    def report(on_disk: str) -> str:
        f = tmp_path / "ea-mail-mediator"
        f.write_text(on_disk)
        return subprocess.run(["bash", "-c", f'. "{SANDBOX_SH}"; MEDIATOR_AA_FILE="$0"; mediator_sandbox_report apparmor',
                               str(f)], capture_output=True, text=True, check=True,
                              env=dict(os.environ, MEDIATOR_SYSTEMD_VERSION="259")).stdout
    assert "and a connect or a datagram to every socket with an abstract address" in report(
        _sandbox_call('mediator_apparmor_profile /home/owner 3.0 "" abstract'))
    assert "(not one with an abstract address)" in report(_sandbox_call("mediator_apparmor_profile /home/owner 3.0"))


def test_both_forms_of_the_profile_compile_where_a_parser_is_installed(tmp_path):
    import shutil
    import subprocess
    import pytest
    parser = shutil.which("apparmor_parser") or ("/sbin/apparmor_parser" if Path("/sbin/apparmor_parser").exists() else "")
    forms = [abi for abi in ("4.0", "3.0") if Path(f"/etc/apparmor.d/abi/{abi}").exists()]
    if not parser or not forms:
        pytest.skip("no AppArmor parser here")
    for abi in forms:
        for abstract in ("", "abstract"):
            f = tmp_path / f"ea-mail-mediator-{abi}{abstract}"
            f.write_text(_sandbox_call(f'mediator_apparmor_profile /home/owner-made-up {abi} "" {abstract}'))
            r = subprocess.run([parser, "--skip-kernel-load", "--skip-cache", "--quiet", str(f)],
                               capture_output=True, text=True)
            assert r.returncode == 0, (abi, abstract, r.stderr)


def test_install_takes_the_first_form_the_parser_takes(tmp_path):
    """A parser that knows no rule for all (AppArmor 3) gets the older
    form; one that takes neither leaves no profile and says what it
    needs. And the step asks, under each form it loads, whether a process
    can still make a unix socket: where the newer form refuses that (one
    parser and kernel pair in the sandbox-live job), it takes the other,
    and with neither it leaves no profile and says why. A made-up parser
    and a made-up aa-exec stand in."""
    import os
    import subprocess
    home = "/home/owner-made-up"
    enabled = Path("/sys/module/apparmor/parameters/enabled")
    if not enabled.exists() or enabled.read_text().strip() != "Y" or os.geteuid() == 0:
        import pytest
        pytest.skip("the install function asks the kernel first; no AppArmor here, or root")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "apparmor_parser"
    target = tmp_path / "etc" / "ea-mail-mediator"
    target.parent.mkdir()
    # the step's reason goes to a file in a folder the step makes
    left = tmp_path / "etc" / "ea" / "mediator-apparmor.declined"
    import sys
    sys.path.insert(0, str(REPO / "preprocessor"))
    import mediator_guard
    # what this code's step asks, as the guard check makes it for this home
    code = mediator_guard.asked_now(Path(home))
    assert len(code) == 64

    asks = bin_dir / "aa-exec"

    def run(script: str, serves: str = "exit 0", define: str = "") -> subprocess.CompletedProcess:
        fake.write_text(script)
        fake.chmod(0o755)
        asks.write_text(f"#!/bin/bash\n{serves}\n")
        asks.chmod(0o755)
        # install(1) as a function: the real one sets root as the owner.
        return subprocess.run(
            ["bash", "-c", f'. "{SANDBOX_SH}"; MEDIATOR_AA_FILE="$1"; MEDIATOR_AA_DECLINED="$2"; '
             f'install() {{ cp "${{@: -2:1}}" "${{@: -1}}"; }}; '
             f'{define}mediator_apparmor_install "$0"', home, str(target), str(left)],
            capture_output=True, text=True, env=dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}"))
    old_parser = '#!/bin/bash\nfor a in "$@"; do f="$a"; done\n[ "$1" = --version ] && { echo "made-up parser 3"; exit 0; }\n! grep -q "allow all" "$f"\n'
    r = run(old_parser)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "loaded in its form for AppArmor 3.0" in r.stdout
    assert "abi <abi/3.0>," in target.read_text() and "allow all" not in target.read_text()
    r = run('#!/bin/bash\nexit 0\n')
    assert r.returncode == 0 and "its form for AppArmor 4.0" in r.stdout
    assert "abi <abi/4.0>," in target.read_text()
    # The form that serves is asked once more with the rule on abstract
    # addresses (the ask's last argument is the address a listener outside
    # the profile waits at), and carries the rule when that is refused.
    rule = '  audit deny unix (connect, send) peer=(addr="@**"),\n'
    assert rule in target.read_text() and "with its rule on abstract addresses" in r.stdout
    r = run('#!/bin/bash\nexit 0\n', serves='[ -n "${@: -1}" ] && exit 4; exit 0')
    assert r.returncode == 0 and "its form for AppArmor 4.0" in r.stdout, (r.stdout, r.stderr)
    assert rule not in target.read_text() and "abi <abi/4.0>," in target.read_text()
    assert "without its rule on abstract addresses" in r.stdout and "stays reachable" in r.stdout
    asked = "  # No rule on sockets with an abstract address: the root step asked, and under this kernel"
    assert asked in target.read_text()
    # A form with the rule under which a process loses its own sockets is
    # not taken either: the plain form stays.
    unusable = "  # No rule on sockets with an abstract address: the root step asked, and the AppArmor of this host"
    r = run('#!/bin/bash\nexit 0\n', serves='[ -n "${@: -1}" ] && exit 1; exit 0')
    assert r.returncode == 0 and rule not in target.read_text(), (r.stdout, r.stderr)
    assert unusable in target.read_text() and asked not in target.read_text()
    assert "or with it refuses a socket the mediator needs" in r.stdout
    # A parser that does not take the rule: the plain form, and no error.
    r = run('#!/bin/bash\nfor a in "$@"; do f="$a"; done\n! grep -q "audit deny unix" "$f"\n')
    assert r.returncode == 0 and rule not in target.read_text(), (r.stdout, r.stderr)
    assert "without its rule on abstract addresses" in r.stdout and unusable in target.read_text()
    # A question that got no answer says nothing of the kernel: the try
    # ended some way of its own, or the listener never started. The
    # profile says "no answer", never "this kernel does not hold the
    # rule", and the step says to run it again.
    unanswered = "  # No rule on sockets with an abstract address: the root step asked this kernel and got no answer"
    once = tmp_path / "one-mktemp"
    for serves, define in (('[ -n "${@: -1}" ] && exit 7; exit 0', ""),
                           ('[ -n "${@: -1}" ] && kill -9 $$; exit 0', ""),
                           ("exit 0", f'mktemp() {{ if [ -e "{once}" ]; then return 1; fi; : > "{once}"; '
                                      'command mktemp; }; ')):
        once.unlink(missing_ok=True)
        r = run('#!/bin/bash\nexit 0\n', serves=serves, define=define)
        assert r.returncode == 0 and "its form for AppArmor 4.0" in r.stdout, (serves, r.stdout, r.stderr)
        assert unanswered in target.read_text() and rule not in target.read_text(), serves
        assert asked not in target.read_text() and "is not refused such a socket" not in r.stdout, serves
        assert "the step got no answer from this kernel" in r.stdout and "Run this step again" in r.stdout
    r = run('#!/bin/bash\n[ "$1" = --version ] && { echo "made-up parser 2"; exit 0; }\nexit 1\n')
    assert r.returncode == 1 and "it needs 3.0 or later" in r.stdout and "made-up parser 2" in r.stdout
    assert not target.exists()
    # The step keeps that reason, with the kernel it asked, for the guard
    # check, and says that another run changes nothing.
    assert left.read_text() == ("this host's AppArmor (made-up parser 2) does not take the profile; it needs "
                                f"3.0 or later\nkernel={os.uname().release}\nparser=made-up parser 2\n"
                                f"asked={code}\n")
    assert os.stat(left).st_mode & 0o777 == 0o644 and not left.with_name(left.name + ".new").exists()
    assert "run it again after an AppArmor or kernel update" in r.stdout
    # A parser that takes both forms, under a kernel where the newer one
    # refuses a unix socket: the other form is the one that stays. Each
    # form is asked under a trial name, so the profile a running mediator
    # sits under is replaced once, by the form that was chosen.
    loaded, log = tmp_path / "loaded", tmp_path / "loads.log"
    both = ('#!/bin/bash\nfor a in "$@"; do f="$a"; done\n[ "$1" = --version ] && echo "made-up parser 4"\n'
            f'case " $* " in *" --replace "*) cp "$f" "{loaded}"; grep "^abi\\|^profile " "$f" | tr "\\n" " " >> "{log}"; '
            f'echo >> "{log}" ;; esac\nexit 0\n')
    r = run(both, serves=f'! grep -q "allow all" "{loaded}"')
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "loaded in its form for AppArmor 3.0" in r.stdout
    assert "the form for 4.0 refuses a process a unix socket of its own" in r.stdout
    assert not left.exists(), "a run that loads the profile takes the reason away"
    assert "abi <abi/3.0>," in target.read_text()
    assert "profile ea-mail-mediator flags" in target.read_text()
    # The loads: each form under the trial name, the one that serves once
    # more there with the rule on abstract addresses, then the real name.
    assert log.read_text().splitlines() == [
        "abi <abi/4.0>, profile ea-mail-mediator-check flags=(attach_disconnected) { ",
        "abi <abi/3.0>, profile ea-mail-mediator-check flags=(attach_disconnected) { ",
        "abi <abi/3.0>, profile ea-mail-mediator-check flags=(attach_disconnected) { ",
        "abi <abi/3.0>, profile ea-mail-mediator flags=(attach_disconnected) { "]
    # Neither form serves: no profile, and the reason names the pair.
    log.unlink()
    r = run(both, serves="exit 1")
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "is refused a unix socket of its own, in the form for 4.0 3.0" in r.stdout
    assert "made-up parser 4, kernel " in r.stdout and "read-only by mount alone" in r.stdout
    assert not target.exists()
    why = left.read_text().splitlines()
    assert why[0].endswith("is refused a unix socket of its own, in the form for 4.0 3.0")
    assert why[1] == f"kernel={os.uname().release}" and f"not used ({why[0]})." in r.stdout
    assert why[2] == "parser=made-up parser 4" and why[3] == f"asked={code}" and len(why) == 4
    assert "profile ea-mail-mediator flags" not in log.read_text()
    here = dict(holder=os.geteuid(), home=Path(home))
    assert mediator_guard.declined(left, parser="made-up parser 4", **here) == (why[0], True)
    assert mediator_guard.declined(left, parser="made-up parser 5", **here) == (why[0], False)
    # the reason is for this home's profile and this code's forms
    assert mediator_guard.declined(left, holder=os.geteuid(), home=Path("/home/other-made-up"),
                                   parser="made-up parser 4") == (why[0], False)
    # A try that gave no answer is no reason that lasts: an aa-exec that
    # does not start the try, or a try that ends some way of its own,
    # leaves no profile and no reason file, so the guard check goes on
    # naming this step. A reason kept by an earlier run goes too.
    for serves in ("exit 2", "exit 126", "kill -9 $$", f'grep -q "allow all" "{loaded}" && exit 1; exit 2'):
        assert left.exists() or serves != "exit 2"
        r = run(both, serves=serves)
        assert r.returncode == 1, (serves, r.stdout, r.stderr)
        assert "the step got no answer" in r.stdout and "run this step again" in r.stdout, (serves, r.stdout)
        assert "Another run of this step on this host changes nothing" not in r.stdout, serves
        assert not left.exists() and not target.exists(), serves
    # One form with no answer and one that serves: the one that serves stays.
    r = run(both, serves=f'grep -q "allow all" "{loaded}" && exit 2; exit 0')
    assert r.returncode == 0 and "loaded in its form for AppArmor 3.0" in r.stdout, (r.stdout, r.stderr)
    assert "the step got no answer for the form for 4.0" in r.stdout
    assert not left.exists()
    # A socket the work needs that fails for a cause that is no refusal
    # leaves an errno. Once is no answer: the run keeps what it saw under
    # an empty first line, which the guard check reads as no reason. The
    # same on the next run, under the same kernel, parser and code, is
    # this host's reason and stays.
    saw = "noanswer=4.0:errno 22 3.0:errno 22;refused;open"
    r = run(both, serves='echo "errno 22"; exit 5')
    assert r.returncode == 1 and "the step got no answer" in r.stdout and "run this step again" in r.stdout
    assert "4.0:errno 22 3.0:errno 22" in r.stdout and "changes nothing" not in r.stdout
    assert left.read_text().splitlines() == ["", f"kernel={os.uname().release}", "parser=made-up parser 4",
                                             f"asked={code}", saw]
    assert mediator_guard.declined(left, parser="made-up parser 4", **here) == ("", False)
    for _ in range(2):
        r = run(both, serves='echo "errno 22"; exit 5')
        assert r.returncode == 1 and "the same on two runs of this step (4.0:errno 22 3.0:errno 22)" in r.stdout
        assert "Another run of this step on this host changes nothing" in r.stdout
        said = left.read_text().splitlines()
        assert said[0].endswith("the same on two runs of this step (4.0:errno 22 3.0:errno 22)") and said[4] == saw
        assert mediator_guard.declined(left, parser="made-up parser 4", **here) == (said[0], True)
        assert left.stat().st_size <= mediator_guard.MAX_DECLINED
    # another errno, another parser, or one form refused where it gave no
    # answer before: what was seen is new, so it is no reason yet
    other_parser = both.replace("made-up parser 4", "made-up parser 4.1")
    for script, serves in ((both, 'echo "errno 13"; exit 5'), (both, 'echo "errno 22"; exit 5'),
                           (other_parser, 'echo "errno 22"; exit 5'),
                           (other_parser, f'grep -q "allow all" "{loaded}" && exit 1; echo "errno 22"; exit 5')):
        r = run(script, serves=serves)
        assert r.returncode == 1 and "run this step again" in r.stdout, (serves, r.stdout)
        assert left.read_text().splitlines()[0] == "" and "changes nothing" not in r.stdout, serves
    assert left.read_text().splitlines()[4] == "noanswer=3.0:errno 22;refused 4.0;open"
    # an errno from one form only, or words that are no errno: nothing to compare, nothing kept
    for serves in (f'grep -q "allow all" "{loaded}" && exit 2; echo "errno 22"; exit 5',
                   'echo "errno 22; made up"; exit 5', 'echo "errno 0"; exit 5', 'echo "errno 22"; exit 2'):
        for _ in range(2):
            r = run(both, serves=serves)
            assert r.returncode == 1 and "run this step again" in r.stdout and not left.exists(), (serves, r.stdout)
    # the words of a try that gave an answer are not read
    r = run(both, serves='echo "errno 22"; exit 1')
    assert "is refused a unix socket of its own, in the form for 4.0 3.0" in r.stdout
    assert "noanswer" not in left.read_text()
    # a file another run of the step cannot have written decides nothing
    run(both, serves='echo "errno 22"; exit 5')
    kept = left.read_text()
    left.unlink()
    (tmp_path / "elsewhere").write_text(kept)
    left.symlink_to(tmp_path / "elsewhere")
    r = run(both, serves='echo "errno 22"; exit 5')
    assert "run this step again" in r.stdout and "changes nothing" not in r.stdout
    left.unlink(missing_ok=True)
    # A reason longer than the guard reads, with characters of several
    # bytes: the step cuts by bytes, so the guard still takes the file.
    r = subprocess.run(
        ["bash", "-c", f'. "{SANDBOX_SH}"; MEDIATOR_AA_DECLINED="$0"; _aa_declined "$1" "$2" "$3"', str(left),
         "the home /home/" + "\u00e9" * 900 + " has a character", home, "4.0:errno 22 " * 40],
        capture_output=True, text=True, env=dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}"))
    assert r.returncode == 0 and left.stat().st_size <= mediator_guard.MAX_DECLINED, left.stat().st_size
    kept, same = mediator_guard.declined(left, parser="made-up parser 4", **here)
    assert kept.startswith("the home /home/") and same
    left.unlink()
    # A form under which a look into another process is not refused (the
    # check's exit 3) is not taken either: the rule is what the profile is for.
    r = run(both, serves=f'grep -q "allow all" "{loaded}" && exit 3; exit 0')
    assert r.returncode == 0 and "loaded in its form for AppArmor 3.0" in r.stdout, (r.stdout, r.stderr)
    assert "the form for 4.0 does not refuse a look into another process" in r.stdout
    r = run(both, serves=f'grep -q "allow all" "{loaded}" && exit 1; exit 3')
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert ("is refused a unix socket of its own, in the form for 4.0, and is not refused a look into "
            "another process, in the form for 3.0") in r.stdout
    assert not target.exists()
    # With nothing to ask with, the form is taken as loaded, and said so.
    r = run(both, serves="exit 1", define="mediator_apparmor_asks() { return 1; }; ")
    assert r.returncode == 0 and "its form for AppArmor 4.0" in r.stdout, (r.stdout, r.stderr)
    assert "(not tested: this host has no aa-exec or no /usr/bin/python3" in r.stdout
    assert "audit deny unix" not in target.read_text()
    assert "the root step had no aa-exec to ask this kernel with" in target.read_text()
    assert "nothing to ask this kernel with" in r.stdout and "apparmor-utils" in r.stdout
    assert "not tested" not in run(both).stdout
    # What it asks, under the profile: a socket pair, a connect to a socket
    # at a path of its own, which it removes again, and a look at process 1.
    text = SANDBOX_SH.read_text()
    assert 'aa-exec -p "${1:-$MEDIATOR_AA_NAME}" -- /usr/bin/python3 -I -c' in text
    assert 'mediator_apparmor_serves "$MEDIATOR_AA_TRIAL" || rc=$?' in text
    assert 'mediator_apparmor_serves "$MEDIATOR_AA_TRIAL" abstract' in text
    ask = text[text.index("mediator_apparmor_serves() {"):text.index("# mediator_apparmor_install <owner home>")]
    for part in ("socket.socketpair()", "socket.socket(socket.AF_UNIX)", 'listener.bind(d + "/s")',
                 'caller.connect(d + "/s")', "shutil.rmtree(d, ignore_errors=True)", 'os.readlink("/proc/1/root")',
                 'box.bind(d + "/g")', 'sender.sendto(b"x", d + "/g")',
                 'outside.connect(name + "-s")', 'outside.sendto(b"x", name + "-g")', "except PermissionError:"):
        assert part in ask, part


def test_the_question_about_abstract_addresses_uses_a_name_no_other_account_can_guess(tmp_path):
    """Abstract names are one space for every account on the host, so an
    account that knew the listener's name could take it first and leave
    the question with no answer. The listener makes the name itself from
    128 random bits, nothing of it comes from the step's process id, and
    both a stream and a datagram listener wait there while the try runs.
    A try that ends any way but with one of its own answers is "no
    answer" (5), never "this kernel does not hold the rule" (4)."""
    import os
    import re
    import subprocess
    import sys
    import pytest
    if not sys.platform.startswith("linux") or not os.access("/usr/bin/python3", os.X_OK):
        pytest.skip("abstract addresses are Linux's, and the step asks with /usr/bin/python3")
    bin_dir, seen = tmp_path / "bin", tmp_path / "seen"
    bin_dir.mkdir()
    fake = bin_dir / "aa-exec"

    def ask(body: str) -> tuple[int, str]:
        seen.unlink(missing_ok=True)
        fake.write_text(f"#!/bin/bash\n{body}\n")
        fake.chmod(0o755)
        r = subprocess.run(["bash", "-c", f'. "{SANDBOX_SH}"; mediator_apparmor_serves made-up-profile abstract; '
                                          'echo "rc=$? pid=$$"'],
                           capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}"))
        rc, pid = re.fullmatch(r"rc=(\d+) pid=(\d+)\n", r.stdout).groups()
        name = seen.read_text().strip() if seen.exists() else ""
        assert pid not in name
        return int(rc), name
    # The try, standing in for the process under the profile: both
    # listeners are there, at the name the step hands it.
    both = ('/usr/bin/python3 -I -c \'import socket, sys\n'
            'n = "\\0" + sys.argv[1][1:]\n'
            's = socket.socket(socket.AF_UNIX); s.connect(n + "-s")\n'
            'g = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); g.sendto(b"x", n + "-g")\' "${@: -1}" || exit 9\n'
            f'echo "${{@: -1}}" > "{seen}"; ')
    rc, first = ask(both + "exit 0")
    assert rc == 0 and re.fullmatch(r"@ea-mediator-check-[0-9a-f]{32}", first), (rc, first)
    rc, second = ask(both + "exit 4")
    assert rc == 4 and re.fullmatch(r"@ea-mediator-check-[0-9a-f]{32}", second) and second != first
    assert ask(both + "exit 1")[0] == 1 and ask(both + "exit 3")[0] == 3
    for other in ("exit 5", "exit 2", "exit 126", "kill -9 $$"):
        assert ask(other)[0] == 5, other
    # A socket the work needs that fails for a reason other than a refusal
    # (here: no descriptor left) is no answer about the rule. The step's own
    # try runs, with a limit set ahead of it.
    starved = ('exec /usr/bin/python3 -I -c "import os, resource, shutil, socket, sys, tempfile\n'
               'resource.setrlimit(resource.RLIMIT_NOFILE, (3, 3))\n$7" "$8"')
    assert ask(starved)[0] == 5
    # and the errno is left for the step to compare with its next run's
    r = subprocess.run(["bash", "-c", f'. "{SANDBOX_SH}"; mediator_apparmor_serves made-up-profile; '
                                      'echo "rc=$? saw=$MEDIATOR_AA_NOANSWER"'],
                       capture_output=True, text=True, timeout=120,
                       env=dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}"))
    assert r.stdout == "rc=5 saw=errno 24\n", (r.stdout, r.stderr)
    for body, said in (("exit 5", "rc=5 saw=\n"), ('echo "errno 24"; exit 1', "rc=1 saw=\n"),
                       ('echo "errno 24"; exit 0', "rc=0 saw=\n"), ('echo "errno 24"; kill -9 $$', "rc=5 saw=\n")):
        fake.write_text(f"#!/bin/bash\n{body}\n")
        r = subprocess.run(["bash", "-c", f'. "{SANDBOX_SH}"; mediator_apparmor_serves made-up-profile; '
                                          'echo "rc=$? saw=$MEDIATOR_AA_NOANSWER"'],
                           capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}"))
        assert r.stdout == said, (body, r.stdout, r.stderr)
    # The listeners are gone once the question is answered.
    probe = subprocess.run(["/usr/bin/python3", "-I", "-c",
                            'import socket, sys\ns = socket.socket(socket.AF_UNIX)\n'
                            'try:\n    s.connect("\\0" + sys.argv[1][1:] + "-s")\nexcept OSError:\n    sys.exit(7)',
                            second], capture_output=True)
    assert probe.returncode == 7
    ask_text = SANDBOX_SH.read_text()
    ask_text = ask_text[ask_text.index("mediator_apparmor_serves() {"):
                        ask_text.index("# mediator_apparmor_install <owner home>")]
    assert "secrets.token_hex(16)" in ask_text and "$RANDOM" not in ask_text and "$$" not in ask_text


def test_install_refuses_a_home_a_profile_cannot_carry_and_leaves_no_profile(tmp_path):
    """The reason is printed, the call returns 1, and a profile file left by
    an earlier run is taken away (here a made-up path stands in for it)."""
    import subprocess
    stale = tmp_path / "ea-mail-mediator"
    stale.write_text("an older profile\n")
    for home in ("/home/owner made up", "relative/home", "/home/o{wn}er"):
        r = subprocess.run(["bash", "-c", f'. "{SANDBOX_SH}"; MEDIATOR_AA_FILE="$1"; MEDIATOR_AA_DECLINED="$2"; '
                            'PATH=/nonexistent:"$PATH" mediator_apparmor_install "$0"', home, str(stale),
                            str(tmp_path / "declined")],
                           capture_output=True, text=True)
        assert r.returncode == 1, (home, r.stdout, r.stderr)
        assert "not used (" in r.stdout and "read-only by mount alone" in r.stdout
    assert not stale.exists()


def test_the_step_keeps_its_reason_only_while_it_declines(tmp_path):
    """The reason file: one line and the kernel, for all to read and its
    writer alone to write; no reason takes it away; a folder that cannot
    be made costs the step nothing. A reason no run of the step changes
    on a host with no AppArmor is the guard's own to read, so none is
    kept for it."""
    import os
    import subprocess
    left = tmp_path / "ea" / "mediator-apparmor.declined"

    def keep(why: str, path=left) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", "-c", f'. "{SANDBOX_SH}"; MEDIATOR_AA_DECLINED="$1"; '
                               '_aa_declined "$0" /home/owner-made-up', why, str(path)],
                              capture_output=True, text=True)
    r = keep("a made-up reason\nwith a second line")
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""
    said = left.read_text().splitlines()
    assert said[:2] == ["a made-up reasonwith a second line", f"kernel={os.uname().release}"]
    assert len(said) == 4 and said[2].startswith("parser=") and left.read_text().endswith("\n")
    import re
    assert re.fullmatch(r"asked=[0-9a-f]{64}", said[3])
    assert os.stat(left).st_mode & 0o777 == 0o644 and os.stat(left.parent).st_mode & 0o777 == 0o755
    assert keep("x" * 900).returncode == 0 and len(left.read_text().splitlines()[0]) == 400
    assert keep("").returncode == 0 and not left.exists()
    assert keep("").returncode == 0
    r = keep("a made-up reason", tmp_path / "none" / "deeper" / "declined")
    assert r.returncode == 0 and r.stderr == "" and not (tmp_path / "none").exists()
    SANDBOX = SANDBOX_SH.read_text()
    step = SANDBOX[SANDBOX.index("mediator_apparmor_install() {"):SANDBOX.index("# What a try of mediator_settle left out")]
    assert '_aa_declined "${stays:+$why}" "$home" "$seen"' in step
    assert step.rstrip().count('_aa_declined ""') == 1
    assert step.index('why="AppArmor is not enabled on this host"') < step.index("stays=1")
    # outside /etc/apparmor.d, where the boot would load it as a profile
    assert "MEDIATOR_AA_DECLINED=/etc/ea/mediator-apparmor.declined\n" in SANDBOX


def test_harden_checks_the_mediator_answers_and_keeps_the_way_back():
    seg = HARDEN[HARDEN.index("mediator_label(){"):HARDEN.index('echo "[harden] 7/7  reload and restart"')]
    assert "mediator_ping.py" in seg
    # on every host, with the profile or without
    assert 'mediator_settle "$state" "$MEDIATOR_AA" || ok=0' in HARDEN
    assert "mediator_guard_settle" not in HARDEN
    # Each drop-in this run replaces stays beside the new one under a name
    # systemd does not read, and the run prints the copy that goes back,
    # when it ends well and when it does not (deploy/harden-steps.sh).
    assert '. "$REPO_DIR/deploy/harden-steps.sh"' in HARDEN
    assert (HARDEN.index('dropin_keep "$MEDIATOR_DROPIN"') < HARDEN.index('write_mediator_dropin "$MEDIATOR_AA"\n')
            < HARDEN.index('dropin_kept "$MEDIATOR_DROPIN" ea-mail-mediator'))
    assert (HARDEN.index('dropin_keep "$BOT_DROPIN"')
            < HARDEN.index("cat > /etc/systemd/system/ea-chat-bot.service.d/harden.conf <<EOF")
            < HARDEN.index('dropin_kept "$BOT_DROPIN" ea-chat-bot'))
    assert "BOT_DROPIN=/etc/systemd/system/ea-chat-bot.service.d/harden.conf" in HARDEN
    tail = HARDEN[HARDEN.index('if [ "$ok" = 1 ]; then'):]
    assert tail.count("dropin_undo_print") == 2 and "dropin_undo_print >&2\n    exit 1" in tail
    # and when it stops anywhere before those lines
    assert (HARDEN.index('. "$REPO_DIR/deploy/harden-steps.sh"') < HARDEN.index("trap 'dropin_undo_print >&2' EXIT")
            < HARDEN.index('echo "[harden] 1/7'))
    # the settle step's own rewrite of the drop-in is kept too, when step 6 kept none
    settle = HARDEN[HARDEN.index('[ -n "${MEDIATOR_WAS:-}" ] || dropin_keep "$MEDIATOR_DROPIN"'):]
    assert settle.index('mediator_settle "$state" "$MEDIATOR_AA" || ok=0') \
        < settle.index('[ -n "${MEDIATOR_WAS:-}" ] || dropin_kept "$MEDIATOR_DROPIN" ea-mail-mediator')


STEPS_SH = REPO / "deploy" / "harden-steps.sh"


def _steps(call: str, tmp_path, path: str = "") -> "subprocess.CompletedProcess":
    import os
    import subprocess
    env = dict(os.environ)
    if path:
        env["PATH"] = path
    return subprocess.run(["bash", "-euo", "pipefail", "-c", f'. "{STEPS_SH}"; {call}'],
                          capture_output=True, text=True, cwd=tmp_path, env=env)


def test_a_drop_in_that_changes_is_kept_under_a_name_systemd_skips_with_its_undo(tmp_path):
    bot = tmp_path / "ea-chat-bot.service.d" / "harden.conf"
    med = tmp_path / "ea-mail-mediator.service.d" / "harden.conf"
    for f in (bot, med):
        f.parent.mkdir()
    write = ('one(){ dropin_keep "$1"; printf "%s\\n" "$3" > "$1"; dropin_kept "$1" "$2"; }; '
             f'one "{bot}" ea-chat-bot "$BOT"; one "{med}" ea-mail-mediator "$MED"; dropin_undo_print')

    def run(bot_text: str, med_text: str):
        r = _steps(f"BOT='{bot_text}'; MED='{med_text}'; {write}", tmp_path)
        assert r.returncode == 0, r.stderr
        return r.stdout

    # a first run writes both: nothing to keep, nothing to undo
    out = run("[Service]\nA=1", "[Service]\nB=1")
    assert out == "" and sorted(p.name for p in bot.parent.iterdir()) == ["harden.conf"]
    # a run that writes the same lines again keeps no copy
    assert run("[Service]\nA=1", "[Service]\nB=1") == ""
    assert [p.name for p in med.parent.iterdir()] == ["harden.conf"]
    # the mediator's changes: its old drop-in stays, the bot's does not
    out = run("[Service]\nA=1", "[Service]\nB=2")
    (kept,) = [p for p in med.parent.iterdir() if p.name != "harden.conf"]
    import re
    assert re.fullmatch(r"harden\.conf\.before-\d{8}-\d{6}", kept.name) and not kept.name.endswith(".conf")
    assert kept.read_text() == "[Service]\nB=1\n" and med.read_text() == "[Service]\nB=2\n"
    assert [p.name for p in bot.parent.iterdir()] == ["harden.conf"]
    assert f"ea-mail-mediator: its drop-in changed; the one it replaces is kept as {kept}" in out
    undo = [ln for ln in out.splitlines() if "sudo cp -p" in ln]
    assert undo == [f"[harden]   sudo cp -p {kept} {med} && sudo systemctl daemon-reload && "
                    "sudo systemctl restart ea-mail-mediator"], out
    assert "to put a drop-in back as it was before this run:" in out
    # both change in one run: one undo line each, each for its own unit
    for old in list(med.parent.iterdir()):
        if old.name != "harden.conf":
            old.unlink()
    out = run("[Service]\nA=3", "[Service]\nB=3")
    undo = [ln for ln in out.splitlines() if "sudo cp -p" in ln]
    assert len(undo) == 2 and undo[0].endswith("restart ea-chat-bot") and undo[1].endswith("restart ea-mail-mediator")
    assert not list(tmp_path.rglob("*.this-run"))


def test_the_way_back_prints_once_even_when_the_run_stops_and_old_copies_are_pruned(tmp_path):
    """The undo lines printed only at the script's two last exits, a run
    that died between the copy and the write lost the copy on the next
    run, the copies were never removed, and the mediator's undo line did
    not say its AppArmor profile is apart."""
    import re
    med = tmp_path / "ea-mail-mediator.service.d" / "harden.conf"
    med.parent.mkdir()
    med.write_text("[Service]\nB=1\n")
    one = 'one(){ dropin_keep "$1"; printf "%s\\n" "$3" > "$1"; dropin_kept "$1" "$2" "${4:-}"; }; '
    # a run that changes the drop-in and then stops: the EXIT trap prints the way back, once
    r = _steps(f"trap 'dropin_undo_print >&2' EXIT; {one}"
               f"one \"{med}\" ea-mail-mediator '[Service]\nB=2' 'the profile is separate'; "
               "dropin_undo_print >&2; false", tmp_path)
    assert r.returncode == 1
    undo = [ln for ln in r.stderr.splitlines() if "sudo cp -p" in ln]
    assert len(undo) == 1 and undo[0].endswith("restart ea-mail-mediator"), r.stderr
    assert r.stderr.count("to put a drop-in back as it was before this run:") == 1
    assert "[harden]     (the profile is separate)" in r.stderr
    r = _steps(f"trap 'dropin_undo_print >&2' EXIT; {one}"
               f"one \"{med}\" ea-mail-mediator '[Service]\nB=3'; false", tmp_path)
    assert r.returncode == 1 and r.stderr.count("sudo cp -p") == 1, r.stderr
    # a run that died between the copy and the write: the next run keeps that copy
    for old in med.parent.glob("harden.conf.before-*"):
        old.unlink()
    (med.parent / "harden.conf.this-run").write_text("[Service]\nB=0\n")
    r = _steps(f"{one}one \"{med}\" ea-mail-mediator '[Service]\nB=3'", tmp_path)
    assert r.returncode == 0, r.stderr
    (left,) = med.parent.glob("harden.conf.before-*")
    assert re.fullmatch(r"harden\.conf\.before-\d{8}-\d{6}-unfinished", left.name), left.name
    assert left.read_text() == "[Service]\nB=0\n" and f"is kept as {left}" in r.stdout
    assert not list(med.parent.glob("*.this-run"))
    # the newest three copies stay
    left.unlink()
    for stamp in ("20200101-000001", "20200102-000001", "20200103-000001", "20200104-000001"):
        (med.parent / f"harden.conf.before-{stamp}").write_text(stamp)
    r = _steps(f"{one}one \"{med}\" ea-mail-mediator '[Service]\nB=4'", tmp_path)
    assert r.returncode == 0, r.stderr
    names = sorted(p.name for p in med.parent.glob("harden.conf.before-*"))
    assert len(names) == 3 and names[:2] == ["harden.conf.before-20200103-000001",
                                             "harden.conf.before-20200104-000001"], names
    assert all(not n.endswith(".conf") for n in names)


def test_a_deployed_folder_that_is_not_the_owners_alone_is_named(tmp_path):
    """Started from the deployed folder the hardening copies no code over
    it, so it asks whether another account could have changed that code."""
    import getpass
    import sys
    import pytest
    if not sys.platform.startswith("linux"):
        pytest.skip("the hardening is the Linux step; it uses GNU find's -perm /mode")
    me = getpass.getuser()
    live = tmp_path / "live"
    (live / "preprocessor").mkdir(parents=True)
    (live / "preprocessor" / "tool.py").write_text("x = 1\n")
    for path in (live, live / "preprocessor"):
        path.chmod(0o755)
    (live / "preprocessor" / "tool.py").chmod(0o644)
    (live / "link").symlink_to("preprocessor")
    r = _steps(f'live_tree_problem "{live}" {me}', tmp_path)
    assert (r.returncode, r.stdout) == (0, ""), r.stderr
    (live / "preprocessor" / "tool.py").chmod(0o664)
    r = _steps(f'live_tree_problem "{live}" {me}', tmp_path)
    assert r.stdout.strip() == str(live / "preprocessor" / "tool.py")
    (live / "preprocessor" / "tool.py").chmod(0o644)
    (live / "preprocessor").chmod(0o757)
    r = _steps(f'live_tree_problem "{live}" {me}', tmp_path)
    assert r.stdout.strip() == str(live / "preprocessor")
    (live / "preprocessor").chmod(0o755)
    # a tree another account owns (here: any account but this one and root)
    r = _steps(f'live_tree_problem "{live}" nobody', tmp_path)
    assert r.stdout.strip() == str(live)


def _fake_git(tmp_path, has_git: bool) -> str:
    """A PATH whose runuser runs the command and whose git knows a HEAD or
    does not, so the test reads no repository of the machine's."""
    import sys
    sys.path.insert(0, str(REPO / "tests"))
    import host_tools
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    for name, body in (("runuser", 'while [ $# -gt 0 ] && [ "$1" != -- ]; do shift; done; shift; exec "$@"\n'),
                       ("git", f"exit {0 if has_git else 128}\n")):
        (fake / name).write_text("#!/bin/bash\n" + body)
        (fake / name).chmod(0o755)
    return host_tools.stub_path(fake)


def test_started_from_the_deployed_folder_with_no_git_data_the_code_stays(tmp_path):
    """An install with updates off whose live folder is a plain directory:
    the hardening run from there has nothing newer to copy, so it keeps the
    code and goes on. Any other folder without git data is refused, with
    the folder to run it from."""
    live, other = tmp_path / "live", tmp_path / "unpacked"
    live.mkdir()
    other.mkdir()
    no_git = _fake_git(tmp_path, has_git=False)
    r = _steps(f'live_code_source "{live}" "{live}" owner', tmp_path, no_git)
    assert (r.returncode, r.stdout.strip()) == (0, "self"), r.stderr
    # reached through another name of the same folder
    (tmp_path / "alias").symlink_to(live)
    r = _steps(f'live_code_source "{tmp_path}/alias/" "{live}" owner', tmp_path, no_git)
    assert (r.returncode, r.stdout.strip()) == (0, "self")
    r = _steps(f'live_code_source "{other}" "{live}" owner || no_git_message "{other}" "{live}"', tmp_path, no_git)
    assert "has no git data" in r.stdout and "from your checkout" in r.stdout and f"{live} is unchanged" in r.stdout
    # the updater's layout (a link) is never taken for a plain folder
    layout = tmp_path / "layout"
    layout.symlink_to(live)
    r = _steps(f'live_code_source "{live}" "{layout}" owner', tmp_path, no_git)
    assert r.returncode == 1 and r.stdout == ""
    # a checkout: its HEAD is the source, as before
    r = _steps(f'live_code_source "{other}" "{live}" owner', tmp_path, _fake_git(tmp_path, has_git=True))
    assert (r.returncode, r.stdout.strip()) == (0, "git")


def test_harden_copies_code_only_from_a_checkout_and_says_where_to_run_it():
    step = HARDEN[HARDEN.index('echo "[harden] 1/7'):HARDEN.index('echo "[harden] 2/7')]
    plain = step[step.rindex("\nelse\n"):]
    assert plain.index('live_code_source "$REPO_DIR" "$LIVE" "$OWNER"') < plain.index('if [ "$CODE_FROM" = self ]; then') \
        < plain.index("rsync -a --delete")
    assert 'no_git_message "$REPO_DIR" "$LIVE" >&2; exit 1' in plain
    kept = plain[plain.index('if [ "$CODE_FROM" = self ]; then'):plain.index("    else\n")]
    assert "its code stays as it is" in kept and "run it from your checkout" in kept
    assert "rsync" not in kept and "chown" not in kept
    # the code that stays must be the owner's alone, and the run names its commit
    refuse = kept[kept.index('NOT_YOURS="$(live_tree_problem "$LIVE" "$OWNER")"'):kept.index("its code stays as it is")]
    assert 'if [ -n "$NOT_YOURS" ]; then' in refuse and "exit 1" in refuse
    assert '$LIVE/.deployed-commit' in kept


def _settle(breaks: str, tmp_path, state: str = "active", aa: str = "apparmor", systemd: str = "259"):
    """mediator_settle with a made-up unit: `breaks` names the line under
    which the made-up mediator does not answer (profile, pids, hide, both
    for pids and hide together, other for a cause outside the lines, none).
    Returns (exit code, output, the drop-in it ended on, every one tried)."""
    import os
    import subprocess
    cur, log = tmp_path / "current", tmp_path / "tried"
    cur.write_text(f"{aa}|")
    log.write_text("")
    script = f'''. "{SANDBOX_SH}"
write_mediator_dropin() {{ printf '%s|%s' "$1" "${{2:-}}" > "{cur}"; printf '%s|%s\\n' "$1" "${{2:-}}" >> "{log}"; }}
systemctl() {{ :; }}
mediator_label() {{ case "$(cat "{cur}")" in apparmor*) echo "ea-mail-mediator (enforce)" ;; *) echo unconfined ;; esac; }}
mediator_answers() {{
    local c a w
    c="$(cat "{cur}")"; a="${{c%%|*}}"; w=" ${{c#*|}} "
    case "$0" in
        none) return 0 ;;
        profile) [ -z "$a" ] ;;
        pids) case "$w" in *" pids "*) return 0 ;; esac; return 1 ;;
        hide) case "$w" in *" hide "*) return 0 ;; esac; return 1 ;;
        both) case "$w" in *" pids hide "*) return 0 ;; esac; return 1 ;;
        *) return 1 ;;
    esac
}}
mediator_settle "$1" "$2"
'''
    r = subprocess.run(["bash", "-c", script, breaks, state, aa], capture_output=True, text=True,
                       env=dict(os.environ, MEDIATOR_SYSTEMD_VERSION=systemd))
    return r.returncode, r.stdout + r.stderr, cur.read_text(), log.read_text().split()


def test_settle_finds_the_line_that_stops_the_mediator(tmp_path):
    """After the restart the mediator must answer in its whole sandbox.
    When it does not, the lines a newer step added are left out in turn,
    it keeps running in the first form in which it answers, and the step
    fails and names what was left out. A cause outside those lines leaves
    the whole sandbox on."""
    rc, out, ended, tried = _settle("none", tmp_path)
    assert rc == 0 and tried == [] and "AppArmor profile ea-mail-mediator (enforce" in out
    rc, out, ended, tried = _settle("profile", tmp_path)
    assert rc == 1 and ended == "|" and tried == ["|"], (out, tried)
    assert "it answers without: the AppArmor profile." in out and "read-only by mount alone" in out
    # The process list of its own: the profile stays on.
    rc, out, ended, tried = _settle("pids", tmp_path)
    assert rc == 1 and ended == "apparmor|pids", (out, tried)
    assert "it answers without: PrivatePIDs=yes (a process list of its own)." in out
    assert "the AppArmor profile" not in out.split("it answers without:")[1]
    assert "by mount alone" not in out
    # The hidden folders: the profile and the process list stay on.
    rc, out, ended, tried = _settle("hide", tmp_path)
    assert rc == 1 and ended == "apparmor|hide" and tried == ["|", "apparmor|pids", "apparmor|hide"], (out, tried)
    assert "it answers without: the hidden session and daemon folders" in out
    rc, out, ended, tried = _settle("both", tmp_path)
    assert rc == 1 and ended == "|pids hide", (out, tried)
    assert "the AppArmor profile, PrivatePIDs=yes (a process list of its own), the hidden session" in out
    # None of the lines: the whole sandbox goes back on, and the step fails.
    rc, out, ended, tried = _settle("other", tmp_path)
    assert rc == 1 and ended == "apparmor|" and tried[-1] == "apparmor|", (out, tried)
    assert "none of them is the cause; the whole sandbox stays on" in out
    # A systemd with no PrivatePIDs= has no such line to leave out.
    rc, out, ended, tried = _settle("hide", tmp_path, systemd="255")
    assert rc == 1 and ended == "apparmor|hide" and tried == ["|", "apparmor|hide"], (out, tried)
    # A host with no profile is asked too, and its lines searched alike.
    rc, out, ended, tried = _settle("none", tmp_path, aa="")
    assert rc == 0 and tried == [] and "read-only mounts alone" in out
    rc, out, ended, tried = _settle("pids", tmp_path, aa="")
    assert rc == 1 and ended == "|pids" and tried == ["|pids"], (out, tried)
    rc, out, ended, tried = _settle("other", tmp_path, aa="", systemd="255")
    assert rc == 1 and ended == "|" and tried == ["|hide", "|"], (out, tried)
    # A unit that is not active is searched the same way.
    rc, out, ended, tried = _settle("hide", tmp_path, state="failed")
    assert rc == 1 and ended == "apparmor|hide" and "state failed" in out


def test_the_three_scripts_parse():
    import subprocess
    for name in ("harden-permissions.sh", "enable-mail-mediation.sh", "mediator-sandbox.sh", "harden-steps.sh"):
        r = subprocess.run(["bash", "-n", str(REPO / "deploy" / name)], capture_output=True, text=True)
        assert r.returncode == 0, (name, r.stderr)


def test_the_label_check_takes_the_profile_alone_or_in_a_stack():
    """systemd on a GitHub-hosted runner shows the profile stacked on
    unconfined; the step and the audit read both forms alike."""
    import subprocess
    import sys
    sys.path.insert(0, str(REPO / "preprocessor"))
    import mediator_guard
    cases = {"ea-mail-mediator (enforce)": True, "ea-mail-mediator//&unconfined (enforce)": True,
             "unconfined//&ea-mail-mediator (enforce)": True, "ea-mail-mediator (complain)": False,
             "ea-mail-mediator//&unconfined (mixed)": False, "unconfined": False,
             "ea-mail-mediator-x (enforce)": False, "": False}
    for text, want in cases.items():
        r = subprocess.run(["bash", "-c", f'. "{SANDBOX_SH}"; mediator_apparmor_enforced "$1"', "_", text])
        assert (r.returncode == 0) == want, text
        assert mediator_guard.enforced(text) == want, text


def test_the_owner_private_records_owner_processes_trust_are_read_only_to_the_mediator():
    """The owner's identity record, his closure policy and his decisions
    record steer owner processes; no verb the mediator runs writes them."""
    ro, _ = _lists()
    for name in ("identity.json", "closure-policy.json", "owner-decisions.jsonl"):
        assert name in ro, name
