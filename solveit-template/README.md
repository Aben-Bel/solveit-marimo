# solveit-template

## Purpose

A marimo notebook for working through one problem with Claude, step by step, following Pólya's four phases: understand the problem, make a plan, carry out the plan, look back. Each prompt cell sends everything above it on the page to Claude, and the answer comes back as an editable markdown cell directly below the prompt.

The approach is Answer.AI's: see [SolveIt](https://www.answer.ai/posts/2025-10-01-solveit-full.html).

## Prerequisites

- [`uv`](https://docs.astral.sh/uv/)
- Claude Code, installed and logged in (`claude`, then `/login`). No API key is used: `ANTHROPIC_API_KEY` is removed from the environment the assistant runs in, so your Claude Code login is always used.

## New problem

```
cp -r solveit-template my-problem && cd my-problem
uv sync
uv run marimo edit dialog.py
```

If `solveit-template` already has a `.venv` (for example after running the tests), run `rm -rf .venv` in `my-problem` before `uv sync`: a copied `.venv` still points at the template.

## Usage

- The four headings (`## 1.` to `## 4.`) in `dialog.py` are an optional scaffold; the assistant keeps Pólya's method in mind whether or not they are there. Write the problem, notes and code above the prompt you run; the assistant sees every cell above it, including code output and earlier answers.
- After editing a prompt's text, re-run the cell, then click **Run**. The answer appears directly below the prompt; running again replaces it. While Claude works, that cell shows the elapsed time, every step (its remarks, each tool call and what came back) and the text as it is written. Afterwards, open **Run details** to see how the answer was reached: turns, model, tokens and cost, then each step in order; open a tool call to see its result, and click a cell link to jump to the cell it used. The full, untruncated trace is saved next to the notebook.
- Click **Stop** to end a Run that is taking too long or going the wrong way. The answer keeps what Claude did so far (steps, tool results, partial text) and says it was stopped; Claude Code is shut down, which takes a few seconds.
- Give a prompt its own Claude settings as keyword arguments, for that prompt only: `prompt("...", effort="low")`, `prompt("...", model="claude-fable-5-2", effort="high")`, `annotate(effort="low")`. The first prompt in `dialog.py` shows `model`, `effort` and `thinking` set to `None`, which means Claude Code's own default; change a value there to try it. Any option of the Claude Agent SDK's `ClaudeAgentOptions` works; a misspelled name, a wrong value, or a setting solveit needs (such as `system_prompt`) is explained in the answer cell instead of being sent. Run details show the options a Run used. Thinking cannot be turned off: the Claude Code that solveit runs (2.1.337) ignores `thinking` and always thinks, so use `effort="low"` to make it think less.
- Answers can explain with pictures, not only words and formulas: the assistant draws diagrams as SVG, flows as mermaid diagrams, tables, colour and math, and they render in the answer. Ask for a picture when you want one.
- Use **Add code** to copy the python code blocks of an answer you have read into code cells (they are not run). It never asks Claude to write code; if there is nothing to copy, it says why.
- The assistant works in small steps: it gives the next step and stops, so you do the work. It also tells you first when your note, plan or request has a problem, instead of agreeing. To get a whole solution, say that you want it and why.
- Prompts have a green bar on the left and answers a blue one; your notes stay plain, and anything hidden from Claude turns grey. Answers show only their rendered text; open the cell to edit it.
- When a prompt turns into a side quest or a dead end, click **Hide from Claude** on it instead of correcting the assistant in a new prompt. The prompt and its answer stay on the page for you but are no longer sent. **Show to Claude** undoes it.
- To see exactly what a Run sent (system prompt, tools and every cell), open the file named in its Run details: `__marimo__/solveit/sent-<cell id>.md` next to the notebook.
- Edit or delete answers to steer the assistant; the context is rebuilt from the page on every **Run**.
- `` $`var` `` in a prompt sends the value of the variable `var`.
- `` &`fn` `` (or `` &`[f, g]` ``) gives the assistant any function of yours as a tool, written however you like (for example `def avg(a: list[float]) -> float`). Type hints and a docstring help the assistant call it correctly; arguments arrive converted to the types you declared. The assistant can send only plain data (numbers, text, lists, dicts), not live objects from your notebook.
- Put `ai:hide` anywhere in a cell (for example in a comment) to keep it out of the context.
- Ask the assistant to change the page when you want it to edit cells.

## Reading a paper

Read a paper the way *The Annotated Turing* reads Turing: one excerpt at a time, with an annotation under each.

1. In a new cell, run `load_paper("https://arxiv.org/abs/2606.24218")` (an arXiv link or id), then click **Load paper**. The paper appears below as one cell per paragraph, equation and figure. This works for papers that have an HTML version on arXiv.
2. Under any excerpt, add a cell `annotate()` and click **Run**. The answer explains that excerpt line by line: every symbol defined, every step shown, background first, a numerical check where possible, and one question to test yourself.
3. `annotate("""Why must the determinant be 1?""")` asks about the excerpt with your own question.
4. Write your own explanation in a note under an excerpt, then put `annotate()` under your note: it checks your explanation instead of writing its own.

## Export

```
uv run marimo export html dialog.py -o dialog.html
uv run marimo export md dialog.py -o dialog.md
```

## Tests

```
uv run playwright install chromium
uv run pytest
```
