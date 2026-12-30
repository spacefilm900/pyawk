"""Match end for a pattern that contains a shortest repetition.

Ordinary patterns keep the lazy DFA and the longest-match step. This
module runs only when the pattern contains ``*?``, ``+?``, ``??`` or
``{m,n}?``. It walks the automaton from an already chosen start and
returns the end that gawk 5.4.1 chooses.

The start is still the leftmost place a match can begin. A shortest
repetition prefers fewer characters, but a later part of the pattern may
force it to take more. Alternatives are not "first branch wins": the
leftmost branch decides whether the match used a shortest repetition, and
a longer match is then accepted when it does not lengthen those
repetitions. That is why ``a|ab*?`` matches ``ab`` on ``abc``, while
``ab*?|a`` matches ``a``.

The walk keeps one path per automaton position, so the work stays
proportional to the text length times the pattern size.
"""

from __future__ import annotations

from pyawk.regex import BOL, EOL, Alt, Cat, Chars, Repeat

# Instruction kinds.
_BYTE, _SPLIT, _ENTER, _EXIT, _BOL, _EOL, _MATCH = range(7)


class _Thread:
    """One path through the automaton at the current text position."""

    __slots__ = ("counts", "enters", "minvalid", "pri")

    def __init__(self, nmin: int) -> None:
        self.counts = [0] * nmin
        self.enters: list[tuple[int, int]] = []
        self.minvalid = False
        self.pri = 0

    def copy(self) -> _Thread:
        other = _Thread(0)
        other.counts = self.counts[:]
        other.enters = self.enters[:]
        other.minvalid = self.minvalid
        other.pri = self.pri
        return other


def end_at(tree: object, text: str, start: int) -> int:
    """End of the chosen match starting at ``start``, or -1 if none."""
    prog, prog_start, nmin = _compile(tree)
    # gawk 5.4.1 scores a shortest repetition by the bytes it consumed,
    # even in a UTF-8 locale. ``match("aé", /.*.+?/)`` is length 1 there.
    # Counting characters would choose length 2 and disagree with gawk.
    offsets = [0]
    for ch in text:
        offsets.append(offsets[-1] + len(ch.encode("utf-8", "surrogateescape")))
    return _match_end(prog, prog_start, nmin, text, start, offsets)


def _compile(tree: object) -> tuple[list[tuple], int, int]:
    insts: list[tuple] = []
    nmin = 0

    def emit(inst: tuple) -> int:
        insts.append(inst)
        return len(insts) - 1

    def build(node: object, nxt: int) -> int:
        nonlocal nmin
        t = type(node)
        if t is Chars:
            return emit((_BYTE, node, nxt))
        if node is BOL:
            return emit((_BOL, nxt))
        if node is EOL:
            return emit((_EOL, nxt))
        if t is Cat:
            cur = nxt
            for item in reversed(node.items):  # type: ignore[attr-defined]
                cur = build(item, cur)
            return cur
        if t is Alt:
            cur = nxt
            branches = node.branches  # type: ignore[attr-defined]
            for i, branch in enumerate(reversed(branches)):
                start = build(branch, nxt)
                if i == 0:
                    cur = start
                else:
                    cur = emit((_SPLIT, start, cur, True))
            return cur
        if t is Repeat:
            inner, lo, hi, minimal = node.node, node.min, node.max, node.minimal  # type: ignore[attr-defined]
            rid = None
            if minimal:
                rid = nmin
                nmin += 1
                after = emit((_EXIT, rid, nxt))
            else:
                after = nxt
            if hi is None:
                split = emit((_SPLIT, 0, 0, False))
                body = build(inner, split)
                insts[split] = (_SPLIT, body, after, False)
                cur = split
            else:
                cur = after
                for _ in range(hi - lo):
                    body = build(inner, cur)
                    cur = emit((_SPLIT, body, after, False))
            for _ in range(lo):
                cur = build(inner, cur)
            if rid is not None:
                cur = emit((_ENTER, rid, cur))
            return cur
        return nxt  # EMPTY

    match = emit((_MATCH,))
    start = build(tree, match)
    return insts, start, nmin


def _match_end(
    prog: list[tuple], start: int, nmin: int, text: str, at: int, offsets: list[int]
) -> int:
    threads = _closure(prog, text, at, [(start, _Thread(nmin))], offsets)
    best_end = -1
    best_score = 0
    pos = at
    while True:
        accepts = [t for pc, group in threads.items() if prog[pc][0] == _MATCH for t in group]
        # Left alternative first, then a path that finished a shortest
        # repetition. Only this first accept sets the bound.
        accepts.sort(key=lambda t: (t.pri, not t.minvalid, sum(t.counts)))
        if accepts and best_end < 0:
            best_end = pos
            best_score = _score(accepts[0]) if accepts[0].minvalid else 0
        if best_end >= 0:
            for t in accepts:
                score = _score(t)
                if pos > best_end and ((not t.minvalid) or score >= best_score):
                    best_end = pos
                    if t.minvalid:
                        best_score = max(best_score, score)
        if pos == len(text) or not threads:
            break
        # Once a shortest repetition has fixed the bound, a thread still
        # inside one can only lengthen it. Those later accepts are rejected.
        if (
            best_end >= 0
            and best_score > 0
            and all(
                prog[pc][0] == _MATCH or all(t.enters for t in group)
                for pc, group in threads.items()
            )
        ):
            break
        ch = text[pos]
        stepped: list[tuple[int, _Thread]] = []
        for pc, group in threads.items():
            inst = prog[pc]
            if inst[0] == _BYTE and ch in inst[1]:
                for t in group:
                    stepped.append((inst[2], t.copy()))
        pos += 1
        threads = _closure(prog, text, pos, stepped, offsets)
    return best_end


def _score(t: _Thread) -> int:
    return (10**9 - sum(t.counts)) if t.minvalid else 0


def _closure(
    prog: list[tuple],
    text: str,
    pos: int,
    seeds: list[tuple[int, _Thread]],
    offsets: list[int],
) -> dict[int, list[_Thread]]:
    best: dict[int, list[_Thread]] = {}
    seen: set[tuple] = set()
    stack = list(seeds)
    while stack:
        pc, thread = stack.pop()
        # Priority can grow when an alternative is re-entered inside a
        # repeat, so the visit key ignores it. Expand again only when a
        # better priority arrives.
        key = (pc, tuple(thread.counts), thread.minvalid)
        prev = next((item for item in seen if item[0] == key), None)
        if prev is not None and thread.pri >= prev[1]:
            continue
        seen.discard(prev)
        seen.add((key, thread.pri))
        inst = prog[pc]
        kind = inst[0]
        if kind == _SPLIT:
            right = thread.copy()
            if inst[3]:
                right.pri += 1
            stack.append((inst[2], right))
            stack.append((inst[1], thread))
        elif kind == _ENTER:
            nxt = thread.copy()
            nxt.enters.append((inst[1], pos))
            stack.append((inst[2], nxt))
        elif kind == _EXIT:
            nxt = thread.copy()
            rid, began = nxt.enters.pop()
            nxt.counts[rid] += offsets[pos] - offsets[began]
            nxt.minvalid = True
            stack.append((inst[2], nxt))
        elif kind == _BOL:
            if pos == 0:
                stack.append((inst[1], thread))
        elif kind == _EOL:
            if pos == len(text):
                stack.append((inst[1], thread))
        elif kind == _MATCH:
            best.setdefault(pc, []).append(thread)
        else:
            slot = best.get(pc)
            rank = (thread.pri, thread.minvalid, sum(thread.counts))
            if slot is None or rank < (slot[0].pri, slot[0].minvalid, sum(slot[0].counts)):
                best[pc] = [thread]
    return best
