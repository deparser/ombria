"""File and folder names are never masked: the model works with real paths. Level 1 paths stay out of its view."""

from ombria.agent.tools import ToolBox
from ombria.policy.rules import merge_layers
from tests.agent.test_gateway import sent_text
from tests.conftest import tool_call


def test_a_path_keeps_the_name_and_the_same_name_in_prose_is_masked(masker):
    """A name inside a written path stays in clear; the same name in a sentence is still a person."""
    # a file named after a fictional person, and a file in capitals that looks like an organization
    masker.set_paths(["clienti/Mario Rossi.md", "CONTEXT.md"])
    text = "Apri clienti/Mario Rossi.md e CONTEXT.md. Ieri ho chiamato Mario Rossi per il contratto."
    masked = masker.mask(text)

    # the path and the file name are kept, the person in the sentence is not
    assert "clienti/Mario Rossi.md" in masked and "CONTEXT.md" in masked
    assert "chiamato Mario Rossi" not in masked and "<PERSON_1>" in masked


def test_a_folder_name_is_clear_only_where_it_reads_as_a_path(masker):
    """A folder named like a person is clear with its slash, but its bare name in prose stays masked."""
    # a folder with a fictional name
    masker.set_paths(["Luca Bianchi"])
    masked = masker.mask("Nella cartella Luca Bianchi/ ci sono le note. Domani incontro Luca Bianchi a Milano.")

    # with the slash it is a path; without it, a person
    assert "Luca Bianchi/" in masked
    assert "incontro Luca Bianchi" not in masked


def test_without_paths_a_file_name_is_masked_as_before(masker):
    """A name that is not a project path is not left in clear just because it has an extension."""
    # no paths given: the file does not exist in the project
    masked = masker.mask("Scrivi il file Mario Rossi.md con le note.")

    # the name is masked
    assert "Mario Rossi" not in masked


def test_the_model_gets_real_names_except_for_level_1(tmp_path, make_gateway):
    """Listings and tool calls keep the file names; a level 1 file is neither listed nor named."""
    # a visible file named after a fictional person, and a hidden one
    (tmp_path / "Mario Rossi.md").write_text("Telefonata con Mario Rossi sul preventivo.\n")
    (tmp_path / "Anna Verdi.txt").write_text("riservato\n")
    rules = merge_layers([{"paths": {"hidden": ["Anna Verdi.txt"]}}])
    box = ToolBox(tmp_path, rules)
    gateway, client = make_gateway(
        [[tool_call("ls", {})], [tool_call("read", {"path": "Mario Rossi.md"})], "ok"], tools=box
    )
    gateway.send("Leggi le note")

    # the name of the visible file reaches the model, in the listing and in the call that reads it
    sent = sent_text(client, 2) + "\n".join(
        call["function"]["arguments"]
        for message in client.requests[2]["messages"]
        for call in message.get("tool_calls", [])
    )
    assert "Mario Rossi.md" in sent and '"Mario Rossi.md"' in sent

    # the content of the file is still masked, and the hidden file never appears
    assert "Telefonata con Mario Rossi" not in sent and "<PERSON_1>" in sent
    assert "Anna Verdi" not in sent


def test_visible_paths_leave_out_level_1(tmp_path):
    """The toolbox lists every path the model may see, files and folders, without level 1."""
    # a visible folder with a file, and a credentials file hidden by default
    (tmp_path / "note").mkdir()
    (tmp_path / "note" / "idee.md").write_text("x\n")
    (tmp_path / ".env").write_text("KEY=1\n")
    paths = ToolBox(tmp_path, merge_layers([])).visible_paths()

    # the folder and the file are there, the secret file is not
    assert "note" in paths and "note/idee.md" in paths and ".env" not in paths
