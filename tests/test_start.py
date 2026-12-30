"""Starting the dashboard while something else is on its port."""
from pathlib import Path

import httpx
import pytest
import yaml

from stackbom import __version__
from stackbom.web import run


@pytest.mark.parametrize("answer, code, text, opened", [
    ({"app": "stackbom", "version": __version__}, 0, "already running", True),
    ({"app": "stackbom", "version": "0.0.1"}, 2, "version 0.0.1 is still running", False),
    ({"app": "stackbom"}, 2, "an older version is still running", False),
    ({"app": "stackbom", "version": "\x1b[2J9"}, 2, "version 2J9 is still running", False),
    ({"app": "other"}, 2, "in use by another program", False),
    (["stackbom"], 2, "in use by another program", False)])
def test_port_in_use(monkeypatch, capsys, answer, code, text, opened):
    pages = []
    monkeypatch.setattr(run, "_free", lambda port: False)
    monkeypatch.setattr(run.httpx, "get", lambda *_, **__: httpx.Response(200, json=answer))
    monkeypatch.setattr(run.webbrowser, "open", pages.append)
    assert run.serve(8420) == code
    output = capsys.readouterr().out
    assert text in output and bool(pages) == opened and "\x1b" not in output
    assert ("Ctrl+C" in output) == ("still running" in text)


def test_action_never_puts_an_input_into_its_script():
    """Otherwise the text of an input could run as a command in someone's workflow."""
    folder = Path(__file__).parent.parent
    action = yaml.safe_load((folder / "action.yml").read_text("utf-8"))
    (step,) = action["runs"]["steps"]
    assert "${{" not in step["run"] and "${{" not in (folder / "action.sh").read_text("utf-8")
    used = " ".join(step["env"].values())
    assert all(f"inputs.{name} " in used for name in action["inputs"]) and action["inputs"]["online"]["default"] == "false"
