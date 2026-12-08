# solveit-marimo

Work through a problem, or read a research paper, in a [marimo](https://marimo.io) notebook with Claude, one small step at a time.

The idea comes from Answer.AI's [SolveIt](https://www.answer.ai/posts/2025-10-01-solveit-full.html): work in small steps you understand, keep the dialog clean by editing it instead of correcting the AI inside it, and let the AI see what you see. solveit-marimo is my own take on that approach in marimo; it is not affiliated with Answer.AI.

- **Prompt cells.** `prompt("""…""")` sends every cell above it to Claude (code, outputs, notes and earlier answers) and writes the answer back as an editable markdown cell directly below. Edit or delete an answer and the next run sees the change.
- **Pólya's method.** Claude keeps *understand the problem, make a plan, carry it out, look back* in mind and does not hand over full solutions unless asked.
- **Reading papers.** `load_paper("<arXiv link>")` turns an arXiv paper into one cell per paragraph, equation and figure, with the math rendered. `annotate()` under an excerpt explains it the way Petzold's *The Annotated Turing* explains Turing: every symbol defined, every step shown, a numerical check, and one question to test yourself.
- **Transparency.** Each answer ends with a collapsed *Run details* block: what was sent, every tool call and its result, and how long it took.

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
