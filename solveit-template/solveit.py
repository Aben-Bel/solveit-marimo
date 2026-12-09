"""Pólya-style problem solving and paper reading in marimo with Claude.

`prompt(text, **options)` renders Run / Stop / Add code / Hide buttons; `annotate` does the same
but asks for a Petzold-style annotation of the excerpt above. Keyword arguments are Claude Agent
SDK options (checked against ClaudeAgentOptions), e.g. thinking={"type": "disabled"}.
Run shows live progress below the prompt, rebuilds the context from every cell
above it (`ai:hide` cells skipped), makes one `claude_agent_sdk.query` call and
writes the result back (SVG and mermaid made to render) as a `mo.md` cell with a Run
details block that is never sent back; the exact request is saved under __marimo__/solveit.
Add code copies the answer's python blocks into cells. Hide marks a prompt and its
answer `ai:hide`. Stop ends a working Run; the answer keeps what it got so far.
`load_paper(url)` inserts an arXiv HTML paper as excerpt cells.
Code mode needs the document context set only by `marimo pair execute`; clicks relay.
The agent gets WebSearch/WebFetch, eight page tools and the user's &`fn` tools,
and authenticates with the Claude Code login (ANTHROPIC_API_KEY is removed).
"""

import ast
import asyncio
import contextlib
import dataclasses
import difflib
import html
import inspect
import io
import json
import os
import re
import sys
import time
import typing
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

import marimo as mo
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    StreamEvent,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    create_sdk_mcp_server,
    query,
    tool,
)

LIMIT = 2000
MARK = "<!-- ai:answer -->"
THINKING = "thinking…"   # first word of the progress line while Run works
TICK = 1.0               # seconds between progress updates
FAKE_ANSWER = "fake answer\n```python\nx = 1\n```"
BUILTIN_TOOLS = ["WebSearch", "WebFetch"]
CONTEXT_RULE = ("Context is only the cells above the prompt. Cells below exist but are not sent, "
                "so never call something missing because it is not above.")
MATH_RULE = "Both $...$ and \\(...\\) render in marimo. Never call either one wrong."
VISUAL_RULE = ("Show, do not only tell: when a picture explains better than words (a setup, rays or "
               "forces, the shape of a function, the steps of an argument, a comparison of cases), "
               "draw it. These render in your answer: LaTeX math in $...$, \\(...\\) and $$...$$; "
               "inline SVG with a viewBox, a width of at most 600 and <text> labels; ```mermaid "
               "blocks for flows and structures; markdown and HTML tables; HTML colour and boxes. "
               "LaTeX outside math (\\section, TikZ, tabular) does not render, so draw it as SVG or "
               "a table instead. Keep each picture small, label what matters, and say in words "
               "what it shows.")
POLYA_RULE = ("Keep Pólya's method in mind as a way of thinking (understand the problem, make a "
              "plan, carry it out, look back), not as steps to announce or headings to look for. "
              "Never ask which phase the user is in.")
CANDOR_RULE = ("Be candid. If the request is too broad, the plan has a flaw, or the user's reasoning "
               "or note is wrong, say so first, with the reason. Never open by agreeing or praising. "
               "When the user pushes back, check the argument: concede only the part that is "
               "correct and name it; if the user is wrong, say why.")
STYLE_RULE = ("Write plain, connected prose: no filler, no repetition, no long sentences and no "
              "clipped fragments. Concise is not brief: never drop a step, definition or check to "
              "save space.")
SYSTEM_PROMPT = "\n".join([
    "Answer the latest prompt directly. Do not list or summarise the cells above unless asked.",
    CONTEXT_RULE,
    MATH_RULE,
    POLYA_RULE,
    "The user learns by doing it themselves, in small steps. Give the smallest useful next step "
    "(one idea, one question, or a few lines of code), then stop so the user can take it. If the "
    "prompt asks several things, say so and answer the first; if it asks for a whole solution, "
    "program or notebook, say in one sentence that it would take the work away from the user and "
    "give the first step instead, unless the user has said they want the whole thing and why.",
    CANDOR_RULE,
    "Never propose page edits unless asked. Ask at most one clarifying question.",
    VISUAL_RULE,
    STYLE_RULE,
])
ANNOTATE_PROMPT = "\n".join([
    "Annotate the paper the way Petzold annotates Turing: line by line, nothing assumed.",
    "Explain the excerpt directly above the prompt, in its order. Do not jump ahead in the paper.",
    "Define every symbol and term the first time it appears, and say what it means here.",
    "If the excerpt relies on background not yet on the page, give that background first, "
    "briefly.",
    "Show every step of every derivation. Never write \"it follows that\" without the step.",
    "Where a claim can be checked with numbers, check it with a small example.",
    "Point out errors, gaps or unstated assumptions in the paper.",
    "Cells marked ## excerpt are text from the paper. A ## note may be the user's own writing or "
    "pasted paper text; judge from its content. If the cell directly above the prompt is the "
    "user's own writing, check it for mistakes and gaps instead of rewriting it.",
    "End with one question the reader should now be able to answer.",
    CONTEXT_RULE,
    MATH_RULE,
    POLYA_RULE,
    CANDOR_RULE,
    "Never propose page edits unless asked.",
    VISUAL_RULE,
    STYLE_RULE,
])
ANNOTATE_DEFAULT = "Annotate the excerpt directly above."
PROMPT_FUNCS = ("prompt", "annotate")
# The Run details block is one line of HTML at the end of an answer; it nests <details>,
# so it runs from its opening tag to the last </details> on that line.
DETAILS_RE = re.compile(r"\s*<details><summary>Run details[^\n]*</details>")
CELL_ARGS = {"read_cell": "i", "replace_in_cell": "i", "delete_cell": "i", "add_cell": "after",
             "sub_cells": "indices", "check_render": "indices"}   # page-tool args naming cells
PAPER_RE = re.compile(r"\s*<!-- paper: (\S+) -->\n?")
STATUS = "<!-- load_paper ai:hide -->"
CODE_STATUS = "<!-- add_code ai:hide -->"
HIDE_LINE = "# ai:hide"                                  # first line of a hidden prompt cell
HIDDEN_NOTE = "<!-- ai:hide --> _hidden from Claude_"    # first line of a hidden answer
SENT_DIR = os.path.join("__marimo__", "solveit")          # exact Run requests, per prompt cell
PROMPT_COLOR, ANSWER_COLOR, HIDDEN_COLOR = "success", "info", "neutral"   # mo.callout kinds
_prompts = {}  # prompt cell id -> (text, run, add-code, notebook filename, hide button)
_kinds = {}  # cell id -> "prompt", "annotate" or "paper" (load_paper; text is the url)
_tasks = set()  # strong references to running background tasks
_stop_buttons = {}  # prompt cell id -> its Stop button
_running = {}  # prompt cell id -> (Run task, its Progress), while a Run works
_options = {}  # prompt cell id -> agent options given to prompt()/annotate() as keyword arguments
SOLVEIT_OPTIONS = ("system_prompt", "tools", "mcp_servers", "allowed_tools",
                   "include_partial_messages")  # set by solveit; a Run depends on them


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


def _buttons(text, kind, options=None):
    """Record the calling cell as a prompt of kind, and return its Run, Stop, Add code and Hide buttons."""
    rc = _runtime()
    cell_id = rc.cell_id
    _options[cell_id] = dict(options or {})
    run = mo.ui.button(value=0, label="Run", on_click=lambda v: _click(cell_id, "run", v))
    stop = mo.ui.button(value=0, label="Stop", on_click=lambda v: _click(cell_id, "stop", v))
    _stop_buttons[cell_id] = stop
    add = mo.ui.button(value=0, label="Add code", on_click=lambda v: _click(cell_id, "add", v))
    label = "Show to Claude" if _hidden_now(rc, cell_id) else "Hide from Claude"
    hide = mo.ui.button(value=0, label=label, on_click=lambda v: _click(cell_id, "hide", v))
    _prompts[cell_id] = (text, run, add, getattr(rc, "filename", None), hide)
    _kinds[cell_id] = kind
    color = HIDDEN_COLOR if label == "Show to Claude" else PROMPT_COLOR
    return mo.hstack([run, stop, add, hide], justify="start").callout(color)


def _hidden_now(rc, cell_id):
    """Tell whether the running prompt cell starts with the hide line."""
    try:
        return rc.graph.cells[cell_id].code.startswith(HIDE_LINE + "\n")
    except Exception:
        return False


def prompt(text="", **options):
    """Record the calling cell's id, text and agent options; return its buttons."""
    return _buttons(text, "prompt", options)


def annotate(text="", **options):
    """Like prompt, but ask for a line-by-line annotation of the excerpt above the cell."""
    return _buttons(text, "annotate", options)


def check_options(options):
    """Return options checked against ClaudeAgentOptions (None ones dropped), or raise ValueError."""
    from pydantic import TypeAdapter, ValidationError

    names = [f.name for f in dataclasses.fields(ClaudeAgentOptions)]
    try:
        hints = typing.get_type_hints(ClaudeAgentOptions)
    except Exception:
        hints = {}
    checked = {}
    for name, value in options.items():
        if value is None and name not in SOLVEIT_OPTIONS and name in names:
            continue                                              # None: Claude Code's default
        if name in SOLVEIT_OPTIONS:
            raise ValueError(f"`{name}` is set by solveit and cannot be given to prompt()")
        if name not in names:
            close = difflib.get_close_matches(name, names, n=1)
            hint = f"; did you mean `{close[0]}`?" if close else ""
            raise ValueError(f"`{name}` is not a Claude Agent SDK option{hint}")
        try:
            adapter = TypeAdapter(hints.get(name, typing.Any))
        except Exception:
            checked[name] = value                                 # a type pydantic cannot check
            continue
        try:
            checked[name] = adapter.validate_python(value)
        except ValidationError:
            expected = str(hints[name]).replace("typing.", "")
            raise ValueError(f"`{name}={value!r}` is not valid; expected {expected}") from None
    return checked


def options_text(options):
    """Return the agent options of a Run as `name=value` pairs, or an empty string."""
    return ", ".join(f"{k}={v!r}" for k, v in options.items())


def load_paper(url):
    """Return a Load paper button that inserts the arXiv HTML paper at url below this cell."""
    rc = _runtime()
    cell_id = rc.cell_id
    load = mo.ui.button(value=0, label="Load paper", on_click=lambda v: _click(cell_id, "load", v))
    _prompts[cell_id] = (url, load, None, getattr(rc, "filename", None))
    _kinds[cell_id] = "paper"
    return load


def _click(cell_id, action, value):
    """Handle a button click: start the action, or relay it when code mode is unavailable."""
    if _has_document():
        _start(cell_id, action)
    else:
        _spawn(_relay(cell_id, action))
    return (value or 0) + 1


def _start(cell_id, action):
    """Start the Run, Stop, Add code, Hide or Load paper task for the cell cell_id."""
    actions = {"run": run_prompt, "add": add_code, "load": insert_paper, "hide": toggle_hide,
               "stop": stop_run}
    return _spawn(actions[action](cell_id))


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
    """Return the single top-level call in code (inside any `.callout(...)`), or None."""
    try:
        body = ast.parse(code).body
    except SyntaxError:
        return None
    if len(body) == 1 and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Call):
        call = body[0].value
        f = call.func                       # `<call>.callout(kind)` colours an output: unwrap it
        if isinstance(f, ast.Attribute) and f.attr == "callout" and isinstance(f.value, ast.Call):
            return f.value
        return call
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
    """Return the `prompt(...)`/`annotate(...)` call in code (True if unparsable), or None."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return True if re.search(r"(?<![\w.])(?:prompt|annotate)\(", code) else None
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id in PROMPT_FUNCS:
            return node
    return None


def _is_annotate(code):
    """Tell whether a prompt cell's source calls annotate rather than prompt."""
    call = _prompt_call(code)
    if isinstance(call, ast.Call):
        return call.func.id == "annotate"
    return bool(re.search(r"(?<![\w.])annotate\(", code))


def cell_kind(code):
    """Classify a cell source as 'answer', 'excerpt', 'note', 'prompt' or 'code'."""
    if MARK in code:
        return "answer"
    call = _parse_call(code)
    if call is not None and _is_md(call):
        return "excerpt" if PAPER_RE.match(_first_arg(code, call)) else "note"
    if _prompt_call(code) is not None:
        return "prompt"
    return "code"


def strip_details(text):
    """Remove the Run details block from answer text or source."""
    return DETAILS_RE.sub("", text)


def note_text(code):
    """Return the markdown text of a note, excerpt or answer, without marks or Run details."""
    call = _parse_call(code)
    text = _first_arg(code, call) if call is not None else code
    if PAPER_RE.match(text):
        return PAPER_RE.sub("", text, count=1)
    if MARK not in text:
        return text
    return _mermaid_back(strip_details(_answer_body(text)))


def _answer_body(text):
    """Return an answer cell's text without its mark and hidden note (Run details kept)."""
    text = text.replace(MARK + "\n", "", 1).replace(MARK, "", 1)
    if text.lstrip("\n").startswith(HIDDEN_NOTE):
        text = text.lstrip("\n")[len(HIDDEN_NOTE):].lstrip("\n")
    return text


def _source(cell):
    """Return a cell's source as the agent may see it (answers without Run details)."""
    return strip_details(cell.code) if cell_kind(cell.code) == "answer" else cell.code


def prompt_text(code):
    """Return the text argument of a prompt cell (positional or `text=`; other options ignored)."""
    call = _prompt_call(code)
    if not isinstance(call, ast.Call):
        return code
    args = call.args[:1] or [k.value for k in call.keywords if k.arg == "text"]
    if not args:
        return ""
    if isinstance(args[0], ast.Constant) and isinstance(args[0].value, str):
        return args[0].value
    return ast.get_source_segment(code, args[0]) or ""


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
    if kind in ("answer", "excerpt", "note"):
        return f"## {kind}\n{note_text(cell.code)}"
    if kind == "prompt" and _is_annotate(cell.code):
        return f"## annotate\n{prompt_text(cell.code) or ANNOTATE_DEFAULT}"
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


def context_cells(ctx, cell_id):
    """Return the cells sent as context: every cell above cell_id without `ai:hide`."""
    cells = []
    for cell in ctx.cells.values():
        if cell.id == cell_id:
            return cells
        if "ai:hide" not in cell.code:
            cells.append(cell)
    raise ValueError(f"prompt cell {cell_id} is not on the page")


def build_context(ctx, cell_id, text, kind="prompt"):
    """Build the agent's context: every visible cell above cell_id, then the current prompt."""
    parts = [describe(cell) for cell in context_cells(ctx, cell_id)]
    if kind == "annotate" and not text.strip():
        text = ANNOTATE_DEFAULT
    parts.append("## current prompt\n" + inject(text, ctx.globals))
    return "\n\n".join(parts)


def tool_names(text):
    """Return the function names exposed with &`f` or &`[f, g]` in text."""
    names = []
    for group in re.findall(r"&`\[?([^`\]]*)\]?`", text):
        names += [n.strip() for n in group.split(",") if n.strip()]
    return list(dict.fromkeys(names))


def _param_type(fn, p):
    """Return the type hint of parameter p of fn, or Any when it has none or it cannot be read."""
    try:
        hints = typing.get_type_hints(fn)
    except Exception:
        hints = {}
    hint = hints.get(p.name, p.annotation)
    return typing.Any if hint is p.empty or isinstance(hint, str) else hint


def _field(hint):
    """Return (JSON schema, pydantic adapter or None) for a type hint; None when it has no data form."""
    from pydantic import TypeAdapter
    try:
        adapter = TypeAdapter(hint)
        return adapter.json_schema(), adapter
    except Exception:
        name = getattr(hint, "__name__", repr(hint))
        return {"description": f"a Python {name}; it has no data form, send its closest plain data"}, None


def user_tool(name, fn):
    """Wrap any global function as an agent tool: its signature becomes the input schema."""
    if not callable(fn) or isinstance(fn, type):
        raise ValueError(f"`{name}` is not a function")
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError) as e:
        raise ValueError(f"cannot read the parameters of `{name}`: {e}") from e
    props, required, adapters, defs = {}, [], {}, {}
    for p in sig.parameters.values():
        hint = _param_type(fn, p)
        if p.kind == p.VAR_POSITIONAL:
            hint = list[hint]
        elif p.kind == p.VAR_KEYWORD:
            hint = dict[str, hint]
        schema, adapters[p.name] = _field(hint)
        defs.update(schema.pop("$defs", {}))
        props[p.name] = schema
        if p.default is p.empty and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            required.append(p.name)
    input_schema = {"type": "object", "properties": props, "required": required}
    if defs:
        input_schema["$defs"] = defs
    doc = inspect.getdoc(fn) or f"Python function {name}{sig}"

    async def handler(args):
        """Convert Claude's arguments to the declared types, call the function, return text."""
        values = {}
        for k, v in args.items():
            try:
                values[k] = adapters[k].validate_python(v) if adapters.get(k) else v
            except Exception as e:
                return _reply(f"invalid arguments for {name}{sig}: `{k}`: {e}")
        positional, keywords = [], {}
        for p in sig.parameters.values():
            if p.name not in values:
                continue
            if p.kind == p.POSITIONAL_ONLY:
                positional.append(values[p.name])
            elif p.kind == p.VAR_POSITIONAL:
                positional += list(values[p.name])
            elif p.kind == p.VAR_KEYWORD:
                keywords.update(values[p.name])
            else:
                keywords[p.name] = values[p.name]
        try:
            result = fn(*positional, **keywords)
            if inspect.isawaitable(result):
                result = await result
            result = str(result)
        except Exception as e:
            result = f"{type(e).__name__}: {e}"
        return _reply(result)

    return tool(name, doc, input_schema)(handler)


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


MERMAID_RE = re.compile(r"^[ \t]*```[ \t]*mermaid[ \t]*\n(.*?)^[ \t]*```[ \t]*$", re.M | re.S)
MERMAID_HTML_RE = re.compile(r"<marimo-mermaid data-diagram='([^']*)'></marimo-mermaid>")
FENCE_RE = re.compile(r"^[ \t]*(```|~~~)[^\n]*\n.*?^[ \t]*\1[ \t]*$", re.M | re.S)
SVG_RE = re.compile(r"[ \t]*<svg\b.*?</svg>", re.S | re.I)


def _flat_svg(m):
    """Return an SVG block as markdown keeps it whole: no blank or indented lines, `$` escaped."""
    lines = [ln.strip() for ln in m.group(0).splitlines() if ln.strip()]
    return "\n".join(lines).replace("$", "&#36;")


def visuals(text):
    """Make the pictures in an answer render: mermaid blocks become diagrams, SVG is kept whole."""
    text = MERMAID_RE.sub(lambda m: mo.mermaid(m.group(1).strip("\n")).text, text)
    parts, last = [], 0
    for fence in FENCE_RE.finditer(text):                         # SVG shown as code stays code
        parts += [SVG_RE.sub(_flat_svg, text[last:fence.start()]), fence.group(0)]
        last = fence.end()
    return "".join(parts) + SVG_RE.sub(_flat_svg, text[last:])


def _mermaid_back(text):
    """Turn marimo mermaid elements back into ```mermaid blocks, as Claude wrote them."""
    def block(m):
        """Return the ```mermaid block for one element, or the element if it cannot be read."""
        try:
            return f"```mermaid\n{json.loads(html.unescape(m.group(1)))}\n```"
        except ValueError:
            return m.group(0)
    return MERMAID_HTML_RE.sub(block, text)


def answer_source(text, hidden=False):
    """Return the source of an answer cell holding text, coloured, marked hidden if asked."""
    body = f"{MARK}\n{HIDDEN_NOTE}\n\n{text}" if hidden else f"{MARK}\n{text}"
    return f'{md_source(body)}.callout("{HIDDEN_COLOR if hidden else ANSWER_COLOR}")'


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
        source = answer_source(text, cells[i].code.startswith(HIDE_LINE + "\n"))
        if below is not None and cell_kind(below.code) == "answer":
            ctx.edit_cell(below.id, code=source, hide_code=True)
            target = below.id
        else:
            target = ctx.create_cell(source, after=cell_id, hide_code=True)
        ctx.run_cell(target)


async def toggle_hide(cell_id):
    """Hide the prompt in cell_id and its answer from Claude, or show them again."""
    async with _edit() as ctx:
        cells = _cells(ctx)
        i = _index(cells, cell_id)
        code = cells[i].code
        hide = not code.startswith(HIDE_LINE + "\n")
        ctx.edit_cell(cell_id, code=f"{HIDE_LINE}\n{code}" if hide
                      else code[len(HIDE_LINE) + 1:])
        ctx.run_cell(cell_id)                                     # updates the button label
        below = cells[i + 1] if i + 1 < len(cells) else None
        if below is not None and cell_kind(below.code) == "answer":
            call = _parse_call(below.code)
            body = _answer_body(_first_arg(below.code, call) if call is not None else below.code)
            ctx.edit_cell(below.id, code=answer_source(body, hide), hide_code=True)
            ctx.run_cell(below.id)


def _esc(text):
    """Escape text for one line of the Run details HTML block."""
    return html.escape(str(text)).replace("\r", "").replace("\n", " \u23ce ")


def _pre(text):
    """Escape text for a <pre> block that must stay on one line of HTML."""
    return (html.escape(str(text)).replace("\r", "").replace("\n", "&#10;")
            .replace("$", "&#36;"))


def _first_line(cell):
    """Return the first non-empty line a reader sees in cell (its text, not its wrapper)."""
    kind = cell_kind(cell.code)
    text = note_text(cell.code) if kind in ("answer", "excerpt", "note") else (
        prompt_text(cell.code) if kind == "prompt" else cell.code)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("<!--")]
    return lines[0] if lines else ""


def cell_refs(name, args):
    """Return (index, cell id, first line) for each cell a page-tool call names, as the page is now."""
    key = CELL_ARGS.get(name)
    value = args.get(key) if key and isinstance(args, dict) else None
    indices = value if isinstance(value, list) else [value]
    try:
        cells = _cells(_context())
    except Exception:
        return []
    return [(i, cells[i].id, _first_line(cells[i])) for i in indices
            if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(cells)]


def _steps_html(events, calls):
    """Return the agent's steps as one line of HTML: its text, and each tool call (folded result)."""
    items = []
    for event in events:
        if event[0] == "text":
            items.append(f"<li><em>Claude:</em> {_esc(event[1][:LIMIT])}</li>")
            continue
        name, args, result = calls[event[1]]
        call = f"{name}({json.dumps(args, ensure_ascii=False)})"
        links = "".join(f' \u2192 <a href="#cell-{_esc(cid)}">cell {i}: {_esc(line[:60])}</a>'
                        for i, cid, line in event[2])
        body = _pre(result[:LIMIT]) if result else "(waiting for the result)"
        items.append(f"<li><details><summary><code>{_esc(call)}</code>{links}</summary>"
                     f"<pre>{body}</pre></details></li>")
    return "<ol>" + "".join(items) + "</ol>" if items else ""


def _summary(calls, seconds, meta):
    """Return the one-line summary of a Run: turns, tool calls, time, model, tokens, cost."""
    parts = ["Run details"]
    if meta.get("turns"):
        parts.append(f"{meta['turns']} turns")
    parts += [f"{len(calls)} tool calls", f"{seconds:.1f} s"]
    if meta.get("model"):
        parts.append(meta["model"])
    usage = meta.get("usage") or {}
    if usage:
        sent = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                                "cache_read_input_tokens"))
        parts.append(f"{sent:,} tokens in, {usage.get('output_tokens') or 0:,} out")
    if meta.get("cost") is not None:
        parts.append(f"USD {meta['cost']:.3f}")
    return " \u00b7 ".join(parts)


def run_details(sent, calls, seconds, saved=None, progress=None, trace=None):
    """Return the collapsed Run details block: totals, what was sent, and every step in order."""
    items = [f"Sent: {sent[0]} cells, {sent[1]} characters" if sent
             else "Sent: nothing (the agent was not called)"]
    if saved:
        items.append(f"Exact text sent: {_esc(saved)}")
    if trace:
        items.append(f"Full trace: {_esc(trace)}")
    if progress is not None and progress.options:
        items.append(f"Options: {_esc(options_text(progress.options)).replace('$', '&#36;')}")
    if not calls:
        items.append("Tool calls: none")
    events = progress.events if progress is not None else [("tool", k, []) for k in range(len(calls))]
    meta = progress.meta if progress is not None else {}
    return (f"<details><summary>{_esc(_summary(calls, seconds, meta))}</summary><ul>"
            + "".join(f"<li>{i}</li>" for i in items) + "</ul>"
            + _steps_html(events, calls) + "</details>")


class Progress:
    """Everything the agent does in a Run, in order: its text, tool calls with results, totals."""

    def __init__(self, label=THINKING):
        """Start the clock; label is the first word of the progress line."""
        self.label, self.start = label, time.monotonic()
        self.calls = []      # [name, args, result] per tool call (shared with ask)
        self.events = []     # ("text", text) or ("tool", index into calls, cell refs)
        self.text = ""       # the message being streamed now
        self.meta = {}       # model, turns, usage, cost
        self.stopped = False  # set by Stop
        self.options = {}     # agent options given to the prompt

    def add_text(self, text):
        """Record a finished piece of the agent's text; the stream starts over."""
        if text.strip():
            self.events.append(("text", text.strip()))
        self.text = ""

    def step(self, index, refs=()):
        """Record tool call number index, with the cells it names."""
        self.events.append(("tool", index, list(refs)))

    def event(self, event):
        """Take one raw API stream event: text deltas build the message being written."""
        if event.get("type") == "message_start":
            self.text = ""
        elif event.get("type") == "content_block_delta":
            delta = event.get("delta") or {}
            if delta.get("type") == "text_delta":
                self.text += delta.get("text", "")

    def finish(self, answer):
        """Drop the final text from the steps when it is the answer itself."""
        if self.events and self.events[-1] == ("text", answer.strip()):
            self.events.pop()
        self.text = ""

    def render(self):
        """Return the progress as markdown: time, every step so far, the text being written."""
        parts = [f"_{self.label} {int(time.monotonic() - self.start)} s_"]
        steps = _steps_html(self.events, self.calls)
        if steps:
            parts.append(steps)
        if self.text:
            parts.append(self.text)
        return "\n\n".join(parts)

    def record(self):
        """Return the full trace as plain data (untruncated), for the trace file."""
        steps = [{"text": e[1]} if e[0] == "text" else
                 {"tool": self.calls[e[1]][0], "args": self.calls[e[1]][1],
                  "result": self.calls[e[1]][2],
                  "cells": [{"index": i, "id": c, "first_line": ln} for i, c, ln in e[2]]}
                 for e in self.events]
        return {"meta": self.meta, "options": self.options, "steps": steps}


async def _show_progress(write, progress, last, stop):
    """Write progress.render() every TICK seconds when it changed, until stop is set."""
    while not stop.is_set():
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), TICK)
        text = progress.render()
        if text != last and not stop.is_set():
            try:
                await write(text)
            except Exception as e:     # e.g. the cell was deleted; the final write reports it
                print(f"solveit: progress display stopped: {e}", file=sys.stderr)
                return
            last = text


@contextlib.asynccontextmanager
async def _showing(write, progress):
    """Show progress with write now and while the block runs; stop before the block's result."""
    first = progress.render()
    await write(first)
    stop = asyncio.Event()
    task = asyncio.get_running_loop().create_task(_show_progress(write, progress, first, stop))
    try:
        yield progress
    finally:
        stop.set()
        await task


def _save(cell_id, name, text):
    """Write text to SENT_DIR/name next to the notebook of cell_id; return the path or why not."""
    filename = _prompts[cell_id][3]
    if not filename:
        return None
    try:
        root = os.path.dirname(os.path.abspath(filename))
        path = os.path.join(root, SENT_DIR, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return os.path.relpath(path, root)
    except OSError as e:
        return f"not saved ({e})"


def save_sent(cell_id, system, tools, context, options=None):
    """Save the exact request of a Run next to the notebook; return the path or why it failed."""
    names = BUILTIN_TOOLS + list(PAGE_TOOLS) + [t.name for t in tools]
    extra = f"# Options\n\n{options_text(options)}\n\n" if options else ""
    return _save(cell_id, f"sent-{cell_id}.md",
                 f"# System prompt\n\n{system}\n\n# Tools\n\n{', '.join(names)}\n\n"
                 f"{extra}# Message\n\n{context}\n")


def save_trace(cell_id, progress, answer):
    """Save the full trace of a Run (every step, untruncated) as JSON next to the notebook."""
    data = progress.record() | {"answer": answer}
    return _save(cell_id, f"trace-{cell_id}.json",
                 json.dumps(data, ensure_ascii=False, indent=1, default=str) + "\n")


async def run_prompt(cell_id):
    """Run the prompt in cell_id: live progress, context, agent call, answer and Run details."""
    start, sent, calls, saved, progress = time.monotonic(), None, [], None, Progress()
    task = asyncio.current_task()
    _running[cell_id] = (task, progress)                          # lets Stop find this Run
    try:
        async with _showing(lambda t: write_answer(cell_id, t), progress):
            ctx = _context()
            text, kind = _prompts[cell_id][0], _kinds.get(cell_id, "prompt")
            progress.options = check_options(_options.get(cell_id, {}))
            context = build_context(ctx, cell_id, text, kind)
            tools = user_tools(text, ctx.globals)
            sent = (len(context_cells(ctx, cell_id)), len(context))
            system = ANNOTATE_PROMPT if kind == "annotate" else SYSTEM_PROMPT
            saved = save_sent(cell_id, system, tools, context, progress.options)
            answer = await ask(context, tools, calls, system, progress)
    except asyncio.CancelledError:
        _unregister(cell_id, task)
        if not progress.stopped:
            raise                                                 # not Stop: let it cancel
        task.uncancel()
        answer = _stopped_text(progress, start)
    except Exception as e:
        answer = f"**Error:** {e}"
    _unregister(cell_id, task)
    trace = save_trace(cell_id, progress, answer) if sent else None
    answer = visuals(answer)
    details = run_details(sent, calls, time.monotonic() - start, saved, progress, trace)
    await write_answer(cell_id, f"{answer.rstrip()}\n\n{details}")


def _unregister(cell_id, task):
    """Forget the running Run of cell_id, if it is task (a newer Run keeps its entry)."""
    if _running.get(cell_id, (None,))[0] is task:
        del _running[cell_id]


def _stopped_text(progress, start):
    """Return the answer of a stopped Run: the text written so far and a note that it stopped."""
    note = f"**Stopped by you after {time.monotonic() - start:.0f} s.**"
    partial = progress.text.strip()
    return f"{partial}\n\n{note}" if partial else note


async def stop_run(cell_id):
    """Stop the Run of the prompt in cell_id, if one is working; the Run then writes what it has."""
    task, progress = _running.get(cell_id, (None, None))
    if task is None or task.done() or progress.stopped:
        return
    progress.stopped = True
    progress.label = "stopping\u2026"                        # shown until Claude Code has shut down
    task.cancel()


def code_blocks(text):
    """Return the fenced code blocks in text whose language tag is python or absent."""
    pattern = r"^[ \t]*```[ \t]*([^\s`]*)[^\n]*\n(.*?)^[ \t]*```[ \t]*$"
    return [body.rstrip("\n") for lang, body in re.findall(pattern, text, re.M | re.S)
            if lang.lower() in ("", "python")]


async def add_code(cell_id):
    """Copy the python blocks of the answer below cell_id into new cells (not run), or say why not."""
    async with _context(skip_staleness_check=True, skip_validation=True) as ctx:
        cells = _cells(ctx)
        i = _index(cells, cell_id)
        answer = None
        if i + 1 < len(cells) and cell_kind(cells[i + 1].code) == "answer":
            answer, i = note_text(cells[i + 1].code), i + 1
        anchor = cells[i].id
        if i + 1 < len(cells) and CODE_STATUS in cells[i + 1].code:
            ctx.delete_cell(cells[i + 1].id)          # an old Add code message
        blocks = code_blocks(answer or "")
        after = anchor
        for code in blocks:
            after = ctx.create_cell(code, after=after, hide_code=False)
    if answer is None:
        reason = "There is no answer yet. Click **Run** first."
    elif answer.startswith(f"_{THINKING}"):
        reason = "Run is still working. Click **Add code** when the answer is there."
    elif not blocks:
        reason = "This answer has no python code block, so there is nothing to add."
    else:
        return
    await _code_status(anchor, reason)


async def _code_status(anchor, text):
    """Write the Add code message cell (hidden from the agent) directly below anchor."""
    async with _edit() as ctx:
        cid = ctx.create_cell(md_source(f"{CODE_STATUS}\n{text}"), after=anchor, hide_code=True)
        ctx.run_cell(cid)


# ---------------------------------------------------------------- load_paper


def arxiv_url(source):
    """Return the arXiv HTML URL for an arXiv id or abs/pdf/html link; other URLs unchanged."""
    s = str(source).strip()
    m = re.fullmatch(r"(?:https?://)?(?:www\.|export\.)?arxiv\.org/(?:abs|pdf|html)/"
                     r"([^\s?#]+?)(?:\.pdf)?/?", s)
    if m:
        return f"https://arxiv.org/html/{m.group(1)}"
    if re.fullmatch(r"\d{4}\.\d{4,5}(?:v\d+)?", s):
        return f"https://arxiv.org/html/{s}"
    if re.match(r"https?://\S+$", s):
        return s
    raise ValueError(f"not an arXiv id or URL: {s!r}")


def _fetch(url):
    """Download url; return (final url, page text)."""
    req = urllib.request.Request(url, headers={"User-Agent": "solveit"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.geturl(), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ValueError(f"{url} was not found (HTTP 404). arXiv has HTML only for papers "
                             "it could convert; check the paper's page for an HTML link") from e
        raise ValueError(f"{url}: HTTP {e.code} {e.reason}") from e


_SKIP_TAGS = {"script", "style", "nav", "header", "footer", "head", "button"}
_SKIP_CLASSES = {"ltx_authors", "ltx_page_navbar", "ltx_TOC", "ltx_dates", "ltx_page_footer",
                 "ltx_page_header", "ltx_note_mark", "ltx_tag_note"}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source",
         "track", "wbr"}
_ROW = "\x1e"  # ends a table row inside a paragraph buffer
_HEADING = {"h1": "#", "h2": "##", "h3": "###", "h4": "####", "h5": "####", "h6": "###"}


def _squash(text):
    """Collapse runs of whitespace to one space and strip the ends."""
    return re.sub(r"\s+", " ", text).strip()


class _PaperParser(HTMLParser):
    """Turn arXiv (LaTeXML) HTML into markdown blocks: one per paragraph, equation, figure."""

    def __init__(self, base):
        """Start an empty parse; base resolves relative image links."""
        super().__init__(convert_charrefs=True)
        self.base, self.blocks, self.prefix = base, [], ""
        self.stack = []        # (tag, roles) of open elements
        self.skip = 0          # > 0 inside skipped elements and math
        self.buf = None        # parts of the paragraph or caption being read
        self.head = None       # [markup, parts] of the heading being read
        self.eq = None         # rows [{"math": [...], "tag": [...]}] of the equation being read
        self.eq_tag = False    # inside an equation number
        self.item_tag = None   # parts of a list item's label
        self.bib = None        # entries (lists of parts) of the bibliography
        self.figs = []         # image urls of each open figure
        self.doc = 0           # > 0 inside the paper (<article class="ltx_document">)

    def emit(self, text):
        """Add one block, prefixed with any pending headings or labels."""
        text = (self.prefix + text).strip()
        self.prefix = ""
        if text:
            self.blocks.append(text)

    def math(self, attrs):
        """Place one math element's LaTeX where the reader currently is."""
        latex = _squash(re.sub(r"\\lx@nobreakspace\s*", "~", attrs.get("alttext") or ""))
        if (len(latex) - len(latex.rstrip("\\"))) % 2:
            latex = latex[:-1].rstrip()  # a trailing control space "\ " would escape the closing $
        if self.eq is not None:
            if not self.eq:
                self.eq.append({"math": [], "tag": []})
            self.eq[-1]["math"].append(latex)
            return
        text = f"$${latex}$$" if attrs.get("display") == "block" else f"${latex}$"
        if self.head is not None:
            self.head[1].append(text)
        elif self.bib is not None:
            if self.bib:
                self.bib[-1].append(text)
        elif self.buf is not None:
            self.buf.append(text)

    def handle_starttag(self, tag, attrs):
        """Open an element and start whatever it begins (paragraph, heading, equation...)."""
        attrs = dict(attrs)
        cls = set((attrs.get("class") or "").split())
        roles = set()
        if tag == "article" and "ltx_document" in cls:
            self.doc += 1
            roles.add("doc")
        elif self.skip or tag in _SKIP_TAGS or cls & _SKIP_CLASSES:
            roles.add("skip")
        elif tag == "math":
            self.math(attrs)
            roles.add("skip")
        elif tag == "table" and cls & {"ltx_equation", "ltx_equationgroup"}:
            if self.eq is None:
                self.eq = []
                roles.add("eq")
        elif self.eq is not None:
            if tag == "tr":
                self.eq.append({"math": [], "tag": []})
            elif "ltx_tag_equation" in cls:
                self.eq_tag = True
                roles.add("eq_tag")
        elif tag in _HEADING and "ltx_title" in cls:
            runin = "ltx_runin" in cls
            self.head = ["**" if runin else _HEADING[tag], []]
            roles.add("head")
        elif tag == "section" and "ltx_bibliography" in cls:
            self.bib = []
            roles.add("bib")
        elif self.bib is not None:
            if tag == "li":
                self.bib.append([])
            elif "ltx_bibblock" in cls and self.bib:
                self.bib[-1].append(" ")
        elif "ltx_tag_item" in cls:
            self.item_tag = []
            roles.add("item_tag")
        elif tag == "figure":
            self.figs.append([])
            roles.add("fig")
        elif tag in ("img", "object") and self.figs:
            src = attrs.get("src") or attrs.get("data")
            if src:
                self.figs[-1].append(urllib.parse.urljoin(self.base, src))
        elif tag in ("p", "figcaption") and self.buf is None:
            self.buf = []
            roles.add("caption" if tag == "figcaption" else "p")
        elif tag == "table" and "ltx_tabular" in cls and self.buf is None:
            self.buf = []
            roles.add("p")
        elif "ltx_note_content" in cls and self.buf is not None:
            self.buf.append(" (Footnote: ")
            roles.add("note")
        elif tag == "br" and self.buf is not None:
            self.buf.append(" ")
        if tag in _VOID:
            return
        if "skip" in roles:
            self.skip += 1
        self.stack.append((tag, roles))

    def handle_endtag(self, tag):
        """Close tag (and anything left open inside it)."""
        if not any(t == tag for t, _ in self.stack):
            return
        while self.stack:
            t, roles = self.stack.pop()
            self.finish(t, roles)
            if t == tag:
                return

    def finish(self, tag, roles):
        """Finish whatever the closing element started."""
        if "skip" in roles:
            self.skip -= 1
        if "doc" in roles:
            self.doc -= 1
        if "eq_tag" in roles:
            self.eq_tag = False
        if "eq" in roles:
            lines = []
            for row in self.eq:
                if any(row["math"]):
                    num = _squash("".join(row["tag"])).strip("()")
                    tag_tex = f" \\tag{{{num}}}" if num else ""
                    lines.append(f"$${' '.join(row['math'])}{tag_tex}$$")
            self.eq = None
            self.emit("\n\n".join(lines))
        if "head" in roles:
            markup, parts = self.head
            self.head = None
            text = _squash("".join(parts))
            if text and markup == "**":
                self.prefix += f"**{text}** "
            elif text:
                self.prefix += f"{markup} {text}\n\n"
        if "item_tag" in roles:
            label = _squash("".join(self.item_tag))
            self.item_tag = None
            self.prefix += "- " if label in ("•", "∙", "-", "") else f"{label} "
        if "bib" in roles:
            entries = [_squash("".join(e)) for e in self.bib]
            self.bib = None
            self.emit("\n".join(f"- {e}" for e in entries if e))
        if "note" in roles and self.buf is not None:
            self.buf.append(") ")
        if tag in ("td", "th") and self.buf is not None and not self.eq:
            self.buf.append(" | ")
        if tag == "tr" and self.buf is not None and self.eq is None:
            self.buf.append(_ROW)
        if "p" in roles:
            text, self.buf = "".join(self.buf), None
            lines = [_squash(line) for line in text.split(_ROW)]
            self.emit("\n".join(line for line in lines if line.strip("| ")))
        if "caption" in roles:
            text, self.buf = _squash("".join(self.buf)), None
            images = self.figs[-1] if self.figs else []
            pics = "\n\n".join(f"![]({u})" for u in images)
            if self.figs:
                self.figs[-1] = []
            self.emit(f"{pics}\n\n*{text}*" if pics else f"*{text}*")
        if "fig" in roles:
            self.figs.pop()

    def handle_data(self, data):
        """Route text to the heading, label, equation number, bibliography or paragraph."""
        if self.skip or not self.doc:
            return
        if self.eq is not None:
            if self.eq_tag and self.eq:
                self.eq[-1]["tag"].append(data)
            return
        data = data.replace("$", r"\$")
        if self.head is not None:
            self.head[1].append(data)
        elif self.item_tag is not None:
            self.item_tag.append(data)
        elif self.bib is not None:
            if self.bib:
                self.bib[-1].append(data)
        elif self.buf is not None:
            self.buf.append(data)


def paper_blocks(page, url):
    """Split an arXiv HTML page into markdown blocks: paragraphs, equations, figures, references."""
    if "ltx_" not in page:
        raise ValueError(f"{url} is not an arXiv HTML (LaTeXML) page")
    parser = _PaperParser(url)
    parser.feed(page)
    parser.close()
    for tag, roles in reversed(parser.stack):
        parser.finish(tag, roles)
    parser.emit("")
    if not parser.blocks:
        raise ValueError(f"no paper text found at {url}")
    title = parser.blocks[0]
    if title.startswith("# "):
        first_line, _, rest = title.partition("\n\n")
        parser.blocks[0] = f"{first_line}\n\n<{url}>" + (f"\n\n{rest}" if rest else "")
    return parser.blocks


def excerpt_source(url, text):
    """Return the source of an excerpt cell holding text from the paper at url."""
    return md_source(f"<!-- paper: {url} -->\n{text}")


async def _paper_status(cell_id, text):
    """Write a status note (hidden from the agent) directly below the load_paper cell."""
    async with _edit() as ctx:
        cells = _cells(ctx)
        i = _index(cells, cell_id)
        below = cells[i + 1] if i + 1 < len(cells) else None
        source = md_source(f"{STATUS}\n{text}")
        if below is not None and STATUS in below.code:
            ctx.edit_cell(below.id, code=source, hide_code=True)
            target = below.id
        else:
            target = ctx.create_cell(source, after=cell_id, hide_code=True)
        ctx.run_cell(target)


async def insert_paper(cell_id):
    """Fetch the paper of the load_paper cell cell_id and insert its excerpts below it."""
    try:
        url = arxiv_url(_prompts[cell_id][0])
        mark = f"<!-- paper: {url} -->"
        loaded = sum(mark in c.code for c in _cells(_context()))
        if loaded:
            raise ValueError(f"this paper is already on the page ({loaded} excerpt cells). "
                             "Delete them to load it again")
        base, page = await asyncio.to_thread(_fetch, url)
        blocks = paper_blocks(page, base)
    except Exception as e:
        await _paper_status(cell_id, f"**load_paper failed:** {e}")
        return
    async with _edit() as ctx:
        cells = _cells(ctx)
        i = _index(cells, cell_id)
        if i + 1 < len(cells) and STATUS in cells[i + 1].code:
            ctx.delete_cell(cells[i + 1].id)
        after = cell_id
        for text in blocks:
            after = ctx.create_cell(excerpt_source(url, text), after=after, hide_code=True)
            ctx.run_cell(after)


# ---------------------------------------------------------------- page tools


def read_cell(i: int) -> str:
    """Return cell i's source, plus its output if it is a code cell (hidden cells withheld)."""
    cell = _cells(_context())[i]
    if "ai:hide" in cell.code:
        return f"cell {i} is hidden from you (ai:hide)"
    if cell_kind(cell.code) == "code":
        return _cut(f"{cell.code}\n## output\n{_output_text(cell)}")
    return _cut(_source(cell))


def find_cells(pattern: str) -> str:
    """Return `index: first matching line` for each visible cell whose source matches pattern."""
    rx, lines = re.compile(pattern), []
    for i, cell in enumerate(_cells(_context())):
        if "ai:hide" in cell.code:
            continue
        code = _source(cell)
        hit = next((line for line in code.splitlines() if rx.search(line)), None)
        if hit is None and rx.search(code):
            hit = code.splitlines()[0] if code else ""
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
                        after=cells[after].id, hide_code=kind == "note")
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
        if cell_kind(code) not in ("note", "excerpt", "answer"):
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


def agent_options(user_fns, system_prompt=SYSTEM_PROMPT, extra=None):
    """Build the agent options: system prompt, tools, tool servers, and the prompt's options."""
    servers = {"page": create_sdk_mcp_server(name="page", tools=[page_tool(n) for n in PAGE_TOOLS])}
    allowed = BUILTIN_TOOLS + [f"mcp__page__{n}" for n in PAGE_TOOLS]
    if user_fns:
        servers["user"] = create_sdk_mcp_server(name="user", tools=user_fns)
        allowed += [f"mcp__user__{t.name}" for t in user_fns]
    return ClaudeAgentOptions(system_prompt=system_prompt, tools=list(BUILTIN_TOOLS),
                              mcp_servers=servers, allowed_tools=allowed,
                              include_partial_messages=True, **(extra or {}))


def _result_text(block):
    """Return the text of a tool result block."""
    content = block.content
    if isinstance(content, list):
        content = "\n".join(c.get("text", json.dumps(c)) if isinstance(c, dict) else str(c)
                            for c in content)
    text = "" if content is None else str(content)
    return f"error: {text}" if block.is_error else text


def _tool_name(name):
    """Return a tool name without its `mcp__<server>__` prefix."""
    return re.sub(r"^mcp__[^_]+__", "", name)


async def ask(context, user_fns=(), calls=None, system_prompt=SYSTEM_PROMPT, progress=None):
    """Ask Claude in a new session; return the result, append tool calls, feed progress."""
    calls = [] if calls is None else calls
    if os.environ.get("SOLVEIT_FAKE_AGENT") == "1":
        return FAKE_ANSWER
    os.environ.pop("ANTHROPIC_API_KEY", None)  # the SDK passes os.environ on; use the login
    answer, pending = "", {}
    if progress is not None:
        progress.calls = calls
    options = agent_options(list(user_fns), system_prompt,
                            progress.options if progress is not None else None)
    async for message in query(prompt=context, options=options):
        if isinstance(message, AssistantMessage):
            top = message.parent_tool_use_id is None
            if progress is not None and message.model:
                progress.meta.setdefault("model", message.model)
            for block in message.content:
                if isinstance(block, TextBlock) and progress is not None and top:
                    progress.add_text(block.text)
                if isinstance(block, ToolUseBlock):
                    name = _tool_name(block.name)
                    pending[block.id] = len(calls)
                    calls.append([name, block.input, ""])
                    if progress is not None:
                        progress.step(len(calls) - 1, cell_refs(name, block.input))
        elif isinstance(message, StreamEvent):
            if progress is not None and message.parent_tool_use_id is None:
                progress.event(message.event)
        elif isinstance(message, UserMessage) and isinstance(message.content, list):
            for block in message.content:
                if isinstance(block, ToolResultBlock) and block.tool_use_id in pending:
                    calls[pending[block.tool_use_id]][2] = _result_text(block)
        elif isinstance(message, ResultMessage):
            if message.is_error:
                raise RuntimeError(message.result or "the agent returned an error")
            answer = message.result or ""
            if progress is not None:
                progress.meta.update(turns=message.num_turns, cost=message.total_cost_usd,
                                     usage=message.usage or {})
                progress.finish(answer)
    return answer
