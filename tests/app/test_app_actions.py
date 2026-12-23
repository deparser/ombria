"""Tests for how the app treats the actions of the model that move files and use git."""

from ombria.app.api import AUTO_GROUPS, PERMISSION_MODES
from tests.app.test_app_api import collect, make_api, run_one_write, workdir  # noqa: F401 - the fixture is shared
from tests.conftest import tool_call


def test_every_action_that_changes_things_belongs_to_a_group_that_a_mode_can_allow():
    groups = {"move": "file changes", "copy": "file changes", "git": "git actions"}
    assert all(AUTO_GROUPS[action] == group for action, group in groups.items())
    assert "git actions" in PERMISSION_MODES["auto"] and "git actions" not in PERMISSION_MODES["edits"]


def test_a_move_asks_with_its_own_action_and_the_user_decides(workdir, analyzer):  # noqa: F811
    call = tool_call("move", {"source": "run.py", "destination": "scripts/run.py"}, "c1")
    api, _ = make_api(workdir, analyzer, [[call], "Done."])
    api.send("move it")
    confirm = collect(api, lambda event: event["type"] == "confirm")[-1]
    assert confirm["action"] == "move" and confirm["path"] == "run.py -> scripts/run.py"
    api.answer_confirm(confirm["id"], True)
    collect(api, lambda event: event["type"] == "done")
    assert (workdir / "scripts/run.py").exists() and not (workdir / "run.py").exists()


def test_read_only_mode_refuses_a_move_without_asking(workdir, analyzer):  # noqa: F811
    call = tool_call("move", {"source": "run.py", "destination": "other.py"}, "c1")
    api, _ = make_api(workdir, analyzer, [[call], "Ok."])
    api.permission("readonly")
    events = run_one_write(api, None)
    assert (workdir / "run.py").exists() and not (workdir / "other.py").exists()
    assert not any(event["type"] == "confirm" for event in events)


def test_the_edit_mode_allows_a_copy_without_asking(workdir, analyzer):  # noqa: F811
    call = tool_call("copy", {"source": "run.py", "destination": "copy.py"}, "c1")
    api, _ = make_api(workdir, analyzer, [[call], "Done."])
    api.permission("edits")
    events = run_one_write(api, None)
    assert (workdir / "copy.py").exists() and not any(event["type"] == "confirm" for event in events)
