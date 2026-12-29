"""Opt-in, bounded statement tracing in the pinned MatIEC local backend.

A second, throwaway compilation places numbered markers after supported
MAIN and user function block statements. Only offsets verified against the
original generated C are used.
Captures read end-of-statement fields without re-evaluating RHS expressions,
indices or function blocks. No PRAGMA supplied by an application is accepted.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import tempfile

from plc_idf.open_contract import structural_st_text
from .watch import validate_watch

_LIMIT = 4096
_MAX_EVENTS = 32
_MAX_FIELDS = 32
_MAX_SITES = 128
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


def sites_for(source, types, instances):
    """Return site metadata and hooks for MAIN and user block instances.

    Source is normalized ST text. types contains uppercase bound scalar leaf
    names. instances maps POU types to (IEC path, C expression) pairs from
    MatIEC declarations. Positions are one-based, offsets are internal Python
    string indices. Raise ValueError on an empty plan or excessive tracing.
    """
    code = structural_st_text(source)
    sites, offsets = [], []
    for pou in re.finditer(r"\b(PROGRAM|FUNCTION_BLOCK)\s+(\w+)\b(.*?)\bEND_\1\b", code, re.I | re.S):
        bindings = instances.get(pou[2].upper())
        if not bindings:
            continue
        start = pou.start(3)
        for decl in re.finditer(r"\bEND_VAR\b", pou[3], re.I):
            start = pou.start(3) + decl.end()
        body = code[start:pou.end(3)]
        for match in _STATEMENT.finditer(body):
            relative = re.sub(r"\s+", "", match[1]).upper()
            kind = "assign" if match[2] == ":=" else "call"
            pos = start + match.start(1)
            hooks = []
            for instance, address in bindings:
                target = f"{instance}.{relative}" if instance else relative
                if kind == "assign":
                    fields = {target: types[target]} if target in types else {}
                else:
                    fields = {n: k for n, k in types.items() if n.startswith(target + ".")}
                if not fields:
                    continue
                if len(sites) >= _MAX_SITES or len(fields) > _MAX_FIELDS:
                    raise ValueError("trace exceeds 128 sites or 32 scalar values per event")
                sites.append({"site": len(sites) + 1, "line": code.count("\n", 0, pos) + 1,
                              "column": pos - code.rfind("\n", 0, pos), "target": target,
                              "kind": kind, "types": fields})
                hooks.append((len(sites), address))
            if hooks:
                end = body.find(";", match.end())
                if end < 0:
                    raise ValueError("trace statement terminator missing")
                offsets.append((start + end + 1, hooks))
    if not sites:
        raise ValueError("no traceable scalar assignments or block calls")
    return sites, offsets


def instrument(source, compiler, library, generated, offsets):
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

    original.write_text(TRACE_HEADER + _MARKER.sub(callback, annotated))


def _json(value):
    return json.dumps(value, separators=(",", ":"))


def render_trace(sites, addresses):
    """Return runner C for verified sites and internal leaf addresses.

    Capture scalar values in fixed memory in the scan thread. JSON formatting
    occurs only when emitting a sample. Integer leaves fit exactly in double.
    """
    captures, emissions = [], []
    for site in sites:
        number = site["site"]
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
struct trace_entry { unsigned int site; double values[@MAX_FIELDS@]; };
static struct trace_entry trace_log[@MAX_EVENTS@];
static unsigned int trace_count, trace_space;
static unsigned long long trace_dropped;
static void trace_reset(void) {
    trace_count = 0; trace_space = @LIMIT@; trace_dropped = 0;
}
void plcidf_trace(unsigned int site) {
    if (trace_dropped || trace_count >= @MAX_EVENTS@) { ++trace_dropped; return; }
    struct trace_entry *entry = &trace_log[trace_count];
    switch (site) {
@CAPTURES@
    default: return;
    }
    entry->site = site;
    ++trace_count;
}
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
        "@LIMIT@", str(_LIMIT)).replace("@CAPTURES@", "\n".join(captures)).replace("@EMISSIONS@", "\n".join(emissions))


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
        if (not isinstance(site, dict)
                or set(event) != {"site", "line", "column", "target", "kind", "values"}
                or type(event.get("line")) is not int or event["line"] < 1
                or type(event.get("column")) is not int or event["column"] < 1
                or event.get("kind") not in ("assign", "call")
                or not isinstance(event.get("target"), str) or not isinstance(site.get("types"), dict)
                or not 1 <= len(site["types"]) <= _MAX_FIELDS
                or {k: v for k, v in event.items() if k != "values"} != {k: v for k, v in site.items() if k != "types"}):
            raise ValueError("trace identity mismatch")
        validate_watch({"watch": event.get("values"), "watch_types": site["types"]}, site["types"])
