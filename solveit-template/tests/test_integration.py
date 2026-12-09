"""Integration test (spec section 12.2): a live marimo kernel with the fake agent."""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PROMPT1 = (                                   # the starter prompt, showing its options
    'prompt(\n'
    '    """Help me restate the problem.""",\n'
    '    model=None,  # None: Claude Code\'s default; or e.g. "claude-fable-5-2"\n'
    '    effort=None,  # None: default ("high" on Opus); or "low", "medium", "xhigh", "max"\n'
    '    thinking=None,  # ignored: Claude Code 2.1.337 always thinks; use effort to think less\n'
    ')')
PROMPT1_TEXT = '"""Help me restate the problem.""",'      # its line, as found in the saved file


def clean_env(**extra):
    """The environment without agent-harness variables (so `marimo pair` stays plain)."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CLAUDE", "CODEX", "ANTIGRAVITY", "OPENCODE"))}
    env.update(extra)
    return env


def marimo(*args, stdin=None, cwd=None, timeout=120):
    """Run the marimo CLI and return its stdout, failing the test on a non-zero exit."""
    proc = subprocess.run([sys.executable, "-m", "marimo", *args], input=stdin, cwd=cwd,
                          capture_output=True, text=True, env=clean_env(), timeout=timeout)
    assert proc.returncode == 0, f"marimo {args} failed:\n{proc.stdout}\n{proc.stderr}"
    return proc.stdout


def wait_for(check, timeout=60, interval=0.5, what="condition"):
    """Poll check() until it returns a truthy value."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for {what}")


def saved_cells(path):
    """Split a saved marimo notebook file into cell bodies, in page order."""
    return re.split(r"\n@app\.cell[^\n]*\n", path.read_text())[1:]


class Notebook:
    """A running `marimo edit` server on a copy of the template, driven by `marimo pair`."""

    def __init__(self, folder):
        self.folder = folder
        self.path = folder / "dialog.py"
        self.id = None

    def execute(self, code):
        out = json.loads(marimo("pair", "execute", "--notebook", self.id, "--file", "-", stdin=code))
        assert out["success"], out
        return out["stdout"]

    def cells(self):
        code = ("import marimo._code_mode as cm, json\n"
                "print(json.dumps([[c.id, c.code] for c in cm.get_context().cells.values()]))\n")
        return json.loads(self.execute(code).strip().splitlines()[-1])

    def idle(self):
        out = self.execute("import solveit\nprint('TASKS', len(solveit._tasks))\n")
        return "TASKS 0" in out

    def click(self, prompt_id, which, value=1):
        index = {"run": 1, "add": 2, "hide": 4}[which]
        self.execute(
            "import marimo._code_mode as cm, solveit\n"
            "async with cm.get_context() as ctx:\n"
            f"    ctx.set_ui_value(solveit._prompts[{prompt_id!r}][{index}], {value})\n")
        time.sleep(0.5)
        wait_for(self.idle, what=f"{which} task to finish")


@pytest.fixture(scope="module")
def notebook(tmp_path_factory):
    from playwright.sync_api import sync_playwright

    folder = tmp_path_factory.mktemp("my-problem")
    for name in ("dialog.py", "solveit.py"):
        shutil.copy(ROOT / name, folder / name)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = subprocess.Popen(
        [sys.executable, "-m", "marimo", "edit", "--headless", "--no-token", "--port", str(port),
         str(folder / "dialog.py")],
        cwd=folder, env=clean_env(SOLVEIT_FAKE_AGENT="1"),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    url = f"http://localhost:{port}"
    nb = Notebook(folder)

    def up():
        try:
            return urllib.request.urlopen(url, timeout=2).status == 200
        except OSError:
            return False

    try:
        wait_for(up, what="marimo server")
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.goto(url)

            def find_id():
                listing = json.loads(marimo("pair", "list"))
                for n in listing["notebooks"]:
                    if n["path"] and Path(n["path"]).resolve() == nb.path.resolve():
                        return n["id"]
                return None

            nb.id = wait_for(find_id, what="notebook in `marimo pair list`")
            nb.page = page
            yield nb
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()


def test_live_kernel_flow(notebook):
    nb = notebook
    # 4. run all cells, then click Run in the first prompt cell
    nb.execute("import marimo._code_mode as cm\n"
               "async with cm.get_context() as ctx:\n"
               "    for c in ctx.cells.values():\n"
               "        ctx.run_cell(c.id)\n")
    cells = nb.cells()
    prompt_id = next(cid for cid, code in cells if code.strip() == PROMPT1)
    nb.click(prompt_id, "run")

    # 5. answer directly below the prompt, in code mode and in the saved file
    def answer_below():
        cells = nb.cells()
        i = [cid for cid, _ in cells].index(prompt_id)
        return "fake answer" in cells[i + 1][1] and cells
    cells = wait_for(answer_below, what="answer cell")
    i = [cid for cid, _ in cells].index(prompt_id)
    assert "<!-- ai:answer -->" in cells[i + 1][1]
    # Run details come last, collapsed, with nothing after them (guard for stray trailing text)
    m = re.search(r'<details><summary>Run details · 0 tool calls · \d+\.\d s</summary><ul>'
                  r'<li>Sent: 2 cells, \d+ characters</li>'
                  r'<li>Exact text sent: (__marimo__/solveit/sent-\w+\.md)</li>'
                  r'<li>Full trace: (__marimo__/solveit/trace-\w+\.json)</li>'
                  r'<li>Tool calls: none</li></ul></details>"""\)\.callout\("info"\)$',
                  cells[i + 1][1].rstrip())
    assert m, cells[i + 1][1]
    sent = (nb.folder / m.group(1)).read_text()                 # the exact request, on disk
    assert sent.startswith("# System prompt\n\nAnswer the latest prompt directly.")
    assert sent.rstrip().endswith("## current prompt\nHelp me restate the problem.")
    trace = json.loads((nb.folder / m.group(2)).read_text())     # the full trace, on disk
    assert trace["answer"].startswith("fake answer") and trace["steps"] == []

    def file_answer_below():
        saved = saved_cells(nb.path)
        j = next(k for k, body in enumerate(saved) if PROMPT1_TEXT in body)
        return ("fake answer" in saved[j + 1] and "<!-- ai:answer -->" in saved[j + 1]
                and re.search(r'</details>\s*"""\)\.callout\("info"\)\s*$', saved[j + 1]))
    wait_for(file_answer_below, what="answer in saved file")
    # the answer cell shows only its rendered markdown (code hidden), like excerpt cells
    assert re.search(r'@app\.cell\(hide_code=True\)\ndef _\(mo\):\s+mo\.md\(r?"""\s*<!-- ai:answer -->',
                     nb.path.read_text()), nb.path.read_text()

    # 6. Run again: still exactly one answer cell
    nb.click(prompt_id, "run")
    cells = wait_for(answer_below, what="second answer")
    assert sum("<!-- ai:answer -->" in code for _, code in cells) == 1
    wait_for(lambda: nb.path.read_text().count("<!-- ai:answer -->") == 1, what="one saved answer")

    # 7. Add code: `x = 1` directly after the answer cell
    nb.click(prompt_id, "add")
    cells = nb.cells()
    i = [cid for cid, _ in cells].index(prompt_id)
    assert "fake answer" in cells[i + 1][1]
    assert cells[i + 2][1].strip() == "x = 1"

    def file_code_after_answer():
        saved = saved_cells(nb.path)
        j = next(k for k, body in enumerate(saved) if "fake answer" in body)
        return "x = 1" in saved[j + 1]
    wait_for(file_code_after_answer, what="`x = 1` in saved file")

    # 8. page tools against the live kernel
    k = i + 2
    out = nb.execute("import solveit\n"
                     f"print('R:', await solveit.replace_in_cell({k}, 'x = 1', 'x = 2'))\n"
                     f"print('A:', await solveit.add_cell({k}, 'Added *note* with $y^2$', 'note'))\n")
    assert "R: ok" in out.splitlines() and f"A: {k + 1}" in out.splitlines()
    cells = nb.cells()
    assert cells[k][1].strip() == "x = 2"
    assert "Added *note* with $y^2$" in cells[k + 1][1]
    assert nb.execute("import marimo._code_mode as cm\nprint(cm.get_context().globals['x'])\n") \
        .strip().endswith("2")   # replace_in_cell re-ran the cell

    def file_has_edits():
        saved = saved_cells(nb.path)
        j = next(k for k, body in enumerate(saved) if "fake answer" in body)
        return "x = 2" in saved[j + 1] and "Added *note* with $y^2$" in saved[j + 2]
    wait_for(file_has_edits, what="page-tool edits in saved file")
    out = nb.execute(f"import solveit\nprint(solveit.check_render([{k + 1}]))\n")
    assert f"{k + 1}: 1 math rendered; not rendered: none" in out

    # 9. exports contain the answer
    for fmt, name in (("html", "dialog.html"), ("md", "dialog.md")):
        marimo("export", fmt, "dialog.py", "-o", name, cwd=nb.folder, timeout=300)
        assert "fake answer" in (nb.folder / name).read_text()


def test_browser_click_relays_through_pair(notebook):
    """A real browser click has no code-mode document; Run and Add code must still work."""
    nb = notebook
    page = nb.page
    page.reload()
    page.wait_for_load_state("networkidle")
    cells = nb.cells()
    prompts = [cid for cid, code in cells if code.strip().startswith("prompt(")]
    second = prompts[1]
    i = [cid for cid, _ in cells].index(second)
    assert "fake answer" not in cells[i + 1][1]
    page.get_by_role("button", name="Run", exact=True).nth(1).click(timeout=30000)

    def answer_below_second():
        cells = nb.cells()
        i = [cid for cid, _ in cells].index(second)
        return i + 1 < len(cells) and "fake answer" in cells[i + 1][1] and cells
    wait_for(answer_below_second, timeout=90, what="answer from browser click")
    wait_for(nb.idle, what="run task to finish")

    page.get_by_role("button", name="Add code", exact=True).nth(1).click(timeout=30000)

    def code_after_answer():
        cells = nb.cells()
        i = [cid for cid, _ in cells].index(second)
        return i + 2 < len(cells) and cells[i + 2][1].strip() == "x = 1"
    wait_for(code_after_answer, timeout=90, what="code cell from browser Add code click")


@pytest.fixture
def paper_server():
    """Serve tests/data over HTTP on localhost, and shut it down after the test."""
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT / "tests" / "data"))
    handler.log_message = lambda *a: None
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_load_paper_and_annotate_live(notebook, paper_server):
    """Browser click on Load paper inserts excerpt cells; annotate() answers below an excerpt."""
    nb = notebook
    url = f"{paper_server}/small_paper.html"
    # the browser test's Add code left a second cell defining x (`x = 1` next to `x = 2`);
    # marimo reports that clash on every later run, so remove it first
    nb.execute("import marimo._code_mode as cm\n"
               "async with cm.get_context() as ctx:\n"
               "    for c in list(ctx.cells.values()):\n"
               "        if c.code.strip() == 'x = 1':\n"
               "            ctx.delete_cell(c.id)\n")
    last = nb.cells()[-1][0]
    nb.execute("import marimo._code_mode as cm\n"
               "async with cm.get_context() as ctx:\n"
               f"    cid = ctx.create_cell({f'load_paper({url!r})'!r}, after={last!r}, "
               "hide_code=False)\n"
               "    ctx.run_cell(cid)\n")
    cells = nb.cells()
    loader = next(cid for cid, code in cells if code.startswith("load_paper("))
    page = nb.page
    page.reload()
    page.wait_for_load_state("networkidle")
    page.get_by_role("button", name="Load paper", exact=True).click(timeout=30000)

    mark = f"<!-- paper: {url} -->"

    def excerpts():
        cells = nb.cells()
        found = [(cid, code) for cid, code in cells if mark in code]
        return len(found) == 10 and found
    found = wait_for(excerpts, timeout=90, what="excerpt cells from browser click")
    wait_for(nb.idle, what="load task to finish")
    cells = nb.cells()
    ids = [cid for cid, _ in cells]
    i = ids.index(loader)
    assert [cid for cid, _ in found] == ids[i + 1:i + 11]       # directly below, in order
    assert "# A Small Paper" in found[0][1] and "\\tag{1}" in found[2][1]

    def saved_excerpts():
        text = nb.path.read_text()
        return text.count(mark) == 10 and text
    saved = wait_for(saved_excerpts, what="excerpts in saved file")
    assert saved.count("@app.cell(hide_code=True)") >= 10

    # every excerpt renders its math in the live kernel, and is classed as an excerpt
    out = nb.execute("import solveit, marimo._code_mode as cm\n"
                     "cells = list(cm.get_context().cells.values())\n"
                     f"idx = [k for k, c in enumerate(cells) if {mark!r} in c.code]\n"
                     "print('KINDS', {solveit.cell_kind(cells[k].code) for k in idx})\n"
                     "print('RENDER', solveit.check_render(idx))\n")
    assert "KINDS {'excerpt'}" in out
    # the only visible "$" is the escaped literal "$5" in the abstract, shown as text
    leftovers = re.findall(r"not rendered: (\[.*?\])", out)
    assert leftovers == ["['ices that cost $5.']"], out

    # a second click does not duplicate the paper
    nb.click(loader, "run")       # index 1 of _prompts is the Load paper button
    cells = nb.cells()
    assert sum(mark in code for _, code in cells) == 10
    assert "already on the page" in cells[[c for c, _ in cells].index(loader) + 1][1]

    # annotate() below the first excerpt: excerpt in context, answer below with Run details
    first = found[0][0]
    nb.execute("import marimo._code_mode as cm\n"
               "async with cm.get_context() as ctx:\n"
               f"    cid = ctx.create_cell('annotate()', after={first!r}, hide_code=False)\n"
               "    ctx.run_cell(cid)\n")
    cells = nb.cells()
    ann = next(cid for cid, code in cells if code.strip() == "annotate()")
    out = nb.execute("import solveit, marimo._code_mode as cm\n"
                     f"ctx = solveit.build_context(cm.get_context(), {ann!r}, '', 'annotate')\n"
                     "print('TAIL', repr(ctx[-200:]))\n"
                     "print('HAS', '## excerpt\\n# A Small Paper' in ctx, '<!-- paper' in ctx)\n")
    assert "HAS True False" in out, out
    nb.click(ann, "run")

    def answer_below_annotate():
        cells = nb.cells()
        j = [cid for cid, _ in cells].index(ann)
        return "fake answer" in cells[j + 1][1] and cells[j + 1][1]
    answer = wait_for(answer_below_annotate, what="annotate answer")
    assert "<!-- ai:answer -->" in answer and "Run details" in answer


def test_add_code_without_answer_live(notebook):
    """Browser click on Add code with no answer adds no code, only a message saying why."""
    nb = notebook
    last = nb.cells()[-1][0]
    nb.execute("import marimo._code_mode as cm\n"
               "async with cm.get_context() as ctx:\n"
               f"    cid = ctx.create_cell('prompt(\"\"\"write code\"\"\")', after={last!r}, "
               "hide_code=False)\n"
               "    ctx.run_cell(cid)\n")
    cells = nb.cells()
    pid = next(cid for cid, code in cells if "write code" in code)
    page = nb.page
    page.reload()
    page.wait_for_load_state("networkidle")
    page.get_by_role("button", name="Add code", exact=True).last.click(timeout=30000)

    def message_below():
        cells = nb.cells()
        i = [cid for cid, _ in cells].index(pid)
        return (i + 1 < len(cells) and "<!-- add_code ai:hide -->" in cells[i + 1][1]
                and cells)
    cells = wait_for(message_below, timeout=90, what="Add code message")
    wait_for(nb.idle, what="add task to finish")
    i = [cid for cid, _ in cells].index(pid)
    assert "There is no answer yet" in cells[i + 1][1]
    assert i + 2 == len(cells)                                    # no code cell was added


def test_hide_from_claude_live(notebook):
    """Browser click on Hide from Claude marks the prompt and answer; a second click undoes it."""
    nb = notebook
    cells = nb.cells()
    pid = next(cid for cid, code in cells if code.strip() == PROMPT1)
    before = dict(cells)
    i = [cid for cid, _ in cells].index(pid)
    aid = cells[i + 1][0]
    page = nb.page
    page.reload()
    page.wait_for_load_state("networkidle")
    page.get_by_role("button", name="Hide from Claude", exact=True).first.click(timeout=30000)

    def hidden():
        cells = dict(nb.cells())
        return (cells[pid].startswith("# ai:hide\n")
                and "<!-- ai:hide --> _hidden from Claude_" in cells[aid] and cells)
    wait_for(hidden, timeout=90, what="prompt and answer hidden")
    wait_for(nb.idle, what="hide task to finish")
    page.get_by_role("button", name="Show to Claude", exact=True).first.wait_for(timeout=30000)
    out = nb.execute("import solveit, marimo._code_mode as cm\n"
                     f"print('IN', 'Help me restate' in solveit.build_context(cm.get_context(), "
                     f"{nb.cells()[-1][0]!r}, 'x'))\n")
    assert "IN False" in out                                      # not in a later prompt's context
    page.get_by_role("button", name="Show to Claude", exact=True).first.click(timeout=30000)
    wait_for(lambda: dict(nb.cells())[pid] == before[pid] and dict(nb.cells())[aid] == before[aid],
             timeout=90, what="prompt and answer shown again")
    wait_for(nb.idle, what="show task to finish")
