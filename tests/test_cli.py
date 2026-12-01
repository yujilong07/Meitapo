from __future__ import annotations

import httpx
import pytest

from meitapo import cli
from meitapo.cli import models_cmd


def test_network_errors_are_one_line_messages(monkeypatch, capsys):
    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    monkeypatch.setattr(models_cmd, "http_client", lambda: httpx.Client(transport=httpx.MockTransport(offline)))
    assert cli.main(["models", "show", "org/repo"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error: network problem") and "Traceback" not in err


def test_server_errors_are_one_line_messages(monkeypatch, capsys):
    monkeypatch.setattr(
        models_cmd,
        "http_client",
        lambda: httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503))),
    )
    assert cli.main(["models", "show", "org/repo"]) == 1
    assert "HTTP 503" in capsys.readouterr().err


def test_plan_for_another_machine_needs_no_network(capsys):
    assert cli.main(["plan", "--profile", "tests/fixtures/profiles/desktop_rtx3060_32gb.json"]) == 0
    assert "Main:" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["models", "pull"], ["models", "import", "/no/such/file.gguf"]])
def test_bad_input_fails_cleanly(argv, capsys):
    assert cli.main(argv) == 1
    assert capsys.readouterr().err.startswith("error:")
