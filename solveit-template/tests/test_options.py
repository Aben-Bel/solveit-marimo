"""prompt()/annotate() keyword arguments are Claude Agent SDK options for that prompt's Runs."""

import json
from types import SimpleNamespace

import pytest

import solveit
from conftest import FakeCell, add_prompt


@pytest.fixture(autouse=True)
def no_options(monkeypatch):
    monkeypatch.setattr(solveit, "_options", {})


def with_options(page, text, code=None, kind="prompt", **options):
    """A prompt cell registered as prompt(text, **options) would register it."""
    p = add_prompt(page, text, kind=kind)
    if code is not None:
        p.code = code
    solveit._options[p.id] = options
    return p


def answer_of(page, p):
    return page.cells[page.index(p.id) + 1].code


async def test_options_reach_the_agent(page, agent):
    p = with_options(page, "go", thinking={"type": "disabled"}, effort="low", model="claude-fable-5-2")
    await solveit.run_prompt(p.id)
    o = agent.calls[0].options
    assert (o.thinking, o.effort, o.model) == ({"type": "disabled"}, "low", "claude-fable-5-2")
    assert o.system_prompt == solveit.SYSTEM_PROMPT and o.include_partial_messages is True
    assert o.tools == list(solveit.BUILTIN_TOOLS) and "page" in o.mcp_servers


async def test_no_options_change_nothing(page, agent):
    p = add_prompt(page, "go")
    await solveit.run_prompt(p.id)
    o = agent.calls[0].options
    assert (o.thinking, o.effort, o.model, o.max_turns) == (None, None, None, None)
    assert "Options:" not in answer_of(page, p)


async def test_options_belong_to_their_prompt(page, agent):
    a = with_options(page, "first", effort="high")
    b = add_prompt(page, "second")
    await solveit.run_prompt(a.id)
    await solveit.run_prompt(b.id)
    assert [c.options.effort for c in agent.calls] == ["high", None]


async def test_annotate_takes_options_too(page, agent):
    p = with_options(page, "", kind="annotate", model="claude-fable-5-2")
    await solveit.run_prompt(p.id)
    o = agent.calls[0].options
    assert o.model == "claude-fable-5-2" and o.system_prompt == solveit.ANNOTATE_PROMPT


@pytest.mark.parametrize("options, message", [
    ({"system_prompt": "be nice"}, "`system_prompt` is set by solveit and cannot be given to prompt()"),
    ({"tools": []}, "`tools` is set by solveit"),
    ({"include_partial_messages": False}, "`include_partial_messages` is set by solveit"),
    ({"thinkng": {"type": "disabled"}}, "`thinkng` is not a Claude Agent SDK option; did you mean `thinking`?"),
    ({"colour": "red"}, "`colour` is not a Claude Agent SDK option"),
    ({"effort": "extreme"}, "`effort='extreme'` is not valid; expected"),
    ({"thinking": {"type": "off"}}, "`thinking={'type': 'off'}` is not valid"),
    ({"max_turns": "three"}, "`max_turns='three'` is not valid"),
])
async def test_bad_options_are_explained_and_claude_is_not_called(page, agent, options, message):
    p = with_options(page, "go", **options)
    await solveit.run_prompt(p.id)
    assert agent.calls == []
    text = solveit.note_text(answer_of(page, p))
    assert text.startswith("**Error:** ") and message in text
    assert "Sent: nothing (the agent was not called)" in answer_of(page, p)


def test_check_options_passes_types_it_cannot_check():
    store = object()
    assert solveit.check_options({"session_store": store}) == {"session_store": store}
    assert solveit.check_options({}) == {}


async def test_options_are_shown_saved_and_traced(page, agent, tmp_path):
    p = with_options(page, "go", effort="low", extra_args={"price": "$5"})
    solveit._prompts[p.id] = ("go", None, None, str(tmp_path / "dialog.py"))
    await solveit.run_prompt(p.id)
    code = answer_of(page, p)
    assert "<li>Options: effort=&#x27;low&#x27;, extra_args={&#x27;price&#x27;: &#x27;&#36;5&#x27;}</li>" in code
    sent = (tmp_path / "__marimo__" / "solveit" / f"sent-{p.id}.md").read_text()
    assert "# Options\n\neffort='low', extra_args={'price': '$5'}\n\n# Message" in sent
    trace = json.loads((tmp_path / "__marimo__" / "solveit" / f"trace-{p.id}.json").read_text())
    assert trace["options"] == {"effort": "low", "extra_args": {"price": "$5"}}


async def test_no_options_section_without_options(page, agent, tmp_path):
    p = add_prompt(page, "go")
    solveit._prompts[p.id] = ("go", None, None, str(tmp_path / "dialog.py"))
    await solveit.run_prompt(p.id)
    sent = (tmp_path / "__marimo__" / "solveit" / f"sent-{p.id}.md").read_text()
    assert "# Options" not in sent


@pytest.mark.parametrize("code, text", [
    ('prompt("""hi""", model="claude-fable-5-2")', "hi"),
    ('prompt(model="claude-fable-5-2")', ""),
    ('prompt(text="hi", effort="low")', "hi"),
    ('prompt(effort="low", text="hi")', "hi"),
    ('annotate(thinking={"type": "disabled"})', ""),
    ('prompt("""hi""")', "hi"),
])
def test_prompt_text_ignores_options(code, text):
    assert solveit.prompt_text(code) == text
    assert solveit.cell_kind(code) == "prompt"


async def test_context_shows_prompt_text_not_options(page, agent):
    above = FakeCell('prompt("""earlier""", model="claude-fable-5-2")')
    page.cells.append(above)
    empty = FakeCell('annotate(effort="low")')
    page.cells.append(empty)
    p = add_prompt(page, "now")
    await solveit.run_prompt(p.id)
    sent = agent.calls[0].prompt
    assert "## prompt\nearlier" in sent and "claude-fable-5-2" not in sent
    assert f"## annotate\n{solveit.ANNOTATE_DEFAULT}" in sent and "effort" not in sent


def test_prompt_records_its_options(monkeypatch):
    rc = SimpleNamespace(cell_id="c", filename="/tmp/nb/dialog.py")
    monkeypatch.setattr(solveit, "_runtime", lambda: rc)
    solveit.prompt("x", effort="low")
    assert solveit._options["c"] == {"effort": "low"}
    assert len(solveit._prompts["c"]) == 5                       # the prompt record is unchanged
    solveit.prompt("x")                                           # options removed: forgotten
    assert solveit._options["c"] == {}
    solveit.annotate(model="m")
    assert solveit._options["c"] == {"model": "m"}


async def test_none_means_claude_codes_default(page, agent):
    p = with_options(page, "go", model=None, effort=None, thinking=None)
    await solveit.run_prompt(p.id)
    o = agent.calls[0].options
    assert (o.model, o.effort, o.thinking) == (None, None, None)
    assert "Options:" not in answer_of(page, p)
    assert solveit.check_options({"model": None, "effort": "low"}) == {"effort": "low"}


@pytest.mark.parametrize("options, message", [
    ({"system_prompt": None}, "`system_prompt` is set by solveit"),
    ({"thinkng": None}, "did you mean `thinking`?"),
])
def test_none_does_not_hide_a_mistake(options, message):
    with pytest.raises(ValueError, match=message):
        solveit.check_options(options)
