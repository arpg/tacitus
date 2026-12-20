"""The mediator's path check gives one answer on every supported Python (#762).

A path a resident names for a file flag must land inside an allowed root
once its links are resolved, and the process that checks it must be able to
prove that: it saw every part of the path that exists. A part it may not
look at (a folder it may not search, a link loop, a link to nothing) is
UNSEEN, and UNSEEN refuses.

The check used to ask Path.is_symlink(), which raised PermissionError on
Python 3.12 and older (the check refused) and returns False on 3.13 and
later (the check passed a path it never looked at). These tests stand in
for both behaviours of is_symlink, so the answer is pinned on whichever
interpreter runs them, and for a folder the checking process may not enter,
so they run as root too. The read folder the mediator delivers into (2770,
#746) still passes, in the four link shapes of #684.
"""
import errno
import os
import pathlib
import stat
import sys
import tempfile
from pathlib import Path

import pytest

os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-pathcheck-"))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))

import attachment_reads as ar  # noqa: E402
import mail_mediation as MM  # noqa: E402
import mail_mediator  # noqa: E402


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """A made-up EA tree whose state folder is the only root. /tmp is an
    allowed root in production and tmp_path lives under it, so the roots
    are narrowed to make "outside" mean something."""
    ea = tmp_path / "ea"
    (ea / "state").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "owner-file").write_text("the owner's")
    monkeypatch.setattr(MM, "EA_DIR", ea)
    monkeypatch.setattr(MM, "_allowed_roots", lambda: [MM.EA_DIR / "state"])
    return ea, outside


def _locked(monkeypatch, folder: Path):
    """os.lstat as a process that may not search `folder` sees it: every
    path below the folder is EACCES; the folder itself can be looked at."""
    real_lstat = os.lstat
    prefix = os.path.realpath(folder).rstrip(os.sep) + os.sep

    def lstat(path, *a, **kw):
        p = os.fspath(path)
        if isinstance(p, str) and os.path.isabs(p) and p.startswith(prefix):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), p)
        return real_lstat(path, *a, **kw)
    monkeypatch.setattr(os, "lstat", lstat)


def _is_symlink_312(self):
    """Path.is_symlink() up to Python 3.12: a not-found family error is
    False, anything else (EACCES) raises."""
    try:
        return stat.S_ISLNK(os.lstat(self).st_mode)
    except OSError as e:
        if e.errno in (errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP):
            return False
        raise


def _is_symlink_314(self):
    """Path.is_symlink() from Python 3.13: any OSError is False."""
    try:
        return stat.S_ISLNK(os.lstat(self).st_mode)
    except (OSError, ValueError):
        return False


IS_SYMLINK = {"3.12": _is_symlink_312, "3.14": _is_symlink_314}


@pytest.mark.parametrize("python", sorted(IS_SYMLINK))
def test_a_folder_the_checker_cannot_enter_is_refused_on_every_python(tree, monkeypatch, python):
    ea, _outside = tree
    locked = ea / "state" / "attachment-reads" / "a1b2"
    locked.mkdir(parents=True)
    monkeypatch.setattr(pathlib.Path, "is_symlink", IS_SYMLINK[python])
    monkeypatch.setattr(os.path, "islink", lambda p: IS_SYMLINK[python](pathlib.Path(p)))
    _locked(monkeypatch, locked)
    dest = str(locked / "x.pdf")
    assert MM.path_place(dest) == MM.UNSEEN
    assert MM._within_allowed(dest) is False
    err = MM.sanitize("graph_actions", "download-attachment",
                      ["download-attachment", "--message-id", "m", "--attachment-id", "a",
                       "--output", dest])
    assert err and "cannot be checked" in err, err
    with pytest.raises(mail_mediator.Refused, match="cannot be checked"):
        mail_mediator._write_confined(dest, b"%PDF-1.4 made-up")


@pytest.mark.skipif(os.geteuid() == 0, reason="root searches a mode-000 folder")
def test_a_real_mode_000_folder_is_refused(tree):
    """The issue's own shape, with a real folder this process may not search."""
    ea, _outside = tree
    locked = ea / "state" / "sub"
    locked.mkdir()
    locked.chmod(0)
    try:
        assert MM.path_place(str(locked / "x.pdf")) == MM.UNSEEN
        assert MM._within_allowed(str(locked / "x.pdf")) is False
        assert MM._within_allowed(str(locked / "deeper" / "x.pdf")) is False
    finally:
        locked.chmod(0o700)


@pytest.mark.parametrize("python", sorted(IS_SYMLINK))
def test_the_answers_do_not_depend_on_is_symlink(tree, monkeypatch, python):
    """Each shape gets the same answer under both is_symlink behaviours."""
    ea, outside = tree
    monkeypatch.setattr(pathlib.Path, "is_symlink", IS_SYMLINK[python])
    state = ea / "state"
    (state / "plain").mkdir()
    (state / "to-outside").symlink_to(outside, target_is_directory=True)
    (state / "to-owner-file").symlink_to(outside / "owner-file")
    (state / "to-inside").symlink_to(state / "plain", target_is_directory=True)
    (state / "loop-a").symlink_to(state / "loop-b")
    (state / "loop-b").symlink_to(state / "loop-a")
    (state / "dangling").symlink_to(state / "not-yet")
    (state / "afile").write_text("x")
    want = {
        state / "plain" / "x.pdf": MM.INSIDE,
        state / "new" / "deeper" / "x.pdf": MM.INSIDE,          # delivery makes the folders
        state / "to-inside" / "x.pdf": MM.INSIDE,
        state / "to-outside" / "x.pdf": MM.OUTSIDE,
        state / "to-owner-file": MM.OUTSIDE,
        state / "plain" / ".." / ".." / ".." / "outside" / "owner-file": MM.OUTSIDE,
        state / "to-outside" / ".." / "ea" / "state" / "x": MM.INSIDE,
        state / "loop-a": MM.UNSEEN,
        state / "loop-a" / "x.pdf": MM.UNSEEN,
        state / "dangling": MM.UNSEEN,
        state / "dangling" / "x.pdf": MM.UNSEEN,
        state / "afile" / "x.pdf": MM.INSIDE,                   # cannot exist; delivery fails
        outside / "owner-file": MM.OUTSIDE,
        Path("/no-such-place/x.pdf"): MM.OUTSIDE,
    }
    got = {p: MM.path_place(str(p)) for p in want}
    assert got == want


def test_a_bad_value_is_outside(tree):
    assert MM.path_place("") == MM.OUTSIDE
    assert MM.path_place("a\x00b") == MM.OUTSIDE
    assert MM.path_place(None) == MM.OUTSIDE


def test_an_unseen_path_written_outside_the_roots_reads_as_outside(tree, monkeypatch):
    """The refusal names the plainer reason when the path is not even
    written inside a root."""
    _ea, outside = tree
    _locked(monkeypatch, outside)
    assert MM.path_place(str(outside / "x")) == MM.OUTSIDE
    err = MM.sanitize("graph_actions", "download-attachment",
                      ["download-attachment", "--message-id", "m", "--attachment-id", "a",
                       "--output", str(outside / "x")])
    assert "outside ea-bot dirs" in err


@pytest.mark.parametrize("root_form", ["real", "link"])
@pytest.mark.parametrize("path_form", ["real", "link"])
@pytest.mark.parametrize("python", sorted(IS_SYMLINK))
def test_the_read_folder_passes_in_every_link_shape(tmp_path, monkeypatch, root_form, path_form, python):
    """The read folder (2770, group may enter) passes the check and takes
    the delivery whether the mediator's root and the resident's path name
    the EA tree as its link or its real path (#684), on both is_symlink
    behaviours."""
    real = tmp_path / "ea"
    (real / "state").mkdir(parents=True)
    link = tmp_path / "ea-link"
    link.symlink_to(real, target_is_directory=True)
    forms = {"real": real, "link": link}
    monkeypatch.setattr(MM, "EA_DIR", forms[root_form])
    monkeypatch.setattr(MM, "_allowed_roots", lambda: [MM.EA_DIR / "state"])
    monkeypatch.setattr(pathlib.Path, "is_symlink", IS_SYMLINK[python])
    drop = forms[path_form] / "state" / ar.READ_DROP / "a1b2c3"
    drop.mkdir(parents=True)
    os.chmod(drop, ar.DROP_MODE)
    dest = str(drop / "call.pdf")
    assert MM.path_place(dest) == MM.INSIDE
    if path_form == "link":
        # Delivery matches a root as written or as its real path and walks
        # below it without following a link, so a lane names the folder by
        # its resolved path (attachment_reads.drop_base).
        dest = str(ar.drop_base(forms[path_form]) / drop.name / "call.pdf")
    assert MM.sanitize("graph_actions", "download-attachment",
                       ["download-attachment", "--message-id", "m", "--attachment-id", "a",
                        "--output", dest]) is None
    mail_mediator._write_confined(dest, b"%PDF-1.4 made-up")
    assert Path(dest).read_bytes() == b"%PDF-1.4 made-up"
