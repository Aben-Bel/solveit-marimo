"""Pictures in answers render: SVG is kept whole, ```mermaid blocks become marimo diagrams."""

import json

import solveit
from conftest import add_prompt

SVG = ('<svg viewBox="0 0 100 50" width="100">\n'
       '  <line x1="0" y1="0" x2="50" y2="50"/>\n'
       '\n'
       '  <text x="5" y="40">cost $5 and $y$</text>\n'
       '</svg>')
FLOW = "graph LR\n  A[Ray] --> B[Lens] --> C[Focus]"


def test_svg_is_flattened_and_dollars_escaped():
    out = solveit.visuals(f"See:\n\n{SVG}\n\nDone.")
    assert out == ('See:\n\n<svg viewBox="0 0 100 50" width="100">\n<line x1="0" y1="0" x2="50" y2="50"/>\n'
                   '<text x="5" y="40">cost &#36;5 and &#36;y&#36;</text>\n</svg>\n\nDone.')


def test_indented_svg_starts_at_the_margin():
    out = solveit.visuals("x\n\n    <svg width='9'>\n      <rect/>\n    </svg>\n")
    assert "\n<svg width='9'>\n<rect/>\n</svg>\n" in out


def test_svg_inside_a_code_block_is_left_alone():
    text = f"As code:\n\n```html\n{SVG}\n```\n\nand drawn:\n\n{SVG}"
    out = solveit.visuals(text)
    assert f"```html\n{SVG}\n```" in out
    assert out.count("&#36;") == 3                               # only the drawn copy


def test_text_without_pictures_is_unchanged():
    text = ("Inline $f$ and $$\\begin{pmatrix}A&B\\\\C&D\\end{pmatrix}$$\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n"
            "```python\nx = 1\n```\n\n<span style=\"color:red\">red</span>\n\n```text\nray --> F\n```")
    assert solveit.visuals(text) == text
    assert solveit.visuals("") == ""


def test_mermaid_becomes_a_diagram_and_reads_back():
    out = solveit.visuals(f"Flow:\n\n```mermaid\n{FLOW}\n```\n\nend")
    assert "```mermaid" not in out and "<marimo-mermaid data-diagram=" in out
    assert out.startswith("Flow:\n\n") and out.endswith("\n\nend")
    source = solveit.answer_source(out)
    assert solveit.note_text(source) == f"Flow:\n\n```mermaid\n{FLOW}\n```\n\nend"


def test_two_mermaid_blocks_and_svg_together():
    text = f"```mermaid\ngraph TD\n  X-->Y\n```\n\n{SVG}\n\n```mermaid\n{FLOW}\n```"
    out = solveit.visuals(text)
    assert out.count("<marimo-mermaid") == 2 and "<svg" in out
    back = solveit.note_text(solveit.answer_source(out))
    assert back.count("```mermaid") == 2 and FLOW in back and "graph TD\n  X-->Y" in back


async def test_run_writes_pictures_that_render_and_sends_them_back_as_written(page, agent):
    agent.answer = f"Picture:\n\n{SVG}\n\n```mermaid\n{FLOW}\n```\n\n```python\nx = 1\n```"
    p = add_prompt(page, "draw it")
    await solveit.run_prompt(p.id)
    code = page.cells[1].code
    assert "<marimo-mermaid" in code and "cost &#36;5" in code and "\n\n  <text" not in code
    later = add_prompt(page, "next")
    await solveit.run_prompt(later.id)
    sent = agent.calls[1].prompt
    assert f"```mermaid\n{FLOW}\n```" in sent and "cost &#36;5" in sent
    await solveit.add_code(p.id)                                   # only the python block is copied
    assert page.cells[2].code == "x = 1"


async def test_trace_keeps_what_claude_wrote(page, agent, tmp_path):
    agent.answer = f"```mermaid\n{FLOW}\n```"
    p = add_prompt(page, "draw")
    solveit._prompts[p.id] = ("draw", None, None, str(tmp_path / "dialog.py"))
    await solveit.run_prompt(p.id)
    trace = json.loads((tmp_path / "__marimo__" / "solveit" / f"trace-{p.id}.json").read_text())
    assert trace["answer"] == f"```mermaid\n{FLOW}\n```"


def test_unreadable_mermaid_element_is_left_as_is():
    bad = "<marimo-mermaid data-diagram='not json'></marimo-mermaid>"
    assert solveit._mermaid_back(bad) == bad
