import pytest
from repomind.config import Config


def test_worker_reads_screen_only_on_opt_in(monkeypatch):
    for k, v in dict(
        PROVIDER="openai",
        BASE_URL="https://api.openai.com/v1",
        MODEL="gpt-6.2-sol",
        DEMO="0",
        API_KEY="fixture",
        SOL_EXCERPTS="1",
        SOL_SEMANTIC="0",
    ).items():
        monkeypatch.setenv("REPOMIND_" + k, v)
    monkeypatch.delenv("REPOMIND_SOL_SCREEN", raising=False)
    normal = Config.load(worker=True)
    assert not normal.sol_screen
    monkeypatch.setenv("REPOMIND_SOL_SCREEN", "1")
    screen = Config.load(worker=True)
    assert screen.sol_screen and screen.guided_repair and screen.route_id != normal.route_id
    for k, v in [("SOL_SCREEN", "y"), ("SOL_EXCERPTS", "0"), ("SOL_SEMANTIC", "1")]:
        with monkeypatch.context() as ctx:
            ctx.setenv("REPOMIND_" + k, v)
            with pytest.raises(RuntimeError, match="SCREEN"):
                Config.load(worker=True)
