"""Local supervisor safety: bounded restart, stale ownership and unavailable engine."""

import json

import pytest

from operations import workers as w


class FakeDocker:
    def __init__(self, record, *, available=True):
        self.record, self.available = record, available
        self.commands, self.present, self.running = [], True, False

    def ready(self):
        if not self.available:
            raise w.OperationError("controlled_engine_unavailable")

    def inspect(self, identifier):
        if not self.present:
            return None
        return {
            "id": identifier,
            "labels": {
                w.LABEL: self.record["owner"],
                w.LABEL + ".instance": self.record["instance"],
            },
            "state": {
                "Status": "running" if self.running else "exited",
                "Running": self.running,
                "ExitCode": 1,
            },
        }

    def call(self, args, **kwargs):
        self.commands.append(args)
        if args[0] == "rm":
            self.present = False
        return "controlled"


def state():
    return {
        "owner": "owned",
        "instance": "current",
        "desired": "running",
        "phase": "running",
        "heartbeat": 0,
        "containers": {"worker": "owned-container"},
        "restarts": {},
    }


def test_external_registry_mount_and_environment_name_only(tmp_path, monkeypatch):
    record = {
        **state(),
        "external_registry": str(tmp_path / "registry.json"),
        "external_credentials": ["AGENTCHAOS_EXTERNAL_SAMPLE_TOKEN"],
    }
    docker = FakeDocker(record)
    docker.present = False
    monkeypatch.setattr(w, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(w, "folder_path", lambda _: tmp_path)
    monkeypatch.setenv("AGENTCHAOS_EXTERNAL_SAMPLE_TOKEN", "synthetic-not-in-argv")
    w.create_container(docker, "worker", record, tmp_path, tmp_path / "runtime.env", "image")
    args = docker.commands[0]
    assert any(f"target={w.EXTERNAL_REGISTRY_MOUNT},readonly" in value for value in args)
    assert args[args.index("--env") + 1] == "AGENTCHAOS_EXTERNAL_SAMPLE_TOKEN"
    assert all("synthetic-not-in-argv" not in value for value in args)


def test_web_policy_directory_mount_and_environment_name_only(tmp_path, monkeypatch):
    record = {
        **state(),
        "external_web_directory": str(tmp_path / "web-policy"),
        "external_credentials": ["AGENTCHAOS_EXTERNAL_SAMPLE_TOKEN"],
    }
    docker = FakeDocker(record)
    docker.present = False
    monkeypatch.setattr(w, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(w, "folder_path", lambda _: tmp_path)
    monkeypatch.setenv("AGENTCHAOS_EXTERNAL_SAMPLE_TOKEN", "synthetic-not-in-argv")
    w.create_container(docker, "dispatcher", record, tmp_path, tmp_path / "runtime.env", "image")
    args = docker.commands[0]
    assert any(
        f"source={record['external_web_directory']},target={w.EXTERNAL_WEB_MOUNT},readonly" in value
        for value in args
    )
    assert args[args.index("--env") + 1] == "AGENTCHAOS_EXTERNAL_SAMPLE_TOKEN"
    assert all("synthetic-not-in-argv" not in value for value in args)


def test_engine_unavailable_stop_preserves_container_identity_for_a_later_stop(tmp_path):
    record = state()
    w.write_json(tmp_path / "state.json", record)
    docker = FakeDocker(record, available=False)
    with pytest.raises(w.OperationError):
        w.stop(tmp_path, docker)
    saved = w.load(tmp_path)
    assert saved["desired"] == "stopped" and saved["containers"] == record["containers"]
    assert docker.commands == []
    docker.available = True
    assert w.stop(tmp_path, docker)["phase"] == "stopped"
    assert docker.commands == [
        ["stop", "--time", "15", "owned-container"],
        ["rm", "owned-container"],
    ]
    assert w.load(tmp_path)["containers"] == {}


def test_changed_container_owner_is_never_stopped_or_removed(tmp_path):
    record = state()
    w.write_json(tmp_path / "state.json", record)
    docker = FakeDocker({**record, "owner": "another-project"})
    with pytest.raises(w.OperationError, match="ownership"):
        w.stop(tmp_path, docker)
    assert docker.commands == []
    assert w.load(tmp_path)["containers"] == record["containers"]


def test_repeated_crash_has_three_delayed_retries_then_requires_intervention(tmp_path, monkeypatch):
    record = state()
    w.write_json(tmp_path / "state.json", record)
    docker = FakeDocker(record)
    clock = [0]

    class Done(Exception):
        pass

    def sleep(_):
        clock[0] += 2
        if clock[0] > 30:
            raise Done

    monkeypatch.setattr(w.time, "time", lambda: clock[0])
    monkeypatch.setattr(w.time, "sleep", sleep)
    with pytest.raises(Done):
        w.serve(tmp_path, record["instance"], docker)
    saved = w.load(tmp_path)
    assert docker.commands == [["start", "owned-container"]] * 3
    assert saved["phase"] == "failed" and saved["last_error"] == "worker_restart_limit_reached"
    assert saved["restarts"]["worker"] == 3


def test_old_supervisor_and_explicit_stopped_state_cannot_restart_anything(tmp_path):
    record = state()
    docker = FakeDocker(record)
    w.write_json(tmp_path / "state.json", record)
    w.serve(tmp_path, "old-instance", docker)
    w.write_json(tmp_path / "state.json", {**record, "desired": "stopped"})
    w.serve(tmp_path, record["instance"], docker)
    assert docker.commands == []


def test_public_status_does_not_echo_configuration_secrets(tmp_path):
    record = {**state(), "config": "private-config", "arbitrary_secret": "must-never-appear"}
    w.write_json(tmp_path / "state.json", record)
    result = json.dumps(w.status(tmp_path, FakeDocker(record)))
    assert "must-never-appear" not in result and "private-config" not in result


def test_worker_snapshot_preserves_judge_policy_for_async_batch(tmp_path):
    from app.core.config import Settings

    settings = Settings(
        _env_file=None,
        casegen_allow_paid_model_calls=True,
        judge_allow_paid_model_calls=True,
    )
    _, env_file = w.snapshot(tmp_path, settings)
    worker_settings = Settings(_env_file=env_file)
    assert worker_settings.casegen_allow_paid_model_calls is False
    assert worker_settings.judge_allow_paid_model_calls is True


@pytest.mark.parametrize(
    ("profile", "role", "control", "shared"),
    [
        ("main", "worker", False, True),
        ("main", "dispatcher", False, False),
        ("main", "worker", True, False),
        ("t17h-test", "worker", False, False),
    ],
)
def test_only_daily_worker_shares_api_judging_receipts(
    tmp_path, monkeypatch, profile, role, control, shared,
):
    record = {**state(), "profile": profile, "control": control}
    docker = FakeDocker(record)
    docker.present = False
    monkeypatch.setattr(w, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(w, "folder_path", lambda _: tmp_path / profile)

    w.create_container(docker, role, record, tmp_path, tmp_path / "runtime.env", "image")
    path = tmp_path / ".local" / "judging"
    mount = f"type=bind,source={path},target=/workspace/AgentChaos/.local/judging"
    assert (mount in docker.commands[0]) is shared
    assert path.is_dir() is shared
