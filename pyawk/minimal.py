"""Shortest-match selection for a pattern with ``*?``, ``+?``, ``??`` or ``{m,n}?``.

The selection follows the structured automaton in gawk 5.4.1
``support/minrx.c`` (Mike Haertel).  Each iteration of a shortest
repetition is wrapped in MinL/MinR, a MinB marks the repetition, and one
counter is kept per nesting level.  Paths that reach the same node are
merged by MinRX's ordering.  A later match at the same start is kept only
when it does not lengthen those repetitions.

The scan is the unanchored one.  A match that starts later can be found
before the leftmost match has finished, and that earlier minimized count
stays in force.

Ordinary patterns keep the lazy DFA.  This module runs only when the
pattern contains a shortest repetition.  One path is kept per automaton
node.  The program is compiled once and stored on the pattern.

Portions adapted from MinRX:
Copyright (C) 2023, 2024, 2025, 2026 Michael J. Haertel.
Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the BSD-2-Clause conditions
in MINRX-LICENSE are met.
"""

from __future__ import annotations

import heapq

from pyawk.regex import BOL, EOL, Alt, Cat, Chars, Group, Repeat

_BYTE, _FORK, _GOTO, _JOIN, _LOOP, _NEXT, _SKIP = range(7)
_MINB, _MINL, _MINR, _SUBL, _SUBR, _BOL, _EOL, _EXIT = range(7, 15)
_NONE = (1 << 64) - 1


class _Inst:
    """One automaton node."""

    __slots__ = ("a0", "a1", "chars", "kind", "nstk")

    def __init__(self, kind: int, a0: int = 0, a1: int = 0, nstk: int = 0, chars: object = None) -> None:
        self.kind = kind
        self.a0 = a0
        self.a1 = a1
        self.nstk = nstk
        self.chars = chars


class Prog:
    """A compiled shortest-match program."""

    def __init__(self, insts: list[_Inst], nmin: int) -> None:
        self.insts = insts
        self.nmin = nmin
        self.maxstk = max((inst.nstk for inst in insts), default=0)
        # None means some node can consume any character, so a failed scan
        # cannot skip ahead by looking at the next character.
        self.can_start = _can_start(insts)
        self.nullable = _reaches_exit(insts)


def program_size(tree: object) -> int:
    """Instructions the shortest-match program would emit, including Exit."""
    return _node_size(tree) + 1


def _node_size(node: object) -> int:
    t = type(node)
    if t is Chars or node is BOL or node is EOL:
        return 1
    if t is Group:
        return _node_size(node.node) + 2  # type: ignore[attr-defined]
    if t is Cat:
        return sum(_node_size(item) for item in node.items)  # type: ignore[attr-defined]
    if t is Alt:
        branches = node.branches  # type: ignore[attr-defined]
        # One Fork, one Goto before each branch after the first, and one Join.
        return sum(_node_size(branch) for branch in branches) + len(branches) + 1
    if t is Repeat:
        body = _node_size(node.node)  # type: ignore[attr-defined]
        if node.minimal:  # type: ignore[attr-defined]
            body += 2
        size = _repeat_size(body, node.min, node.max)  # type: ignore[attr-defined]
        if node.minimal:  # type: ignore[attr-defined]
            size += 1
        return size
    return 0


def _repeat_size(body: int, lo: int, hi: int | None) -> int:
    if hi is None and lo in (0, 1):
        return body + 2
    if lo == 0 and hi == 1:
        return body + 1
    if lo == 1 and hi == 1:
        return body
    return _braces_size(body, lo, hi)


def _braces_size(body: int, m: int, n: int | None) -> int:
    if n == 0:
        return 0
    if m == 0 and n == 1:
        return body + 1
    if m == 0 and n is None:
        return body + 2
    if m == 1 and n == 1:
        return body
    if m == 1 and n is None:
        return body + 2
    copies = max(m, 1)
    size = body * copies
    if n is not None and copies < n:
        size += (n - copies) * (body + 1)
    elif n is None:
        size += body + 2
    if m == 0:
        size += 1
    return size


def compile_prog(tree: object) -> Prog:
    """Compile a grouped syntax tree."""
    nmin = [0]
    seq = _build(tree, 0, nmin)
    seq.append(_Inst(_EXIT))
    if nmin[0]:
        for inst in seq:
            inst.nstk += nmin[0]
    return Prog(seq, nmin[0])


def search(prog: Prog, text: str, pos: int) -> tuple[int, int] | None:
    """Leftmost shortest-rule match at or after ``pos``, as (start, end)."""
    exe = _Exec(prog, text)
    exe.inject(pos)
    exe.closure(pos)
    at = pos
    n = len(text)
    while at < n:
        at += 1
        exe.advance(at - 1)
        if exe.best is None:
            # When nothing is live and the pattern cannot match empty,
            # characters that no node consumes cannot begin a match.
            if exe.idle() and not prog.nullable and prog.can_start is not None:
                while at < n and text[at] not in prog.can_start:
                    at += 1
            exe.inject(at)
        exe.closure(at)
        if exe.best is not None and exe.idle():
            break
    if exe.best is None:
        return None
    return exe.best[0], exe.best[1]


def _can_start(insts: list[_Inst]) -> set[str] | None:
    chars: set[str] = set()
    for inst in insts:
        if inst.kind != _BYTE:
            continue
        node = inst.chars
        if node.negated:  # type: ignore[union-attr]
            return None
        for lo, hi in node.ranges:  # type: ignore[union-attr]
            if hi - lo > 512:
                return None
            chars.update(chr(c) for c in range(lo, hi + 1))
    return chars


def _reaches_exit(insts: list[_Inst]) -> bool:
    """True if Exit is reachable without consuming a character.

    Anchors count as passable, so a pattern that matches empty only at
    the start or the end is treated as nullable and is not skipped.
    """
    seen = [False] * len(insts)
    stack = [0]
    while stack:
        k = stack.pop()
        if k >= len(insts) or seen[k]:
            continue
        seen[k] = True
        inst = insts[k]
        kind = inst.kind
        if kind == _EXIT:
            return True
        if kind == _BYTE:
            continue
        if kind == _FORK:
            stack.append(k + 1)
            at = k
            while True:
                at = at + 1 + insts[at].a0
                if insts[at].kind == _JOIN:
                    break
                stack.append(at + 1)
        elif kind == _GOTO:
            stack.append(k + 1 + inst.a1)
        elif kind == _LOOP:
            stack.append(k + 1)
            if inst.a1:
                stack.append(k + 1 + inst.a0)
        elif kind == _NEXT:
            stack.append(k + 1)
            if inst.a1:
                stack.append(k - inst.a0)
        elif kind == _SKIP:
            stack.append(k + 1)
            stack.append(k + 1 + inst.a0)
        else:
            stack.append(k + 1)
    return False


def _build(node: object, nstk: int, nmin: list[int]) -> list[_Inst]:
    t = type(node)
    if t is Chars:
        return [_Inst(_BYTE, nstk=nstk, chars=node)]
    if node is BOL:
        return [_Inst(_BOL, nstk=nstk)]
    if node is EOL:
        return [_Inst(_EOL, nstk=nstk)]
    if t is Group:
        inner = _build(node.node, nstk + 1, nmin)  # type: ignore[attr-defined]
        return [_Inst(_SUBL, nstk=nstk + 1), *inner, _Inst(_SUBR, nstk=nstk)]
    if t is Cat:
        out: list[_Inst] = []
        for item in node.items:  # type: ignore[attr-defined]
            out.extend(_build(item, nstk, nmin))
        return out
    if t is Alt:
        return _alt(node.branches, nstk, nmin)  # type: ignore[attr-defined]
    if t is Repeat:
        return _repeat(node, nstk, nmin)
    return []


def _alt(branches: list[object], nstk: int, nmin: list[int]) -> list[_Inst]:
    built = [_build(branch, nstk + 1, nmin) for branch in branches]
    left = built[0]
    for inst in left:
        inst.nstk += 1
    right = built[-1]
    right = [_Inst(_GOTO, len(right), len(right) + 1, nstk + 1), *right]
    for mid in reversed(built[1:-1]):
        combined = len(mid) + len(right)
        right = [_Inst(_GOTO, len(mid), combined + 1, nstk + 1), *mid, *right]
    return [_Inst(_FORK, len(left), 0, nstk + 1), *left, *right, _Inst(_JOIN, nstk=nstk + 1)]


def _repeat(node: object, nstk: int, nmin: list[int]) -> list[_Inst]:
    lo, hi = node.min, node.max  # type: ignore[attr-defined]
    minimal = bool(node.minimal)  # type: ignore[attr-defined]
    if hi == 0:
        # ``{0}`` matches the empty string. Building the body first would
        # emit every discarded copy, and ``((a{32767}){32767}){0}`` is
        # more than a billion instructions.
        if minimal:
            nmin[0] = max(nmin[0], 1)
            return [_Inst(_MINB, nstk=nstk)]
        return []
    body = _build(node.node, nstk, nmin)  # type: ignore[attr-defined]
    if any(inst.kind in (_MINB, _MINL, _MINR) for inst in body):
        _raise(body, nmin)
    if minimal:
        body = _minimize(body, nstk, nmin)
    if lo == 0 and hi is None:
        seq = _mkrep(body, True, True, nstk)
    elif lo == 1 and hi is None:
        seq = _mkrep(body, False, True, nstk)
    elif lo == 0 and hi == 1:
        seq = _mkrep(body, True, False, nstk)
    elif lo == 1 and hi == 1:
        seq = body
    else:
        seq = _mkrep_braces(body, lo, hi, nstk)
    if minimal:
        seq = [_Inst(_MINB, nstk=nstk), *seq]
    return seq


def _minimize(body: list[_Inst], nstk: int, nmin: list[int]) -> list[_Inst]:
    for inst in body:
        inst.nstk += 1
    nmin[0] = max(nmin[0], 1)
    return [_Inst(_MINL, nstk=nstk + 1), *body, _Inst(_MINR, nstk=nstk)]


def _raise(body: list[_Inst], nmin: list[int]) -> None:
    # MinRX's MAX macro evaluates the incremented level twice when it is
    # larger, so the first raised node is incremented twice.
    level = 0
    for inst in body:
        if inst.kind in (_MINB, _MINL, _MINR):
            inst.a0 += 1
            if level < inst.a0:
                inst.a0 += 1
                level = inst.a0
    nmin[0] = max(nmin[0], level + 1)


def _clone(seq: list[_Inst]) -> list[_Inst]:
    return [_Inst(i.kind, i.a0, i.a1, i.nstk, i.chars) for i in seq]


def _mkrep(body: list[_Inst], optional: bool, infinite: bool, nstk: int) -> list[_Inst]:
    body = _clone(body)
    if optional and not infinite:
        for inst in body:
            inst.nstk += 2
        return [_Inst(_SKIP, len(body), 0, nstk + 2), *body]
    for inst in body:
        inst.nstk += 3
    return [_Inst(_LOOP, len(body), int(optional), nstk + 3), *body, _Inst(_NEXT, len(body), int(infinite), nstk)]


def _mkrep_braces(body: list[_Inst], m: int, n: int | None, nstk: int) -> list[_Inst]:
    if n == 0:
        return []
    if m == 0 and n == 1:
        return _mkrep(body, True, False, nstk)
    if m == 0 and n is None:
        return _mkrep(body, True, True, nstk)
    if m == 1 and n == 1:
        return body
    if m == 1 and n is None:
        return _mkrep(body, False, True, nstk)
    copies = _clone(body)
    k = 1
    while k < m:
        copies.extend(_clone(body))
        k += 1
    if n is not None and k < n:
        raised = _clone(body)
        for inst in raised:
            inst.nstk += 2
        rest = [_Inst(_SKIP, len(body), 1, nstk + 2), *raised]
        while k < n:
            copies.extend(_clone(rest))
            k += 1
    elif n is None:
        raised = _clone(body)
        for inst in raised:
            inst.nstk += 3
        copies.append(_Inst(_LOOP, len(body), 1, nstk + 3))
        copies.extend(raised)
        copies.append(_Inst(_NEXT, len(body), 1, nstk))
    if m == 0:
        return _mkrep(copies, True, False, nstk)
    return copies


class _Exec:
    """One unanchored scan.  Each node holds at most one path."""

    def __init__(self, prog: Prog, text: str) -> None:
        self.prog = prog
        self.text = text
        n = len(prog.insts)
        self.chars: list[tuple[int, list[int]] | None] = [None] * n
        self.next: list[tuple[int, list[int]] | None] = [None] * n
        self.live: list[int] = []
        self.eps: list[tuple[int, list[int]] | None] = [None] * n
        self.pending: list[int] = []
        self.queued: set[int] = set()
        self.best: tuple[int, int, int] | None = None
        self.bestmin = 0
        self.minvoff = prog.maxstk + 2
        # One valid-bit word per 64 nesting levels.
        minvcnt = 0 if prog.nmin == 0 else (prog.nmin + 63) // 64
        self.nestoff = self.minvoff + minvcnt
        self.slen = self.nestoff + prog.nmin + 2
        blank = [_NONE] * self.slen
        for i in range(prog.nmin):
            blank[self.nestoff + i] = 0
        self.blank = blank

    def inject(self, pos: int) -> None:
        self.add(0, (pos, self.blank), self.prog.insts[0].nstk)

    def idle(self) -> bool:
        return not self.pending and not self.live

    def advance(self, pos: int) -> None:
        ch = self.text[pos]
        nxt = self.next
        for i in range(len(nxt)):
            nxt[i] = None
        for i, slot in enumerate(self.eps):
            if slot is not None:
                self.eps[i] = None
        self.pending.clear()
        self.queued.clear()
        live = self.live
        self.live = []
        for k in live:
            slot = self.chars[k]
            if slot is None:
                continue
            inst = self.prog.insts[k]
            if inst.kind == _BYTE and ch in inst.chars:  # type: ignore[operator]
                dest = k + 1
                if self.prog.insts[dest].kind == _BYTE:
                    self._store(nxt, dest, slot, inst.nstk)
                else:
                    self._store(self.eps, dest, slot, inst.nstk)
        self.chars, self.next = nxt, self.chars

    def closure(self, pos: int) -> None:
        if self.prog.insts[0].kind != _BYTE and self.chars[0] is not None:
            self.eps[0] = self.chars[0]
            self.chars[0] = None
            if 0 in self.live:
                self.live.remove(0)
            heapq.heappush(self.pending, 0)
            self.queued.add(0)
        while self.pending:
            k = heapq.heappop(self.pending)
            self.queued.discard(k)
            slot = self.eps[k]
            if slot is None:
                continue
            if self.best is not None and slot[0] > self.best[0]:
                continue
            inst = self.prog.insts[k]
            nstk = inst.nstk
            kind = inst.kind
            if kind == _EXIT:
                self.accept(slot, pos)
            elif kind == _FORK:
                priority = _NONE
                at = k
                while True:
                    self.add(at + 1, slot, nstk, [priority])
                    at = at + 1 + self.prog.insts[at].a0
                    priority = (priority - 1) & _NONE
                    if self.prog.insts[at].kind == _JOIN:
                        break
            elif kind == _GOTO:
                self.add(k + 1 + inst.a1, slot, nstk)
            elif kind in (_JOIN, _SUBR):
                self.add(k + 1, slot, nstk)
            elif kind == _LOOP:
                self.add(k + 1, slot, nstk, [pos, _NONE, pos])
                if inst.a1:
                    self.add(k + 1 + inst.a0, slot, nstk, [pos, 0, pos])
            elif kind == _MINB:
                stack = slot[1][:]
                _clear_bits(stack, self.minvoff, inst.a0)
                self.add(k + 1, (slot[0], stack), nstk)
            elif kind == _MINL:
                self.add(k + 1, slot, nstk, [pos])
            elif kind == _MINR:
                stack = slot[1][:]
                level = inst.a0
                mininc = pos - stack[nstk]
                oldlen = _NONE - stack[level]
                mininc -= stack[self.nestoff + level]
                stack[self.nestoff + level] = 0
                stack[level] = (_NONE - (oldlen + mininc)) & _NONE
                i = level
                while i > 0:
                    i -= 1
                    oldlen = _NONE - stack[i]
                    stack[i] = (_NONE - (oldlen + mininc)) & _NONE
                    stack[self.nestoff + i] = (stack[self.nestoff + i] + mininc) & _NONE
                self.add(k + 1, (slot[0], stack), nstk)
            elif kind == _NEXT:
                self.add(k + 1, slot, nstk)
                if inst.a1 and pos > slot[1][nstk + 2]:
                    self.add(k - inst.a0, slot, nstk + 3, [slot[1][nstk], (slot[1][nstk + 1] - 1) & _NONE, pos])
            elif kind == _SKIP:
                self.add(k + 1, slot, nstk, [pos, 1 ^ inst.a1])
                self.add(k + 1 + inst.a0, slot, nstk, [pos, 0 ^ inst.a1])
            elif kind == _SUBL:
                stack = slot[1][:]
                stack[nstk - 1] = pos
                self.add(k + 1, (slot[0], stack), nstk)
            elif kind == _BOL:
                if pos == 0:
                    self.add(k + 1, slot, nstk)
            elif kind == _EOL:
                if pos == len(self.text):
                    self.add(k + 1, slot, nstk)

    def accept(self, slot: tuple[int, list[int]], pos: int) -> None:
        count = slot[1][0] if self.prog.nmin else _NONE
        valid = self.prog.nmin > 0 and slot[1][self.minvoff] < (1 << 63)
        take = self.best is None or slot[0] < self.best[0] or (
            slot[0] == self.best[0] and pos > self.best[1] and ((not valid) or count >= self.bestmin)
        )
        if take:
            self.best = (slot[0], pos, count)
            if valid:
                self.bestmin = max(self.bestmin, count)

    def add(self, k: int, slot: tuple[int, list[int]], nstk: int, pending: list[int] | None = None) -> None:
        beg, stack = slot
        if pending:
            stack = stack[:]
            base = nstk - len(pending)
            for j, value in enumerate(pending):
                stack[base + j] = value & _NONE
        dest = self.chars if self.prog.insts[k].kind == _BYTE else self.eps
        self._store(dest, k, (beg, stack), nstk, copied=pending is not None)

    def _store(
        self,
        dst: list[tuple[int, list[int]] | None],
        k: int,
        slot: tuple[int, list[int]],
        nstk: int,
        copied: bool = False,
    ) -> None:
        old = dst[k]
        if old is None or _better(slot, old, nstk, self.minvoff, self.prog.nmin):
            # Share the stack until a later step writes it.
            dst[k] = slot if copied else (slot[0], slot[1])
            if dst is not self.eps and old is None:
                self.live.append(k)
            if dst is self.eps and k not in self.queued:
                self.queued.add(k)
                heapq.heappush(self.pending, k)


def _better(new: tuple[int, list[int]], old: tuple[int, list[int]], nstk: int, minvoff: int, nmin: int) -> bool:
    if new[0] != old[0]:
        return new[0] < old[0]
    for i in range(nstk):
        if new[1][i] != old[1][i]:
            return new[1][i] > old[1][i]
    if nmin == 0:
        return False
    words = (nmin + 63) // 64
    for w in range(words):
        if new[1][minvoff + w] != old[1][minvoff + w]:
            return new[1][minvoff + w] > old[1][minvoff + w]
    return False


def _clear_bits(stack: list[int], minvoff: int, level: int) -> None:
    w = level // 64
    bit = 1 << (63 - level % 64)
    bit |= (-bit) & _NONE
    while True:
        stack[minvoff + w] &= ~bit & _NONE
        bit = _NONE
        if w == 0:
            break
        w -= 1
