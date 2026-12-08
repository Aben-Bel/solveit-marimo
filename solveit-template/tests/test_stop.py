"""Stop: a separate path that cancels a working Run; if Stop fails, the Run is unaffected."""

import ast
import asyncio

import pytest

import solveit
from conftest import FakeCell, add_prompt


def md_value(source):
    call = ast.parse(source).body[0].value
    if isinstance(call.func, ast.Attribute) and call.func.attr == "callout":
        call = call.func.value
    return ast.literal_eval(call.args[0])


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(solveit, "_running", {})
    monkeypatch.setattr(solveit, "_stop_buttons", {})
    monkeypatch.setattr(solveit, "TICK", 0.01)


def slow_ask(started, finish=None):
    """An ask that records one step, streams some text, then waits (for finish, or forever)."""
    async def ask(context, user_fns=(), calls=None, system_prompt=None, progress=None):
        progress.add_text("Checking cell 0.")
        calls.append(["read_cell", {"i": 0}, "a = 1"])
        progress.calls = calls
        progress.step(0)
        progress.event({"type": "content_block_delta",
                        "delta": {"type": "text_delta", "text": "Half an ans"}})
        started.set()
        if finish is None:
            await asyncio.sleep(3600)
        await finish.wait()
        return "the full answer"
    return ask


async def start_run(page, monkeypatch, finish=None):
    started = asyncio.Event()
    monkeypatch.setattr(solveit, "ask", slow_ask(started, finish))
    page.cells.append(FakeCell("a = 1"))
    p = add_prompt(page, "go")
    task = solveit._start(p.id, "run")
    await asyncio.wait_for(started.wait(), 5)
    return p, task


async def test_stop_keeps_what_happened_so_far(page, agent, monkeypatch):
    p, task = await start_run(page, monkeypatch)
    assert p.id in solveit._running
    await solveit.stop_run(p.id)
    await asyncio.wait_for(task, 5)
    assert not task.cancelled()                                   # the Run ended normally
    answer = page.cells[page.index(p.id) + 1]
    text = solveit.note_text(answer.code)
    assert text.startswith("Half an ans\n\n**Stopped by you after ")
    details = md_value(answer.code)
    assert "<em>Claude:</em> Checking cell 0." in details and "read_cell" in details
    assert "thinking" not in details and "stopping" not in details
    assert solveit._running == {}


async def test_stop_shows_stopping_until_the_run_ends(page, agent, monkeypatch):
    p, task = await start_run(page, monkeypatch)
    entry = solveit._running[p.id]
    await solveit.stop_run(p.id)
    assert entry[1].render().startswith("_stopping… ")
    await asyncio.wait_for(task, 5)


async def test_stop_with_nothing_running_does_nothing(page, agent):
    p = add_prompt(page, "go")
    before = [c.code for c in page.cells]
    await solveit.stop_run(p.id)
    await solveit.stop_run("not-a-cell")
    assert [c.code for c in page.cells] == before and agent.calls == []


async def test_second_stop_is_harmless(page, agent, monkeypatch):
    p, task = await start_run(page, monkeypatch)
    await solveit.stop_run(p.id)
    await solveit.stop_run(p.id)
    await asyncio.wait_for(task, 5)
    assert solveit.note_text(page.cells[page.index(p.id) + 1].code).count("Stopped by you") == 1


async def test_run_without_stop_is_unchanged(page, agent, monkeypatch):
    finish = asyncio.Event()
    p, task = await start_run(page, monkeypatch, finish)
    finish.set()
    await asyncio.wait_for(task, 5)
    assert solveit.note_text(page.cells[page.index(p.id) + 1].code) == "the full answer"
    assert solveit._running == {}
    await solveit.stop_run(p.id)                                  # after the Run: nothing to stop
    assert solveit.note_text(page.cells[page.index(p.id) + 1].code) == "the full answer"


async def test_a_failing_stop_leaves_the_run_alone(page, agent, monkeypatch, capsys):
    finish = asyncio.Event()
    p, task = await start_run(page, monkeypatch, finish)

    async def broken(cell_id):
        raise RuntimeError("stop is broken")

    monkeypatch.setattr(solveit, "stop_run", broken)
    monkeypatch.setattr(solveit, "_has_document", lambda: True)
    solveit._click(p.id, "stop", 0)
    await asyncio.sleep(0.05)
    assert not task.done()                                        # the Run is still working
    finish.set()
    await asyncio.wait_for(task, 5)
    assert solveit.note_text(page.cells[page.index(p.id) + 1].code) == "the full answer"


async def test_other_cancellation_is_not_turned_into_an_answer(page, agent, monkeypatch):
    p, task = await start_run(page, monkeypatch)
    task.cancel()                                                 # e.g. the kernel shutting down
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "Stopped by you" not in page.cells[page.index(p.id) + 1].code
    assert solveit._running == {}


async def test_a_newer_run_keeps_its_entry(page, agent, monkeypatch):
    p, first = await start_run(page, monkeypatch)
    second = asyncio.get_running_loop().create_task(asyncio.sleep(3600))
    progress = solveit.Progress()
    solveit._running[p.id] = (second, progress)                   # a second Run took over
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert solveit._running[p.id] == (second, progress)
    second.cancel()


async def test_stop_button_and_click_routes(page, agent, monkeypatch, running_cell=None):
    from types import SimpleNamespace
    rc = SimpleNamespace(cell_id="c", filename="/tmp/nb/dialog.py")
    monkeypatch.setattr(solveit, "_runtime", lambda: rc)
    out = solveit.prompt("x").text
    assert out.index("Run") < out.index("Stop") < out.index("Add code")
    assert solveit._stop_buttons["c"] is not None
    assert len(solveit._prompts["c"]) == 5                       # the prompt record is unchanged
    calls = []

    async def fake_cli(*args, stdin=""):
        calls.append((args, stdin))
        if args[:2] == ("pair", "list"):
            return '{"notebooks": [{"id": "nb-1", "path": "/tmp/nb/dialog.py"}]}'
        return "{}"

    monkeypatch.setattr(solveit, "_cli", fake_cli)
    monkeypatch.setattr(solveit, "_has_document", lambda: False)
    solveit._click("c", "stop", 0)                                # a browser click: relayed
    await asyncio.gather(*solveit._tasks)
    assert "solveit._start('c', 'stop')" in calls[-1][1]
