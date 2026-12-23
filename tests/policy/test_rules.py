"""Tests for the levels, the configuration merge and the classification of paths."""

import json

import pytest

from ombria.masking.masker import Masker
from ombria.masking.session import SessionStore
from ombria.policy.rules import (
    NOISY_NAMES,
    Level,
    PathClassification,
    Rules,
    RulesError,
    classify_tree,
    folder_rule_level,
    load_rules,
    merge_layers,
    set_path_level,
    summarize_counts,
)


def test_defaults_protect_secrets_and_personal_data():
    """Masked text hides secrets, personal data, places and organizations; dates and URLs are off."""
    # resolve the defaults
    rules = merge_layers([])

    # personal entities, places and organizations are on, dates and URLs are off, secrets are on
    assert {"SECRET", "PERSON", "IBAN_CODE", "EMAIL_ADDRESS", "LOCATION", "ORGANIZATION"} <= rules.entities
    assert not {"DATE_TIME", "URL"} & rules.entities


def test_the_removed_protection_threshold_is_refused(tmp_path):
    """The global ``level`` key is gone: the error says to give a level to the folder instead."""
    # in a layer and in a project file
    with pytest.raises(RulesError, match="folder"):
        merge_layers([{"level": 2}])
    (tmp_path / ".ombria.toml").write_text("level = 3\n")
    with pytest.raises(RulesError):
        load_rules(tmp_path)


def test_most_specific_layer_wins_for_the_level(tmp_path):
    """Defaults < user file < project file, for a rule on the same paths."""
    # the user opens every file, the project masks them again
    user = tmp_path / "user.toml"
    user.write_text('[paths]\nclear = ["**"]\n')
    project = tmp_path / "work"
    project.mkdir()
    (project / ".ombria.toml").write_text('[paths]\nmasked = ["**"]\n')

    # each layer overrides the previous one
    assert load_rules(project, user_config=tmp_path / "none.toml").classify_path("a.txt").level == Level.MASKED
    assert load_rules(tmp_path, user_config=user).classify_path("a.txt").level == Level.CLEAR
    assert load_rules(project, user_config=user).classify_path("a.txt").level == Level.MASKED


def test_invalid_values_are_rejected(tmp_path):
    """Bad lists, bad keys and bad TOML raise RulesError."""
    # a list must hold strings, and a category must exist
    with pytest.raises(RulesError):
        merge_layers([{"lists": {"whitelist": "Roma"}}])
    with pytest.raises(RulesError):
        merge_layers([{"categories": {"enable": ["NOPE"]}}])

    # broken TOML names the file
    (tmp_path / ".ombria.toml").write_text("[paths] = = 2")
    with pytest.raises(RulesError):
        load_rules(tmp_path)


def test_level_one_cannot_be_loosened():
    """The secret category cannot be disabled and default secret paths cannot be reassigned."""
    # disabling secrets is refused
    with pytest.raises(RulesError):
        merge_layers([{"categories": {"disable": ["SECRET"]}}])

    # a manual level 4 or 3 on a default secret file is ignored
    rules = merge_layers([{"paths": {"level4": [".env*", "keys/*.pem"], "data": ["*.key"]}}])
    assert rules.classify_path(".env.local").level == Level.HIDDEN
    assert rules.classify_path("keys/a.pem").level == Level.HIDDEN
    assert rules.classify_path("a.key").level == Level.HIDDEN

    # a whitelisted word does not unmask a secret
    assert "SECRET" in merge_layers([{"lists": {"whitelist": ["x"]}}]).entities


def test_places_and_organizations_are_on_but_dates_and_urls_need_a_switch():
    """Dates and URLs are off by default; a project file can turn them on or any category off."""
    # nothing configured: places and organizations are masked, dates and URLs are not
    default = merge_layers([]).entities
    assert {"LOCATION", "ORGANIZATION", "PERSON"} <= default and not {"DATE_TIME", "URL"} & default
    assert {"DATE_TIME", "URL"} <= merge_layers([{"categories": {"enable": ["DATE", "URL"]}}]).entities

    # a later layer can switch one off, and a secret never goes off
    off = merge_layers([{"categories": {"disable": ["PHONE"]}}, {"categories": {"disable": ["LOCATION"]}}])
    assert "LOCATION" not in off.entities and "PHONE_NUMBER" not in off.entities and "SECRET" in off.entities


@pytest.mark.parametrize(
    ("path", "level", "source"),
    [
        (".env", 1, "default-glob"),
        ("sub/.env.production", 1, "default-glob"),
        ("prod_credentials.json", 1, "default-glob"),
        ("keys/id_ed25519", 1, "default-glob"),
        (".git/config", 1, "default-glob"),
        ("my-service-account-1.json", 1, "default-glob"),
        ("Table.CSV", 2, "format"),
        ("a/b/sheet.xlsx", 2, "format"),
        ("shop.sqlite", 2, "format"),
        ("notes.md", 3, "default"),
        ("config.json", 3, "default"),
    ],
)
def test_default_classification(path, level, source):
    """Secret globs, data formats (structure only) and the default level (masked)."""
    # classify with the defaults
    result = Rules().classify_path(path)
    assert (result.level, result.source) == (level, source)


def test_manual_paths_on_all_levels():
    """Manual lists work on every level; the deepest match wins, and folders apply below."""
    # a folder is hidden, a file inside it is clear, a json is data; names and numbers are the same keys
    rules = merge_layers(
        [
            {
                "paths": {
                    "secret": ["private/**"],
                    "level4": ["private/public.txt"],
                    "structure": ["books/*.json"],
                    "masked": ["data.csv"],
                    "data": ["extra/*"],
                    "level2": ["more/*.json"],
                }
            }
        ]
    )

    # the deepest rule wins, and the folder rule covers what is below it
    assert rules.classify_path("private/a/b.txt") == PathClassification(Level.HIDDEN, "manual", "private/**")
    assert rules.classify_path("private/public.txt").level == Level.CLEAR
    assert rules.classify_path("books/x.json").level == Level.STRUCTURE
    assert rules.classify_path("extra/y.txt").level == Level.STRUCTURE
    assert rules.classify_path("more/z.json").level == Level.STRUCTURE

    # a manual level overrides the format
    assert rules.classify_path("data.csv") == PathClassification(Level.MASKED, "manual", "data.csv")


def test_later_layer_wins_on_equal_depth():
    """Same depth: the project file beats the user file."""
    # the user says level 4, the project says level 1 for the same glob, and the reverse
    first = merge_layers([{"paths": {"level4": ["*.log"]}}, {"paths": {"level1": ["*.log"]}}])
    second = merge_layers([{"paths": {"level1": ["*.log"]}}, {"paths": {"level4": ["*.log"]}}])
    assert first.classify_path("a.log").level == Level.HIDDEN
    assert second.classify_path("a.log").level == Level.CLEAR


def test_classify_tree_lists_files_and_folders_without_reading(tmp_path):
    """The tree has files and folders, stops at level 1 folders and rejects paths outside the root."""
    # a folder with a secret, a hidden git folder and a table
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.txt").write_text("x")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("x")
    (tmp_path / "t.csv").write_text("a\n")
    rules = merge_layers([{"paths": {"level4": ["docs/"]}}])

    # classify everything
    entries = {item["path"]: item for item in classify_tree(rules, tmp_path)}
    assert set(entries) == {".git", "docs", "docs/a.txt", "t.csv"}
    assert entries[".git"]["level"] == 1 and entries["docs/a.txt"]["level"] == 4 and entries["docs"]["is_dir"]
    json.dumps(list(entries.values()))

    # a single folder, and a path outside the root
    assert [item["path"] for item in classify_tree(rules, tmp_path, ["docs"])] == ["docs", "docs/a.txt"]
    with pytest.raises(RulesError):
        classify_tree(rules, tmp_path, ["../x"])


def test_known_names_are_masked_in_every_form_from_the_start(analyzer):
    """Known names, extra terms and extra secrets are preloaded in the session."""
    # a masker built from the rules, with fictional values
    rules = merge_layers(
        [
            {
                "lists": {
                    "known_names": ["Anna Bianchi"],
                    "extra": ["Progetto Nettuno"],
                    "extra_secret": ["tango-77-zulu"],
                }
            }
        ]
    )
    masker = Masker(analyzer, SessionStore("rules"), **rules.masker_options())

    # the first message already uses the loaded placeholders, with no name finding needed
    masked = masker.mask("scrivi a bianchi e anna. Parola: tango-77-zulu. Il progetto nettuno parte.")
    assert "<PERSON_1>" in masked
    assert "bianchi" not in masked.lower() and "tango" not in masked
    assert "nettuno" not in masked.lower()
    assert "<TERM_1>" in masked and "<SECRET_1>" in masked


def test_counts_group_by_level_without_values(analyzer):
    """The masker counts distinct values by label, and the summary groups them by level."""
    # mask two different people and one token
    masker = Masker(analyzer, SessionStore("counts"))
    masker.mask("Mario Rossi e Luca Verdi hanno token: ghp_abcdefghijklmnopqrstuvwxyz0123456789.")

    # counts are numbers by label
    counts = masker.counts()
    assert counts["PERSON"] == 2 and counts["SECRET"] == 1
    assert summarize_counts(counts) == {Level.HIDDEN: {"SECRET": 1}, Level.MASKED: {"PERSON": 2}}


def test_mask_only_secrets_keeps_other_values(analyzer):
    """With ``only`` the masker hides secrets and leaves names."""
    # mask a text restricted to secrets
    masker = Masker(analyzer, SessionStore("only"))
    masked = masker.mask("Mario Rossi token: ghp_abcdefghijklmnopqrstuvwxyz0123456789.", only=["SECRET"])
    assert masked.startswith("Mario Rossi") and "ghp_" not in masked


def _paths(tmp_path):
    """Read the ``[paths]`` table written in the project file."""
    # parse the file the writer produced
    import tomllib

    return tomllib.loads((tmp_path / ".ombria.toml").read_text(encoding="utf-8")).get("paths", {})


def test_set_path_level_creates_the_file_and_moves_between_lists(tmp_path):
    """A folder becomes ``folder/**``, and a new level removes the path from the old list."""
    # a folder and a file
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.txt").write_text("hi")

    # set, then move, then classify with the written rules
    assert set_path_level(tmp_path, "docs", 3) == "docs/**"
    set_path_level(tmp_path, "docs/a.txt", "4")
    assert _paths(tmp_path) == {"level3": ["docs/**"], "level4": ["docs/a.txt"]}
    set_path_level(tmp_path, "docs", 1)
    assert _paths(tmp_path) == {"level1": ["docs/**"], "level4": ["docs/a.txt"]}
    rules = load_rules(tmp_path, user_config=tmp_path / "none.toml")
    assert rules.classify_path("docs/a.txt").level == Level.CLEAR
    assert rules.classify_path("docs/b.txt").level == Level.HIDDEN


def test_set_path_level_auto_removes_the_assignment(tmp_path):
    """``auto`` removes the manual rule, whatever its spelling, and keeps the other rules."""
    # a rule written by hand as ``docs/``, and another path
    (tmp_path / "docs").mkdir()
    (tmp_path / "x.log").write_text("x")
    (tmp_path / ".ombria.toml").write_text('[paths]\nlevel2 = ["docs/", "x.log"]\n')

    # remove the folder only
    set_path_level(tmp_path, "docs", "auto")

    # the other rule stays
    assert _paths(tmp_path) == {"level2": ["x.log"]}


def test_set_path_level_keeps_the_rest_of_the_file(tmp_path):
    """Only ``[paths]`` is rewritten: comments and other tables stay where they are."""
    # a file with a level, a comment and tables around [paths]
    (tmp_path / "a b[1].txt").write_text("x")
    original = '# project rules\n# keep me\n[lists]\nknown_names = ["Mario Rossi"]\n\n[paths]\nlevel1 = ["old"]\n\n[categories]\nenable = ["LOCATION"]\n'
    (tmp_path / ".ombria.toml").write_text(original)

    # a name with glob characters is escaped so it matches itself
    glob = set_path_level(tmp_path, "a b[1].txt", 2)

    # everything outside [paths] is unchanged, and the new rule matches the file
    text = (tmp_path / ".ombria.toml").read_text()
    assert text.startswith('# project rules\n# keep me\n[lists]\nknown_names = ["Mario Rossi"]\n\n[paths]\n')
    assert text.endswith('[categories]\nenable = ["LOCATION"]\n')
    assert _paths(tmp_path) == {"level1": ["old"], "level2": [glob]}
    assert load_rules(tmp_path, user_config=tmp_path / "none.toml").classify_path("a b[1].txt").rule == glob


def test_set_path_level_keeps_comments_and_blank_lines_inside_paths(tmp_path):
    """Comments, blank lines and unchanged keys inside ``[paths]`` survive an edit."""
    # a table with comments, a multi-line array and a blank line
    for name in ("a.txt", "b.txt", "c.txt"):
        (tmp_path / name).write_text("x")
    original = (
        '[paths]\n# why level 1\nlevel1 = [\n  "old",  # legacy\n]\n\n'
        '# private notes\nlevel3 = ["c.txt"]  # keep\n\n[lists]\nknown_names = []\n'
    )
    (tmp_path / ".ombria.toml").write_text(original)

    # a new key is added, an existing one is extended
    set_path_level(tmp_path, "a.txt", 4)
    set_path_level(tmp_path, "b.txt", 3)

    # every comment and the untouched array are still there, the data is right
    text = (tmp_path / ".ombria.toml").read_text()
    for kept in ("# why level 1", '  "old",  # legacy\n', "# private notes", "[lists]\nknown_names = []\n"):
        assert kept in text
    assert _paths(tmp_path) == {"level1": ["old"], "level3": ["c.txt", "b.txt"], "level4": ["a.txt"]}

    # removing the last item of a key drops its line but keeps the comment above it
    set_path_level(tmp_path, "a.txt", "auto")
    text = (tmp_path / ".ombria.toml").read_text()
    assert "level4" not in text and "# why level 1" in text
    assert _paths(tmp_path) == {"level1": ["old"], "level3": ["c.txt", "b.txt"]}


def test_set_path_level_appends_to_a_file_without_paths(tmp_path):
    """A file with no ``[paths]`` table gets one at the end."""
    # a file with no trailing newline
    (tmp_path / "n.txt").write_text("x")
    (tmp_path / ".ombria.toml").write_text("level = 1")

    # the table is appended and the file stays valid
    set_path_level(tmp_path, "n.txt", 3)
    assert _paths(tmp_path) == {"level3": ["n.txt"]}


def test_set_path_level_refuses_default_secrets_and_bad_input(tmp_path):
    """Default level 1 paths cannot be moved, and paths outside the folder or bad levels are errors."""
    # a default secret file and a normal one
    (tmp_path / ".env").write_text("A=1")
    (tmp_path / "n.txt").write_text("x")

    # every refusal is a RulesError and leaves no file behind
    for path, level in [(".env", 4), ("../x", 2), ("missing.txt", 2), ("n.txt", 5), ("n.txt", "high")]:
        with pytest.raises(RulesError):
            set_path_level(tmp_path, path, level)
    assert not (tmp_path / ".ombria.toml").exists()


def test_root_level_rule_does_not_reach_nested_files_of_the_same_name(tmp_path):
    """A rule written for a file in the root must not make the same name in a subfolder level 4."""
    # write the rule the way the CLI does, then load it back
    (tmp_path / "notes.txt").write_text("hi")
    set_path_level(tmp_path, "notes.txt", 4)
    rules = load_rules(tmp_path, user_config=tmp_path / "none.toml")

    # only the root file is affected
    assert rules.classify_path("notes.txt").level == Level.CLEAR
    assert rules.classify_path("a/b/notes.txt").level == Level.MASKED

    # the same holds for a bare glob written by hand in [paths]
    manual = merge_layers([{"paths": {"level4": ["*.log"]}}])
    assert manual.classify_path("x.log").level == Level.CLEAR
    assert manual.classify_path("a/x.log").level == Level.MASKED


def test_explicit_double_star_matches_at_any_depth():
    """``**/name`` is the way to ask for any depth, including the root."""
    # a floating glob matches the root and every depth
    rules = merge_layers([{"paths": {"level4": ["**/notes.txt"], "level2": ["**/raw/*.json"]}}])
    assert rules.classify_path("notes.txt").level == Level.CLEAR
    assert rules.classify_path("a/b/notes.txt").level == Level.CLEAR
    assert rules.classify_path("x/raw/d.json").level == Level.STRUCTURE
    assert rules.classify_path("x/other/d.json").level == Level.MASKED


def test_default_secret_globs_still_match_at_any_depth():
    """Credentials are level 1 in the root and in every subfolder."""
    # the default globs are not anchored
    rules = Rules()
    for path in (".env", "a/b/.env.local", "x/server.pem", "deep/er/id_rsa", "a/.git/config"):
        assert rules.classify_path(path).level == Level.HIDDEN


def test_classify_tree_skips_noisy_names_and_folder_rule_is_exact(tmp_path):
    """Skipped names are left out with their content, and a folder rule is not inherited by its subfolders."""
    # a cache folder, a nested folder and a rule on the parent folder only
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "x.pyc").write_text("x")
    (tmp_path / "docs" / "inner").mkdir(parents=True)
    (tmp_path / "docs" / "a.txt").write_text("x")
    rules = merge_layers([{"paths": {"level4": ["docs/**"]}}])

    # the cache is gone, and only the parent has a rule of its own
    paths = [item["path"] for item in classify_tree(rules, tmp_path, skip=NOISY_NAMES)]
    assert paths == ["docs", "docs/inner", "docs/a.txt"]
    assert folder_rule_level(rules, "docs") == Level.CLEAR
    assert folder_rule_level(rules, "docs/inner") is None


def test_protected_paths_are_anchored_cover_folders_and_add_up():
    rules = merge_layers(
        [
            {"protected": {"paths": ["scripts/**", "Makefile"]}},
            {"protected": {"paths": ["docs/guide.md", "scripts/**"]}},
        ]
    )
    assert rules.protected == ("scripts/**", "Makefile", "docs/guide.md")

    # a folder covers what is below it, letters match in both cases, a bare name is anchored at the working folder
    for path in ("scripts", "scripts/a/b.py", "Scripts/A.PY", "makefile", "docs/guide.md"):
        assert rules.is_protected(path), path
    for path in ("other/scripts/a.py", "scripts2/a.py", "sub/Makefile", "docs/other.md", "src/a.py", "."):
        assert not rules.is_protected(path), path
    assert not Rules().is_protected("scripts/a.py")


def test_protected_paths_keep_their_level():
    rules = merge_layers([{"paths": {"level4": ["scripts/**"]}, "protected": {"paths": ["scripts/**"]}}])
    assert rules.classify_path("scripts/a.py").level == Level.CLEAR and rules.is_protected("scripts/a.py")


def test_protected_paths_must_be_a_list_of_strings():
    with pytest.raises(RulesError):
        merge_layers([{"protected": {"paths": "scripts/**"}}])
    with pytest.raises(RulesError):
        merge_layers([{"protected": {"paths": [1]}}])


def test_set_path_level_keeps_the_protected_table(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    (tmp_path / ".ombria.toml").write_text('[protected]\npaths = ["scripts/**"]\n')
    set_path_level(tmp_path, "a.txt", 4)
    assert load_rules(tmp_path, tmp_path / "none.toml").protected == ("scripts/**",)
