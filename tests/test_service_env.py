"""The CLI reads the same brain settings as the background service."""

import plistlib

import pytest

from sellbird.collectors.discover import ClaudeWebSearch, DiscoveryQuery, ProviderExhausted
from sellbird import claude_runtime
from sellbird.service_env import load_service_env


def _service(agents, home, args=None, name="ai.example.sellbird", **env):
    agents.mkdir(exist_ok=True)
    env = {"SELLBIRD_HOME": str(home), "ANTHROPIC_BASE_URL": "https://bridge.example.com",
           "ANTHROPIC_AUTH_TOKEN": "stored-token", "ANTHROPIC_MODEL": "bridge-model", **env}
    path = agents / f"{name}.plist"
    path.write_bytes(plistlib.dumps({"Label": name, "EnvironmentVariables": env,
                                     "ProgramArguments": args or ["sellbird", "run"]}))
    return path


def test_the_service_settings_are_used_when_the_shell_has_none(tmp_path):
    path = _service(tmp_path / "agents", tmp_path)
    env = {}
    assert load_service_env(tmp_path, tmp_path / "agents", env) == str(path)
    assert env == {"ANTHROPIC_BASE_URL": "https://bridge.example.com",
                   "ANTHROPIC_AUTH_TOKEN": "stored-token", "ANTHROPIC_MODEL": "bridge-model"}


def test_a_wrapper_that_refreshes_the_token_is_run_like_the_service_runs_it(tmp_path):
    wrapper = ["/bin/sh", "-c", 'export ANTHROPIC_AUTH_TOKEN=fresh-token; exec "$@"', "sh", "sellbird", "run"]
    _service(tmp_path / "agents", tmp_path, args=wrapper)
    env = {}
    load_service_env(tmp_path, tmp_path / "agents", env)
    assert env["ANTHROPIC_AUTH_TOKEN"] == "fresh-token"


@pytest.mark.parametrize("own", ["ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"])
def test_your_own_brain_settings_are_never_mixed_with_the_service(tmp_path, own):
    _service(tmp_path / "agents", tmp_path)
    env = {own: "mine"}
    assert load_service_env(tmp_path, tmp_path / "agents", env) == "" and env == {own: "mine"}
    (tmp_path / ".env").write_text(f"{own}=mine\n")
    assert load_service_env(tmp_path, tmp_path / "agents", {}) == ""


def test_another_installation_s_service_is_ignored(tmp_path):
    _service(tmp_path / "agents", tmp_path / "elsewhere")
    env = {}
    assert load_service_env(tmp_path, tmp_path / "agents", env) == "" and env == {}


@pytest.mark.asyncio
async def test_a_model_without_its_endpoint_is_explained(monkeypatch):
    async def call(prompt, timeout=240.0):
        return {"is_error": True, "result": "There's an issue with the selected model (bridge-model)."}
    monkeypatch.setattr(claude_runtime, "web_search_call", call)
    monkeypatch.setenv("ANTHROPIC_MODEL", "bridge-model")
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    with pytest.raises(ProviderExhausted, match="ANTHROPIC_BASE_URL is not"):
        await ClaudeWebSearch().fetch(None, {}, DiscoveryQuery(term="x"))


def test_the_command_line_loads_them_and_says_where_from(tmp_path, monkeypatch, capsys):
    from sellbird import cli, service_env
    seen = {}
    monkeypatch.setattr(service_env, "load_service_env", lambda home: "/x/service.plist")
    monkeypatch.setattr(cli, "cmd_discover", lambda args: seen.setdefault("count", args.count))
    monkeypatch.setattr("sys.argv", ["sellbird", "discover", "--count", "80"])
    cli.main()
    assert seen == {"count": 80}
    assert "/x/service.plist" in capsys.readouterr().err
