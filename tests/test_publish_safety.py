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

from datetime import datetime, timezone

from oneshot import cli
from oneshot.config import DEFAULT_ENV, TOKEN_FILE, CredentialScope
from oneshot.services.publish import Token, TokenStore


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
    # cli.build_session; the reload restored that too. A reload undoes every patch
    # on the module — including the safety net of whoever is testing the safety net.
    #
    # An earlier version of this comment claimed the reload-proof guard was that
    # --env names a file that does not exist. THAT WAS FALSE, and false in the
    # direction that matters: an absent env file is no guard at all, because the
    # stored token at ~/.oneshot outranked the file, so a publisher built here
    # would have carried the LIVE token however the file was named. What actually
    # keeps this test off the account is that argv carries no --yes, so nothing is
    # built — and, since CredentialScope, that a named scope reads no stored token
    # even when one is.

    with pytest.raises(SystemExit) as exc:
        cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env")])
    assert "never asked to" in str(exc.value)


def test_publishing_without_approval_is_refused(tmp_path, no_real_publisher):
    _queued(tmp_path)
    with pytest.raises(SystemExit, match="never asked to"):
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


def test_the_default_folder_keeps_the_live_scope(tmp_path, monkeypatch):
    """The scheduler passes no --env. Its pairing is the one safe pairing and the
    constraint must not cost it."""
    monkeypatch.setattr(cli, "DEFAULT_FOLDER", tmp_path)
    args = type("A", (), {"folder": str(tmp_path), "env": None})()
    scope = cli.resolve_scope(args)
    assert (scope.env_path, scope.allow_process_env) == (DEFAULT_ENV, True)
    assert scope.token_path == TOKEN_FILE


# -- the round-1 blocker: --env scoped ONE of three sources --------------------

def test_a_named_scope_ignores_the_process_environment(tmp_path, monkeypatch):
    """config.py let a process env var override the file, so exporting
    IG_ACCESS_TOKEN once made every later --env cosmetic."""
    env = tmp_path / "scratch.env"
    env.write_text("IG_USER_ID=1\nIG_ACCESS_TOKEN=scratch-placeholder\n")
    monkeypatch.setenv("IG_ACCESS_TOKEN", "LIVE-FROM-THE-PROCESS")
    assert CredentialScope.named(str(env)).values()["IG_ACCESS_TOKEN"] == "scratch-placeholder"
    assert CredentialScope.live().allow_process_env is True


def test_a_named_scope_never_reads_the_stored_token(tmp_path):
    """THE BLOCKER. TokenStore.load ignored its bootstrap whenever
    ~/.oneshot/ig_token.json existed — and that file exists on this machine — so a
    scratch .env satisfied the new rule while the LIVE token went on the wire."""
    scope = CredentialScope.named(str(tmp_path / "scratch.env"))
    assert scope.token_path is None
    assert TokenStore(scope.token_path).load("scratch-placeholder").access_token \
        == "scratch-placeholder"


def test_a_named_scope_never_writes_the_stored_token(tmp_path):
    """The leak runs both ways: load() persists its bootstrap when the file is
    absent, so an unscoped scratch run wrote its placeholder over the real token."""
    store = TokenStore(None)
    store.load("scratch-placeholder")
    store.save(Token("scratch-placeholder", datetime.now(timezone.utc)))
    assert not (tmp_path / "ig_token.json").exists()


def test_the_live_scope_still_uses_the_stored_token(tmp_path):
    """No false positive: the scheduler's scope keeps the refresh behaviour the
    account depends on."""
    path = tmp_path / "ig_token.json"
    path.write_text('{"access_token": "STORED", "obtained_at": "2026-09-15T00:00:00+00:00"}')
    assert TokenStore(path).load("bootstrap").access_token == "STORED"


# -- round 2: the refusal has to be heard, and heard early ---------------------

@pytest.mark.parametrize("command,label", [("post-next", "drip"), ("preflight", "preflight")])
def test_every_scheduler_command_says_so_when_it_refuses(tmp_path, monkeypatch, command,
                                                         label, no_real_publisher):
    """Enumerated, because the first version wrapped the drip only.

    preflight is the other scheduler-run command and has its own template, so a
    plist installed before the approval gate refused SILENTLY — and the drip then
    rebuilds containers inside its 15-minute budget, which is what preflight exists
    to prevent. A guard on the command that happened to be looked at is the next
    incident.
    """
    _queued(tmp_path)
    notes: list[tuple[str, str]] = []
    monkeypatch.setattr(cli, "notify", lambda title, msg: notes.append((title, msg)))

    with pytest.raises(SystemExit):
        cli.main([command, str(tmp_path), "--env", str(tmp_path / ".env")])

    assert [t for t, _ in notes] == [f"oneshot {label} refused to run"]
    assert "--yes" in notes[0][1], "the notification has to say what to do about it"


def test_the_token_store_has_no_default_path():
    """An unsafe default is fixed at the definition, not at each call site.

    `TokenStore()` used to mean ~/.oneshot — the source that outranked the other
    two — so any new caller got the live token by writing nothing. Same reason
    `env_path or DEFAULT_ENV` came out: the next call site does not know.
    """
    with pytest.raises(TypeError):
        TokenStore()


def test_a_refused_drip_notifies_a_human(tmp_path, monkeypatch, no_real_publisher):
    """SystemExit is not an Exception, so `except Exception` never saw one and a
    drip refused by its own guards told nobody. That matters more now: a plist
    installed before the approval gate refuses every night, and silence used to
    mean the post went out."""
    _queued(tmp_path)
    notes: list[tuple[str, str]] = []
    monkeypatch.setattr(cli, "notify", lambda title, msg: notes.append((title, msg)))

    with pytest.raises(SystemExit):
        cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env")])

    assert len(notes) == 1, "a refused drip must not be silent"
    assert "--yes" in notes[0][1], "the notification has to say what to do about it"


def test_the_refusal_comes_before_any_work(tmp_path, monkeypatch, no_real_publisher):
    """`approved` is known from argv at line one. Checked only at the publisher it
    was still safe, but a refused run had already read the queue, stat'd every
    file, opened the watchdog and decoded every frame in _announce_shape."""
    def must_not_run(*a, **k):
        raise AssertionError("the run reached the queue before refusing")
    monkeypatch.setattr(cli, "drip_gate", must_not_run)
    monkeypatch.setattr(cli, "notify", lambda *a: None)

    with pytest.raises(SystemExit, match="never asked to"):
        cli.main(["post-next", str(tmp_path), "--force", "--env", str(tmp_path / ".env")])
