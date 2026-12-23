"""Tests for the instructions of a project (``AGENTS.md`` and its imports) and the date in the prompt."""

from datetime import datetime, timedelta, timezone

from ombria.agent.gateway import date_line
from ombria.agent.instructions import MAX_IMPORT_DEPTH, MAX_INSTRUCTION_CHARS, load_instructions
from ombria.agent.tools import ToolBox
from ombria.policy.rules import load_rules


def passages_of(root, config=""):
    """
    Load the instructions of a folder the way the tools do.

    :param root: the working folder
    :param config: the text of ``.ombria.toml``, empty for the defaults
    :return: the passages
    """
    # the rules come from the file, like in a session
    if config:
        (root / ".ombria.toml").write_text(config)
    return ToolBox(root, load_rules(root)).instruction_passages()


def joined(passages):
    """
    Join the text of the passages.

    :param passages: the passages
    :return: their text, one after the other
    """
    # the order is the reading order
    return "\n".join(passage.text for passage in passages)


def test_an_import_goes_where_its_line_was(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Before.\n\n@notes/more.md\n\nAfter.\n")
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes/more.md").write_text("Imported rule.\n")
    text = joined(passages_of(tmp_path))
    assert text.index("Before.") < text.index("Imported rule.") < text.index("After.")
    assert "@notes/more.md" not in text


def test_an_import_is_relative_to_the_file_that_names_it(tmp_path):
    (tmp_path / "AGENTS.md").write_text("@docs/index.md\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/index.md").write_text("Index.\n@detail.md\n")
    (tmp_path / "docs/detail.md").write_text("Detail.\n")
    assert "Index." in joined(passages_of(tmp_path)) and "Detail." in joined(passages_of(tmp_path))


def test_an_at_sign_that_is_not_an_import_line_stays_text(tmp_path):
    (tmp_path / "other.md").write_text("SHOULD NOT LOAD\n")
    (tmp_path / "AGENTS.md").write_text(
        "Write to @other.md when asked.\nMention `@other.md` in notes.\n@other.md and a sentence\n```\n@other.md\n```\n"
    )
    text = joined(passages_of(tmp_path))
    assert "SHOULD NOT LOAD" not in text and text.count("@other.md") == 4


def test_a_hidden_import_is_dropped_without_its_name(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Keep.\n@private/rules.md\n@missing.md\n")
    (tmp_path / "private").mkdir()
    (tmp_path / "private/rules.md").write_text("Secret rules.\n")
    text = joined(passages_of(tmp_path, '[paths]\nlevel1 = ["private/**"]\n'))
    assert text == "Keep."


def test_an_import_outside_the_folder_or_through_a_link_is_dropped(tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("Outside rules.\n")
    project = tmp_path / "project"
    project.mkdir()
    (project / "AGENTS.md").write_text("Inside.\n@../outside.md\n@link.md\n")
    (project / "link.md").symlink_to(outside)
    assert joined(passages_of(project)) == "Inside."


def test_a_file_that_is_hidden_or_only_described_is_not_instructions(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Rules.\n")
    assert passages_of(tmp_path, '[paths]\nlevel1 = ["AGENTS.md"]\n') == []
    assert passages_of(tmp_path, '[paths]\nstructure = ["AGENTS.md"]\n') == []


def test_the_level_of_each_file_decides_how_its_text_is_masked(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Masked start.\n@clear.md\nMasked end.\n")
    (tmp_path / "clear.md").write_text("Clear part.\n")
    passages = passages_of(tmp_path, '[paths]\nclear = ["clear.md"]\n')
    assert [(passage.text, passage.secrets_only, passage.files) for passage in passages] == [
        ("Masked start.", False, ("AGENTS.md",)),
        ("Clear part.", True, ("clear.md",)),
        ("Masked end.", False, ("AGENTS.md",)),
    ]


def test_a_file_reached_twice_counts_once_and_a_cycle_ends(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Top.\n@a.md\n@b.md\n")
    (tmp_path / "a.md").write_text("A.\n@b.md\n")
    (tmp_path / "b.md").write_text("B.\n@a.md\n@AGENTS.md\n")
    text = joined(passages_of(tmp_path))
    assert [text.count(word) for word in ("Top.", "A.", "B.")] == [1, 1, 1]


def test_imports_stop_at_the_depth_limit(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Level 0.\n@d1.md\n")
    for depth in range(1, MAX_IMPORT_DEPTH + 3):
        (tmp_path / f"d{depth}.md").write_text(f"Level {depth}.\n@d{depth + 1}.md\n")
    text = joined(passages_of(tmp_path))
    assert f"Level {MAX_IMPORT_DEPTH}." in text and f"Level {MAX_IMPORT_DEPTH + 1}." not in text


def test_long_instructions_are_cut_and_say_so(tmp_path):
    (tmp_path / "AGENTS.md").write_text("x" * (MAX_INSTRUCTION_CHARS + 500))
    text = joined(passages_of(tmp_path))
    assert text.endswith("too long") and len(text) < MAX_INSTRUCTION_CHARS + 100


def test_no_instruction_file_means_no_passage(tmp_path):
    assert passages_of(tmp_path) == []
    assert load_instructions(tmp_path.resolve(), lambda path: None) == []


def test_the_date_line_names_the_day_and_the_offset():
    now = datetime(2026, 12, 23, 18, 30, tzinfo=timezone(timedelta(hours=1)))
    assert date_line(now) == "Today is Wednesday 2026-12-23 (time zone UTC+01:00)."
    far = datetime(2026, 1, 4, tzinfo=timezone(timedelta(hours=-5, minutes=-30)))
    assert date_line(far) == "Today is Sunday 2026-01-04 (time zone UTC-05:30)."


def test_the_system_prompt_has_the_date_and_the_masked_instructions(make_gateway, tmp_path):
    (tmp_path / "AGENTS.md").write_text("Always greet Mario Rossi first.\n@clear.md\n")
    (tmp_path / "clear.md").write_text("Open with Anna Bianchi, key sk-abc123def456ghi789jkl012mno345.\n")
    (tmp_path / ".ombria.toml").write_text('[paths]\nclear = ["clear.md"]\n')
    box = ToolBox(tmp_path, load_rules(tmp_path))
    gateway, client = make_gateway(["ok"], tools=box)
    gateway.send("hello")
    prompt = client.requests[0]["messages"][0]["content"]

    # the day is told, and the instructions follow their header
    assert datetime.now().astimezone().strftime("%Y-%m-%d") in prompt
    assert "Instructions of this project" in prompt

    # a level 3 file is masked, a level 4 file keeps its names, and the secret is hidden in both
    assert "Mario Rossi" not in prompt and "<PERSON_1>" in prompt
    assert "Anna Bianchi" in prompt and "sk-abc123def456ghi789jkl012mno345" not in prompt


def test_the_flow_tells_the_instruction_files_once_and_each_value_swapped(make_gateway, tmp_path):
    (tmp_path / "AGENTS.md").write_text("Always greet Mario Rossi first.\n@clear.md\nBe brief.\n")
    (tmp_path / "clear.md").write_text("Open with Anna Bianchi.\n")
    (tmp_path / ".ombria.toml").write_text('[paths]\nclear = ["clear.md"]\n')
    gateway, _ = make_gateway(["Hello <PERSON_1>.", "Fine."], tools=ToolBox(tmp_path, load_rules(tmp_path)))
    steps = []
    gateway.on_flow = steps.append
    gateway.send("Who is Mario Rossi?")
    gateway.send("Thanks")

    # the instructions come first, each file once with its level, and are not told again while they stay the same
    assert [step["step"] for step in steps] == ["instructions", "sent", "received", "sent", "received"]
    assert steps[0]["files"] == [{"path": "AGENTS.md", "level": 3}, {"path": "clear.md", "level": 4}]
    assert steps[0]["swaps"] == [{"placeholder": "<PERSON_1>", "value": "Mario Rossi"}]

    # the same value has the same placeholder on the way out and back; a message without one swaps nothing
    assert steps[1]["swaps"] == [{"placeholder": "<PERSON_1>", "value": "Mario Rossi"}]
    assert steps[2]["swaps"] == [{"placeholder": "<PERSON_1>", "value": "Mario Rossi"}]
    assert steps[2]["clear"] == "Hello Mario Rossi."
    assert steps[3]["swaps"] == [] and steps[4]["swaps"] == []


def test_a_change_of_the_file_is_seen_by_the_next_request(make_gateway, tmp_path):
    (tmp_path / "AGENTS.md").write_text("First version.\n")
    gateway, client = make_gateway(["ok", "ok"], tools=ToolBox(tmp_path))
    gateway.send("one")
    (tmp_path / "AGENTS.md").write_text("Second version.\n")
    gateway.send("two")
    assert "First version." in client.requests[0]["messages"][0]["content"]
    assert "Second version." in client.requests[1]["messages"][0]["content"]
    assert "First version." not in client.requests[1]["messages"][0]["content"]


def test_a_plain_chat_has_the_date_and_no_instructions(make_gateway):
    gateway, client = make_gateway(["ok"])
    gateway.send("hello")
    prompt = client.requests[0]["messages"][0]["content"]
    assert "Today is" in prompt and "Instructions of this project" not in prompt
