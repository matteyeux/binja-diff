# Copyright 2026
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""Pairs worth fixing before belief propagation runs.

QBinDiff scores functions on feature vectors, which say little about small or
repetitive functions, and its assignment then places every one of them
somewhere. Most functions of a real upgrade are the same code relinked, and
that can be recognized outright: the code with its addresses masked, the
strings it refers to, what sits next to it and what it calls.

Each tier only acts on what the previous ones left, and only where the evidence
points at a single candidate on both sides. Everything else is left to the
matcher, which does better the fewer open rows it has.
"""

from __future__ import annotations

import difflib
import itertools
from bisect import bisect_left
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .backend import FunctionShape

#: Shorter code is too common to identify a function by, even where it happens
#: to be unique: the counterpart of a two-instruction stub is a coincidence.
MIN_UNIQUE_INSTRUCTIONS = 3

#: The same with constants masked too, which leaves less to be unique by.
MIN_OUTLINE_INSTRUCTIONS = 8

#: Share of lines two neighbours have to have in common to be paired in a gap.
GAP_SIMILARITY = 0.6

#: What identical code, constants included, scores above a perfect line match.
SAME_CODE_BONUS = 0.25

#: Largest gap searched, in candidate pairs. A bigger hole between two anchors
#: says little about where inside it a function belongs, and costs more to look.
MAX_GAP_PAIRS = 2500

#: Longest function compared line by line in a gap.
MAX_GAP_LINES = 1500


class AnchorFinder:
    """Accumulates one-to-one pairs between two programs' functions.

    ``primary`` and ``secondary`` map function addresses to their shapes;
    ``allowed`` vetoes a pair other evidence contradicts (two different symbol
    names, say). ``checkpoint`` is called regularly and may raise to cancel.
    """

    def __init__(
        self,
        primary: Mapping[int, FunctionShape],
        secondary: Mapping[int, FunctionShape],
        *,
        primary_imports: Mapping[int, str] | None = None,
        secondary_imports: Mapping[int, str] | None = None,
        allowed: Callable[[int, int], bool] | None = None,
        checkpoint: Callable[[], None] | None = None,
    ):
        self._left, self._right = primary, secondary
        self._left_order, self._right_order = sorted(primary), sorted(secondary)
        self._left_index = {addr: i for i, addr in enumerate(self._left_order)}
        self._right_index = {addr: i for i, addr in enumerate(self._right_order)}
        self._allowed = allowed or (lambda left, right: True)
        self._checkpoint = checkpoint or (lambda: None)
        self._left_keys = _content_keys(primary, primary_imports or {})
        self._right_keys = _content_keys(secondary, secondary_imports or {})
        self.pairs: dict[int, int] = {}
        self._taken: set[int] = set()

    def add(self, pairs: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
        """Record pairs, skipping any whose either side is already placed."""

        added = []
        for left, right in pairs:
            if left in self.pairs or right in self._taken or not self._allowed(left, right):
                continue
            self.pairs[left] = right
            self._taken.add(right)
            added.append((left, right))
        return added

    def same_code(self, left: int, right: int) -> bool:
        return self._left_keys[left] == self._right_keys[right]

    # -- tiers -------------------------------------------------------------

    def unique_code(self) -> list[tuple[int, int]]:
        """Same code, strings and imports, found once on each side."""

        return self._unique(
            {a: k for a, k in self._left_keys.items() if self._identifying(self._left[a])},
            {a: k for a, k in self._right_keys.items() if self._identifying(self._right[a])},
        )

    def unique_outline(self) -> list[tuple[int, int]]:
        """Same code but for its constants, found once on each side.

        Whatever :meth:`gaps` would settle by position has to come after this: a
        function that moved out of its gap leaves a hole that something merely
        similar fits into. It must not seed :meth:`neighbours`, for the reason
        given there.
        """

        def keys(shapes: Mapping[int, FunctionShape]) -> dict[int, object]:
            return {
                a: s.outline
                for a, s in shapes.items()
                if s.outline and s.count >= MIN_OUTLINE_INSTRUCTIONS
            }

        return self._unique(keys(self._left), keys(self._right))

    def unique_strings(self) -> list[tuple[int, int]]:
        """The same strings, where no other function refers to exactly those.

        What finds a function whose code was edited: messages outlive the code
        around them.
        """

        def keys(shapes: Mapping[int, FunctionShape]) -> dict[int, object]:
            return {a: tuple(sorted(s.strings)) for a, s in shapes.items() if s.strings}

        return self._unique(keys(self._left), keys(self._right))

    def neighbours(self) -> list[tuple[int, int]]:
        """Same code directly beside a pair already made.

        Repeated helpers are told apart by where they sit: a linker keeps the
        order of an object file. Run this from independent evidence only. Seeded
        from :meth:`callees` or :meth:`unique_outline` it chained along runs of identical stubs, one off,
        and was wrong more often than right.
        """

        added = []
        queue = list(self.pairs.items())
        while queue:
            left, right = queue.pop()
            if left not in self._left_index or right not in self._right_index:
                continue
            for step in (1, -1):
                i, j = self._left_index[left] + step, self._right_index[right] + step
                if not (0 <= i < len(self._left_order) and 0 <= j < len(self._right_order)):
                    continue
                beside = (self._left_order[i], self._right_order[j])
                if self.same_code(*beside):
                    new = self.add([beside])
                    added += new
                    queue += new
        return added

    def callees(self) -> list[tuple[int, int]]:
        """What two copies of the same code call, call site by call site."""

        added = []
        queue = list(self.pairs.items())
        while queue:
            left, right = queue.pop()
            if left not in self._left or right not in self._right:
                continue
            if not self.same_code(left, right):
                continue
            new = self.add(
                (a, b)
                for a, b in zip(self._left[left].targets, self._right[right].targets, strict=False)
                if a in self._left and b in self._right
            )
            added += new
            queue += new
        return added

    def gaps(
        self,
        left_lines: Callable[[int], Sequence[str]],
        right_lines: Callable[[int], Sequence[str]],
    ) -> list[tuple[int, int]]:
        """Similar code between the same two anchors, kept in order.

        Runs of near-identical accessors tie on every score, so which one a
        function is depends on its place in the run: each gap is aligned as a
        sequence rather than by picking the best pair first. What moved within
        its gap is then paired by similarity alone.

        The first pass takes consecutive anchors as they come, which follows a
        block of code that moved as a whole. The second keeps only the anchors
        in the common order, so one that jumped elsewhere no longer splits the
        gap it left.
        """

        added = []
        for in_common_order in (False, True):
            anchors = sorted(
                (self._left_index[a], self._right_index[b])
                for a, b in self.pairs.items()
                if a in self._left_index and b in self._right_index
            )
            if in_common_order:
                anchors = _common_order(anchors)
            for (i, j), (i_next, j_next) in itertools.pairwise(anchors):
                left = [a for a in self._left_order[i + 1 : i_next] if a not in self.pairs]
                right = [b for b in self._right_order[j + 1 : j_next] if b not in self._taken]
                if left and right and len(left) * len(right) <= MAX_GAP_PAIRS:
                    self._checkpoint()
                    added += self.add(self._align_gap(left, right, left_lines, right_lines))
        return added

    def _align_gap(self, left, right, left_lines, right_lines) -> list[tuple[int, int]]:
        scores: dict[tuple[int, int], float] = {}
        for j, b in enumerate(right):
            b_lines = right_lines(b)
            if not 0 < len(b_lines) <= MAX_GAP_LINES:
                continue
            matcher = difflib.SequenceMatcher(None, autojunk=False)
            matcher.set_seq2(b_lines)
            for i, a in enumerate(left):
                if not self._allowed(a, b):
                    continue
                if self.same_code(a, b):
                    # Constants included, which the lines leave out: worth more
                    # than any pair that merely reads alike.
                    scores[i, j] = 1.0 + SAME_CODE_BONUS
                    continue
                a_lines = left_lines(a)
                if not 0 < len(a_lines) <= MAX_GAP_LINES:
                    continue
                matcher.set_seq1(a_lines)
                # Each bound is cheaper than the next and never too low.
                if (
                    matcher.real_quick_ratio() >= GAP_SIMILARITY
                    and matcher.quick_ratio() >= GAP_SIMILARITY
                    and (ratio := matcher.ratio()) >= GAP_SIMILARITY
                ):
                    scores[i, j] = ratio

        in_order = _best_in_order(scores, len(left), len(right))
        moved = sorted((-score, abs(i - j), i, j) for (i, j), score in scores.items())
        # `add` keeps the first claim on a function, so order comes before score.
        return [(left[i], right[j]) for i, j in in_order] + [
            (left[i], right[j]) for _score, _distance, i, j in moved
        ]

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _identifying(shape: FunctionShape) -> bool:
        return shape.count >= MIN_UNIQUE_INSTRUCTIONS

    def _unique(
        self, left: Mapping[int, object], right: Mapping[int, object]
    ) -> list[tuple[int, int]]:
        left_once = _once((a, k) for a, k in left.items() if a not in self.pairs)
        right_once = _once((a, k) for a, k in right.items() if a not in self._taken)
        return self.add(
            (addr, right_once[key]) for key, addr in left_once.items() if key in right_once
        )


def _best_in_order(
    scores: Mapping[tuple[int, int], float], rows: int, columns: int
) -> list[tuple[int, int]]:
    """The heaviest set of pairs that crosses nowhere, by dynamic programming."""

    best = [[0.0] * (columns + 1) for _ in range(rows + 1)]
    for i in range(rows - 1, -1, -1):
        for j in range(columns - 1, -1, -1):
            best[i][j] = max(best[i + 1][j], best[i][j + 1])
            if (score := scores.get((i, j))) is not None:
                best[i][j] = max(best[i][j], score + best[i + 1][j + 1])
    pairs, i, j = [], 0, 0
    while i < rows and j < columns:
        score = scores.get((i, j))
        if score is not None and best[i][j] == score + best[i + 1][j + 1]:
            pairs.append((i, j))
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1
    return pairs


def _common_order(anchors: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """The longest run of anchors whose order agrees on both sides."""

    tails: list[int] = []
    tail_index: list[int] = []
    previous: list[int] = []
    for index, (_left, right) in enumerate(anchors):
        place = bisect_left(tails, right)
        previous.append(tail_index[place - 1] if place else -1)
        if place == len(tails):
            tails.append(right)
            tail_index.append(index)
        else:
            tails[place] = right
            tail_index[place] = index
    kept = []
    index = tail_index[-1] if tail_index else -1
    while index >= 0:
        kept.append(anchors[index])
        index = previous[index]
    return kept[::-1]


def _once(items: Iterable[tuple[int, object]]) -> dict[object, int]:
    """key -> address, for the keys exactly one address has."""

    found: dict[object, int] = {}
    repeated = set()
    for addr, key in items:
        if key in found:
            repeated.add(key)
        found[key] = addr
    for key in repeated:
        del found[key]
    return found


def _content_keys(
    shapes: Mapping[int, FunctionShape], imports: Mapping[int, str]
) -> dict[int, tuple]:
    """What makes two functions the same code: text, strings, imported callees.

    A call target's address is masked out of the text, but an import's name is
    the same in both builds, and is what separates two one-line wrappers.
    """

    return {
        addr: (
            shape.digest,
            shape.strings,
            tuple(imports[target] for target in shape.targets if target in imports),
        )
        for addr, shape in shapes.items()
    }
