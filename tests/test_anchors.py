"""Cover the anchor tiers: what pairs two functions before the matcher runs.

Each tier is checked for what it must pair and, more importantly, for what it
must leave alone: an anchor is final, so a wrong one cannot be recovered.

    .venv/bin/python tests/test_anchors.py
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "_bootstrap", Path(__file__).resolve().parent / "bootstrap.py"
)
assert _spec is not None and _spec.loader is not None
_bootstrap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_bootstrap)
_bootstrap.install()

from binja_diff.core import anchors, engine  # noqa: E402
from binja_diff.core.backend import FunctionShape, ProgramBackendBinja  # noqa: E402

check = _bootstrap.check
stubs = _bootstrap.stubs()
TT = stubs.InstructionTextTokenType


def shape(code: str, *, count: int = 10, strings=(), targets=()) -> FunctionShape:
    return FunctionShape(count, code.encode(), tuple(strings), tuple(targets))


def test_unique_code():
    print("relocated code pairs only when unambiguous")
    left = {1: shape("a"), 2: shape("twin"), 3: shape("twin"), 4: shape("tiny", count=2)}
    right = {10: shape("twin"), 20: shape("a"), 40: shape("tiny", count=2)}
    finder = anchors.AnchorFinder(left, right)
    finder.unique_code()
    check("the unique function pairs", finder.pairs == {1: 20}, f"{finder.pairs}")

    vetoed = anchors.AnchorFinder(left, right, allowed=lambda a, b: False)
    vetoed.unique_code()
    check("a veto is respected", vetoed.pairs == {})


def test_imports_tell_wrappers_apart():
    print("two wrappers with the same text differ by what they import")
    left = {1: shape("w", targets=[100]), 2: shape("w", targets=[200])}
    right = {11: shape("w", targets=[900]), 12: shape("w", targets=[800])}
    finder = anchors.AnchorFinder(
        left,
        right,
        primary_imports={100: "malloc", 200: "free"},
        secondary_imports={800: "malloc", 900: "free"},
    )
    finder.unique_code()
    check("each follows its import", finder.pairs == {1: 12, 2: 11}, f"{finder.pairs}")


def test_strings():
    print("strings pair edited code, unless shared or absent")
    left = {
        1: shape("a", strings=["bad magic"]),
        2: shape("b", strings=["oom"]),
        3: shape("c", strings=["oom"]),
        4: shape("d"),
    }
    right = {
        10: shape("A", strings=["bad magic"]),
        20: shape("B", strings=["oom"]),
        40: shape("D"),
    }
    finder = anchors.AnchorFinder(left, right)
    finder.unique_strings()
    check("only the unique message pairs", finder.pairs == {1: 10}, f"{finder.pairs}")


def test_outline():
    print("code whose constants shifted pairs when long enough and unique")

    def outlined(code: str, outline: str, count: int = 10) -> FunctionShape:
        return FunctionShape(count, code.encode(), (), (), outline.encode())

    left = {
        1: outlined("a", "same"),
        2: outlined("b", "twin"),
        3: outlined("c", "twin"),
        4: outlined("d", "short", count=4),
        5: shape("e"),
    }
    right = {
        10: outlined("A", "same"),
        20: outlined("B", "twin"),
        40: outlined("D", "short", count=4),
        50: shape("E"),
    }
    finder = anchors.AnchorFinder(left, right)
    finder.unique_code()
    check("different constants are different code", finder.pairs == {}, f"{finder.pairs}")
    finder.unique_outline()
    check("the unique outline pairs", finder.pairs == {1: 10}, f"{finder.pairs}")


def test_neighbours_and_callees():
    print("identical helpers follow their neighbours and callers")
    left = {1: shape("anchor"), 2: shape("stub"), 5: shape("x"), 6: shape("stub")}
    right = {10: shape("anchor"), 20: shape("stub"), 50: shape("y"), 60: shape("stub")}
    finder = anchors.AnchorFinder(left, right)
    finder.unique_code()
    finder.neighbours()
    check("only the one beside the anchor", finder.pairs == {1: 10, 2: 20}, f"{finder.pairs}")

    left = {1: shape("caller", targets=[8, 9]), 8: shape("p"), 9: shape("p")}
    right = {10: shape("caller", targets=[90, 80]), 80: shape("p"), 90: shape("p")}
    finder = anchors.AnchorFinder(left, right)
    finder.unique_code()
    finder.callees()
    check("call order decides", finder.pairs == {1: 10, 8: 90, 9: 80}, f"{finder.pairs}")


def test_gaps_keep_order():
    print("a run of look-alikes is aligned in order, around an insertion")
    names = ["first", "g1", "g2", "g3", "last"]
    left = {i: shape(name) for i, name in enumerate(names)}
    right = {
        10 + i: shape(name) for i, name in enumerate(["first", "g1", "new", "g2'", "g3", "last"])
    }
    getter = ("ldr", "ret")
    finder = anchors.AnchorFinder(left, right)
    finder.add([(0, 10), (4, 15)])
    finder.gaps(lambda addr: getter, lambda addr: ("brk", "nop", "b") if addr == 12 else getter)
    check(
        "the insertion shifts nothing",
        finder.pairs == {0: 10, 4: 15, 1: 11, 2: 13, 3: 14},
        f"{finder.pairs}",
    )

    finder = anchors.AnchorFinder(left, right)
    finder.add([(0, 10), (4, 15)])
    finder.gaps(lambda addr: ("a", "b"), lambda addr: ("c", "d"))
    same = {1: 11, 3: 14}
    check(
        "unlike code stays open, identical code does not",
        finder.pairs == {0: 10, 4: 15, **same},
        f"{finder.pairs}",
    )


def test_common_order():
    print("an anchor that jumped elsewhere is left out of the order")
    check(
        "outlier dropped",
        anchors._common_order([(0, 0), (1, 9), (2, 1), (3, 2)]) == [(0, 0), (2, 1), (3, 2)],
    )
    check("nothing in, nothing out", anchors._common_order([]) == [])


def test_cancellation():
    print("a checkpoint can stop the search")

    class Stop(Exception):
        pass

    def stop():
        raise Stop

    finder = anchors.AnchorFinder(
        {i: shape(f"l{i}") for i in range(3)},
        {i: shape(f"r{i}") for i in range(3)},
        checkpoint=stop,
    )
    finder.add([(0, 0), (2, 2)])
    try:
        finder.gaps(lambda addr: ("a",), lambda addr: ("a",))
        stopped = False
    except Stop:
        stopped = True
    check("raised out of the gap pass", stopped)


def insn(mnemonic: str, *operands):
    tokens = [stubs.Token(TT.InstructionToken, mnemonic)]
    return ([*tokens, *(stubs.Token(*operand) for operand in operands)], 4)


def relinked(base: int, constant: int, message: str | None = None, name: str = "sub_{:x}"):
    """One function at ``base``, calling ``base + 0x100``, with a page offset."""

    bv = stubs.BinaryView(f"view_{base:x}")
    block = stubs.BasicBlock(
        base,
        [
            insn("adrp", (TT.IntegerToken, hex(base & ~0xFFF), base & ~0xFFF)),
            insn("add", (TT.IntegerToken, hex(base & 0xFFF), base & 0xFFF)),
            insn("cmp", (TT.IntegerToken, hex(constant), constant)),
            insn("bl", (TT.PossibleAddressToken, hex(base + 0x100), base + 0x100)),
        ],
    )
    bv.functions.append(stubs.Function(bv, base, name.format(base), [block]))
    if message is not None:
        bv.get_data_refs_from = lambda addr: [0x9000] if addr == base + 4 else []
        bv.get_string_at = lambda addr: type("Str", (), {"value": message})()
    return bv


def shape_of(bv) -> FunctionShape:
    found = ProgramBackendBinja(bv).function_shape(bv.functions[0])
    assert found is not None
    return found


def test_function_shape():
    print("a shape survives relinking but not a changed constant")
    first = shape_of(relinked(0x1010, 0x2A, "hello"))
    moved = shape_of(relinked(0x5450, 0x2A, "hello"))
    patched = shape_of(relinked(0x5450, 0x63, "hello"))
    check("addresses and page offsets are masked", first.digest == moved.digest)
    check("a constant is not", first.digest != patched.digest)
    check("except in the outline", first.outline == patched.outline != b"")
    check("the string is kept", first.strings == ("hello",), f"{first.strings}")
    check("so is the call target", first.targets == (0x1110,), f"{first.targets}")
    empty = stubs.Function(stubs.BinaryView("v"), 0x10, "imp", [])
    backend = ProgramBackendBinja(stubs.BinaryView("v"))
    check("a function without code has none", backend.function_shape(empty) is None)


def test_symbols_outrank_code():
    print("same code under a name that belongs elsewhere is not anchored")
    import numpy as np
    from qbindiff.loader import Program

    def anchored(left_name: str, right_name: str, extra: str | None) -> bool:
        views = [
            relinked(0x1010, 1, "message", name=left_name),
            relinked(0x5450, 1, "message", name=right_name),
        ]
        # Distinct bytes, so the exact-bytes anchor stays out of it.
        for fill, bv in zip((b"A", b"B"), views, strict=True):
            bv.read = lambda addr, length, fill=fill: fill * length
        if extra is not None:
            block = stubs.BasicBlock(0x9000, [insn("nop")])
            views[1].functions.append(stubs.Function(views[1], 0x9000, extra, [block]))
        programs = [Program.from_backend(ProgramBackendBinja(bv)) for bv in views]
        maps = [{a: i for i, (a, _) in enumerate(program.items())} for program in programs]
        sim = np.full((len(maps[0]), len(maps[1])), 0.1, dtype=np.float32)
        engine.match_named_functions(
            sim, *programs, *maps, primary_bv=views[0], secondary_bv=views[1]
        )
        return bool(sim[maps[0][0x1010], maps[1][0x5450]] == 1)

    check("unnamed code is anchored", anchored("sub_1010", "sub_5450", None))
    check("a renamed function still is", anchored("old_name", "new_name", None))
    check("unless the name exists elsewhere", not anchored("encrypt", "decrypt", "encrypt"))


def main() -> int:
    return _bootstrap.run(
        [
            test_unique_code,
            test_imports_tell_wrappers_apart,
            test_strings,
            test_outline,
            test_neighbours_and_callees,
            test_gaps_keep_order,
            test_common_order,
            test_cancellation,
            test_function_shape,
            test_symbols_outrank_code,
        ]
    )


if __name__ == "__main__":
    sys.exit(main())
