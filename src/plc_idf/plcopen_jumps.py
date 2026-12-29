"""Checked explicit jumps for one PLCopen LD body and local MatIEC ST.

A label and JMP are an exchange syntax. The pinned MatIEC grammar supports
JMP in IL only. For local ST, dispatch between basic blocks *within* one
scan. No statement is speculatively executed and the counter is reset at
each entry. This module neither executes a program nor accesses any files,
device or runtime state. Arbitrary condition-driven termination is unproved.
"""
from __future__ import annotations

from collections import defaultdict
import re

from .backends.watch import WATCH_TYPES
from .edit_instructions import TypedEditor
from .ladder_import import _name, _require
from .plcopen_flow import Lower, Term
from .structured_ld import _export_graph
from .watch_logic import _Model

_LIMIT = 128 * 1024
_KEYWORDS = WATCH_TYPES | set("""
JMP JMPC JMPCN GOTO CONTINUE TYPE END_TYPE VAR_ACCESS VAR_CONFIG VAR_TEMP
ACTION END_ACTION TRANSITION END_TRANSITION STEP END_STEP INITIAL_STEP
LINT ULINT LWORD WSTRING DATE DT TOD TIME_OF_DAY DATE_AND_TIME
""".split())


def _label(name):
    word = _name(name).upper()
    _require(word not in _KEYWORDS, f"reserved LD jump label {word}")
    return word


def has_jumps(source: str) -> bool:
    """Detect explicit transfer syntax only in statement bodies, ignoring comments.

    Source is ST text. Ignore declarations, configuration and numeric CASE
    arms. A positive result selects the checked parser, not an approval of
    the syntax. Invalid or excessive input raises ValueError.
    """
    _require(type(source) is str and len(source.encode()) <= _LIMIT, "invalid ST program size")
    words = _Model(source).words
    declaration = False
    for i, word in enumerate(words):
        if word == "CONFIGURATION":
            break
        if word in {"VAR", "VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT", "VAR_TEMP", "TYPE"}:
            declaration = True
        elif word in ("END_TYPE", "END_VAR"):
            declaration = False
        elif not declaration:
            if word in ("JMP", "GOTO"):
                return True
            if (words[i+1:i+2] == [":"] and re.fullmatch(r"[A-Z_]\w*", word, re.ASCII)
                    and (i == 0 or words[i-1] not in ("FUNCTION", "OF", ",", ".."))):
                return True
    return False


def validate_jumps(networks: list[dict]) -> None:
    """Check the editor's label/goto names and direct unconditional cycles.

    Networks are in source order. A nested conditional can divert execution,
    so full path validation occurs on lowered steps. Raise ValueError on a
    missing, duplicate, reserved or unconditionally looping jump. No edits.
    """
    labels, jumps = {}, {}
    for i, row in enumerate(networks):
        if row["kind"] == "label":
            name = _label(row["target"])
            _require(name not in labels, f"duplicate LD label {name}")
            labels[name] = i
        elif row["kind"] == "goto":
            jumps[i] = _label(row["target"])
    if not jumps:
        return
    # Only follow provably unconditional edges. A change of control scope,
    # opaque action, RETURN or EXIT interrupts the proof. This still catches
    # multi-label cycles and an unconditional self-loop nested in an IF.
    successor = {}
    for i, row in enumerate(networks):
        if i in jumps:
            name = jumps[i]
            _require(name in labels, f"missing LD jump target {name}")
            successor[i] = labels[name]
        elif (row["kind"] not in ("jump", "st") and i + 1 < len(networks)
              and row.get("controls", ()) == networks[i+1].get("controls", ())):
            successor[i] = i + 1
    done = set()
    for start in jumps:
        i, chain = start, set()
        while i in successor and i not in done:
            _require(i not in chain, "unconditional jump cycle")
            chain.add(i)
            i = successor[i]
        done.update(chain)


def _constant(value):
    """Only structural Boolean constants are known outside a real scan."""
    if value is None:
        return True
    if value == Term("TRUE"):
        return True
    if value == Term("FALSE"):
        return False
    if value.name == "NOT" and len(value.args) == 1:
        inner = _constant(value.args[0])
        return None if inner is None else not inner
    return None


def _check_loop_entries(steps):
    # A foreign edge to a counted-loop header or body can bypass its
    # initialization (including an array index becoming invalid). Identify
    # the complete FOR skeleton; a label's *name* alone proves nothing.
    # Consecutive labels all enter the same basic block. A newly inserted
    # alias before a loop head must not disguise the preceding initializer.
    # Compact them only in this proof; preserve every label on exchange.
    compact, labels = [], {}
    for step in steps:
        if step.kind != "label" or not compact or compact[-1].kind != "label":
            compact.append(step)
        if step.kind == "label":
            labels[step.name.upper()] = len(compact) - 1
    steps = compact
    jumps = {i: labels[s.name.upper()] for i, s in enumerate(steps) if s.kind == "jump"}
    for tail, head in jumps.items():
        if not 0 < head < tail - 2 or steps[tail].value is not None:
            continue
        init, gate, update = steps[head - 1], steps[head + 1], steps[tail - 1]
        if (init.kind != "write" or gate.kind != "jump" or not gate.value
                or labels[gate.name.upper()] != tail + 1 or update.kind != "write" or update.name != init.name):
            continue
        test = gate.value.inverse()
        counter = Term(init.name)
        if (test.name not in ("LE", "GE") or test.args[:1] != (counter,)
                or update.value.name != "ADD" or update.value.args[:1] != (counter,)):
            continue
        _require(not any(head <= dest <= tail and not head <= src <= tail for src, dest in jumps.items()),
                 "jump bypasses counted-loop initialization")


def validate_steps(steps):
    """Check transfer edges in ordered typed Steps, returning label indices.

    Raise ValueError on unknown or duplicate labels, structurally closed
    cycles or jumps bypassing a counted loop's initializer. No execution.
    """
    _require(0 < len(steps) <= 1024, "invalid LD step count")
    _require(any(step.kind != "label" for step in steps), "empty LD transfer program")
    labels, jumps = {}, {}
    for i, step in enumerate(steps):
        _require(step.kind in ("write", "call", "label", "jump", "return"), "unsupported LD action")
        if step.kind == "label":
            name = _label(step.name)
            _require(name not in labels and step.value is None, f"duplicate or invalid LD label {name}")
            labels[name] = i
    # A reachable region with no path to RETURN or the end of the scan
    # cannot terminate. Avoid claims about data-dependent branches.
    end = len(steps)
    successors = {}
    parents = defaultdict(set)
    for i, step in enumerate(steps):
        edges = set()
        if step.kind == "jump":
            name = _label(step.name)
            _require(name in labels, f"missing LD jump target {name}")
            jumps[i] = labels[name]
        if step.kind in ("jump", "return"):
            test = _constant(step.value)
            if test is not False:
                edges.add(end if step.kind == "return" else jumps[i])
            if test is not True:
                edges.add(i + 1)
        else:
            edges.add(i + 1)
        successors[i] = edges
        for dest in edges:
            parents[dest].add(i)
    _check_loop_entries(steps)

    def reach(first, edges):
        seen, work = {first}, [first]
        while work:
            for dest in edges.get(work.pop(), ()):
                if dest not in seen:
                    seen.add(dest)
                    work.append(dest)
        return seen

    _require(reach(0, successors) <= reach(end, parents), "unconditional jump cycle with no scan exit")
    return labels


def lower_jumps(source: str):
    """Return (native graph, validated ordered Steps) for a typed ST program.

    The graph retains original prefix and suffix. Raises ValueError on
    ambiguous declarations, unsupported statements, duplicate or missing
    labels, closed cycles and unsafe counted-loop entries. No side effects.
    """
    from .plcopen_pous import _program_signatures
    with _program_signatures(source):
        graph = _export_graph(source, TypedEditor)
        return graph, Lower(graph).lower()


def _statement(step):
    if step.kind == "call":
        args = [f"{pin} := {value.text()}" for pin, value in step.inputs]
        args.extend(f"{pin} => {name}" for pin, name in step.outputs)
        return f"{step.name}({', '.join(args)});"
    if step.kind == "write":
        return f"{step.name} := {step.value.text()};"
    if step.kind == "label":
        return f"{step.name}:"
    action = "RETURN;" if step.kind == "return" else f"JMP {step.name};"
    return action if step.value is None else f"IF {step.value.text()} THEN {action} END_IF;"


def explicit_body(steps) -> str:
    """Render a typed LD reader's ordered Steps as an explicit ST body.

    Raises ValueError on invalid transfer topology. The caller must bind
    this body to its declarations with lower_jumps before accepting it.
    The result is an exchange syntax, with no execution or file access.
    """
    validate_steps(steps)
    return "\n".join(_statement(step) for step in steps)


def _blocks(steps):
    # Labels start blocks, transfers terminate them. Keeping straight-line
    # actions together avoids one dispatch per assignment. Multiple labels
    # may have the same destination. Block zero is the scan's normal exit.
    blocks, destinations, current = [], {}, []
    for step in steps:
        if step.kind == "label":
            if current:
                blocks.append(current)
                current = []
            destinations[step.name] = len(blocks) + 1
        else:
            current.append(step)
            if step.kind in ("jump", "return"):
                blocks.append(current)
                current = []
    if current:
        blocks.append(current)
    return blocks, {label: number if number <= len(blocks) else 0
                    for label, number in destinations.items()}


def _dispatch(blocks, destinations, pc):
    lines = [f"{pc} := 1;", f"WHILE {pc} <> 0 DO", f"    CASE {pc} OF"]
    for index, block in enumerate(blocks, 1):
        following = index + 1 if index < len(blocks) else 0
        lines.append(f"        {index}:")
        for step in block:
            if step.kind == "jump":
                dest = destinations[step.name]
                if step.value is None:
                    lines.append(f"            {pc} := {dest};")
                else:
                    lines.extend([f"            IF {step.value.text()} THEN",
                                  f"                {pc} := {dest};", "            ELSE",
                                  f"                {pc} := {following};", "            END_IF;"])
            else:
                lines.append("            " + _statement(step))
        last = block[-1]
        if last.kind != "jump" and not (last.kind == "return" and last.value is None):
            lines.append(f"            {pc} := {following};")
    lines.extend(["    END_CASE;", "END_WHILE;"])
    return "\n".join(lines)


def portable_source(source: str) -> str:
    """Compile explicit jumps in one ST PROGRAM into ordinary IEC ST text.

    Returns the input unchanged if no explicit transfers were detected.
    Otherwise inserts one fresh, non-retained local INT dispatcher. Reset
    at entry, it follows every branch in the same scan; no timeout, forced
    exit or extra scan is added. Existing types, declarations and task
    configuration are kept. Body formatting and comments are not preserved.
    Invalid transfer graphs or excessive source size raise ValueError.
    No compiler, file, device or program execution occurs here.
    """
    return portable_program(source)[0]


def portable_program(source: str) -> tuple[str, str | None]:
    """Return portable_source text and its generated INT name, if any.

    Same input, limits and errors as portable_source. Exposes the selected
    local name for CLI declaration reports without reparsing generated ST.
    """
    if not has_jumps(source):
        return source, None
    graph, steps = lower_jumps(source)
    header, suffix = graph["prefix"], graph["suffix"]
    words = set(_Model(source).words)
    _require("PROGRAM" in words and suffix.lstrip().upper().startswith("END_PROGRAM"),
             "portable jumps require a PROGRAM")
    _require(not has_jumps(header),
             "portable jumps in auxiliary POUs require separate conversion")
    pc = "LDPC"
    serial = 0
    while pc in words:
        serial += 1
        pc = f"LDPC{serial}"
    blocks, destinations = _blocks(steps)
    _require(blocks, "empty LD transfer program")
    body = _dispatch(blocks, destinations, pc)
    text = f"{header}\nVAR\n    {pc} : INT := 0;\nEND_VAR\n{body}\n{suffix}"
    _require(len(text.encode()) <= _LIMIT, "portable ST exceeds 128 KiB")
    return text, pc
