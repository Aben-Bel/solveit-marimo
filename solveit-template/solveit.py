"""Pólya-style problem solving in marimo with Claude.

`prompt(text)` renders Run / Add code buttons and remembers its cell id and text.
Run starts a background task that writes `_thinking…_` into the answer cell
directly below the prompt, rebuilds the context from every cell above the
prompt (notes, code, outputs, earlier answers; `ai:hide` cells skipped), makes
one `claude_agent_sdk.query` call and writes the result back as an editable
`mo.md` cell. Add code copies fenced python blocks from the answer into cells.
The page is read and edited through marimo code mode (`marimo._code_mode`),
which needs the document context marimo sets for `marimo pair execute`; a
browser click lacks it, so the click is relayed through `marimo pair execute`.
The agent gets WebSearch/WebFetch, eight page tools and the user's &`fn` tools,
and authenticates with the Claude Code login (ANTHROPIC_API_KEY is removed).
"""

import ast
import asyncio
import contextlib
import html
import inspect
import io
import json
import os
import re
import sys
import typing

import marimo as mo
from claude_agent_sdk import (
    ClaudeAgentOptions,
    ResultMessage,
    create_sdk_mcp_server,
    query,
    tool,
)

LIMIT = 2000
MARK = "<!-- ai:answer -->"
THINKING = "_thinking…_"
FAKE_ANSWER = "fake answer\n```python\nx = 1\n```"
BUILTIN_TOOLS = ["WebSearch", "WebFetch"]
TOOL_TYPES = (int, float, str, bool)
SYSTEM_PROMPT = (
    "You assist with Pólya's method. Find the nearest heading above the current prompt that "
    "begins `## 1.`, `## 2.`, `## 3.` or `## 4.`, and act for that phase. 1. Understand: "
    "identify the unknown, the data and the condition; suggest a figure and notation. 2. Plan: "
    "suggest heuristics (a related problem, a simpler or partial problem, working backwards, an "
    "auxiliary element, an analogy, splitting into parts, using all the data) and ask questions; "
    "do not solve. 3. Carry out: one small step at a time, a few lines of code in a fenced block, "
    "which the user runs and checks. 4. Look back: verify the result, find another method, "
    "generalise. Ask a clarifying question when the request is unclear. Do not give a full "
    "solution unless asked. Change cells only when the user asks you to change the page. Prefer "
    "`sub_cells` and `replace_in_cell` over rewriting whole cells. After editing notes, call "
    "`check_render` on every changed cell, and report its result before you say you are done. In "
    "markdown, write inline math as `$...$` and display math as `$$...$$` on its own line. Be "
    "concise."
)

_prompts = {}  # prompt cell id -> (text, run button, add-code button, notebook filename)
_tasks = set()  # strong references to running background tasks


def _cut(text):
    """Truncate text to LIMIT characters."""
    return str(text)[:LIMIT]


def _context(**kwargs):
    """Return a fresh marimo code-mode context for the running kernel."""
    import marimo._code_mode as cm

    return cm.get_context(**kwargs)


def _edit():
    """Return a code-mode context for editing that overwrites without re-reading."""
    return _context(skip_staleness_check=True)


def _has_document():
    """Tell whether code mode can see the notebook document in this request."""
    from marimo._messaging.notebook.document import get_current_document

    return get_current_document() is not None


def _spawn(coro):
    """Start coro as a background task on the kernel's event loop."""
    task = asyncio.get_running_loop().create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


def _runtime():
    """Return marimo's runtime context for the cell that is running."""
    from marimo._runtime.context import get_context as runtime_context

    return runtime_context()


def prompt(text=""):
    """Record the calling cell's id and text, and return its Run and Add code buttons."""
    rc = _runtime()
    cell_id = rc.cell_id
    run = mo.ui.button(value=0, label="Run", on_click=lambda v: _click(cell_id, "run", v))
    add = mo.ui.button(value=0, label="Add code", on_click=lambda v: _click(cell_id, "add", v))
    _prompts[cell_id] = (text, run, add, getattr(rc, "filename", None))
    return mo.hstack([run, add], justify="start")


def _click(cell_id, action, value):
    """Handle a button click: start the action, or relay it when code mode is unavailable."""
    if _has_document():
        _start(cell_id, action)
    else:
        _spawn(_relay(cell_id, action))
    return (value or 0) + 1


def _start(cell_id, action):
    """Start the Run or Add code task for the prompt in cell_id."""
    return _spawn(run_prompt(cell_id) if action == "run" else add_code(cell_id))


async def _cli(*args, stdin=""):
    """Run a marimo CLI command without agent-harness variables and return its stdout."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CLAUDE", "CODEX", "ANTIGRAVITY", "OPENCODE"))}
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "marimo", *args, env=env, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate(stdin.encode())
    if proc.returncode:
        raise RuntimeError(f"marimo {' '.join(args[:2])} failed: {(err or out).decode()[-500:]}")
    return out.decode()


async def _relay(cell_id, action):
    """Re-send a browser click through `marimo pair execute`, which supplies code mode's document."""
    try:
        path = os.path.realpath(_prompts[cell_id][3] or "")
        listing = json.loads(await _cli("pair", "list"))
        ids = [n["id"] for n in listing["notebooks"]
               if n.get("path") and os.path.realpath(n["path"]) == path]
        if not ids:
            raise RuntimeError(f"no running marimo server found for {path}")
        code = f"import solveit\nsolveit._start({cell_id!r}, {action!r})\n"
        await _cli("pair", "execute", "--notebook", ids[0], "--file", "-", stdin=code)
    except Exception as e:
        print(f"solveit: {action} failed: {e}", file=sys.stderr)


def _parse_call(code):
    """Return the single top-level call expression in code, or None."""
    try:
        body = ast.parse(code).body
    except SyntaxError:
        return None
    if len(body) == 1 and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Call):
        return body[0].value
    return None


def _first_arg(code, call):
    """Return the first argument of call as a string (literal value or source text)."""
    args = list(call.args) + [k.value for k in call.keywords]
    if not args:
        return ""
    if isinstance(args[0], ast.Constant) and isinstance(args[0].value, str):
        return args[0].value
    return ast.get_source_segment(code, args[0]) or ""


def _is_md(call):
    """Tell whether call is `mo.md(...)`."""
    f = call.func
    return isinstance(f, ast.Attribute) and f.attr == "md" and isinstance(f.value, ast.Name) \
        and f.value.id == "mo"


def _prompt_call(code):
    """Return the `prompt(...)` call in code (True if unparsable but it calls prompt), or None."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return True if re.search(r"(?<![\w.])prompt\(", code) else None
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "prompt":
            return node
    return None


def cell_kind(code):
    """Classify a cell source as 'answer', 'note', 'prompt' or 'code'."""
    if MARK in code:
        return "answer"
    call = _parse_call(code)
    if call is not None and _is_md(call):
        return "note"
    if _prompt_call(code) is not None:
        return "prompt"
    return "code"


def note_text(code):
    """Return the markdown text of a note or answer cell (without the answer mark)."""
    call = _parse_call(code)
    text = _first_arg(code, call) if call is not None else code
    return text.replace(MARK + "\n", "", 1).replace(MARK, "", 1)


def prompt_text(code):
    """Return the text argument of a prompt cell."""
    call = _prompt_call(code)
    return _first_arg(code, call) if isinstance(call, ast.Call) else code


def _strip_html(text):
    """Remove HTML tags and unescape entities."""
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def _output_text(cell):
    """Return a cell's output (HTML tags removed) followed by its standard output."""
    out = ""
    if cell.output is not None and isinstance(cell.output.data, str):
        data = cell.output.data
        out = _strip_html(data) if "html" in str(cell.output.mimetype) else data
    stdout = "".join(str(o.data) for o in cell.console_outputs
                     if str(getattr(o.channel, "value", o.channel)) == "stdout")
    return out + ("\n" + stdout if stdout else "")


def describe(cell):
    """Represent one cell for the agent's context."""
    kind = cell_kind(cell.code)
    if kind in ("answer", "note"):
        return f"## {kind}\n{note_text(cell.code)}"
    if kind == "prompt":
        return f"## prompt\n{prompt_text(cell.code)}"
    return _cut(f"## code\n{cell.code}\n## output\n{_output_text(cell)}")


def inject(text, env):
    """Replace each $`name` in text with the repr of the global variable name."""
    def value(m):
        """Return the injected text for one $`name` match."""
        name = m.group(1).strip()
        return _cut(repr(env[name])) if name in env else f"<{name}: not defined>"
    return re.sub(r"\$`([^`]+)`", value, text)


def build_context(ctx, cell_id, text):
    """Build the agent's context: every visible cell above cell_id, then the current prompt."""
    parts = []
    for cell in ctx.cells.values():
        if cell.id == cell_id:
            break
        if "ai:hide" not in cell.code:
            parts.append(describe(cell))
    else:
        raise ValueError(f"prompt cell {cell_id} is not on the page")
    parts.append("## current prompt\n" + inject(text, ctx.globals))
    return "\n\n".join(parts)


def tool_names(text):
    """Return the function names exposed with &`f` or &`[f, g]` in text."""
    names = []
    for group in re.findall(r"&`\[?([^`\]]*)\]?`", text):
        names += [n.strip() for n in group.split(",") if n.strip()]
    return list(dict.fromkeys(names))


def user_tool(name, fn):
    """Wrap a global function as an agent tool, checking its type hints and docstring."""
    if not inspect.isfunction(fn):
        raise ValueError(f"`{name}` is not a function")
    doc = inspect.getdoc(fn)
    if not doc:
        raise ValueError(f"function `{name}` needs a docstring")
    try:
        hints = typing.get_type_hints(fn)
    except Exception as e:
        raise ValueError(f"function `{name}` has unresolvable type hints: {e}") from e
    schema = {}
    for p in inspect.signature(fn).parameters.values():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD) or hints.get(p.name) not in TOOL_TYPES:
            raise ValueError(f"parameter `{p.name}` of `{name}` needs a type hint of "
                             "int, float, str or bool")
        schema[p.name] = hints[p.name]

    async def handler(args):
        """Call the user function and return its result as text."""
        try:
            result = str(fn(**args))
        except Exception as e:
            result = f"{type(e).__name__}: {e}"
        return _reply(result)

    return tool(name, doc, schema)(handler)


def user_tools(text, env):
    """Return agent tools for the functions named in text, raising if any is invalid."""
    tools = []
    for name in tool_names(text):
        if name not in env:
            raise ValueError(f"function `{name}` is not defined")
        tools.append(user_tool(name, env[name]))
    return tools


def _reply(text):
    """Wrap text (truncated) as an MCP tool result."""
    return {"content": [{"type": "text", "text": _cut(text)}]}


def md_source(text):
    """Return a `mo.md(...)` cell source for text, as a raw string when that is valid."""
    if '"""' not in text and not text.endswith("\\"):
        src = f'mo.md(r"""{text}""")'
        call = _parse_call(src)
        if call is not None and _first_arg(src, call) == text:
            return src
    return f"mo.md({text!r})"


def answer_source(text):
    """Return the source of an answer cell holding text."""
    return md_source(f"{MARK}\n{text}")


def _cells(ctx):
    """Return the cells of ctx as a list in page order."""
    return list(ctx.cells.values())


def _index(cells, cell_id):
    """Return the page index of cell_id."""
    for i, cell in enumerate(cells):
        if cell.id == cell_id:
            return i
    raise ValueError(f"cell {cell_id} is not on the page")


async def write_answer(cell_id, text):
    """Write or replace the answer cell directly below the prompt in cell_id, and run it."""
    async with _edit() as ctx:
        cells = _cells(ctx)
        i = _index(cells, cell_id)
        below = cells[i + 1] if i + 1 < len(cells) else None
        if below is not None and cell_kind(below.code) == "answer":
            ctx.edit_cell(below.id, code=answer_source(text))
            target = below.id
        else:
            target = ctx.create_cell(answer_source(text), after=cell_id, hide_code=False)
        ctx.run_cell(target)


async def run_prompt(cell_id):
    """Run the prompt in cell_id: thinking marker, context, agent call, answer."""
    try:
        await write_answer(cell_id, THINKING)
        ctx = _context()
        text = _prompts[cell_id][0]
        context = build_context(ctx, cell_id, text)
        answer = await ask(context, user_tools(text, ctx.globals))
    except Exception as e:
        answer = f"**Error:** {e}"
    await write_answer(cell_id, answer)


def code_blocks(text):
    """Return the fenced code blocks in text whose language tag is python or absent."""
    pattern = r"^[ \t]*```[ \t]*([^\s`]*)[^\n]*\n(.*?)^[ \t]*```[ \t]*$"
    return [body.rstrip("\n") for lang, body in re.findall(pattern, text, re.M | re.S)
            if lang.lower() in ("", "python")]


async def add_code(cell_id):
    """Create a cell for each python code block of the answer below cell_id, without running."""
    async with _context(skip_staleness_check=True, skip_validation=True) as ctx:
        cells = _cells(ctx)
        i = _index(cells, cell_id)
        if i + 1 >= len(cells) or cell_kind(cells[i + 1].code) != "answer":
            return
        after = cells[i + 1].id
        for code in code_blocks(note_text(cells[i + 1].code)):
            after = ctx.create_cell(code, after=after, hide_code=False)


# ---------------------------------------------------------------- page tools


def read_cell(i: int) -> str:
    """Return cell i's source, plus its output if it is a code cell."""
    cell = _cells(_context())[i]
    if cell_kind(cell.code) == "code":
        return _cut(f"{cell.code}\n## output\n{_output_text(cell)}")
    return _cut(cell.code)


def find_cells(pattern: str) -> str:
    """Return `index: first matching line` for each cell whose source matches pattern."""
    rx, lines = re.compile(pattern), []
    for i, cell in enumerate(_cells(_context())):
        hit = next((line for line in cell.code.splitlines() if rx.search(line)), None)
        if hit is None and rx.search(cell.code):
            hit = cell.code.splitlines()[0] if cell.code else ""
        if hit is not None:
            lines.append(f"{i}: {hit}")
    return _cut("\n".join(lines))


async def add_cell(after: int, content: str, kind: str) -> str:
    """Insert a note or code cell after cell `after`, without running it; return its index."""
    if kind not in ("note", "code"):
        return "failed: kind must be 'note' or 'code'"
    async with _edit() as ctx:
        cells = _cells(ctx)
        ctx.create_cell(md_source(content) if kind == "note" else content,
                        after=cells[after].id, hide_code=False)
    return str(after + 1)


async def _set_codes(changes):
    """Replace the code of the given cells ({cell id: code}) and re-run them."""
    if not changes:
        return
    async with _edit() as ctx:
        for cid, code in changes.items():
            ctx.edit_cell(cid, code=code)
        for cid in changes:
            ctx.run_cell(cid)


async def replace_in_cell(i: int, old: str, new: str) -> str:
    """Replace the exact text old with new in cell i; fail unless old occurs exactly once."""
    cell = _cells(_context())[i]
    n = cell.code.count(old) if old else 0
    if n != 1:
        return f"failed: `old` occurs {n} times in cell {i}, it must occur exactly once"
    await _set_codes({cell.id: cell.code.replace(old, new)})
    return "ok"


async def sub_cells(pattern: str, repl: str, indices: list[int]) -> str:
    """Regex-substitute pattern with repl in the given cells (all cells if empty)."""
    cells = _cells(_context())
    targets = indices or range(len(cells))
    counts, changes = {}, {}
    for i in targets:
        code, n = re.subn(pattern, repl, cells[i].code)
        if n or indices:
            counts[i] = n
        if n:
            changes[cells[i].id] = code
    await _set_codes(changes)
    return _cut(str(counts))


async def delete_cell(i: int) -> str:
    """Delete cell i."""
    async with _edit() as ctx:
        ctx.delete_cell(_cells(ctx)[i].id)
    return "ok"


def render_report(text):
    """Return (rendered math count, up to 3 unrendered `$`/LaTeX snippets) for markdown text."""
    rendered = mo.md(text).text
    count = len(re.findall(r"<marimo-tex\b", rendered))
    rest = re.sub(r"<marimo-tex\b.*?</marimo-tex>", " ", rendered, flags=re.S)
    rest = re.sub(r"<(code|pre)\b.*?</\1>", " ", rest, flags=re.S)
    rest = _strip_html(rest)
    leftovers = [m.group(0).strip() for m in re.finditer(r".{0,15}(?:\$|\\[A-Za-z]+).{0,15}", rest)]
    return count, leftovers[:3]


def check_render(indices: list[int]) -> str:
    """Render each listed note and report rendered math and leftover `$`/LaTeX snippets."""
    cells, lines = _cells(_context()), []
    for i in indices:
        code = cells[i].code
        if cell_kind(code) not in ("note", "answer"):
            lines.append(f"{i}: not a note")
            continue
        count, leftovers = render_report(note_text(code))
        lines.append(f"{i}: {count} math rendered; not rendered: {leftovers if leftovers else 'none'}")
    return _cut("\n".join(lines))


def run_python(code: str) -> str:
    """Run code in a copy of the kernel globals; return stdout and the repr of the last expression."""
    ns = dict(_context().globals)
    buf, result = io.StringIO(), None
    try:
        tree = ast.parse(code)
        last = tree.body.pop() if tree.body and isinstance(tree.body[-1], ast.Expr) else None
        with contextlib.redirect_stdout(buf):
            exec(compile(tree, "<run_python>", "exec"), ns)
            if last is not None:
                result = eval(compile(ast.Expression(last.value), "<run_python>", "eval"), ns)
    except Exception as e:
        return _cut(f"{buf.getvalue()}{type(e).__name__}: {e}")
    return _cut(buf.getvalue() + ("" if result is None else repr(result)))


PAGE_TOOLS = {
    "read_cell": (read_cell, {"i": int}),
    "find_cells": (find_cells, {"pattern": str}),
    "add_cell": (add_cell, {"after": int, "content": str, "kind": str}),
    "replace_in_cell": (replace_in_cell, {"i": int, "old": str, "new": str}),
    "sub_cells": (sub_cells, {"pattern": str, "repl": str, "indices": list[int]}),
    "delete_cell": (delete_cell, {"i": int}),
    "check_render": (check_render, {"indices": list[int]}),
    "run_python": (run_python, {"code": str}),
}


def page_tool(name):
    """Wrap a page function as an agent tool whose result is truncated text."""
    fn, schema = PAGE_TOOLS[name]

    async def handler(args):
        """Call the page function and return its result or error as text."""
        try:
            result = fn(**args)
            if inspect.isawaitable(result):
                result = await result
        except Exception as e:
            result = f"failed: {type(e).__name__}: {e}"
        return _reply(result)

    return tool(name, inspect.getdoc(fn), schema)(handler)


def agent_options(user_fns):
    """Build the agent options: system prompt, built-in tools, page and user tool servers."""
    servers = {"page": create_sdk_mcp_server(name="page", tools=[page_tool(n) for n in PAGE_TOOLS])}
    allowed = BUILTIN_TOOLS + [f"mcp__page__{n}" for n in PAGE_TOOLS]
    if user_fns:
        servers["user"] = create_sdk_mcp_server(name="user", tools=user_fns)
        allowed += [f"mcp__user__{t.name}" for t in user_fns]
    return ClaudeAgentOptions(system_prompt=SYSTEM_PROMPT, tools=list(BUILTIN_TOOLS),
                              mcp_servers=servers, allowed_tools=allowed)


async def ask(context, user_fns=()):
    """Send context to Claude in a new session and return the final result text."""
    if os.environ.get("SOLVEIT_FAKE_AGENT") == "1":
        return FAKE_ANSWER
    os.environ.pop("ANTHROPIC_API_KEY", None)  # the SDK passes os.environ on; use the login
    answer = ""
    async for message in query(prompt=context, options=agent_options(list(user_fns))):
        if isinstance(message, ResultMessage):
            if message.is_error:
                raise RuntimeError(message.result or "the agent returned an error")
            answer = message.result or ""
    return answer
