"""User tools (&`fn`): any Python function works; its signature becomes the input schema."""

import dataclasses
import enum
import typing

import solveit
from conftest import add_prompt


def text(reply):
    return reply["content"][0]["text"]


def avg(a: list[float]) -> float:
    """takes a list of real numbers as argument and returns float representing the average"""
    return sum(a) / len(a)


@dataclasses.dataclass
class Point:
    x: float
    y: float


class Colour(enum.Enum):
    RED = "red"
    BLUE = "blue"


class Opaque:
    """A type with no data form."""


def norm(p: Point, scale: float = 1.0) -> float:
    """Length of p times scale."""
    return scale * (p.x ** 2 + p.y ** 2) ** 0.5


def mixed(tags: dict[str, int], pick: typing.Literal["a", "b"], c: Colour,
          maybe: typing.Optional[tuple[int, int]] = None):
    """Show what arrived, with types."""
    return repr((tags, pick, c, maybe))


def no_hints(a, b=2):
    return f"{a!r} {b!r}"


def stars(first: int, /, *rest: float, **named: str):
    """Positional-only, *args and **kwargs."""
    return repr((first, rest, named))


async def later(n: int) -> int:
    """An async function."""
    return n + 1


def uses_opaque(o: Opaque, n: int):
    """Takes a Python object."""
    return f"{type(o).__name__} {n}"


def unresolvable(x: "NotDefinedAnywhere") -> str:  # noqa: F821
    """Its hint cannot be resolved."""
    return repr(x)


def tool(fn):
    (t,) = solveit.user_tools(f"&`{fn.__name__}`", {fn.__name__: fn})
    return t


async def test_avg_exactly_as_written():
    t = tool(avg)
    assert t.description.startswith("takes a list of real numbers")
    assert t.input_schema == {"type": "object", "required": ["a"], "properties": {
        "a": {"type": "array", "items": {"type": "number"}}}}
    assert text(await t.handler({"a": [1, 2, 3.5, 5.5]})) == "3.0"


async def test_dataclass_defaults_and_nested_schema():
    t = tool(norm)
    assert t.input_schema["required"] == ["p"]
    point = t.input_schema["properties"]["p"]
    assert point["type"] == "object" and set(point["properties"]) == {"x", "y"}
    assert text(await t.handler({"p": {"x": 3, "y": 4}})) == "5.0"
    assert text(await t.handler({"p": {"x": 3, "y": 4}, "scale": 2})) == "10.0"


def line(a: Point, b: Point) -> float:
    """Distance between two points."""
    return ((a.x - b.x) ** 2 + (a.y - b.y) ** 2) ** 0.5


def path(points: list[Point]) -> int:
    """Number of points."""
    return len(points)


async def test_shared_nested_types_use_defs():
    t = tool(path)
    assert t.input_schema["properties"]["points"]["items"] == {"$ref": "#/$defs/Point"}
    assert set(t.input_schema["$defs"]["Point"]["properties"]) == {"x", "y"}
    assert text(await t.handler({"points": [{"x": 0, "y": 0}, {"x": 1, "y": 1}]})) == "2"
    assert text(await tool(line).handler({"a": {"x": 0, "y": 0}, "b": {"x": 3, "y": 4}})) == "5.0"


async def test_values_arrive_as_the_declared_types():
    t = tool(mixed)
    props = t.input_schema["properties"]
    assert props["pick"]["enum"] == ["a", "b"] and t.input_schema["required"] == ["tags", "pick", "c"]
    out = text(await t.handler({"tags": {"x": 1}, "pick": "a", "c": "red", "maybe": [1, 2]}))
    assert out == "({'x': 1}, 'a', <Colour.RED: 'red'>, (1, 2))"


async def test_no_hints_and_no_docstring():
    t = tool(no_hints)
    assert t.description == "Python function no_hints(a, b=2)"
    assert t.input_schema["properties"] == {"a": {}, "b": {}} and t.input_schema["required"] == ["a"]
    assert text(await t.handler({"a": [1, {"k": None}]})) == "[1, {'k': None}] 2"


async def test_positional_only_args_and_kwargs():
    t = tool(stars)
    props = t.input_schema["properties"]
    assert props["rest"] == {"type": "array", "items": {"type": "number"}}
    assert props["named"] == {"type": "object", "additionalProperties": {"type": "string"}}
    assert t.input_schema["required"] == ["first"]
    out = text(await t.handler({"first": 1, "rest": [2, 3.5], "named": {"k": "v"}}))
    assert out == "(1, (2.0, 3.5), {'k': 'v'})"


async def test_async_function_is_awaited():
    assert text(await tool(later).handler({"n": 41})) == "42"


async def test_type_without_data_form_and_unresolvable_hint():
    t = tool(uses_opaque)
    assert "no data form" in t.input_schema["properties"]["o"]["description"]
    assert t.input_schema["properties"]["n"] == {"type": "integer"}
    assert text(await t.handler({"o": {"any": "thing"}, "n": 1})) == "dict 1"   # passed as sent
    u = tool(unresolvable)
    assert u.input_schema["properties"]["x"] == {}
    assert text(await u.handler({"x": 5})) == "5"


async def test_bad_input_is_told_to_claude_not_raised():
    out = text(await tool(avg).handler({"a": ["one", 2]}))
    assert out.startswith("invalid arguments for avg(a: list[float]) -> float:")
    assert "`a`: " in out and "input_value='one'" in out               # names the bad value


async def test_function_errors_are_returned_as_text():
    out = text(await tool(avg).handler({"a": []}))
    assert out == "ZeroDivisionError: division by zero"


async def test_schema_passes_through_the_sdk_and_validates(page, agent):
    page.globals["avg"] = avg
    p = add_prompt(page, "average of 1 and 2? &`avg`")
    await solveit.run_prompt(p.id)
    server = agent.calls[0].options.mcp_servers["user"]
    assert "mcp__user__avg" in agent.calls[0].options.allowed_tools
    assert server["type"] == "sdk"
