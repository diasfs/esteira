import os

from esteira.agents import DshAgent, OpenCodeAgent, ShellAgent


def test_opencode_expands_home_and_vars(monkeypatch) -> None:
    monkeypatch.setenv("FAKE_BIN", "/opt/fake")
    agent = OpenCodeAgent("~/bin/opencode run --model $FAKE_BIN/model")
    assert agent.argv("prompt") == [
        os.path.expanduser("~/bin/opencode"),
        "run",
        "--model",
        "/opt/fake/model",
        "prompt",
    ]


def test_dsh_and_shell_use_the_same_split(monkeypatch) -> None:
    monkeypatch.setenv("FAKE_BIN", "/opt/fake")
    assert DshAgent("$FAKE_BIN/dsh headless").argv("p") == [
        "/opt/fake/dsh",
        "headless",
        "p",
    ]
    assert ShellAgent("$FAKE_BIN/run --prompt {prompt}").argv("hi") == [
        "/opt/fake/run",
        "--prompt",
        "hi",
    ]
