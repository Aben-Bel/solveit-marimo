# Specification: marimo Problem-Solving Template

## 1. Scope

This document specifies a template folder for solving problems in a marimo notebook with an AI assistant. A user copies the folder once per problem. The notebook is structured around Pólya's four phases of problem solving: understand the problem, make a plan, carry out the plan, look back. A prompt cell sends the content of the page above it to Claude through the Claude Agent SDK, and the answer is inserted into the notebook as an editable markdown cell. The same notebook can be used to read a paper the way Petzold reads Turing in *The Annotated Turing*: the paper is loaded as excerpt cells, and an annotate cell under an excerpt asks for a line-by-line annotation of it.

## 2. Principles

1. **Shared context.** The assistant receives every cell above the prompt: notes, code, code output and earlier answers.
2. **Rebuilt context.** The context is rebuilt from the page on every run. If the user edits or deletes an answer, the assistant's next run sees the change.
3. **Small steps.** The assistant supports one small, verifiable step at a time and does not give a full solution unless the user asks for one. An annotation explains the paper's own derivations in full; that is not a solution to the user's problem.
4. **Verification.** The assistant checks the result of any change it makes before it reports that the change is done.

## 3. Deliverable

```
solveit-template/
  README.md
  pyproject.toml      # also [tool.marimo.runtime] auto_instantiate = true
  .gitignore          # .venv/, __marimo__/
  solveit.py          # all production code
  dialog.py           # starter notebook
  tests/
```

## 4. Requirements on the implementation

1. All production code is in `solveit.py`. No functionality beyond this specification.
2. `solveit.py` begins with a module docstring of at most 15 lines that describes the design. Every function has a one-line docstring.
3. Tests are unlimited in number. Unit tests mock the notebook interface and the agent, so they never call the model.
4. The environment is managed with `uv`, using a project-local `.venv` and Python 3.11 or newer.
5. Dependencies are pinned exactly: `marimo==0.26.1` and `claude-agent-sdk==0.2.190`. Development dependencies: `pytest`, `pytest-asyncio` and `playwright`. The marimo version must not be changed, because section 10.1 relies on an internal marimo API.
6. **Authentication** uses the user's existing Claude Code login. No API key is used or requested. `solveit.py` removes `ANTHROPIC_API_KEY` from the environment passed to the agent, so that the login is always used.

## 5. Prompt cell

5.1 A prompt cell is a code cell of the form `prompt("""<text>""")`.

5.2 `prompt(text, **options)` records the id of the cell that called it (section 10.2) and its options (section 5.11), and returns four buttons side by side: **Run**, **Stop** (section 5.10), **Add code** and **Hide from Claude** (section 5.9). The buttons are wrapped in a green callout (`.callout("success")`), grey (`neutral`) when the prompt is hidden, so prompts carry a coloured bar on the left.

5.3 Running or re-running a prompt cell never calls the agent. The agent is called only when **Run** is clicked.

5.4 **Run** starts a background task (section 10.3) that does the following, in order:
1. Writes or replaces the answer cell (section 8) with live progress (section 7.8), updated about once a second until the agent returns.
2. Builds the context (section 6).
3. Calls the agent (section 7).
4. Replaces the answer cell with the agent's answer, or with `**Error:** <message>` if any step failed, followed by the Run details block (section 8.4).

5.5 **Add code** creates one code cell for each fenced code block in the answer cell whose language tag is `python` or absent. The cells go directly below the answer cell, in order, and are not run. Add code never calls the agent: AI code reaches the page only from an answer the user has read. When there is nothing to copy, it writes a message cell (marked `<!-- add_code ai:hide -->`, code hidden) directly below the answer, or below the prompt when there is no answer, saying why: there is no answer yet, Run is still working, or the answer has no python code block. The next Add code click removes the message.

5.6 The prompt text is the `text` argument from the cell's most recent run.

5.7 **Annotate cell.** `annotate("""<text>""")` behaves exactly like a prompt cell (5.2 to 5.6), with two differences: the agent gets the annotation system prompt (section 7.7) instead of the system prompt, and empty text is sent as `Annotate the excerpt directly above.`

5.8 **Load paper.** `load_paper(url)` records its cell id and returns one button, **Load paper**. Running the cell never fetches anything. Clicking the button starts a background task that:
1. Turns `url` into an arXiv HTML URL: `arxiv.org/abs/<id>`, `arxiv.org/pdf/<id>[.pdf]` and `arxiv.org/html/<id>` (with or without `www.`, `export.`, the scheme, a trailing slash) and a bare new-style id `NNNN.NNNNN[vN]` all become `https://arxiv.org/html/<id>`. Any other `http(s)` URL is used as given. Anything else is an error.
2. Stops with the error `this paper is already on the page (<n> excerpt cells)` if any cell already holds an excerpt of that URL.
3. Downloads the page with the standard library (`User-Agent: solveit`, 30 s timeout). HTTP 404 gives an error explaining that arXiv has HTML only for papers it could convert.
4. Splits the paper into blocks (section 8.5) and inserts one excerpt cell per block directly below the load cell, in order, with hidden code, and runs each one.

On any error, nothing is inserted: a status note `**load_paper failed:** <message>` is written directly below the load cell (replacing an earlier status note there) and run. The status note contains `ai:hide`, so it is never sent as context. A successful load removes it.

5.9 **Hide from Claude.** The third button hides the prompt and its answer from the agent, for side quests and dead ends (the post's "dialog engineering": prune the page instead of correcting the AI in it). A click adds the line `# ai:hide` at the top of the prompt cell, and the visible line `<!-- ai:hide --> _hidden from Claude_` at the top of its answer (Run details kept), then re-runs both. The button then reads **Show to Claude**, and a click on it removes both lines, restoring both cells exactly. A Run of a hidden prompt writes a hidden answer. Hidden cells are excluded from the context (section 6.1) and from `read_cell` and `find_cells`.

5.10 **Stop.** The second button ends a working Run of its prompt. It is a separate path that only cancels: the Run registers its task while it works, a Stop click marks the Run stopped, shows `_stopping… N s_` (Claude Code takes a few seconds to shut down) and cancels the task. The Run catches only a cancellation marked by Stop and writes its answer as usual from what it has: the streamed text so far, then `**Stopped by you after N s.**`, then Run details with the steps and tool results so far and the saved trace. Any other cancellation (the kernel shutting down) is not turned into an answer. Stop with no working Run, or a second click, does nothing. If Stop itself fails, the Run is unaffected. Cancelling the agent call shuts down the Claude Code process (verified: no process is left).

5.11 **Options per prompt.** `prompt(text, **options)` and `annotate(text, **options)` take any keyword argument that `claude_agent_sdk.ClaudeAgentOptions` has, for the Runs of that prompt only: `prompt("...", effort="low")`, `prompt("...", model="claude-fable-5-2", effort="high")`. Every option is passed to Claude Code, but Claude Code decides what reaches Anthropic: Claude Code 2.1.337 (bundled with claude-agent-sdk 0.2.190) ignores `thinking` and always sends adaptive thinking, verified from its request log for `{"type": "disabled"}` on Opus and Sonnet and for `{"type": "enabled", "budget_tokens": 2000}`; `effort` does reach Anthropic. Without options a Run is exactly as before. An option set to `None` means Claude Code's own default: it is dropped before the Run (a `None` for a protected or unknown name is still refused, so it cannot hide a mistake). At the start of a Run the options are checked: an option solveit sets itself (`system_prompt`, `tools`, `mcp_servers`, `allowed_tools`, `include_partial_messages`) is refused; an unknown name is refused, naming the closest real option; a value is checked against the option's type hint with pydantic, and types pydantic cannot check are passed as given. A refused option becomes the answer (`**Error:** …`) and the agent is not called. The options of a Run are shown in Run details (`Options: name=value, …`), saved in the request file (`# Options`) and in the trace (`options`). The prompt text is the first positional argument or `text=`; options never appear in the context.

## 6. Context

6.1 The context consists of every cell above the prompt cell, in page order. A cell whose source contains `ai:hide` is excluded.

6.2 Each included cell is represented as follows:

| Cell | Identified by | Representation |
|---|---|---|
| Answer | source contains `<!-- ai:answer -->` | `## answer`, followed by its markdown text without the Run details block (section 8.4) |
| Note | source is a call `mo.md(...)` and is not an excerpt | `## note`, followed by the string argument, extracted with `ast` |
| Excerpt | a note whose string argument starts with `<!-- paper: <url> -->` (leading whitespace allowed) | `## excerpt`, followed by the string argument without that first line |
| Prompt | source calls `prompt(` | `## prompt`, followed by the text argument |
| Annotate | source calls `annotate(` | `## annotate`, followed by the text argument, or `Annotate the excerpt directly above.` if it is empty |
| Code | any other cell | `## code` and the source, then `## output` and the output with HTML tags removed, then the standard output. Truncated to 2000 characters. |

6.3 The prompt text comes last, under the heading `## current prompt`.

6.4 **Variable injection.** In the prompt text, `` $`name` `` is replaced with `repr()` of the global variable `name`, truncated to 2000 characters. If the variable is not defined, it is replaced with `<name: not defined>`.

6.5 **User tools.** In the prompt text, `` &`f` `` or `` &`[f, g]` `` exposes those global functions to the agent as tools (section 7.3).

## 7. Agent

7.1 Each **Run** makes exactly one call to `claude_agent_sdk.query`. Each call starts a new session.

7.2 **Built-in tools** are restricted to `WebSearch` and `WebFetch`.

7.3 **User tools.** Any Python function named with `` &`fn` `` becomes a tool; solveit does not restrict types. The function's signature becomes the tool's JSON input schema, built per parameter with pydantic: any type hint with a data form works (numbers, strings, booleans, `list[...]`, `dict[...]`, `tuple`, `Optional`, `Literal`, enums, dataclasses, nested types; shared nested types go in `$defs`). A parameter with no hint, or a hint that cannot be resolved, accepts any value. A type with no data form (a live Python object) is described as such and receives the plain data Claude sends. `*args` becomes a list and `**kwargs` a dict; positional-only parameters are passed by position; parameters with defaults are optional. Claude's arguments are converted to the declared types before the call; a value that does not fit is not raised but returned to Claude as `invalid arguments for <name><signature>: `<param>`: <reason>`. Async functions are awaited. The description is the docstring, or `Python function <name><signature>` without one. The tool returns `str(result)`, or the text of the exception if the function raises one, truncated to 2000 characters. Claude can send only JSON data, never live objects from the notebook. If a named name does not exist, or is not a function (a class or a value), the answer cell shows `**Error:** <message>` and the agent is not called.

7.4 **Page tools** are always available. A cell is addressed by its index on the page. Every result is truncated to 2000 characters.

| Tool | Behaviour | Result |
|---|---|---|
| `read_cell(i)` | Reads cell `i` | Source, plus the output if it is a code cell; for a cell containing `ai:hide`, only `cell <i> is hidden from you (ai:hide)` |
| `find_cells(pattern)` | Regular-expression search over all cell sources, skipping cells that contain `ai:hide` | `index: first matching line`, one line per cell |
| `add_cell(after, content, kind)` | Inserts a cell after cell `after`. `kind` is `note` (wrapped as in section 8) or `code`. The new cell is not run. | Index of the new cell |
| `replace_in_cell(i, old, new)` | Replaces exact text. Fails unless `old` occurs exactly once. | `ok`, or the reason it failed |
| `sub_cells(pattern, repl, indices)` | Regular-expression substitution over the given cells, or over all cells if `indices` is empty | `{index: number of replacements}` |
| `delete_cell(i)` | Deletes cell `i` | `ok` |
| `check_render(indices)` | Renders each listed note (section 10.4) | For each index: how many math expressions rendered, and up to 3 snippets of `$` or LaTeX commands that did not |
| `run_python(code)` | Runs code in a namespace copied from the kernel globals. Does not change the kernel globals. | Standard output, plus the `repr` of the last expression |

After changing a cell, a page tool re-runs that cell. `read_cell` and `find_cells` see answer cells without their Run details block.

7.5 **System prompt.** The system prompt is fixed text in `solveit.py`, one rule per line. It makes learning mode the default (the user does the work, one small step at a time) and requires candor (Radical Candor: challenge directly, never open by agreeing):

> Answer the latest prompt directly. Do not list or summarise the cells above unless asked.
> Context is only the cells above the prompt. Cells below exist but are not sent, so never call something missing because it is not above.
> Both $...$ and \(...\) render in marimo. Never call either one wrong.
> Keep Pólya's method in mind as a way of thinking (understand the problem, make a plan, carry it out, look back), not as steps to announce or headings to look for. Never ask which phase the user is in.
> The user learns by doing it themselves, in small steps. Give the smallest useful next step (one idea, one question, or a few lines of code), then stop so the user can take it. If the prompt asks several things, say so and answer the first; if it asks for a whole solution, program or notebook, say in one sentence that it would take the work away from the user and give the first step instead, unless the user has said they want the whole thing and why.
> Be candid. If the request is too broad, the plan has a flaw, or the user's reasoning or note is wrong, say so first, with the reason. Never open by agreeing or praising. When the user pushes back, check the argument: concede only the part that is correct and name it; if the user is wrong, say why.
> Never propose page edits unless asked. Ask at most one clarifying question.
> Show, do not only tell: when a picture explains better than words (a setup, rays or forces, the shape of a function, the steps of an argument, a comparison of cases), draw it. These render in your answer: LaTeX math in $...$, \(...\) and $$...$$; inline SVG with a viewBox, a width of at most 600 and <text> labels; ```mermaid blocks for flows and structures; markdown and HTML tables; HTML colour and boxes. LaTeX outside math (\section, TikZ, tabular) does not render, so draw it as SVG or a table instead. Keep each picture small, label what matters, and say in words what it shows.
> Write plain, connected prose: no filler, no repetition, no long sentences and no clipped fragments. Concise is not brief: never drop a step, definition or check to save space.

7.6 The answer is the `result` field of the final `ResultMessage`. Tool calls are read from the same message stream: each `ToolUseBlock` (name and arguments) is paired with the `ToolResultBlock` that has its id. This covers the built-in, page and user tools.

7.7 **Annotation system prompt.** Used for annotate cells (section 5.7), one rule per line:

> Annotate the paper the way Petzold annotates Turing: line by line, nothing assumed.
> Explain the excerpt directly above the prompt, in its order. Do not jump ahead in the paper.
> Define every symbol and term the first time it appears, and say what it means here.
> If the excerpt relies on background not yet on the page, give that background first, briefly.
> Show every step of every derivation. Never write "it follows that" without the step.
> Where a claim can be checked with numbers, check it with a small example.
> Point out errors, gaps or unstated assumptions in the paper.
> Cells marked ## excerpt are text from the paper. A ## note may be the user's own writing or pasted paper text; judge from its content. If the cell directly above the prompt is the user's own writing, check it for mistakes and gaps instead of rewriting it.
> End with one question the reader should now be able to answer.
> *(the context, math, Pólya and candor rules of section 7.5, word for word)*
> Never propose page edits unless asked.
> *(the picture rule of section 7.5, word for word)*
> *(the prose rule of section 7.5, word for word)*

The annotation prompt has no small-step rule: annotating the whole excerpt is the step the user asked for.

7.8 **Live progress.** The query sets `include_partial_messages=True`. While the agent works, the answer cell shows: the label and the whole seconds elapsed (`_thinking… 12 s_`); then every step so far, in order, as one numbered list (section 8.4: the agent's text between tool calls, and each tool call with its result folded, `(waiting for the result)` until it arrives, and links to the cells it names); then the text of the message being written, streamed. Thinking is not shown. Stream events and text from subagents are ignored. The display is updated only when it changed, and stops before the final answer is written. If the cell cannot be written (for example it was deleted), the display stops and the final write reports the problem.

## 8. Answer cell

8.1 An answer cell has this form:

```python
mo.md(r"""<!-- ai:answer -->
<answer text>""")
```

If the text contains `"""` or ends with a backslash, the cell is written as `mo.md(<repr of the text>)` instead.

**Pictures.** Before the answer is written, solveit makes its pictures render (verified in a browser). Each ```` ```mermaid ```` block becomes marimo's diagram element (`mo.mermaid(...).text`), since `mo.md` shows mermaid only as code. Each inline `<svg>…</svg>` outside a code block is flattened: blank lines removed (markdown silently drops everything after a blank line inside the SVG), every line starting at the margin (indented SVG shows as code), and `$` written `&#36;` (a `$` in a label is read as math). SVG inside a code block is left as it is. When an answer is read back (context, Add code, page tools), each diagram element is turned back into the ```` ```mermaid ```` block Claude wrote. The trace keeps the answer exactly as Claude wrote it.

The answer's output is a blue callout: the source ends with `.callout("info")` (`neutral`, grey, when hidden), and every reader of answer cells unwraps it; older answers without it still read as answers. Notes stay uncoloured. The answer cell is created with hidden code (`hide_code=True`), so it shows only the rendered markdown, like a markdown cell; the source appears only while the user edits it. Every later edit of an answer (a new Run, Hide, Show) sets `hide_code=True` again, so answers made before this rule are hidden on their next Run; the same holds for the Load paper status note. Notes added by the `add_cell` page tool are created the same way; code cells (from Add code or `add_cell`) keep their code visible.

8.2 The answer cell sits directly below its prompt cell. A second **Run** replaces it, and never adds another one.

8.3 After it is written, the answer cell is run.

8.4 **Run details.** After the answer (separated by a blank line), the answer cell ends with one collapsed block, on one line of HTML. It shows everything the agent's message stream gave us, so the reader can see how the answer was reached and repeat the steps:

- **Summary** (the `<summary>`): `Run details · <turns> turns · <n> tool calls · <s> s · <model> · <tokens in> tokens in, <out> out · USD <cost>`. Turns, tokens (input plus cache reads and writes) and cost come from the final `ResultMessage`, the model from the agent's messages; parts that are missing are left out.
- **What was sent:** `Sent: <n> cells, <m> characters` (`<n>` cells sent as context per section 6.1, `<m>` the length of the context), or `Sent: nothing (the agent was not called)`.
- **Exact text sent:** before the agent is called, the full request is saved as `__marimo__/solveit/sent-<cell id>.md` next to the notebook (one file per prompt cell, replaced on each Run): `# System prompt`, `# Tools` (names) and `# Message`. The item gives that relative path, or `not saved (<reason>)`; the Run goes on either way. With no notebook path (tests), there is no item.
- **Full trace:** the whole trace (every step with untruncated results, the cells each step named, totals, the answer) is saved as `__marimo__/solveit/trace-<cell id>.json`, and the item gives its path.
- `Options: name=value, …` when the prompt has options (section 5.11).
- `Tool calls: none` when there were none.
- **Steps**, a numbered list in the order they happened: the agent's text between tool calls (`Claude: …`), and each tool call as a folded row: its summary is the tool name without the `mcp__<server>__` prefix and its arguments as JSON, then a link per cell the call names (`→ cell <i>: <first line>`, pointing to `#cell-<id>`); opened, it shows the result (at most 2000 characters, `error: ` first if the tool failed). The final message, which is the answer itself, is not repeated as a step. The cells a page tool names (`i`, `after`, `indices`) are resolved to cell ids when the call is made, because indices shift; marimo assigns ids by page position when a notebook loads, so after a reload a link can point to a different cell if cells were added or moved above it, and the first line in the link shows which cell was meant.
- Every value is HTML-escaped; newlines are `⏎` in the agent's text and character references inside results, and `$` in results is escaped, so no tool result can end the block early, render as math, or add code blocks for **Add code**.
- The block is never sent as context in later prompts (section 6.2), never shown by the page tools (section 7.4), and ignored by **Add code** and `check_render`. It runs from `<details><summary>Run details` to the last `</details>` on its line, so older blocks (`<details><summary>Run details</summary>…`) are read the same way.

8.5 **Excerpt cells.** An excerpt cell is `mo.md(r"""<!-- paper: <url> -->` + newline + `<block>""")`, written like an answer cell (8.1) and run after it is created. `load_paper` reads only the paper (`<article class="ltx_document">` of arXiv's LaTeXML HTML), leaving out navigation, the author block, footnote marks and scripts. Blocks, in page order:
- each paragraph (`p.ltx_p`) and each figure caption;
- each numbered equation or equation group, with one `$$<LaTeX> \tag{<n>}$$` per row;
- the whole bibliography, as one list.

Headings (`#` to `####`) are put in front of the block that follows them; run-in theorem and proof titles become `**<title>** `; list item labels (`1.`, `-`) are put in front of the item. Math is taken from the `alttext` LaTeX: inline as `$…$`, display as `$$…$$`. `\lx@nobreakspace` becomes `~`, and a lone trailing backslash is dropped so that it cannot escape the closing `$`. A `$` in the paper's text becomes `\$`. Images become `![](<absolute url>)` before their caption. Footnotes become `(Footnote: …)` in place. The first block starts with the title and `<url>`. Bold and italic are not carried over.

## 9. Starter notebook `dialog.py`

The starter notebook contains, in order:

1. A cell with `import marimo as mo` and `from solveit import annotate, load_paper, prompt`.
2. A note `## 1. Understand the problem` with the text: *What is the unknown? What are the data? What is the condition? Draw a figure. Introduce notation. Restate the problem.* Then a prompt cell that also shows the most useful options (section 5.11) with their defaults:

   ```python
   prompt(
       """Help me restate the problem.""",
       model=None,  # None: Claude Code's default; or e.g. "claude-fable-5-2"
       effort=None,  # None: default ("high" on Opus); or "low", "medium", "xhigh", "max"
       thinking=None,  # ignored: Claude Code 2.1.337 always thinks; use effort to think less
   )
   ```

3. A note `## 2. Make a plan` with the text: *A related problem? A simpler or partial problem? Work backwards? An auxiliary element? Split into parts? Are all the data used?* Then a prompt cell with empty text.
4. A note `## 3. Carry out the plan` with the text: *A few lines at a time. Check every output.* Then a prompt cell with empty text.
5. A note `## 4. Look back` with the text: *Check the result. Another method? Does it generalise? What was learned?* Then a prompt cell with empty text.

`pyproject.toml` sets `[tool.marimo.runtime] auto_instantiate = true`, which overrides the user's global marimo setting for this folder only. Opening a notebook then runs every cell, so notes and answers render and prompts get working buttons; this never calls the agent, since prompt and `load_paper` cells only draw buttons. (With auto-run off, marimo shows saved outputs for notes but none for answers, and buttons do not work until the cells run.)

The four notes are saved with `@app.cell(hide_code=True)`, so they show only their rendered text, like answers; the import and prompt cells show their code.

## 10. Implementation reference

All facts in this section were verified against marimo 0.26.1 and claude-agent-sdk 0.2.190.

### 10.1 Reading and editing the notebook (marimo code mode, an internal API)

```python
import marimo._code_mode as cm

ctx = cm.get_context()               # reading works without `async with`
for c in ctx.cells.values():         # page order
    c.id, c.code, c.output, c.console_outputs
ctx.globals                          # kernel globals
ctx.cells.grep(pattern)

async with cm.get_context(skip_staleness_check=True) as ctx:   # edits are applied and saved on exit
    new_id = ctx.create_cell(code, after=cell_id, hide_code=False)  # inserted directly below cell_id
    ctx.edit_cell(cell_id, code=new_code)
    ctx.delete_cell(cell_id)
    ctx.run_cell(new_id)             # new or edited cells run only when run_cell is called
```

- `c.output` is `None` or has `.mimetype` and `.data`, where `.data` is HTML for code cells.
- Each item in `c.console_outputs` has `.channel` and `.data`.
- Outputs are a snapshot taken when `get_context()` is called, so `get_context()` must be called again for each run.

### 10.2 A cell's own id

```python
from marimo._runtime.context import get_context as runtime_context
cell_id = runtime_context().cell_id     # called while the cell is running
```

### 10.3 Buttons and background work

- `mo.ui.button(value=0, on_click=f, label=...)` calls `f(value)` in the kernel on a click only. Running the cell does not call `f`.
- Inside `f`, `asyncio.get_running_loop().create_task(coroutine)` starts the background work. The kernel stays responsive while the task runs, and code mode can edit cells from inside the task.
- `marimo export html` and `marimo export md` do not click buttons, and they include the answer cells.

### 10.4 Math rendering

- Inline math renders when written as `$...$` or `\(...\)`.
- Display math renders when written as `$$...$$` forming its own paragraph. `\tag{n}` is supported.
- `mo.md(text).text` returns the rendered HTML. Each rendered expression appears as a `<marimo-tex>` element. A `$` or LaTeX command outside those elements did not render.

### 10.5 Claude Agent SDK

```python
from claude_agent_sdk import query, ClaudeAgentOptions, ResultMessage, tool, create_sdk_mcp_server

@tool("name", "description", {"a": float, "b": str})
async def handler(args):
    return {"content": [{"type": "text", "text": "..."}]}

server = create_sdk_mcp_server(name="page", tools=[...])
options = ClaudeAgentOptions(
    system_prompt=SYSTEM_PROMPT,
    tools=["WebSearch", "WebFetch"],             # restricts the built-in tools
    mcp_servers={"page": page_server, "user": user_server},
    allowed_tools=["WebSearch", "WebFetch", "mcp__page__read_cell", ...],   # names: mcp__<server>__<tool>
)
async for message in query(prompt=context, options=options):
    if isinstance(message, ResultMessage):
        answer = message.result
```

The SDK includes the Claude Code program, so no separate installation is needed.

## 11. README

The README has these sections:

1. **Purpose:** two sentences.
2. **Prerequisites:** `uv`, and a logged-in Claude Code.
3. **New problem:**
   ```
   cp -r solveit-template my-problem && cd my-problem
   uv sync
   uv run marimo edit dialog.py
   ```
4. **Usage:** work through the four headings in order. After editing a prompt's text, re-run the cell, then click **Run**. Use **Add code** to copy code from an answer you have read into cells. Use **Hide from Claude** on side quests and dead ends instead of correcting the assistant in later prompts. Each Run's exact request is saved; its path is in Run details. Edit or delete answers to steer the assistant. `` $`var` `` sends a variable's value; `` &`fn` `` gives the assistant a function as a tool; `ai:hide` keeps a cell out of the context. Ask the assistant to change the page when you want it to edit cells. To read a paper: `load_paper("<arXiv link>")`, click **Load paper**, then put `annotate()` under any excerpt and click **Run**.
5. **Export:** `uv run marimo export html dialog.py -o dialog.html` and `uv run marimo export md dialog.py -o dialog.md`.
6. **Tests:** `uv run playwright install chromium`, then `uv run pytest`.

## 12. Acceptance tests

### 12.1 Unit tests (notebook interface and agent mocked)

1. Calling `prompt()` does not call the agent.
2. **Run** calls the agent once, with every cell above the prompt in page order and no cell below it.
3. Cells containing `ai:hide` are excluded.
4. Each cell kind is represented as in section 6.2, and HTML tags are removed from code output.
5. Variable injection follows section 6.4, including the undefined case.
6. User tools follow section 7.3, including every error case.
7. The answer cell is placed and replaced as in section 8.2.
8. An answer containing `"""`, or ending with a backslash, produces valid Python.
9. **Add code** follows section 5.5.
10. Every truncation is at 2000 characters.
11. The built-in tools are exactly `WebSearch` and `WebFetch`, and all eight page tools are present.
12. `replace_in_cell` fails when `old` occurs zero times or more than once.
13. `sub_cells` returns correct counts and changes only the given cells.
14. `check_render` reports no leftovers for `$\epsilon>0$`, nor for `$$S_d=1\tag{8}$$` as its own paragraph. It reports a leftover for `\epsilon>0` with no delimiters.
15. `run_python` returns standard output and the last expression, and leaves the kernel globals unchanged.
16. `ANTHROPIC_API_KEY` is not passed to the agent.
17. The system prompt is exactly the nine rules of section 7.5, and none of the earlier rules remain (including "Never give a full solution unless asked", "short sentences" and "Be concise").
18. The Run details block follows section 8.4: placement after the answer, collapsed, one line; the summary with turns, tool calls, duration, model, tokens and cost; cells and characters sent; every step in order with the agent's text, each tool call folded with its full result (capped at 2000) and links to the cells it names, resolved when the call was made; the saved full trace; and `Tool calls: none` or `Sent: nothing` when they apply.
19. The Run details block is not in the context of a later prompt, and `read_cell`, `find_cells`, `check_render` and **Add code** ignore it. Tool results containing newlines, code fences, `</details>`, `$`, `"""` or a trailing backslash cannot break it.
20. For answers ending in plain text, a newline, a backslash, `"""`, emphasis, dashes, a quote, a code block, display math or an ellipsis, written and then replaced, the answer cell holds exactly the answer and the Run details block, with nothing after it.
21. `annotate()` and `prompt()` record their cell id, text and kind. Annotate cells are prompt cells for every other purpose (answer placement, Add code, an unparsable cell).
22. An annotate cell's Run sends the annotation system prompt; a prompt cell's Run still sends the system prompt. Empty annotate text is sent as `Annotate the excerpt directly above.` Earlier annotate cells appear as in section 6.2.
23. The annotation system prompt has the rules of section 7.7, shares the context, math and Pólya rules word for word, and has no "Never give a full solution". Both system prompts end with the prose rule and contain the candor rule; neither says "Be concise" or "short sentences". The annotation prompt has no small-step rule.
24. Excerpt cells follow sections 6.2 and 8.5, also in the form marimo saves (leading newline). A note that mentions the mark later in its text is still a note. `check_render` and `read_cell` accept excerpts.
25. URL normalisation follows section 5.8 step 1, including the error case.
26. A small LaTeXML page with every element kind of section 8.5, plus page chrome, gives exactly the expected blocks.
27. The real page of arXiv 2606.24218v1 (saved in `tests/data`) gives: title and URL first; equation tags 1, 2, … in order (at least 40); one bibliography block with 15 entries, followed by the appendix; the run-in Definition 1; no chrome and no empty table line. Every block renders all its math (no `check_render` leftovers), and survives being written as an excerpt cell and read back.
28. `load_paper()` returns the **Load paper** button and records the URL. `_start(…, "load")` runs the load task, and a click without a code-mode document relays the `load` action.
29. A load inserts one excerpt cell per block directly below the load cell, in order, and runs each one.
30. A second load of the same paper fetches and inserts nothing. It writes one status note, which later loads reuse.
31. A failed download, a bad source or a page that is not LaTeXML writes a status note with the reason, and a later successful load removes it. The status note is never sent as context.
32. A 404 is explained, other HTTP errors give their code, and the download sends `User-Agent: solveit` with a 30 s timeout.
33. Progress follows section 7.8: elapsed time, every step in order with results as they arrive, streamed text reset by a new message, subagent events and text ignored, the final answer not repeated as a step. Run shows it in the answer cell while the agent works, and the final answer contains none of it. A deleted cell stops the display.
34. Add code never calls the agent. Without an answer, with an answer that has no python block, or while Run is still working, it writes the message of section 5.5 in the right place; the next click replaces or removes it; the message is never sent as context.
35. Each Run saves its exact request as in section 8.4 (system prompt, tool names including user tools, message), and Run details give the path; a failed save is reported and the Run still answers; no path, no item.
36. Hide follows section 5.9: the marks on prompt and answer, both re-run, Run details kept, hidden cells left out of a later prompt's context, showing again restores both cells exactly, a Run of a hidden prompt writes a hidden answer, the button label follows the cell, and `read_cell` and `find_cells` withhold hidden cells.
37. Stop mid-Run keeps the streamed text, steps and tool results and adds the stopped line; it shows `stopping…` until the Run ends; with nothing running, a second click, or after the Run it does nothing; a Run that is not stopped writes its full answer; a Stop that raises leaves the Run working to its normal answer; another cancellation is not turned into an answer; a newer Run keeps its registration; the button sits between Run and Add code and its browser click is relayed.
38. Options follow section 5.11: they reach the agent with solveit's own options intact; without options nothing changes; they belong to their prompt only; annotate takes them; protected, unknown (with the closest name) and ill-typed options become an error answer and the agent is not called; types pydantic cannot check pass; Run details, the request file and the trace show them, with `$` escaped in Run details; the prompt text ignores options in every form, and options never reach the context; prompt() re-run without options forgets them; `None` options are dropped, but a `None` for a protected or misspelled name is still refused; the starter prompt lists `model`, `effort` and `thinking`, each `None`.
39. Pictures follow section 8.1: SVG is flattened with `$` escaped, indented SVG starts at the margin, SVG in a code block is untouched, text without pictures is unchanged, mermaid blocks become diagram elements and read back exactly (one or several, mixed with SVG), a Run writes them and sends them back as written, Add code copies only python, the trace keeps Claude's text, and an unreadable element is left as is.

### 12.2 Integration test (live kernel, fake agent)

When `SOLVEIT_FAKE_AGENT=1` is set, the agent call returns the following text instead of calling `query`:

````
fake answer
```python
x = 1
```
````

The test does the following:

1. Starts `marimo edit --headless --no-token --port <free port> <copy of dialog.py>` with `SOLVEIT_FAKE_AGENT=1`.
2. Opens the notebook URL in headless Chromium using Playwright. A browser session must exist before the notebook can be found.
3. Finds the notebook id with `marimo pair list`.
4. Through `marimo pair execute --notebook <id> --file -`, runs all cells, then clicks **Run** in the first prompt cell using `ctx.set_ui_value(<button>, 1)` inside `async with cm.get_context() as ctx`.
5. Checks that an answer cell containing `fake answer` sits directly below the prompt cell, both in code mode and in the saved file (with hidden code), and that it ends with the Run details block.
6. Clicks **Run** again, and checks there is exactly one answer cell.
7. Clicks **Add code**, and checks that a cell `x = 1` follows the answer cell.
8. Calls `replace_in_cell` and `add_cell` against the live kernel, and checks the saved file.
9. Runs `marimo export html` and `marimo export md`, and checks that both contain `fake answer`.
10. Clicks **Run** and **Add code** of the second prompt cell with real browser clicks (no code-mode document, so the click is relayed through `marimo pair execute`).
11. Serves the small LaTeXML page from `tests/data` on a local HTTP server, adds a `load_paper(<its url>)` cell and clicks **Load paper** in the browser. Checks that the 10 excerpt cells sit directly below it in order, in code mode and in the saved file with hidden code; that the live kernel classes them as excerpts and renders all their math (the only visible `$` is the escaped literal `$5`); that a second click adds only the status note; and that an `annotate()` cell under the first excerpt sends that excerpt, without its mark, as context and gets an answer with Run details directly below it. The local server is shut down after the test.
12. Adds a prompt cell with no answer and clicks its **Add code** in the browser; checks that only the "no answer yet" message appears below it, and no code cell.
13. Clicks **Hide from Claude** on the first prompt in the browser; checks the marks on the prompt and its answer, the **Show to Claude** label, that the prompt is left out of a later prompt's context, and that clicking **Show to Claude** restores both cells exactly. Step 5 also checks that the Run details name the saved request file and that it holds the system prompt and the prompt.

### 12.3 Live check

One real **Run** with only the Claude Code login available, which returns an answer. The result is reported to the user.

The implementation is complete when every test in section 12 passes, and a fresh copy of the folder works by following the README alone.
