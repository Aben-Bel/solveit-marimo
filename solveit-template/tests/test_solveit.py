"""Unit tests for solveit.py (spec section 12.1). The notebook and the agent are faked."""

import ast
import asyncio
import os
import re
from types import SimpleNamespace

import pytest

import solveit
from conftest import FakeCell, add_prompt, html_output, stderr, stdout


def answer_cells(page):
    return [c for c in page.cells if solveit.MARK in c.code]


def md_value(source):
    """Evaluate the string argument of a mo.md(...) source, inside any .callout(...)."""
    call = ast.parse(source).body[0].value
    if isinstance(call.func, ast.Attribute) and call.func.attr == "callout":
        call = call.func.value
    return ast.literal_eval(call.args[0])


# 12.1.1 ---------------------------------------------------------------------

@pytest.fixture
def running_cell(monkeypatch):
    rc = SimpleNamespace(cell_id="prompt-cell", filename="/tmp/dialog.py")
    monkeypatch.setattr(solveit, "_runtime", lambda: rc)
    return rc


async def test_prompt_call_does_not_call_agent(page, agent, running_cell):
    out = solveit.prompt("Help me restate the problem.")
    await asyncio.sleep(0)
    assert agent.calls == []
    assert not solveit._tasks
    text, run, add, filename, hide = solveit._prompts["prompt-cell"]
    assert text == "Help me restate the problem."
    assert "Run" in run.text and "Add code" in add.text
    assert "Run" in out.text and "Add code" in out.text
    assert out.text.index("Run") < out.text.index("Add code")


async def test_rerunning_prompt_records_latest_text(page, agent, running_cell):
    solveit.prompt("first")
    solveit.prompt("second")
    assert solveit._prompts["prompt-cell"][0] == "second"
    assert agent.calls == []


# 12.1.2 / 12.1.3 / 12.1.4 ---------------------------------------------------

async def test_run_calls_agent_once_with_cells_above_in_order(page, agent):
    page.cells += [FakeCell("a = 1"), FakeCell('mo.md("first note")'), FakeCell("b = 2")]
    p = add_prompt(page, "go")
    page.cells += [FakeCell("below = 3"), FakeCell('mo.md("below note")')]
    await solveit.run_prompt(p.id)
    assert len(agent.calls) == 1
    ctx = agent.calls[0].prompt
    assert ctx.index("a = 1") < ctx.index("first note") < ctx.index("b = 2") < ctx.index("## current prompt")
    assert "below" not in ctx
    assert ctx.endswith("## current prompt\ngo")


async def test_run_writes_thinking_then_answer(page, agent, monkeypatch):
    p = add_prompt(page, "go")
    seen = []
    real_ask = solveit.ask

    async def spy(context, user_fns=(), calls=None, system_prompt=None, progress=None):
        seen.append(md_value(page.cells[page.index(p.id) + 1].code))
        return await real_ask(context, user_fns, calls)

    monkeypatch.setattr(solveit, "ask", spy)
    await solveit.run_prompt(p.id)
    assert seen == [solveit.MARK + "\n_thinking… 0 s_"]
    assert solveit.note_text(page.cells[1].code) == "the answer"
    assert page.cells[1].id in page.ran


async def test_click_starts_background_task(page, agent, monkeypatch):
    p = add_prompt(page, "go")
    monkeypatch.setattr(solveit, "_has_document", lambda: True)
    assert solveit._click(p.id, "run", 0) == 1
    assert agent.calls == []          # nothing ran synchronously
    await asyncio.gather(*solveit._tasks)
    assert len(agent.calls) == 1
    assert len(answer_cells(page)) == 1


async def test_click_without_document_relays_through_pair(page, agent, monkeypatch):
    p = add_prompt(page, "go")
    solveit._prompts[p.id] = ("go", None, None, "/tmp/nb/dialog.py")
    calls = []

    async def fake_cli(*args, stdin=""):
        calls.append((args, stdin))
        if args[:2] == ("pair", "list"):
            return ('{"notebooks": [{"id": "nb-other", "path": "/tmp/x.py"},'
                    ' {"id": "nb-1", "path": "/tmp/nb/dialog.py"}], "warnings": []}')
        return "{}"

    monkeypatch.setattr(solveit, "_has_document", lambda: False)
    monkeypatch.setattr(solveit, "_cli", fake_cli)
    solveit._click(p.id, "run", 0)
    await asyncio.gather(*solveit._tasks)
    assert calls[1][0] == ("pair", "execute", "--notebook", "nb-1", "--file", "-")
    assert calls[1][1] == f"import solveit\nsolveit._start({p.id!r}, 'run')\n"
    assert agent.calls == []          # the relayed scratchpad starts the run, not the click


async def test_relay_reports_missing_server(page, agent, monkeypatch, capsys):
    p = add_prompt(page, "go")
    solveit._prompts[p.id] = ("go", None, None, "/tmp/nb/dialog.py")

    async def fake_cli(*args, stdin=""):
        return '{"notebooks": [], "warnings": []}'

    monkeypatch.setattr(solveit, "_cli", fake_cli)
    await solveit._relay(p.id, "run")
    assert "no running marimo server" in capsys.readouterr().err


async def test_hidden_cells_excluded(page, agent):
    page.cells += [FakeCell("secret = 1  # ai:hide"), FakeCell("shown = 2"),
                   FakeCell('mo.md("ai:hide this note")')]
    p = add_prompt(page, "go")
    await solveit.run_prompt(p.id)
    ctx = agent.calls[0].prompt
    assert "secret" not in ctx and "this note" not in ctx and "shown = 2" in ctx


async def test_cell_representations(page, agent):
    page.cells += [
        FakeCell('mo.md(r"""## 1. Understand\n\nThe *unknown* is $x$.""")'),
        FakeCell("x = 6 * 7\nprint('hi')\nx",
                 output=html_output("<pre class='x'>42 &lt; 43</pre>"),
                 console_outputs=[stdout("hi\n"), stderr("warn\n")]),
        FakeCell('prompt("""earlier question""")'),
        FakeCell(solveit.answer_source("earlier **answer**")),
    ]
    p = add_prompt(page, "now")
    await solveit.run_prompt(p.id)
    ctx = agent.calls[0].prompt
    parts = ctx.split("\n\n## ")
    assert ctx.startswith("## note\n## 1. Understand\n\nThe *unknown* is $x$.")
    assert "## code\nx = 6 * 7\nprint('hi')\nx\n## output\n42 < 43\nhi\n" in ctx
    assert "<pre" not in ctx and "warn" not in ctx
    assert "\n\n## prompt\nearlier question\n\n" in ctx
    assert "\n\n## answer\nearlier **answer**\n\n" in ctx
    assert solveit.MARK not in ctx
    assert parts[-1] == "current prompt\nnow"


def test_cell_kinds():
    assert solveit.cell_kind('mo.md("hi")') == "note"
    assert solveit.cell_kind('mo.md(f"hi {x}")') == "note"
    assert solveit.cell_kind(solveit.answer_source("hi")) == "answer"
    assert solveit.cell_kind('prompt("""q""")') == "prompt"
    assert solveit.cell_kind('prompt("""q"""') == "prompt"     # unparsable but calls prompt(
    assert solveit.cell_kind("my_prompt('x')") == "code"
    assert solveit.cell_kind("x = 1\nmo.md('a')") == "code"
    assert solveit.note_text('mo.md(f"hi {x}")') == 'f"hi {x}"'


def test_plain_text_output_kept():
    cell = FakeCell("x", output=html_output("a <b> c", mimetype="text/plain"))
    assert solveit.describe(cell) == "## code\nx\n## output\na <b> c"


# 12.1.5 ---------------------------------------------------------------------

async def test_variable_injection(page, agent):
    page.globals.update(n=42, s="it's", big="x" * 5000)
    p = add_prompt(page, "n=$`n`, s=$`s`, missing=$`nope`, big=$`big`")
    await solveit.run_prompt(p.id)
    current = agent.calls[0].prompt.split("## current prompt\n")[1]
    assert current.startswith("n=42, s=\"it's\", missing=<nope: not defined>, big=")
    big = current.split("big=")[1]
    assert big == repr("x" * 5000)[:2000] and len(big) == 2000


def test_inject_undefined():
    assert solveit.inject("v=$`v`", {}) == "v=<v: not defined>"


# 12.1.6 ---------------------------------------------------------------------

def area(w: float, h: float) -> float:
    """Area of a w by h rectangle."""
    return w * h


def shout(s: str, n: int, loud: bool) -> str:
    """Repeat s n times."""
    return (s.upper() if loud else s) * n


def boom(x: int):
    """Always fails."""
    raise ValueError("bad x " + "y" * 3000)


def huge(n: int):
    """Huge output."""
    return "z" * n


def no_doc(x: int):
    return x


def no_hint(x):
    """Doc."""
    return x


def bad_hint(x: list):
    """Doc."""
    return x


def star(*xs: int):
    """Doc."""
    return xs


def test_tool_names():
    assert solveit.tool_names("use &`f` and &`[g, h]` and &`f`") == ["f", "g", "h"]
    assert solveit.tool_names("nothing") == []


async def test_user_tool_schema_description_and_results():
    env = {"area": area, "shout": shout, "boom": boom, "huge": huge}
    tools = {t.name: t for t in solveit.user_tools("&`[area, shout]` &`boom` &`huge`", env)}
    assert set(tools) == {"area", "shout", "boom", "huge"}
    assert tools["area"].description == "Area of a w by h rectangle."
    assert tools["area"].input_schema == {
        "type": "object", "required": ["w", "h"],
        "properties": {"w": {"type": "number"}, "h": {"type": "number"}}}
    assert tools["shout"].input_schema["properties"] == {
        "s": {"type": "string"}, "n": {"type": "integer"}, "loud": {"type": "boolean"}}
    text = lambda r: r["content"][0]["text"]  # noqa: E731
    assert text(await tools["area"].handler({"w": 2.0, "h": 3.5})) == "7.0"
    assert text(await tools["shout"].handler({"s": "ab", "n": 2, "loud": True})) == "ABAB"
    err = text(await tools["boom"].handler({"x": 1}))
    assert err.startswith("ValueError: bad x") and len(err) == 2000
    assert len(text(await tools["huge"].handler({"n": 5000}))) == 2000


@pytest.mark.parametrize("prompt_text, env, message", [
    ("&`ghost`", {}, "`ghost` is not defined"),
    ("&`v`", {"v": 3}, "`v` is not a function"),
    ("&`cls`", {"cls": dict}, "`cls` is not a function"),
    ("&`[area, ghost]`", {"area": area}, "`ghost` is not defined"),
])
async def test_user_tool_errors_skip_agent(page, agent, prompt_text, env, message):
    page.globals.update(env)
    p = add_prompt(page, prompt_text)
    await solveit.run_prompt(p.id)
    assert agent.calls == []
    text = solveit.note_text(answer_cells(page)[0].code)
    assert text.startswith("**Error:** ") and message in text
    assert "Sent: nothing (the agent was not called)" in answer_cells(page)[0].code


async def test_user_tools_passed_to_agent(page, agent):
    page.globals["area"] = area
    p = add_prompt(page, "compute &`area`")
    await solveit.run_prompt(p.id)
    opts = agent.calls[0].options
    assert set(opts.mcp_servers) == {"page", "user"}
    assert "mcp__user__area" in opts.allowed_tools


# 12.1.7 / 12.1.8 ------------------------------------------------------------

async def test_answer_placed_below_prompt_and_replaced(page, agent):
    page.cells += [FakeCell("a = 1")]
    p = add_prompt(page, "go")
    page.cells += [FakeCell("after = 1")]
    await solveit.run_prompt(p.id)
    agent.answer = "second answer"
    await solveit.run_prompt(p.id)
    assert len(answer_cells(page)) == 1
    i = page.index(p.id)
    assert solveit.note_text(page.cells[i + 1].code) == "second answer"
    assert page.cells[i + 2].code == "after = 1"
    assert page.codes()[0] == "a = 1"


async def test_answer_form(page, agent):
    p = add_prompt(page, "go")
    await solveit.run_prompt(p.id)
    assert page.cells[1].code.startswith('mo.md(r"""<!-- ai:answer -->\nthe answer\n\n<details>')
    assert page.cells[1].code.endswith('</details>""").callout("info")')


@pytest.mark.parametrize("text", [
    'say """hi"""', "ends with backslash \\", "ends with quote\"", 'mixed \\""" and \\',
    "tab\tand \\n literal", "",
])
def test_answer_source_is_valid_python(text):
    src = solveit.answer_source(text)
    assert md_value(src) == solveit.MARK + "\n" + text
    if '"""' in text or text.endswith("\\"):
        assert src == f'mo.md({(solveit.MARK + chr(10) + text)!r}).callout("info")'


async def test_error_written_when_agent_fails(page, monkeypatch):
    p = add_prompt(page, "go")

    async def broken(context, user_fns=(), calls=None, system_prompt=None, progress=None):
        raise RuntimeError("no login")

    monkeypatch.setattr(solveit, "ask", broken)
    await solveit.run_prompt(p.id)
    assert solveit.note_text(page.cells[1].code) == "**Error:** no login"


# 12.1.9 ---------------------------------------------------------------------

ANSWER_WITH_CODE = """Try this:
```python
x = 1
```
Then:
```
y = x + 1
print(y)
```
Not this:
```bash
ls
```
```js
let z
```
"""


async def test_add_code(page, agent):
    p = add_prompt(page, "go")
    page.cells.append(FakeCell("tail = 0"))
    agent.answer = ANSWER_WITH_CODE
    await solveit.run_prompt(p.id)
    ran = list(page.ran)
    await solveit.add_code(p.id)
    assert page.codes()[2:] == ["x = 1", "y = x + 1\nprint(y)", "tail = 0"]
    assert page.ran == ran          # new cells are not run


async def test_add_code_with_code_does_not_call_the_agent(page, agent):
    p = add_prompt(page, "go")
    agent.answer = ANSWER_WITH_CODE
    await solveit.run_prompt(p.id)
    await solveit.add_code(p.id)
    assert len(agent.calls) == 1                                     # only the Run


def test_code_blocks():
    assert solveit.code_blocks(ANSWER_WITH_CODE) == ["x = 1", "y = x + 1\nprint(y)"]
    assert solveit.code_blocks("```Python\na\n```") == ["a"]


# 12.1.10 --------------------------------------------------------------------

def test_truncation_limit_and_code_cells():
    assert solveit.LIMIT == 2000
    cell = FakeCell("x = 1", output=html_output("<p>" + "9" * 5000 + "</p>"))
    assert len(solveit.describe(cell)) == 2000
    assert solveit._cut("a" * 2001) == "a" * 2000


async def test_page_tool_results_truncated(page):
    page.cells += [FakeCell("s = 1\n" + "#" * 5000), FakeCell("t = 2\n" + "#" * 5000)]
    page.globals["s"] = 1
    for name, args in [("read_cell", {"i": 0}), ("find_cells", {"pattern": "#"}),
                       ("run_python", {"code": "print('p' * 5000)"}),
                       ("run_python", {"code": "'q' * 5000"})]:
        out = (await solveit.page_tool(name).handler(args))["content"][0]["text"]
        assert len(out) == 2000, name


# 12.1.11 / 12.1.16 ----------------------------------------------------------

async def test_agent_options(page, agent, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    p = add_prompt(page, "go")
    await solveit.run_prompt(p.id)
    call = agent.calls[0]
    opts = call.options
    assert opts.tools == ["WebSearch", "WebFetch"]
    assert opts.system_prompt == solveit.SYSTEM_PROMPT
    assert set(opts.mcp_servers) == {"page"}
    page_tools = {f"mcp__page__{n}" for n in ["read_cell", "find_cells", "add_cell", "replace_in_cell",
                                               "sub_cells", "delete_cell", "check_render", "run_python"]}
    assert set(opts.allowed_tools) == {"WebSearch", "WebFetch"} | page_tools
    assert not opts.resume and not opts.continue_conversation
    assert not call.api_key_in_environ and not call.api_key_in_options
    assert "ANTHROPIC_API_KEY" not in os.environ


async def test_page_server_lists_all_eight_tools():
    server = solveit.agent_options([]).mcp_servers["page"]["instance"]
    result = await server.get_request_handler("tools/list").handler(None, None)
    names = {t.name for t in result.tools}
    assert names == {"read_cell", "find_cells", "add_cell", "replace_in_cell", "sub_cells",
                     "delete_cell", "check_render", "run_python"}


async def test_each_run_is_one_new_query(page, agent):
    p = add_prompt(page, "go")
    await solveit.run_prompt(p.id)
    await solveit.run_prompt(p.id)
    assert len(agent.calls) == 2
    assert all(not c.options.resume for c in agent.calls)


async def test_fake_agent_env(page, agent, monkeypatch):
    monkeypatch.setenv("SOLVEIT_FAKE_AGENT", "1")
    assert await solveit.ask("ctx") == solveit.FAKE_ANSWER
    assert agent.calls == []


async def test_error_result_message_raises(monkeypatch):
    from claude_agent_sdk import ResultMessage

    async def failing(*, prompt, options):
        yield ResultMessage(subtype="error", duration_ms=1, duration_api_ms=1, is_error=True,
                            num_turns=1, session_id="s", result="Not logged in")

    monkeypatch.setattr(solveit, "query", failing)
    monkeypatch.delenv("SOLVEIT_FAKE_AGENT", raising=False)
    with pytest.raises(RuntimeError, match="Not logged in"):
        await solveit.ask("ctx")


# page tools: 12.1.12 - 12.1.15 ----------------------------------------------

async def test_read_and_find(page):
    page.cells += [FakeCell('mo.md("# Title\\nline two")'),
                   FakeCell("y = 2\nz = y * 3", output=html_output("<b>6</b>"),
                            console_outputs=[stdout("printed\n")])]
    assert solveit.read_cell(0) == 'mo.md("# Title\\nline two")'
    assert solveit.read_cell(1) == "y = 2\nz = y * 3\n## output\n6\nprinted\n"
    assert solveit.find_cells(r"y \*") == "1: z = y * 3"
    assert solveit.find_cells(r"Title|y = ") == '0: mo.md("# Title\\nline two")\n1: y = 2'


async def test_add_cell(page):
    page.cells += [FakeCell("a = 1"), FakeCell("b = 2")]
    assert await solveit.add_cell(0, "c = 3", "code") == "1"
    assert await solveit.add_cell(2, "Some *note* with $x$", "note") == "3"
    assert page.codes() == ["a = 1", "c = 3", "b = 2", 'mo.md(r"""Some *note* with $x$""")']
    assert page.ran == []
    assert (await solveit.add_cell(0, "x", "table")).startswith("failed")


async def test_replace_in_cell(page):
    page.cells += [FakeCell("a = 1\nb = a + a")]
    assert (await solveit.replace_in_cell(0, "c", "d")).startswith("failed: `old` occurs 0 times")
    assert (await solveit.replace_in_cell(0, "a", "x")).startswith("failed: `old` occurs 3 times")
    assert page.cells[0].code == "a = 1\nb = a + a" and page.ran == []
    assert await solveit.replace_in_cell(0, "a = 1", "a = 5") == "ok"
    assert page.cells[0].code == "a = 5\nb = a + a"
    assert page.ran == [page.cells[0].id]


async def test_sub_cells(page):
    page.cells += [FakeCell("v = 1 + 1"), FakeCell("w = 1"), FakeCell("u = 11")]
    assert await solveit.sub_cells(r"\b1\b", "2", [0, 1]) == "{0: 2, 1: 1}"
    assert page.codes() == ["v = 2 + 2", "w = 2", "u = 11"]
    assert page.ran == [page.cells[0].id, page.cells[1].id]
    assert await solveit.sub_cells(r"11", "12", []) == "{2: 1}"
    assert page.codes() == ["v = 2 + 2", "w = 2", "u = 12"]
    assert await solveit.sub_cells(r"nomatch", "x", [0]) == "{0: 0}"


async def test_delete_cell(page):
    page.cells += [FakeCell("a = 1"), FakeCell("b = 2")]
    assert await solveit.delete_cell(0) == "ok"
    assert page.codes() == ["b = 2"]


def test_render_report():
    assert solveit.render_report(r"$\epsilon>0$") == (1, [])
    assert solveit.render_report("Text\n\n$$S_d=1\\tag{8}$$\n\nMore") == (1, [])
    assert solveit.render_report(r"inline \(x\) too") == (1, [])
    count, left = solveit.render_report(r"\epsilon>0")
    assert count == 0 and left and "\\epsilon" in left[0]
    count, left = solveit.render_report("a $ b \\alpha c \\beta d \\gamma e \\delta")
    assert len(left) <= 3 and left
    assert solveit.render_report("code `a$b` is fine") == (0, [])


async def test_check_render(page):
    page.cells += [FakeCell('mo.md(r"""$\\epsilon>0$""")'),
                   FakeCell('mo.md(r"""\\epsilon>0""")'),
                   FakeCell("x = 1"),
                   FakeCell(solveit.answer_source("Hence\n\n$$S_d=1\\tag{8}$$\n"))]
    out = solveit.check_render([0, 1, 2, 3]).splitlines()
    assert out[0] == "0: 1 math rendered; not rendered: none"
    assert out[1].startswith("1: 0 math rendered; not rendered: [") and "\\epsilon" in out[1]
    assert out[2] == "2: not a note"
    assert out[3] == "3: 1 math rendered; not rendered: none"


async def test_run_python(page):
    page.globals.update(k=10, items=[1, 2])
    out = solveit.run_python("k = k + 5\nprint('k is', k)\nnew = 1\nk * 2")
    assert out == "k is 15\n30"
    assert page.globals == {"k": 10, "items": [1, 2]}
    assert solveit.run_python("print('only')") == "only\n"
    assert solveit.run_python("1/0").startswith("ZeroDivisionError")
    assert solveit.run_python("None") == ""


async def test_page_tool_errors_are_text(page):
    out = (await solveit.page_tool("read_cell").handler({"i": 99}))["content"][0]["text"]
    assert out.startswith("failed: IndexError")


def test_module_docstring_and_function_docstrings():
    tree = ast.parse(open(solveit.__file__).read())
    assert len(ast.get_docstring(tree).splitlines()) <= 15
    for node in ast.walk(tree):                      # includes nested functions
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            doc = ast.get_docstring(node)
            assert doc and len(doc.splitlines()) == 1, node.name


# ---------------------------------------------------------------- change 1: system prompt

SYSTEM_RULES = [
    "Answer the latest prompt directly. Do not list or summarise the cells above unless asked.",
    "Context is only the cells above the prompt. Cells below exist but are not sent, so never "
    "call something missing because it is not above.",
    "Both $...$ and \\(...\\) render in marimo. Never call either one wrong.",
    "Keep Pólya's method in mind as a way of thinking (understand the problem, make a plan, "
    "carry it out, look back), not as steps to announce or headings to look for. "
    "Never ask which phase the user is in.",
    "The user learns by doing it themselves, in small steps. Give the smallest useful next step "
    "(one idea, one question, or a few lines of code), then stop so the user can take it. If the "
    "prompt asks several things, say so and answer the first; if it asks for a whole solution, "
    "program or notebook, say in one sentence that it would take the work away from the user and "
    "give the first step instead, unless the user has said they want the whole thing and why.",
    "Be candid. If the request is too broad, the plan has a flaw, or the user's reasoning or note "
    "is wrong, say so first, with the reason. Never open by agreeing or praising. When the user "
    "pushes back, check the argument: concede only the part that is correct and name it; if the "
    "user is wrong, say why.",
    "Never propose page edits unless asked. Ask at most one clarifying question.",
    "Show, do not only tell: when a picture explains better than words (a setup, rays or forces, "
    "the shape of a function, the steps of an argument, a comparison of cases), draw it. These "
    "render in your answer: LaTeX math in $...$, \\(...\\) and $$...$$; inline SVG with a viewBox, "
    "a width of at most 600 and <text> labels; ```mermaid blocks for flows and structures; "
    "markdown and HTML tables; HTML colour and boxes. LaTeX outside math (\\section, TikZ, "
    "tabular) does not render, so draw it as SVG or a table instead. Keep each picture small, "
    "label what matters, and say in words what it shows.",
    "Write plain, connected prose: no filler, no repetition, no long sentences and no clipped "
    "fragments. Concise is not brief: never drop a step, definition or check to save space.",
]


def test_system_prompt_is_exactly_the_rules():
    assert solveit.SYSTEM_PROMPT == "\n".join(SYSTEM_RULES)


def test_system_prompt_drops_old_rules():
    old = ["Find the nearest heading", "act for that phase", "write inline math as `$...$`",
           "Change cells only when", "call `check_render`", "## 1.", "heading is above the prompt",
           "Never give a full solution unless asked", "short sentences", "Be concise"]
    for phrase in old:
        assert phrase not in solveit.SYSTEM_PROMPT


async def test_agent_receives_new_system_prompt(page, agent):
    p = add_prompt(page, "go")
    await solveit.run_prompt(p.id)
    assert agent.calls[0].options.system_prompt == "\n".join(SYSTEM_RULES)


# ---------------------------------------------------------------- change 2: Run details

def tool_use(id_, name, args):
    from claude_agent_sdk import AssistantMessage, ToolUseBlock
    return AssistantMessage(content=[ToolUseBlock(id=id_, name=name, input=args)], model="m")


def tool_result(id_, content, is_error=False):
    from claude_agent_sdk import ToolResultBlock, UserMessage
    return UserMessage(content=[ToolResultBlock(tool_use_id=id_, content=content, is_error=is_error)])


def details_of(code):
    m = re.search(r"<details><summary>Run details[^\n]*</details>", md_value(code))
    assert m, code
    return m.group(0)


async def test_run_details_block(page, agent):
    page.cells += [FakeCell("a = 1"), FakeCell("hidden = 2  # ai:hide"), FakeCell('mo.md("note")')]
    p = add_prompt(page, "go")
    page.cells.append(FakeCell("below = 3"))
    long_result = "R" * 500
    agent.before = [
        tool_use("t1", "mcp__page__read_cell", {"i": 0}),
        tool_result("t1", [{"type": "text", "text": long_result}]),
        tool_use("t2", "WebSearch", {"query": "domino tilings"}),
        tool_result("t2", "search results", is_error=True),
    ]
    await solveit.run_prompt(p.id)
    code = answer_cells(page)[0].code
    text = md_value(code)
    details = details_of(code)
    assert text == f"{solveit.MARK}\nthe answer\n\n{details}"      # block comes after the answer
    assert "<details open" not in details                          # collapsed
    context = agent.calls[0].prompt
    assert f"Sent: 2 cells, {len(context)} characters" in details   # ai:hide and below not counted
    a = page.cells[0].id
    assert (f'<li><details><summary><code>read_cell({{&quot;i&quot;: 0}})</code> → '
            f'<a href="#cell-{a}">cell 0: a = 1</a></summary><pre>{"R" * 500}</pre></details></li>'
            ) in details                                              # full result, folded, linked
    assert ("<li><details><summary><code>WebSearch({&quot;query&quot;: &quot;domino tilings&quot;})"
            "</code></summary><pre>error: search results</pre></details></li>") in details
    assert details.index("read_cell") < details.index("WebSearch")      # in the order they ran
    assert re.search(r"<summary>Run details · 1 turns · 2 tool calls · \d+\.\d s · m</summary>",
                     details), details
    assert "\n" not in details


async def test_run_details_without_tool_calls(page, agent):
    p = add_prompt(page, "go")
    await solveit.run_prompt(p.id)
    details = details_of(answer_cells(page)[0].code)
    assert "Tool calls: none" in details and "Sent: 0 cells" in details


async def test_run_details_never_sent_as_context(page, agent):
    agent.before = [tool_use("t1", "mcp__page__find_cells", {"pattern": "secret"}),
                    tool_result("t1", "0: secret line")]
    first = add_prompt(page, "first")
    await solveit.run_prompt(first.id)
    assert "Run details" in answer_cells(page)[0].code
    second = add_prompt(page, "second")
    await solveit.run_prompt(second.id)
    context = agent.calls[1].prompt
    assert "## answer\nthe answer\n\n## prompt" not in context      # earlier prompt comes first
    assert "## prompt\nfirst\n\n## answer\nthe answer\n\n## current prompt\nsecond" == context
    assert "Run details" not in context and "details" not in context and "secret" not in context
    i = page.index(first.id) + 1                                     # page tools hide it too
    assert "Run details" not in solveit.read_cell(i)
    assert solveit.read_cell(i) == 'mo.md(r"""<!-- ai:answer -->\nthe answer""").callout("info")'
    assert solveit.find_cells("secret|Duration") == ""
    assert solveit.check_render([i]) == f"{i}: 0 math rendered; not rendered: none"


async def test_run_details_escape_hostile_results(page, agent):
    hostile = 'a\n\n```python\ny = 2\n```\n</details> $x$ """ \\'
    agent.before = [tool_use("t1", "mcp__page__run_python", {"code": 'print("""hi""")'}),
                    tool_result("t1", hostile)]
    agent.answer = "Use this:\n```python\nx = 1\n```"
    p = add_prompt(page, "go")
    await solveit.run_prompt(p.id)
    code = answer_cells(page)[0].code
    details = details_of(code)
    assert "\n" not in details                                       # one HTML line, one block
    assert details.count("</details>") == 2                           # the block and one tool call
    assert "&lt;/details&gt;" in details                             # the result's tag is escaped
    assert solveit.note_text(code) == agent.answer
    html_out = solveit.mo.md(md_value(code)).text
    assert html_out.count("<marimo-tex") == 0                        # $x$ in a result is not math
    await solveit.add_code(p.id)                                     # fences in results are ignored
    assert page.codes()[2:] == ["x = 1"]


def test_strip_details_only_removes_the_block():
    block = solveit.run_details((1, 10), [["t", {}, "r"]], 0.5)
    assert solveit.strip_details(f"answer\n\n{block}") == "answer"
    assert solveit.strip_details("no block here") == "no block here"


# ---------------------------------------------------------------- change 3: answer endings
# Guard for the reported stray "_--" at the end of answers. The cause was not reproduced
# (see the commit message); this pins that the written answer is exactly the agent's text
# plus the Run details block, with nothing after it, for endings that take every
# code path in md_source (raw string, repr fallback) and the thinking placeholder.

ENDINGS = ["Plain.", "Trailing newline\n", "Ends with backslash \\", 'Has """ inside',
           "Ends with _emphasis_", "Ends with dashes --", "Ends with a quote \"",
           "Code:\n```python\nx = 1\n```", "Math:\n\n$$a=b$$", "Ellipsis…", "_thinking…_"]


@pytest.mark.parametrize("answer", ENDINGS)
async def test_answer_has_nothing_after_details(page, agent, answer):
    agent.answer = answer
    p = add_prompt(page, "go")
    await solveit.run_prompt(p.id)
    await solveit.run_prompt(p.id)                                   # replacing must not leave residue
    code = answer_cells(page)[0].code
    text = md_value(code)
    assert text.endswith("</ul></details>")
    assert solveit.note_text(code) == answer.rstrip()
    assert "_--" not in text and solveit.THINKING not in text.replace(answer, "")
