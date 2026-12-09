# solveit-marimo

Work through a problem, or read a research paper, in a [marimo](https://marimo.io) notebook with Claude, one small step at a time.

The idea comes from Answer.AI's [SolveIt](https://www.answer.ai/posts/2025-10-01-solveit-full.html): work in small steps you understand, keep the dialog clean by editing it instead of correcting the AI inside it, and let the AI see what you see. solveit-marimo is my own take on that approach in marimo; it is not affiliated with Answer.AI.

- **Prompt cells.** `prompt("""…""")` sends every cell above it to Claude (code, outputs, notes and earlier answers) and writes the answer back directly below, showing only its rendered text. Edit or delete an answer and the next run sees the change.
- **A thinking partner, not an answer machine.** Claude gives the smallest useful next step and stops so you do the work, keeps Pólya's method (*understand the problem, make a plan, carry it out, look back*) in mind, and is candid: it tells you first when your note, plan or request has a problem instead of agreeing.
- **Dialog engineering.** Each prompt has **Run**, **Stop**, **Add code** (copies the python code of an answer you have read into cells) and **Hide from Claude** (keeps a side quest or dead end on the page but out of Claude's context). `ai:hide` in any cell does the same.
- **Pictures.** Answers can explain with SVG diagrams, mermaid flowcharts, tables, colour and math, and solveit makes sure they render.
- **Your tools and settings.** `` &`fn` `` gives Claude any Python function of yours as a tool; `` $`var` `` sends a variable's value. Keyword arguments set Claude's options for one prompt: `prompt("…", model="claude-fable-5-2", effort="low")`. Thinking cannot be turned off: Claude Code ignores the `thinking` option.
- **Reading papers.** `load_paper("<arXiv link>")` turns an arXiv paper into one cell per paragraph, equation and figure, with the math rendered. `annotate()` under an excerpt explains it the way Petzold's *The Annotated Turing* explains Turing: every symbol defined, every step shown, a numerical check, and one question to test yourself.
- **Transparency.** While Claude works you see every step live. Each answer ends with a collapsed *Run details* block: turns, model, tokens and cost, every tool call with its result and links to the cells it used, and the paths of the exact request sent and the full trace.

Claude runs through the [Claude Agent SDK](https://docs.claude.com/en/api/agent-sdk/overview) with your Claude Code login. No API key is used.

## Contents

- [`solveit-template/`](solveit-template/): the template. Copy it once per problem or paper. Its [README](solveit-template/README.md) covers setup and usage.
- [`spec.md`](spec.md): the full specification, including the acceptance tests.

## Quick start

```
cp -r solveit-template my-problem && cd my-problem
uv sync
uv run marimo edit dialog.py
```

## Tests

```
cd solveit-template
uv run playwright install chromium
uv run pytest
```

The unit tests fake the notebook and the agent. The integration tests start a real marimo server and click the buttons in headless Chromium.
