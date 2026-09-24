"""The two constraints that would have stopped the seven live posts.

The incident, in one sentence: a probe set `cli._publisher` to a fake, a mutation
body called `importlib.reload(cli)`, the reload restored the REAL publisher, and
`post-next <scratch folder>` then posted to the live account seven times — because
the folder and the credentials were parameterised independently, so a scratch
folder still carried the real token from a relative `.env`.

Both halves are needed to explain it, so both are tested here: the reload is the
trigger, the `--env` default is the enabling condition.
"""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from oneshot import cli


@pytest.fixture(autouse=True)
def pristine_module():
    """Leave `cli` freshly imported however the test mangled it.

    A reload inside a test is the thing under test here, and monkeypatch cannot
    undo one: it restores onto a module object whose attributes have already been
    replaced wholesale. Reloading again is the only honest teardown.
    """
    yield
    importlib.reload(cli)


@pytest.fixture
def no_real_publisher(monkeypatch):
    """Turn "a real publisher was built" into a loud failure rather than a post.

    Every test below asserts a refusal. Without this they would also pass if the
    refusal never happened but the publisher failed for some unrelated reason, so
    this is what makes them non-vacuous.
    """
    def explode(*a, **k):
        raise AssertionError("a REAL publisher was constructed — the constraint did not hold")
    monkeypatch.setattr(cli, "build_session", explode)


def _queued(tmp_path: Path) -> Path:
    from tests.conftest import make_jpeg
    from oneshot.services import Queue
    make_jpeg(tmp_path / "A.JPG")
    Queue(tmp_path).enqueue([{"file": "A.JPG", "score": 9, "caption": "a", "set": "s"}])
    return tmp_path


# -- constraint 1: publishing is opt-in, and consent is an argument -------------

def test_a_module_reload_cannot_restore_a_publishing_path(tmp_path, monkeypatch,
                                                          no_real_publisher):
    """THE ONE THAT MATTERS. The incident's exact sequence, replayed.

    `importlib.reload` undoes a monkeypatch because both are the same undo — it
    restores whatever the module defined, including the real publisher. What it
    cannot restore is an argument that was never passed, which is why consent is
    a parameter of `publish_attempt` and not module state.
    """
    _queued(tmp_path)
    monkeypatch.setattr(cli, "_publisher", lambda env: object())   # the probe's safety patch
    importlib.reload(cli)                                          # ...and the undo

    assert cli._publisher.__module__ == "oneshot.cli", "reload really did restore the real one"
    # AND IT TOOK THIS TEST'S OWN GUARD WITH IT. `no_real_publisher` patched
    # cli.build_session; the reload restored that too, which is the point being
    # made — a reload undoes every patch on the module, including the safety net
    # of whoever is testing the safety net. What keeps this test off the live
    # account is not a patch at all: --env names a file that does not exist, and
    # argv is not something a reload can put back.
    assert cli.build_session.__module__ != "tests.test_publish_safety"
    assert not (tmp_path / ".env").exists(), "the only reload-proof guard here"

    with pytest.raises(SystemExit) as exc:
        cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env")])
    assert "never asked to publish" in str(exc.value)


def test_publishing_without_approval_is_refused(tmp_path, no_real_publisher):
    _queued(tmp_path)
    with pytest.raises(SystemExit, match="never asked to publish"):
        cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env")])


def test_the_gate_refuses_before_the_token_is_read(tmp_path, no_real_publisher):
    """A refusal must not touch the secret. `no_real_publisher` fails the test if
    `build_session` runs, and `_publisher` loads the env immediately after it."""
    _queued(tmp_path)
    real_env = tmp_path / "real.env"
    real_env.write_text("IG_USER_ID=1\nIG_ACCESS_TOKEN=live-token\n")
    with pytest.raises(SystemExit):
        cli.main(["post-next", str(tmp_path), "--force", "--env", str(real_env)])


def test_the_scheduler_plists_pass_the_approval_flag():
    """The constraint is only real if the one caller that SHOULD publish still can.

    A convention that the scheduler passes --yes is a rule; the installed plist
    carrying it is the constraint. Both templates, because preflight uploads too.
    """
    root = Path(__file__).resolve().parent.parent
    for name in ("com.oneshot.drip.template.plist", "com.oneshot.preflight.template.plist"):
        body = (root / "scripts" / name).read_text()
        assert "<string>--yes</string>" in body, f"{name} would no longer publish"


# -- constraint 2: the folder and the credentials stop being independent --------

def test_a_scratch_folder_must_name_its_credentials(tmp_path, no_real_publisher):
    """The incident invocation, verbatim, minus the trailing flags: a non-default
    folder with no --env. It used to resolve the REAL .env relative to the repo."""
    _queued(tmp_path)
    with pytest.raises(SystemExit) as exc:
        cli.main(["post-next", str(tmp_path), "--force", "--yes"])
    message = str(exc.value)
    assert "--env" in message and str(tmp_path) in message


@pytest.mark.parametrize("command", ["post", "post-next", "preflight"])
def test_every_publishing_command_has_the_same_constraint(tmp_path, command,
                                                          no_real_publisher):
    """Enumerated, because --env defaulted to ".env" in three parsers, not one.
    A guard on the command that happened to be used is the next incident."""
    _queued(tmp_path)
    with pytest.raises(SystemExit, match="--env"):
        cli.main([command, str(tmp_path), "--yes"])


def test_naming_the_credentials_explicitly_is_still_allowed(tmp_path, monkeypatch):
    """No false positive. A deliberate pairing of scratch folder and named env is
    exactly what a probe should do, and it must keep working."""
    from tests.test_carousel_drip import FakeIG
    _queued(tmp_path)
    ig = FakeIG()
    monkeypatch.setattr(cli, "_publisher", lambda env: ig)
    assert cli.main(["post-next", str(tmp_path), "--force", "--yes",
                     "--env", str(tmp_path / "scratch.env")]) == 0
    assert ig.publishes == 1


def test_the_default_folder_keeps_the_default_env(tmp_path, monkeypatch):
    """The scheduler passes neither flag. Its pairing is the one safe pairing, and
    the constraint must not cost it."""
    monkeypatch.setattr(cli, "DEFAULT_FOLDER", tmp_path)
    args = type("A", (), {"folder": str(tmp_path), "env": None})()
    assert cli.resolve_env(args) == cli.DEFAULT_ENV
