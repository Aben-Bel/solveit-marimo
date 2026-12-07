"""Live progress while the agent works, and Add code asking Claude when the answer has no code."""

import ast
import asyncio

import pytest
from claude_agent_sdk import StreamEvent

import solveit
from conftest import FakeCell, add_prompt


def md_value(source):
    """Evaluate the string argument of a mo.md(...) source, inside any .callout(...)."""
    call = ast.parse(source).body[0].value
    if isinstance(call.func, ast.Attribute) and call.func.attr == "callout":
        call = call.func.value
    return ast.literal_eval(call.args[0])


def text_delta(text, parent=None):
    return StreamEvent(uuid="u", session_id="s", parent_tool_use_id=parent,
                       event={"type": "content_block_delta", "index": 0,
                              "delta": {"type": "text_delta", "text": text}})


def message_start():
    return StreamEvent(uuid="u", session_id="s", event={"type": "message_start"})


def tool_use(id_, name, args):
    from claude_agent_sdk import AssistantMessage, ToolUseBlock
    return AssistantMessage(content=[ToolUseBlock(id=id_, name=name, input=args)], model="m")


def status_cells(page):
    return [c for c in page.cells if solveit.CODE_STATUS in c.code]


# ---------------------------------------------------------------- Progress

def test_step_lines():
    assert solveit._step("WebSearch", {"query": "abcd  matrix"}) == "searching the web: abcd matrix"
    assert solveit._step("WebFetch", {"url": "https://x.org"}) == "reading https://x.org"
    assert solveit._step("read_cell", {"i": 3}) == "read_cell(i=3)"
    assert solveit._step("find_cells", {"pattern": "a`b"}) == "find_cells(pattern=\"a'b\")"
    long = solveit._step("run_python", {"code": "x" * 200})
    assert len(long) == 80 and long.endswith("…")


def test_progress_render(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(solveit.time, "monotonic", lambda: clock[0])
    p = solveit.Progress()
    assert p.render() == "_thinking… 0 s_"
    clock[0] = 112.7
    p.step("read_cell", {"i": 1})
    p.event({"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "a<b"}})
    assert p.render() == "_thinking… 12 s_\n\n- `read_cell(i=1)`\n\n> a&lt;b"
    p.event({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hel"}})
    p.event({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "lo"}})
    assert p.render().endswith("- `read_cell(i=1)`\n\nHello")      # text replaces the thought
    p.event({"type": "message_start"})
    assert "Hello" not in p.render()                                  # a new message starts over
    for i in range(10):
        p.step("read_cell", {"i": i})
    lines = p.render().splitlines()
    assert "- … 3 earlier" in lines and lines[-1] == "- `read_cell(i=9)`"
    assert sum(line.startswith("- `") for line in lines) == solveit.STEPS


async def test_ask_streams_into_progress(agent):
    agent.before = [message_start(), text_delta("Let me "), text_delta("sub", parent="t0"),
                    tool_use("t1", "mcp__page__read_cell", {"i": 2}),
                    message_start(), text_delta("The answer")]
    progress = solveit.Progress()
    calls = []
    assert await solveit.ask("ctx", calls=calls, progress=progress) == "the answer"
    assert agent.calls[0].options.include_partial_messages is True
    assert progress.steps == ["read_cell(i=2)"] and progress.text == "The answer"
    assert calls == [["read_cell", {"i": 2}, ""]]
    assert await solveit.ask("ctx") == "the answer"                  # progress is optional


async def test_run_shows_progress_then_answer(page, agent, monkeypatch):
    monkeypatch.setattr(solveit, "TICK", 0.01)
    p = add_prompt(page, "go")
    seen = []

    async def slow(context, user_fns=(), calls=None, system_prompt=None, progress=None):
        progress.step("WebSearch", {"query": "q"})
        progress.event({"type": "content_block_delta",
                        "delta": {"type": "text_delta", "text": "partial"}})
        for _ in range(50):
            await asyncio.sleep(0.01)
            seen.append(md_value(page.cells[1].code))
        return "final"

    monkeypatch.setattr(solveit, "ask", slow)
    await solveit.run_prompt(p.id)
    assert any("`searching the web: q`" in s and s.endswith("partial") for s in seen)
    assert all(s.startswith(solveit.MARK + "\n_thinking… ") for s in seen)
    final = solveit.note_text(page.cells[1].code)
    assert final == "final" and "thinking" not in md_value(page.cells[1].code)
    assert len(page.cells) == 2


async def test_progress_stops_when_the_cell_is_gone(page, agent, monkeypatch, capsys):
    monkeypatch.setattr(solveit, "TICK", 0.01)
    p = add_prompt(page, "go")

    async def deleting(context, user_fns=(), calls=None, system_prompt=None, progress=None):
        page.cells.remove(page.cells[page.index(p.id)])               # the prompt is deleted
        progress.text = "changed"
        await asyncio.sleep(0.1)
        return "final"

    monkeypatch.setattr(solveit, "ask", deleting)
    with pytest.raises(ValueError, match="not on the page"):
        await solveit.run_prompt(p.id)                                # final write cannot place it
    assert "progress display stopped" in capsys.readouterr().err


# ---------------------------------------------------------------- Add code only copies

async def test_add_code_answer_without_code_says_so(page, agent):
    p = add_prompt(page, "go")
    page.cells.append(FakeCell("tail = 0"))
    agent.answer = "Use the square root of two."
    await solveit.run_prompt(p.id)
    await solveit.add_code(p.id)
    assert len(agent.calls) == 1                                      # Add code never asks Claude
    (status,) = status_cells(page)
    assert page.index(status.id) == 2 and status.code.count("ai:hide") == 1
    assert "no python code block" in md_value(status.code)
    assert page.codes()[-1] == "tail = 0"
    await solveit.add_code(p.id)                                      # the message is replaced
    assert len(status_cells(page)) == 1


async def test_add_code_without_answer_says_so(page, agent):
    p = add_prompt(page, "go")
    await solveit.add_code(p.id)
    assert agent.calls == []
    (status,) = status_cells(page)
    assert page.index(status.id) == 1
    assert "There is no answer yet" in md_value(status.code)


async def test_add_code_with_code_removes_an_old_message(page, agent):
    p = add_prompt(page, "go")
    await solveit.add_code(p.id)                                      # message: no answer yet
    agent.answer = "```python\nx = 1\n```"
    await solveit.run_prompt(p.id)
    await solveit.add_code(p.id)
    assert not status_cells(page)
    assert page.codes()[2:] == ["x = 1"]


async def test_add_code_while_run_is_working(page, agent):
    p = add_prompt(page, "go")
    await solveit.write_answer(p.id, solveit.Progress().render())
    await solveit.add_code(p.id)
    assert agent.calls == []
    (status,) = status_cells(page)
    assert "Run is still working" in md_value(status.code)
    assert page.index(status.id) == 2                                 # below the answer


async def test_add_code_message_is_not_context(page, agent):
    p = add_prompt(page, "go")
    await solveit.add_code(p.id)                                      # leaves a message
    q = add_prompt(page, "next")
    await solveit.run_prompt(q.id)
    assert "There is no answer yet" not in agent.calls[-1].prompt


# ---------------------------------------------------------------- what was sent

async def test_run_saves_the_exact_request(page, agent, tmp_path):
    page.cells.append(FakeCell("a = 1"))
    p = add_prompt(page, "go &`f`")

    def f(x: int) -> int:
        """Double x."""
        return 2 * x

    page.globals["f"] = f
    solveit._prompts[p.id] = ("go &`f`", None, None, str(tmp_path / "dialog.py"))
    await solveit.run_prompt(p.id)
    path = tmp_path / "__marimo__" / "solveit" / f"sent-{p.id}.md"
    text = path.read_text()
    call = agent.calls[0]
    assert text == (f"# System prompt\n\n{call.options.system_prompt}\n\n# Tools\n\n"
                    "WebSearch, WebFetch, " + ", ".join(solveit.PAGE_TOOLS) + ", f\n\n"
                    f"# Message\n\n{call.prompt}\n")
    answer = page.cells[page.index(p.id) + 1].code
    assert f"Exact text sent: __marimo__/solveit/sent-{p.id}.md" in md_value(answer)
    assert "Exact text sent" not in solveit.note_text(answer)          # part of Run details


async def test_save_failure_is_reported_not_fatal(page, agent, tmp_path):
    (tmp_path / "__marimo__").write_text("a file, not a folder")
    p = add_prompt(page, "go")
    solveit._prompts[p.id] = ("go", None, None, str(tmp_path / "dialog.py"))
    await solveit.run_prompt(p.id)
    text = md_value(page.cells[1].code)
    assert solveit.note_text(page.cells[1].code) == "the answer"
    assert "Exact text sent: not saved (" in text


async def test_no_file_without_a_notebook_path(page, agent):
    p = add_prompt(page, "go")
    await solveit.run_prompt(p.id)
    assert "Exact text sent" not in md_value(page.cells[1].code)


# ---------------------------------------------------------------- Hide from Claude

async def test_hide_marks_prompt_and_answer_and_keeps_them_out(page, agent):
    page.cells.append(FakeCell("a = 1"))
    p = add_prompt(page, "side quest")
    await solveit.run_prompt(p.id)
    answer = page.cells[2]
    await solveit.toggle_hide(p.id)
    assert page.cells[1].code.startswith(solveit.HIDE_LINE + "\n")
    assert solveit.cell_kind(page.cells[1].code) == "prompt"
    assert md_value(answer.code).startswith(f"{solveit.MARK}\n{solveit.HIDDEN_NOTE}\n\nthe answer")
    assert "Run details" in md_value(answer.code)                     # details kept
    assert solveit.note_text(answer.code) == "the answer"
    assert {p.id, answer.id} <= set(page.ran)                         # both re-rendered
    q = add_prompt(page, "main line")
    await solveit.run_prompt(q.id)
    sent = agent.calls[-1].prompt
    assert "side quest" not in sent and "the answer" not in sent and "a = 1" in sent


async def test_show_again_restores_both_exactly(page, agent):
    p = add_prompt(page, "side quest")
    await solveit.run_prompt(p.id)
    before = [c.code for c in page.cells]
    await solveit.toggle_hide(p.id)
    await solveit.toggle_hide(p.id)
    assert [c.code for c in page.cells] == before


async def test_rerun_of_hidden_prompt_stays_hidden(page, agent):
    p = add_prompt(page, "side quest")
    await solveit.toggle_hide(p.id)                                   # no answer yet: prompt only
    assert len(page.cells) == 1
    await solveit.run_prompt(p.id)
    assert solveit.HIDDEN_NOTE in page.cells[1].code
    assert solveit.note_text(page.cells[1].code) == "the answer"


async def test_hide_button_and_label(page, agent, monkeypatch):
    from types import SimpleNamespace
    code = {"c": 'prompt("""x""")'}
    graph = SimpleNamespace(cells={"c": SimpleNamespace(code=code["c"])})
    rc = SimpleNamespace(cell_id="c", filename=None, graph=graph)
    monkeypatch.setattr(solveit, "_runtime", lambda: rc)
    out = solveit.prompt("x")
    assert "Hide from Claude" in out.text and solveit._prompts["c"][4] is not None
    graph.cells["c"].code = solveit.HIDE_LINE + "\n" + code["c"]
    assert "Show to Claude" in solveit.prompt("x").text
    monkeypatch.setattr(solveit, "_runtime", lambda: SimpleNamespace(cell_id="c", filename=None))
    assert "Hide from Claude" in solveit.prompt("x").text             # no graph: assume shown


async def test_hide_click_starts_task(page, agent, monkeypatch):
    p = add_prompt(page, "go")
    monkeypatch.setattr(solveit, "_has_document", lambda: True)
    solveit._click(p.id, "hide", 0)
    await asyncio.gather(*solveit._tasks)
    assert page.cells[0].code.startswith(solveit.HIDE_LINE)


async def test_page_tools_do_not_show_hidden_cells(page, agent):
    page.cells.append(FakeCell("# ai:hide\nsecret = 1"))
    page.cells.append(FakeCell("public = 2"))
    assert solveit.read_cell(0) == "cell 0 is hidden from you (ai:hide)"
    assert "public = 2" in solveit.read_cell(1)
    assert solveit.find_cells("=") == "1: public = 2"


async def test_answers_and_notes_show_only_rendered_text(page, agent):
    p = add_prompt(page, "go")
    agent.answer = "Try:\n```python\nx = 1\n```"
    await solveit.run_prompt(p.id)
    assert page.cells[1].hide_code is True                            # answer: rendered only
    await solveit.add_code(p.id)
    assert page.cells[2].hide_code is False                           # code from Add code: visible
    await solveit.add_cell(0, "a note", "note")
    await solveit.add_cell(0, "y = 2", "code")
    assert [c.hide_code for c in page.cells[1:3]] == [False, True]   # code cell, then the note



async def test_prompts_and_answers_are_coloured_notes_are_not(page, agent, monkeypatch):
    from types import SimpleNamespace
    page.cells.append(FakeCell('mo.md(r"""my note""")'))
    p = add_prompt(page, "go")
    await solveit.run_prompt(p.id)
    assert page.cells[0].code == 'mo.md(r"""my note""")'               # notes stay plain
    assert page.cells[2].code.endswith(f'.callout("{solveit.ANSWER_COLOR}")')
    await solveit.toggle_hide(p.id)
    assert page.cells[2].code.endswith(f'.callout("{solveit.HIDDEN_COLOR}")')   # hidden: grey
    await solveit.toggle_hide(p.id)
    assert page.cells[2].code.endswith(f'.callout("{solveit.ANSWER_COLOR}")')
    graph = SimpleNamespace(cells={"c": SimpleNamespace(code='prompt("""x""")')})
    monkeypatch.setattr(solveit, "_runtime",
                        lambda: SimpleNamespace(cell_id="c", filename=None, graph=graph))
    out = solveit.prompt("x").text
    assert out.startswith("<marimo-callout-output") and solveit.PROMPT_COLOR in out


def test_old_answers_without_colour_still_read():
    old = 'mo.md(r"""<!-- ai:answer -->\nold answer""")'
    assert solveit.cell_kind(old) == "answer" and solveit.note_text(old) == "old answer"
    note = 'mo.md(r"""a note""").callout("warn")'                     # a user's coloured note
    assert solveit.cell_kind(note) == "note" and solveit.note_text(note) == "a note"
