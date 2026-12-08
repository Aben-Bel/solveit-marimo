"""Fakes for the marimo code-mode interface and the Claude agent."""

import itertools
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest
from claude_agent_sdk import ResultMessage

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import solveit  # noqa: E402

_ids = itertools.count()


@dataclass
class FakeCell:
    code: str
    output: object = None
    console_outputs: list = field(default_factory=list)
    id: str = field(default_factory=lambda: f"c{next(_ids)}")
    hide_code: bool = False


def html_output(data, mimetype="text/html"):
    return SimpleNamespace(mimetype=mimetype, data=data)


def stdout(data):
    return SimpleNamespace(channel="stdout", data=data)


def stderr(data):
    return SimpleNamespace(channel="stderr", data=data)


class FakeView:
    def __init__(self, cells):
        self._cells = cells

    def values(self):
        return list(self._cells)

    def __getitem__(self, i):
        return self._cells[i]

    def __len__(self):
        return len(self._cells)


class FakePage:
    """In-memory notebook that mimics the parts of marimo code mode solveit uses."""

    def __init__(self, codes=(), env=None):
        self.cells = [c if isinstance(c, FakeCell) else FakeCell(c) for c in codes]
        self.globals = {} if env is None else env
        self.ran = []
        self.contexts = []

    def ctx(self, **kwargs):
        self.contexts.append(kwargs)
        return FakeCtx(self)

    def index(self, cid):
        return next(i for i, c in enumerate(self.cells) if c.id == cid)

    def codes(self):
        return [c.code for c in self.cells]


class FakeCtx:
    def __init__(self, page):
        self.page = page
        self.entered = False

    @property
    def cells(self):
        return FakeView(self.page.cells)

    @property
    def globals(self):
        return self.page.globals

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, *exc):
        return False

    def create_cell(self, code, *, after=None, hide_code=True):
        assert self.entered, "edits need `async with`"
        cell = FakeCell(code, hide_code=hide_code)
        self.page.cells.insert(self.page.index(after) + 1, cell)
        return cell.id

    def edit_cell(self, cid, code=None, *, hide_code=None):
        assert self.entered, "edits need `async with`"
        cell = self.page.cells[self.page.index(cid)]
        if code is not None:
            cell.code = code
        if hide_code is not None:                                 # like marimo: None keeps it
            cell.hide_code = hide_code

    def delete_cell(self, cid):
        assert self.entered, "edits need `async with`"
        del self.page.cells[self.page.index(cid)]

    def run_cell(self, cid):
        assert self.entered, "edits need `async with`"
        self.page.ran.append(cid)


class FakeAgent:
    """Stands in for claude_agent_sdk.query and records each call."""

    def __init__(self, answer="the answer"):
        self.answer = answer
        self.calls = []
        self.before = []          # messages (e.g. tool calls) yielded before the result

    def __call__(self, *, prompt, options):
        self.calls.append(SimpleNamespace(
            prompt=prompt, options=options,
            api_key_in_environ="ANTHROPIC_API_KEY" in os.environ,
            api_key_in_options="ANTHROPIC_API_KEY" in (options.env or {}),
        ))
        return self._messages()

    async def _messages(self):
        for message in self.before:
            yield message
        yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                            num_turns=1, session_id="s", result=self.answer)


@pytest.fixture
def page(monkeypatch):
    p = FakePage()
    monkeypatch.setattr(solveit, "_context", p.ctx)
    monkeypatch.setattr(solveit, "_prompts", {})
    monkeypatch.setattr(solveit, "_kinds", {})
    return p


@pytest.fixture
def agent(monkeypatch):
    a = FakeAgent()
    monkeypatch.setattr(solveit, "query", a)
    monkeypatch.delenv("SOLVEIT_FAKE_AGENT", raising=False)
    return a


def add_prompt(page, text, at=None, kind="prompt"):
    """Put a prompt (or annotate) cell on the fake page and register it as prompt() would."""
    cell = FakeCell(f'{kind}("""{text}""")')
    page.cells.insert(len(page.cells) if at is None else at, cell)
    solveit._prompts[cell.id] = (text, None, None, None)
    solveit._kinds[cell.id] = kind
    return cell
