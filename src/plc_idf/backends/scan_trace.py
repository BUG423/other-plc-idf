"""Opt-in, bounded statement tracing in the pinned MatIEC local backend.

A second, throwaway compilation places numbered markers after supported
MAIN and user function block statements. Only offsets verified against the
original generated C are used.
Captures end-of-statement fields and selected indexed reads without
re-evaluating RHS expressions, indices or function blocks. No PRAGMA
supplied by an application is accepted.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import tempfile

from plc_idf.open_contract import structural_st_text
from . import dynamic_trace as indexed
from .watch import validate_watch

_LIMIT = 4096
_MAX_EVENTS = 32
_MAX_FIELDS = 32
_MAX_SITES = 128
_MAX_CHOICES = 4096
TRACE_HEADER = "extern MAIN_data__ RES0__INSTANCE0;\nextern void plcidf_trace(unsigned int);\n"
# Only match statically addressable targets at statement boundaries. Whitespace
# is blanked in comments/strings and preserved for source locations.
_STATEMENT = re.compile(
    r"(?:\A|;|\b(?:THEN|ELSE|DO|REPEAT)\b|:(?!=))\s*"
    r"([a-z_]\w*(?:\s*\.\s*[a-z_]\w*|\s*\[\s*[+-]?\d+(?:\s*,\s*[+-]?\d+)*\s*\])*)"
    r"\s*(:=|\()", re.I | re.ASCII)
# Output of pragma_c in MatIEC stage4/generate_c/generate_c_base.cc. A future
# generator change must be checked before adopting a different marker format.
_MARKER = re.compile(
    r"^([ \t]*)#define GetFbVar\(var,\.\.\.\) __GET_VAR\(data__->var,__VA_ARGS__\)\n"
    r"\1#define SetFbVar\(var,val,\.\.\.\) __SET_VAR\(data__->,var,__VA_ARGS__,val\)\n"
    r"plcidf_trace\((\d+)\);\n\1#undef GetFbVar\n\1#undef SetFbVar\n;\n", re.M)


def sites_for(source, types, instances, *, dynamic=False, leaves=None):
    """Return site metadata and hooks for MAIN and user block instances.

    Source is normalized ST text. types contains uppercase bound scalar leaf
    names. instances maps POU types to (IEC path, C expression) pairs from
    MatIEC declarations. Positions are one-based, offsets are internal Python
    string indices. New builds enable dynamic access sites and may provide
    a larger bounded inventory of leaves than the end-of-scan observation.
    Raise ValueError on an empty plan or excessive tracing.
    """
    code = structural_st_text(source)
    sites, offsets = [], []
    candidates_left = _MAX_CHOICES
    if leaves is None:
        leaves = types

    def register(kind, pos, target, fields, address, hooks, **extra):
        nonlocal candidates_left
        if extra.get("dynamic"):
            candidates_left -= len(fields)
            if candidates_left < 0:
                raise ValueError("trace exceeds 4096 indexed leaf bindings")
        elif len(fields) > _MAX_FIELDS:
            raise ValueError("trace exceeds 32 scalar values per event")
        if len(sites) >= _MAX_SITES:
            raise ValueError("trace exceeds 128 sites")
        sites.append({"site": len(sites) + 1, "line": code.count("\n", 0, pos) + 1,
                      "column": pos - code.rfind("\n", 0, pos), "target": target,
                      "kind": kind, "types": fields, **extra})
        hooks.append((len(sites), address))

    for pou in re.finditer(r"\b(PROGRAM|FUNCTION_BLOCK)\s+(\w+)\b(.*?)\bEND_\1\b", code, re.I | re.S):
        bindings = instances.get(pou[2].upper())
        if not bindings:
            continue
        start = pou.start(3)
        for decl in re.finditer(r"\bEND_VAR\b", pou[3], re.I):
            start = pou.start(3) + decl.end()
        body = code[start:pou.end(3)]
        for match in (indexed.STATEMENT if dynamic else _STATEMENT).finditer(body):
            relative = re.sub(r"\s+", "", match[1]).upper()
            kind = "assign" if match[2] == ":=" else "call"
            pos = start + match.start(1)
            end = body.find(";", match.end())
            read = (indexed.single_read(body[match.end():end])
                    if dynamic and kind == "assign" and end >= 0 else None)
            hooks = []
            for instance, address in bindings:
                prefix = instance + "." if instance else ""
                target = prefix + relative
                extra = {}
                if kind == "assign":
                    # The per-event budget is independent of the scan-end
                    # snapshot. An omitted local can still own a read event.
                    scalar = types.get(target) or (leaves.get(target) if dynamic else None)
                    fields = {target: scalar} if scalar else {}
                    if dynamic and "[" in relative:
                        path = prefix + match[1].upper()
                        choices = indexed.candidates(path, leaves)
                        if choices is not None:
                            target, fields = path, choices
                            extra = {"dynamic": True}
                else:
                    fields = {n: k for n, k in types.items() if n.startswith(target + ".")}
                if not fields:
                    continue
                register(kind, pos, target, fields, address, hooks, **extra)
                # An indexed subexpression in the lvalue could introduce
                # another candidate __GET_VAR. Never guess its C ordering.
                if read and relative.count("[") <= 1 and "(" not in relative:
                    path = prefix + read[0].upper()
                    choices = indexed.candidates(path, leaves)
                    if choices:
                        register("read", start + match.end() + read.start(), path, choices,
                                 address, hooks, dynamic=True, statement=len(sites))
            if hooks:
                if end < 0:
                    raise ValueError("trace statement terminator missing")
                offsets.append((start + end + 1, hooks))
    if not sites:
        raise ValueError("no traceable scalar assignments or block calls")
    return sites, offsets


def instrument(source, compiler, library, generated, offsets, *, sites=None):
    """Add read-only callbacks at byte-verified positions in generated POUS.c.

    All paths are local build inputs. Run MatIEC once more (60 second limit)
    using only SDK-issued numeric markers, compare the stripped code with the
    original, and discard the probe tree. No original ST file is modified.
    A mismatch or probe failure stops the opt-in build before native execution.
    """
    parts, previous = [], 0
    for number, (pos, _) in enumerate(offsets, 1):
        parts.extend((source[previous:pos], f" {{plcidf_trace({number});}}"))
        previous = pos
    parts.append(source[previous:])
    with tempfile.TemporaryDirectory(dir=generated.parent, prefix="probe-") as temp:
        probe = Path(temp)
        (probe / "source.st").write_text("".join(parts), encoding="utf-8")
        result = subprocess.run([str(compiler), "-I", str(library), "-T", temp, "source.st"],
                                cwd=probe, capture_output=True, timeout=60)
        if result.returncode:
            raise ValueError("MatIEC could not place statement trace markers")
        annotated = (probe / "POUS.c").read_text()
    original = generated / "POUS.c"
    order = [int(m[2]) for m in _MARKER.finditer(annotated)]
    if order != list(range(1, len(offsets) + 1)) or _MARKER.sub("", annotated).encode() != original.read_bytes():
        raise ValueError("cannot verify statement locations against original MatIEC output")

    def callback(match):
        # All instances of one FB type share its C function. MatIEC supplies
        # data__ as the actual receiver, so no other instance can claim this
        # event. Read the state only after this statement has completed.
        hooks = offsets[int(match[2]) - 1][1]
        return "".join(f"{match[1]}if (data__ == &{address}) plcidf_trace({site});\n"
                       for site, address in hooks)

    if sites and any(s.get("dynamic") for s in sites):
        body = indexed.add_taps(annotated, _MARKER, offsets, sites, library)
    else:
        body = _MARKER.sub(callback, annotated)
    original.write_text(TRACE_HEADER + (indexed.HEADER if sites is not None else "") + body)


def _json(value):
    return json.dumps(value, separators=(",", ":"))


def render_trace(sites, addresses):
    """Return runner C for verified sites and internal leaf addresses.

    Capture scalar values in fixed memory in the scan thread. JSON formatting
    occurs only when emitting a sample. Integer leaves fit exactly in double.
    """
    tables, captures, emissions = [], [], []
    for site in sites:
        number = site["site"]
        if site.get("dynamic"):
            # Match the address of the actual load/store to the verified
            # IEC layout. The event carries just one concrete leaf. No
            # scan-end lookup or repeated index evaluation is involved.
            fields = site["types"]
            table = f"trace_choices_{number}"
            tables.append(f"static const struct trace_leaf {table}[] = {{")
            tables.extend(f"    {{ &{addresses[key]}, {_json(_json(key))} }}," for key in fields)
            tables.append("};")
            prefix = _json({k: site[k] for k in ("site", "line", "column", "kind")})[:-1] + ',"target":'
            middle = ',"values":{'
            cost = len(prefix) + len(middle) + 2 * max(len(_json(key)) for key in fields) + 35
            captures += [f"case {number}:",
                         f"    if (trace_space < {cost}) {{ ++trace_dropped; return; }}",
                         "    entry->target = NULL;",
                         f"    for (unsigned i = 0; i < {len(fields)}; ++i) {{",
                         f"        if (address == {table}[i].address) {{",
                         f"            entry->target = {table}[i].label; break;",
                         "        }",
                         "    }",
                         "    if (!entry->target) { ++trace_dropped; return; }",
                         f"    trace_space -= {cost};",
                         "    entry->values[0] = observed;",
                         "    break;"]
            emissions += [f"case {number}:",
                          f"    fputs({_json(prefix)}, stdout); fputs(entry->target, stdout);",
                          f"    fputs({_json(middle)}, stdout); fputs(entry->target, stdout); putchar(':');",
                          ('    fputs(entry->values[0] ? "true" : "false", stdout);'
                           if next(iter(fields.values())) == "BOOL" else "    print_real(entry->values[0]);"),
                          "    break;"]
            continue
        meta = {key: value for key, value in site.items() if key != "types"}
        prefix = _json(meta)[:-1] + ',"values":{'
        cost = len(prefix) + 3 + sum(len(name) + 32 for name in site["types"])
        if cost > _LIMIT:
            raise ValueError("single trace event exceeds the sample budget")
        captures += [f"case {number}:", f"    if (trace_space < {cost}) {{ ++trace_dropped; return; }}",
                     f"    trace_space -= {cost};"]
        emissions += [f"case {number}:", f"    fputs({_json(prefix)}, stdout);"]
        for index, (name, kind) in enumerate(site["types"].items()):
            member = addresses[name]
            expr = (f"(double){member}.tv_sec * 1000.0 + {member}.tv_nsec / 1e6"
                    if kind == "TIME" else f"(double){member}")
            captures.append(f"    entry->values[{index}] = {expr};")
            key = ("," if index else "") + _json(name) + ":"
            emissions.append(f"    fputs({_json(key)}, stdout);")
            if kind == "BOOL":
                emissions.append(f'    fputs(entry->values[{index}] ? "true" : "false", stdout);')
            else:
                emissions.append(f"    print_real(entry->values[{index}]);")
        captures.append("    break;")
        emissions.append("    break;")
    return r'''
struct trace_entry { unsigned int site; double values[@MAX_FIELDS@]; const char *target; };
struct trace_leaf { const void *address; const char *label; };
@TABLES@
static struct trace_entry trace_log[@MAX_EVENTS@];
static unsigned int trace_count, trace_space;
static unsigned long long trace_dropped;
static void trace_reset(void) {
    trace_count = 0; trace_space = @LIMIT@; trace_dropped = 0;
}
void plcidf_trace_indexed(unsigned int site, const void *address, double observed) {
    if (trace_dropped || trace_count >= @MAX_EVENTS@) { ++trace_dropped; return; }
    struct trace_entry *entry = &trace_log[trace_count];
    switch (site) {
@CAPTURES@
    default: return;
    }
    entry->site = site;
    ++trace_count;
}
void plcidf_trace(unsigned int site) { plcidf_trace_indexed(site, NULL, 0.0); }
static void emit_trace(void) {
    printf("\"trace_dropped\":%llu,\"trace\":[", trace_dropped);
    for (unsigned int i = 0; i < trace_count; ++i) {
        if (i) putchar(',');
        struct trace_entry *entry = &trace_log[i];
        switch (entry->site) {
@EMISSIONS@
        }
        fputs("}}", stdout);
    }
    fputs("],", stdout);
}
'''.replace("@MAX_FIELDS@", str(_MAX_FIELDS)).replace("@MAX_EVENTS@", str(_MAX_EVENTS)).replace(
        "@LIMIT@", str(_LIMIT)).replace("@TABLES@", "\n".join(tables)).replace(
        "@CAPTURES@", "\n".join(captures)).replace("@EMISSIONS@", "\n".join(emissions))


def validate_trace(sample, sites):
    """Check one ordered trace against site locations and scalar types.

    An uninstrumented legacy record (sites=None) must have no trace data.
    Raises ValueError on unexpected, oversized or mismatched observations.
    """
    if sites is None:
        if "trace" in sample or "trace_dropped" in sample:
            raise ValueError("unbound statement trace")
        return
    events, dropped = sample.get("trace"), sample.get("trace_dropped")
    if (not isinstance(sites, list) or not 1 <= len(sites) <= _MAX_SITES
            or not isinstance(events, list) or len(events) > _MAX_EVENTS
            or type(dropped) is not int or dropped < 0):
        raise ValueError("invalid statement trace")
    if len(_json(events)) > _LIMIT + 2:
        raise ValueError("oversize statement trace")
    for event in events:
        if (not isinstance(event, dict) or type(event.get("site")) is not int
                or not 1 <= event["site"] <= len(sites)):
            raise ValueError("invalid trace site")
        site = sites[event["site"] - 1]
        if (not isinstance(site, dict) or not isinstance(site.get("types"), dict)
                or set(event) != {"site", "line", "column", "target", "kind", "values"}
                or type(event.get("line")) is not int or event["line"] < 1
                or type(event.get("column")) is not int or event["column"] < 1
                or not isinstance(event.get("target"), str)):
            raise ValueError("trace identity mismatch")
        fields = site["types"]
        identity = {k: v for k, v in site.items() if k != "types"}
        if site.get("dynamic") is True:
            target = event["target"]
            if (site.get("kind") not in ("assign", "read") or target not in fields
                    or len(fields) > _MAX_CHOICES or not isinstance(site.get("target"), str)):
                raise ValueError("indexed trace identity mismatch")
            if site["kind"] == "read":
                owner = identity.pop("statement", None)
                if (type(owner) is not int or owner != event["site"] - 1 or owner < 1
                        or not isinstance(sites[owner - 1], dict) or sites[owner - 1].get("kind") != "assign"):
                    raise ValueError("indexed read statement mismatch")
            del identity["dynamic"]
            identity["target"] = target
            fields = {target: fields[target]}
        elif site.get("kind") not in ("assign", "call") or not 1 <= len(fields) <= _MAX_FIELDS:
            raise ValueError("trace identity mismatch")
        if {k: v for k, v in event.items() if k != "values"} != identity:
            raise ValueError("trace identity mismatch")
        validate_watch({"watch": event["values"], "watch_types": fields}, fields)
