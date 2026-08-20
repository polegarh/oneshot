from oneshot import cli, config


def test_photos_dir_defaults(monkeypatch):
    monkeypatch.delenv("ONESHOT_PHOTOS_DIR", raising=False)
    assert config.photos_dir() == config.DEFAULT_PHOTOS_DIR == "~/oneshot-photos"


def test_photos_dir_env_override(monkeypatch):
    monkeypatch.setenv("ONESHOT_PHOTOS_DIR", "/tmp/someones-account")
    assert config.photos_dir() == "/tmp/someones-account"


def test_parser_registers_onboarding_commands():
    parser = cli.build_parser()
    # both new commands parse, default the inbox folder, and dispatch correctly
    init = parser.parse_args(["init"])
    assert init.func is cli.cmd_init
    assert init.folder == cli.DEFAULT_FOLDER

    sched = parser.parse_args(["setup-scheduler"])
    assert sched.func is cli.cmd_setup_scheduler
    assert sched.hour == 21                      # default post hour


def test_setup_scheduler_hour_is_configurable():
    parser = cli.build_parser()
    assert parser.parse_args(["setup-scheduler", "--hour", "8"]).hour == 8
