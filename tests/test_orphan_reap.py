"""The reap of dispatch runs a restart orphaned reads one listing that has a
parent id on Linux and on macOS."""
from preprocessor import orphan_reap

LINUX = """\
    1     0 /sbin/init
 4100     1 claude -p hello --session-id 1111-aaaa --model opus
 4101     1 claude --resume 2222-bbbb
 4102  4000 claude -p hi --session-id 3333-cccc
 4103     1 python3 ea-chat-bot.py --session-id x claude
 4104     1 /usr/bin/vim notes.txt
"""

MACOS = """\
  101     1 /usr/libexec/logd
  8200     1 /Users/bot/.local/bin/claude -p hello --session-id 4444-dddd
  8201   300 /Users/bot/.local/bin/claude -p hi --session-id 5555-eeee
  8202     1 /Users/bot/.local/bin/claude --resume 6666-ffff
"""


def test_a_linux_listing_gives_the_orphaned_dispatch_run_only():
    assert orphan_reap.orphaned_dispatch_pids(LINUX) == ["4100"]


def test_a_macos_listing_gives_the_orphaned_dispatch_run_only():
    assert orphan_reap.orphaned_dispatch_pids(MACOS) == ["8200"]


def test_blank_and_short_lines_are_skipped():
    assert orphan_reap.orphaned_dispatch_pids("\n  12\nabc 1 claude --session-id q\n") == []


def test_the_listing_command_works_on_both_systems():
    assert orphan_reap.LIST_COMMAND == ["ps", "-axo", "pid=,ppid=,command="]
