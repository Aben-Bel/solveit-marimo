"""Unit tests for annotate(), excerpt cells and load_paper() (spec 12.1, points 21-32)."""

import ast
import asyncio
import gzip
import re
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

import solveit
from conftest import FakeCell, add_prompt

DATA = Path(__file__).resolve().parent / "data"
URL = "https://arxiv.org/html/2606.00001v1"
SMALL = (DATA / "small_paper.html").read_text()


def md_value(source):
    """Evaluate the string argument of a mo.md(...) source, inside any .callout(...)."""
    call = ast.parse(source).body[0].value
    if isinstance(call.func, ast.Attribute) and call.func.attr == "callout":
        call = call.func.value
    return ast.literal_eval(call.args[0])


def excerpt(text, url=URL):
    return FakeCell(solveit.excerpt_source(url, text))


@pytest.fixture
def running_cell(monkeypatch):
    rc = SimpleNamespace(cell_id="the-cell", filename="/tmp/dialog.py")
    monkeypatch.setattr(solveit, "_runtime", lambda: rc)
    monkeypatch.setattr(solveit, "_prompts", {})
    monkeypatch.setattr(solveit, "_kinds", {})
    return rc


# 21. annotate() and prompt() ------------------------------------------------------------------

def test_annotate_and_prompt_register_their_kind(running_cell):
    solveit.annotate("why?")
    assert solveit._kinds["the-cell"] == "annotate"
    text, run, add, filename, hide = solveit._prompts["the-cell"]
    assert (text, run.value, add.value, filename) == ("why?", 0, 0, "/tmp/dialog.py")
    solveit.prompt("hi")
    assert solveit._kinds["the-cell"] == "prompt"


def test_annotate_cell_is_a_prompt_cell():
    for code in ['annotate()', 'annotate("""x""")', 'annotate("""broken""" +']:
        assert solveit.cell_kind(code) == "prompt", code
        assert solveit._is_annotate(code)
    assert not solveit._is_annotate('prompt("""annotate this""")')


# 22. annotate() sends the annotation instructions; prompt() keeps the old ones -----------------

async def test_annotate_uses_annotate_prompt(page, agent):
    page.cells.append(excerpt("We establish that ..."))
    a = add_prompt(page, "", kind="annotate")
    p = add_prompt(page, "go")
    await solveit.run_prompt(a.id)
    await solveit.run_prompt(p.id)
    assert agent.calls[0].options.system_prompt == solveit.ANNOTATE_PROMPT
    assert agent.calls[1].options.system_prompt == solveit.SYSTEM_PROMPT


async def test_empty_annotate_asks_for_the_excerpt_above(page, agent):
    page.cells.append(excerpt("We establish that ..."))
    a = add_prompt(page, "", kind="annotate")
    await solveit.run_prompt(a.id)
    sent = agent.calls[0].prompt
    assert sent.endswith("## current prompt\nAnnotate the excerpt directly above.")
    assert "## excerpt\nWe establish that ..." in sent
    assert "<!-- paper:" not in sent


async def test_annotate_with_text_sends_the_text(page, agent):
    a = add_prompt(page, "Why determinant 1?", kind="annotate")
    await solveit.run_prompt(a.id)
    assert agent.calls[0].prompt.endswith("## current prompt\nWhy determinant 1?")


async def test_annotate_answer_goes_below_with_run_details(page, agent):
    page.cells.append(excerpt("text"))
    a = add_prompt(page, "", kind="annotate")
    await solveit.run_prompt(a.id)
    below = page.cells[page.index(a.id) + 1].code
    assert solveit.cell_kind(below) == "answer"
    assert solveit.note_text(below) == "the answer"
    assert "<details><summary>Run details" in md_value(below)


def test_earlier_annotate_cells_are_described():
    assert solveit.describe(FakeCell('annotate()')) == \
        "## annotate\nAnnotate the excerpt directly above."
    assert solveit.describe(FakeCell('annotate("""Why?""")')) == "## annotate\nWhy?"
    assert solveit.describe(FakeCell('prompt("""Why?""")')) == "## prompt\nWhy?"


# 23. the two system prompts ------------------------------------------------------------------

STYLE = ("Write plain, connected prose: no filler, no repetition, no long sentences and no clipped "
         "fragments. Concise is not brief: never drop a step, definition or check to save space.")


def test_annotate_prompt_rules():
    rules = solveit.ANNOTATE_PROMPT.split("\n")
    assert rules[0] == ("Annotate the paper the way Petzold annotates Turing: line by line, "
                        "nothing assumed.")
    for phrase in ["Explain the excerpt directly above the prompt, in its order.",
                   "Define every symbol and term the first time it appears",
                   "give that background first",
                   "Show every step of every derivation.",
                   "check it with a small example",
                   "Point out errors, gaps or unstated assumptions in the paper.",
                   "Cells marked ## excerpt are text from the paper.",
                   "check it for mistakes and gaps instead of rewriting it",
                   "End with one question the reader should now be able to answer."]:
        assert phrase in solveit.ANNOTATE_PROMPT, phrase
    assert "Never give a full solution" not in solveit.ANNOTATE_PROMPT
    system = solveit.SYSTEM_PROMPT.split("\n")
    shared = system[1:4] + [system[5]]          # context, math, Pólya and candor rules
    for line in shared:
        assert line in rules
    assert "smallest useful next step" not in solveit.ANNOTATE_PROMPT   # annotation is the full step


def test_style_and_candor_in_both_prompts():
    for prompt in (solveit.SYSTEM_PROMPT, solveit.ANNOTATE_PROMPT):
        assert prompt.endswith(STYLE)
        assert "Never open by agreeing or praising." in prompt
        assert "concede only the part that is correct and name it" in prompt
        assert "Be concise." not in prompt and "short sentences" not in prompt


# 24. excerpt cells ---------------------------------------------------------------------------

def test_excerpt_cells():
    src = solveit.excerpt_source(URL, "Some $x$ text")
    assert md_value(src).startswith(f"<!-- paper: {URL} -->\n")
    assert solveit.cell_kind(src) == "excerpt"
    assert solveit.note_text(src) == "Some $x$ text"
    assert solveit.describe(FakeCell(src)) == "## excerpt\nSome $x$ text"
    # as marimo saves it: leading newline before the mark
    saved = f'mo.md(r"""\n<!-- paper: {URL} -->\nSome $x$ text\n""")'
    assert solveit.cell_kind(saved) == "excerpt"
    assert solveit.note_text(saved).strip() == "Some $x$ text"
    # the mark only counts at the start of a note
    assert solveit.cell_kind(f'mo.md("""See <!-- paper: {URL} --> here""")') == "note"


def test_check_render_and_read_cell_accept_excerpts(page):
    page.cells.append(excerpt("Math $y^2$ here"))
    assert solveit.check_render([0]) == "0: 1 math rendered; not rendered: none"
    assert "Math $y^2$ here" in solveit.read_cell(0)


# 25. arxiv_url -------------------------------------------------------------------------------

@pytest.mark.parametrize("source", [
    "https://arxiv.org/abs/2606.24218v1", "arxiv.org/abs/2606.24218v1",
    "https://arxiv.org/pdf/2606.24218v1", "https://arxiv.org/pdf/2606.24218v1.pdf",
    "https://arxiv.org/html/2606.24218v1", "https://arxiv.org/html/2606.24218v1/",
    "https://www.arxiv.org/abs/2606.24218v1", "http://export.arxiv.org/abs/2606.24218v1",
    "2606.24218v1", "  2606.24218v1  ",
])
def test_arxiv_url(source):
    assert solveit.arxiv_url(source) == "https://arxiv.org/html/2606.24218v1"


def test_arxiv_url_other_cases():
    assert solveit.arxiv_url("2606.24218") == "https://arxiv.org/html/2606.24218"
    assert solveit.arxiv_url("https://arxiv.org/abs/math/0501001") == \
        "https://arxiv.org/html/math/0501001"
    assert solveit.arxiv_url("http://127.0.0.1:8000/p.html") == "http://127.0.0.1:8000/p.html"
    for bad in ["", "not a paper", "ftp://x/y"]:
        with pytest.raises(ValueError):
            solveit.arxiv_url(bad)


# 26. paper_blocks on a small page with every element kind ------------------------------------

def test_paper_blocks_small_page():
    assert solveit.paper_blocks(SMALL, URL) == [
        f"# A Small Paper\n\n<{URL}>\n\n### Abstract\n\nWe study $2\\times 2$ matrices that "
        "cost \\$5.",
        "## 1 Rays\n\nA ray is a vector:",
        "$$\\begin{pmatrix}y\\\\ ~\\theta\\end{pmatrix} \\tag{1}$$",
        "where $y$ is the height. (Footnote: Measured in mm.)",
        "$$\\displaystyle y \\displaystyle=a \\tag{2}$$\n\n"
        "$$\\displaystyle\\theta \\displaystyle=b \\tag{3}$$",
        "**Definition 1 (Ray).** A ray is two numbers.",
        "1. Shift up: $y+1$",
        "- A bullet.",
        f"![]({URL}/ray.png)\n\n*Figure 1: A ray.*",
        "## References\n\n- [1] A. Author. Rays in $\\mathbb{R}^2$.\n- [2] B. Author. Mirrors.",
    ]


def test_paper_blocks_leave_out_page_chrome():
    text = "\n".join(solveit.paper_blocks(SMALL, URL))
    for chrome in ["Navigation text", "Content selection saved", "Footer text", "not text",
                   "Ann Author", "Small paper"]:
        assert chrome not in text


def test_paper_blocks_errors():
    with pytest.raises(ValueError, match="not an arXiv HTML"):
        solveit.paper_blocks("<html><body><p>hello</p></body></html>", URL)
    with pytest.raises(ValueError, match="no paper text"):
        solveit.paper_blocks('<html><body><div class="ltx_page_main"></div></body></html>', URL)


# 27. paper_blocks on the real paper (arXiv 2606.24218v1, saved 7 Dec 2026) --------------------

@pytest.fixture(scope="module")
def real_blocks():
    page = gzip.decompress((DATA / "2606.24218v1.html.gz").read_bytes()).decode()
    return solveit.paper_blocks(page, "https://arxiv.org/html/2606.24218v1")


def test_real_paper_structure(real_blocks):
    first = real_blocks[0]
    assert first.startswith("# The 2D Ray Tracing Problem using ABCD Lenses and Mirrors is "
                            "Turing Complete\n\n<https://arxiv.org/html/2606.24218v1>\n\n"
                            "### Abstract\n\nWe establish that")
    tags = re.findall(r"\\tag\{(\d+)\}", "\n".join(real_blocks))
    assert tags == [str(n) for n in range(1, len(tags) + 1)] and len(tags) >= 40
    assert "$$\\begin{pmatrix}y_{1}\\\\ \\theta_{1}\\end{pmatrix}=" in "\n".join(real_blocks)
    refs = [b for b in real_blocks if b.startswith("## References")]
    assert len(refs) == 1 and refs[0].startswith("## References\n\n- [1] Rosemary U. Adejoh")
    assert refs[0].count("\n- [") == 15            # 15 references
    after = real_blocks[real_blocks.index(refs[0]) + 1]
    assert after.startswith("## Appendix A Appendix: Combination of Thin Lenses")  # paper order
    assert any(b.startswith("**Definition 1 (2D ray tracing problem") for b in real_blocks)
    assert not any("Content selection saved" in b or b.strip("| ") == "" for b in real_blocks)


def test_real_paper_math_all_renders(real_blocks):
    for i, block in enumerate(real_blocks):
        count, leftovers = solveit.render_report(block)
        assert leftovers == [], (i, block[:200])
    assert sum(solveit.render_report(b)[0] for b in real_blocks) > 300


def test_real_paper_blocks_survive_cell_round_trip(real_blocks):
    url = "https://arxiv.org/html/2606.24218v1"
    for block in real_blocks:
        src = solveit.excerpt_source(url, block)
        assert solveit.cell_kind(src) == "excerpt"
        assert solveit.note_text(src) == block


# 28. load_paper() and the Load paper action -------------------------------------------------

def test_load_paper_registers_button(running_cell):
    button = solveit.load_paper("2606.00001v1")
    assert solveit._kinds["the-cell"] == "paper"
    url, load, none, filename = solveit._prompts["the-cell"]
    assert (url, load, none, filename) == ("2606.00001v1", button, None, "/tmp/dialog.py")
    assert button.value == 0


def test_start_dispatches_load(monkeypatch):
    seen = []

    async def fake_insert(cell_id):
        seen.append(cell_id)
    monkeypatch.setattr(solveit, "insert_paper", fake_insert)
    monkeypatch.setattr(solveit, "_spawn", lambda coro: coro)
    asyncio.run(solveit._start("c1", "load"))
    assert seen == ["c1"]


async def test_click_relays_load(monkeypatch):
    relayed = []
    monkeypatch.setattr(solveit, "_has_document", lambda: False)
    monkeypatch.setattr(solveit, "_spawn",
                        lambda coro: (relayed.append(dict(coro.cr_frame.f_locals)), coro.close()))
    assert solveit._click("c1", "load", 0) == 1
    assert relayed == [{"cell_id": "c1", "action": "load"}]


# 29-31. insert_paper -------------------------------------------------------------------------

@pytest.fixture
def fetched(monkeypatch):
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return url, SMALL
    monkeypatch.setattr(solveit, "_fetch", fake_fetch)
    return calls


def add_loader(page, source="https://arxiv.org/abs/2606.00001v1"):
    cell = FakeCell(f'load_paper("{source}")')
    page.cells.append(cell)
    solveit._prompts[cell.id] = (source, None, None, None)
    solveit._kinds[cell.id] = "paper"
    return cell


async def test_insert_paper_adds_excerpts_below_in_order(page, fetched):
    page.cells.append(FakeCell("import marimo as mo"))
    loader = add_loader(page)
    page.cells.append(FakeCell("after = 1"))
    await solveit.insert_paper(loader.id)
    assert fetched == [URL]
    expected = solveit.paper_blocks(SMALL, URL)
    new = page.cells[2:2 + len(expected)]
    assert [solveit.cell_kind(c.code) for c in new] == ["excerpt"] * len(expected)
    assert [solveit.note_text(c.code) for c in new] == expected
    assert page.cells[-1].code == "after = 1"
    assert page.ran == [c.id for c in new]            # every excerpt rendered


async def test_insert_paper_twice_does_not_duplicate(page, fetched):
    loader = add_loader(page)
    await solveit.insert_paper(loader.id)
    n = len(page.cells)
    await solveit.insert_paper(loader.id)
    assert fetched == [URL]                           # not fetched again
    assert len(page.cells) == n + 1                   # only a status note
    status = page.cells[1].code
    assert solveit.STATUS in status and "already on the page" in status
    await solveit.insert_paper(loader.id)
    assert len(page.cells) == n + 1                   # the status note is reused


async def test_insert_paper_failure_then_retry(page, monkeypatch):
    loader = add_loader(page)

    def failing(url):
        raise ValueError("HTTP 404")
    monkeypatch.setattr(solveit, "_fetch", failing)
    await solveit.insert_paper(loader.id)
    assert len(page.cells) == 2
    assert "**load_paper failed:** HTTP 404" in md_value(page.cells[1].code)
    assert page.ran == [page.cells[1].id]
    monkeypatch.setattr(solveit, "_fetch", lambda url: (url, SMALL))
    await solveit.insert_paper(loader.id)
    assert not any(solveit.STATUS in c.code for c in page.cells)   # status note removed
    assert solveit.cell_kind(page.cells[1].code) == "excerpt"


async def test_insert_paper_bad_source_and_bad_page(page, monkeypatch):
    loader = add_loader(page, "not a paper")
    await solveit.insert_paper(loader.id)
    assert "not an arXiv id or URL" in page.cells[1].code
    loader2 = add_loader(page, "http://example.com/x")
    monkeypatch.setattr(solveit, "_fetch", lambda url: (url, "<html>plain</html>"))
    await solveit.insert_paper(loader2.id)
    i = page.index(loader2.id)
    assert "is not an arXiv HTML (LaTeXML) page" in page.cells[i + 1].code


async def test_status_note_is_not_sent_as_context(page, agent, monkeypatch):
    loader = add_loader(page, "not a paper")
    await solveit.insert_paper(loader.id)
    p = add_prompt(page, "go")
    await solveit.run_prompt(p.id)
    assert "load_paper failed" not in agent.calls[0].prompt


# 32. _fetch ----------------------------------------------------------------------------------

def test_fetch_404_is_explained(monkeypatch):
    def not_found(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
    monkeypatch.setattr(solveit.urllib.request, "urlopen", not_found)
    with pytest.raises(ValueError, match="arXiv has HTML only for papers"):
        solveit._fetch(URL)


def test_fetch_other_http_error(monkeypatch):
    def server_error(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 503, "Busy", {}, None)
    monkeypatch.setattr(solveit.urllib.request, "urlopen", server_error)
    with pytest.raises(ValueError, match="HTTP 503 Busy"):
        solveit._fetch(URL)


def test_fetch_success_sends_generic_user_agent(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def geturl(self):
            return URL

        def read(self):
            return "<p>é</p>".encode()

    def ok(req, timeout):
        seen["ua"], seen["timeout"] = req.get_header("User-agent"), timeout
        return Response()
    monkeypatch.setattr(solveit.urllib.request, "urlopen", ok)
    assert solveit._fetch(URL) == (URL, "<p>é</p>")
    assert seen == {"ua": "solveit", "timeout": 30}


def test_template_markdown_cells_show_only_rendered_text():
    """dialog.py: the Pólya headings hide their code; the import and prompt cells show it."""
    from pathlib import Path
    tree = ast.parse((Path(__file__).parent.parent / "dialog.py").read_text())
    cells = [f for f in tree.body if isinstance(f, ast.FunctionDef)]
    seen = {"md": [], "other": []}
    for f in cells:
        deco = f.decorator_list[0]
        hidden = isinstance(deco, ast.Call) and any(
            k.arg == "hide_code" and k.value.value is True for k in deco.keywords)
        first = f.body[0]
        is_md = (isinstance(first, ast.Expr) and isinstance(first.value, ast.Call)
                 and ast.unparse(first.value.func) == "mo.md")
        seen["md" if is_md else "other"].append(hidden)
    assert seen["md"] == [True] * 4
    assert seen["other"] and not any(seen["other"])


def test_starter_prompt_shows_its_options_with_defaults():
    """dialog.py's first prompt lists model, effort and thinking, each None (Claude Code's default)."""
    from pathlib import Path
    tree = ast.parse((Path(__file__).parent.parent / "dialog.py").read_text())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name) and n.func.id == "prompt"]
    first = calls[0]
    assert first.args[0].value == "Help me restate the problem."
    assert {k.arg: k.value.value for k in first.keywords} == {"model": None, "effort": None,
                                                              "thinking": None}
    assert solveit.check_options({k.arg: None for k in first.keywords}) == {}
