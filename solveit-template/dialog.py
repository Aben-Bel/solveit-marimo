import marimo

__generated_with = "0.26.1"
app = marimo.App()


@app.cell
def _():
    import marimo as mo
    from solveit import annotate, load_paper, prompt
    return annotate, load_paper, mo, prompt


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 1. Understand the problem

    *What is the unknown? What are the data? What is the condition? Draw a figure. Introduce notation. Restate the problem.*
    """)
    return


@app.cell
def _(prompt):
    prompt(
        """Help me restate the problem.""",
        model=None,  # None: Claude Code's default; or e.g. "claude-fable-5-2"
        effort=None,  # None: default ("high" on Opus); or "low", "medium", "xhigh", "max"
        thinking=None,  # ignored: Claude Code 2.1.337 always thinks; use effort to think less
    )
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 2. Make a plan

    *A related problem? A simpler or partial problem? Work backwards? An auxiliary element? Split into parts? Are all the data used?*
    """)
    return


@app.cell
def _(prompt):
    prompt("""""")
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 3. Carry out the plan

    *A few lines at a time. Check every output.*
    """)
    return


@app.cell
def _(prompt):
    prompt("""""")
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 4. Look back

    *Check the result. Another method? Does it generalise? What was learned?*
    """)
    return


@app.cell
def _(prompt):
    prompt("""""")
    return


if __name__ == "__main__":
    app.run()
