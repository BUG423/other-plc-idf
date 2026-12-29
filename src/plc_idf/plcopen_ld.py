"""PLCopen TC6 2.01 LD exchange with real jumps, labels and typed operands.

This profile uses ordered, statement-local data trees. No XML extension,
hidden program, layout heuristic or external service is needed to recover
execution flow. An input outside this profile is rejected rather than run.
Graph-only scalar LD with shared wires uses the existing DAG importer.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import re

from .edit_instructions import TypedEditor
from .ladder import LadderError
from .ladder_import import (_Field, _id, _modifier, _name, _one, _only,
                            _refs, _require, _text, parse_ld)
from .plcopen_flow import Lift, Lower, Step, Term, expression, pins
from .structured_ld import _export_graph
from .typed_ladder import _Drawing, _TaskReader
from .watch_logic import _Model

_TRANSFERS = {"label", "jump", "return"}
# Pinned MatIEC lib/standard_functions.txt has explicitly typed arithmetic
# functions. A function can narrow its result before a comparison, whereas
# the corresponding infix operator may still use C integer promotions.
_TYPED = re.compile(r"(ADD|SUB|MUL|DIV|MOD|EXPT|LT|GT|LE|GE|EQ|NE)_(SINT|INT|DINT|USINT|UINT|UDINT|REAL|LREAL|TIME|BOOL|BYTE|WORD|DWORD)")


def _operand_type(model, term):
    for child in term.args:
        kind = model.validate_expression(child.text())
        if kind not in ("INTEGER", "DECIMAL"):
            return kind
    return None


def _environment(header):
    model = TypedEditor(header+"\nEND_PROGRAM")
    model.build()
    _require(model.declared and not model.networks, "expected an LD declaration section only")
    return model


def _atom(text, model, *, target=False):
    """Only scalar paths and literals may come from XML text, never ST statements."""
    token = _Model(text)
    _require(0 < len(text) <= 512 and token.code == text and not re.search(r"[;{}]", text),
             "invalid LD operand")
    if not target and len(token.words) == 2 and token.words[0] in ("+", "-") and token.is_literal(token.words[1]):
        return Term("".join(token.words))
    _require(len(token.words) == 1, "expected one LD operand")
    word = token.words[0]
    if not target and (token.is_literal(word) or word in ("TRUE","FALSE")):
        return Term(word)
    model.kind(word)
    if target:
        _require(model.writable(word), "invalid or read-only LD destination")
    return Term(word)


class _Writer:
    def __init__(self, graph, model):
        self.graph = graph
        self.model = model

    def emit(self, term):
        if term.args:
            name = term.name
            if term.function or name == "-":
                kind = _operand_type(self.model,term)
                # A TC6 inVariable may contain an expression. Keep unary
                # minus (including signed zero) and context-typed calls
                # exact when no concrete typed block is available.
                if not kind or not _TYPED.fullmatch(f"{name}_{kind}") or name=="EXPT":
                    return self.graph.leaf(term.text(), "")
                name += "_"+kind
            args = {k:self.emit(v) for k,v in zip(pins(term.name, len(term.args)), term.args, strict=True)}
            # The destination and the declared pin types constrain the result.
            # No converted runtime value is substituted for a wire.
            return self.graph.block(name, args, {"OUT":""})["OUT"]
        text = term.name
        _atom(text, self.model)
        bit = self.model.assignable_type(text) == "BOOL"
        return self.graph.leaf(text, "BOOL" if bit else "", bit=bit)

    def operation(self, step):
        graph = self.graph
        if step.kind == "write":
            _atom(step.name, self.model, target=True)
            typ = self.model.assignable_type(step.name)
            self.model.check_value(step.value.text(), typ)
            wire = self.emit(step.value)
            graph.write(step.name, replace(wire, kind=typ))
        elif step.kind == "call":
            kind = self.model.types[step.name]
            _require(kind in self.model.block_outputs, "unsupported block signature")
            inputs = {k:self.emit(v) for k,v in step.inputs}
            _require(inputs, "LD call requires at least one connected input")
            outputs = {k:t for k,t in self.model.block_pins[kind].items() if k in self.model.block_outputs[kind]}
            wires = graph.block(kind, inputs, outputs, step.name)
            graph.networks.append({"block":kind, "target":step.name, "order":len(graph.ld)})
            for key, dest in step.outputs:
                graph.write(dest, wires[key])
        elif step.kind in _TRANSFERS:
            wire = self.emit(step.value) if step.value else None
            x = wire.x+52 if wire else 62
            y = max(wire.y-17, graph.y-58) if wire else graph.y
            attrs = {} if step.kind == "return" else {"label":step.name}
            title = (step.kind.upper()+" "+step.name).strip()
            node, key = graph.node(step.kind, x, y, max(180, 8*len(title)+36), 34, **attrs)
            if wire:
                graph.link(node, x, y, wire, 17)
            graph.label(x+12, y+22, title, color="#834912")
            graph.networks.append({"control":step.kind, "label":step.name, "order":key})
            graph.y = y+64
        else:
            raise LadderError("unknown LD action")


class _Reader:
    """Consume expression connections exactly once before an effect or label.

    Crossing a control boundary with a cached wire could silently read the
    value from a different iteration. Never silently duplicate that read.
    """
    def __init__(self, ld, model, edges):
        self.model = model
        self.edges = edges
        self.connectors = {}
        self.connector_names = set()
        self.wires = {}
        self.rails, self.coils, self.seen = set(), set(), set()
        self.steps = []
        _require(0 < len(ld) <= 8192, "invalid LD node count")
        ordered = [n for n in ld if not n.tag.endswith("PowerRail")]
        ranks = [_id(n.get("executionOrderId","0")) for n in ordered]
        _require(not any(ranks) or min(ranks)>0 and len(set(ranks))==len(ranks),
                 "incomplete or duplicate execution order")
        for n in ld:
            key = _id(n.get("localId"))
            _require(key not in self.seen, "duplicate LD localId")
            self.seen.add(key)
            if n.tag == "leftPowerRail":
                _only(n,"connectionPointOut")
                self.rails.add(key)
        for _, node in sorted(zip(ranks,ordered),key=lambda pair:pair[0]):
            self.node(node)
        for node in ld:
            if node.tag == "rightPowerRail":
                _only(node,"connectionPointIn")
                _require(all(ref in self.coils and not pin for ref,pin in _refs(node)),
                         "right power rail must terminate coils")
            elif node.tag.endswith("PowerRail"):
                _require(node.tag=="leftPowerRail", "unknown power rail")
        _require(not self.wires and not self.connectors and self.steps, "unused LD data or missing actions")

    def read(self, node, *, optional=False):
        if optional and not node.findall("connectionPointIn"):
            return None
        parts = []
        for ref,pin in _refs(node):
            if ref in self.rails:
                _require(not pin, "unsupported named power output")
                parts.append(Term("TRUE"))
                continue
            _require(ref in self.wires, "missing, reused or out-of-order LD connection")
            expected, value = self.wires.pop(ref)
            _require(not pin or pin == expected, "invalid formalParameter on LD connection")
            parts.append(value)
        _require(0 < len(parts) <= 32, "invalid LD source count")
        return parts[0] if len(parts)==1 else Term("OR", tuple(parts))

    def put(self, key, value, pin=""):
        _require(len(value.text()) <= 2048 and len(self.wires) < 512, "LD tree exceeds editor capacity")
        self.wires[key] = (pin,value)

    def action(self, step):
        _require(not self.wires and not self.connectors, "a wire cannot cross a control, call or write boundary")
        _require(len(self.steps)<1024, "too many LD actions")
        self.steps.append(step)

    def block(self, key, node):
        _only(node,"inputVariables","outputVariables","inOutVariables")
        _require(_modifier(node)==(False,"none","none"), "unsupported LD block modifier")
        bidir = _one(node,"inOutVariables",optional=True)
        _require(bidir is None or not len(bidir), "in-out pins are not supported here")
        name = node.get("typeName","").upper()
        inputs, outputs = {}, {}
        for group,dest,tag in (("inputVariables",inputs,"connectionPointIn"),
                               ("outputVariables",outputs,"connectionPointOut")):
            section = _one(node,group)
            _only(section,"variable")
            for port in section:
                _only(port,tag)
                param = port.get("formalParameter","").upper()
                _require(param not in dest and _modifier(port)==(False,"none","none"),"duplicate or modified pin")
                dest[param] = self.read(port) if dest is inputs else None
        if node.get("instanceName"):
            instance = _name(node.get("instanceName")).upper()
            _require(name in self.model.block_outputs and self.model.types.get(instance)==name, "mismatched LD instance")
            _require(inputs and outputs.keys() <= self.model.block_outputs[name] and
                     inputs.keys() <= self.model.block_pins[name].keys()-self.model.block_outputs[name], "unknown block pin")
            for pin, term in inputs.items():
                self.model.check_value(term.text(), self.model.block_pins[name][pin])
            self.action(Step("call", instance, inputs=tuple(inputs.items())))
            self.instance = (key,instance,outputs)
        else:
            typed = _TYPED.fullmatch(name)
            if typed:
                name = typed[1]
            order = pins(name,len(inputs))
            _require(set(inputs)==set(order) and list(outputs) in (["OUT"],[""]), "invalid LD function pins")
            term = Term(name,tuple(inputs[p] for p in order),function=bool(typed))
            if typed:
                _require(_operand_type(self.model,term)==typed[2], "typed operation and operands disagree")
            self.put(key,term,"OUT")

    def edge(self, key, value):
        # One retained edge state per element. Invoke at the original point
        # in the branch/iteration, including when incoming power is false.
        if key not in self.edges:
            return value
        instance = self.edges[key]
        self.model.check_value(value.text(), "BOOL")
        self.action(Step("call", instance, inputs=(("CLK",value),)))
        return Term(instance+".Q")

    def node(self, node):
        key, tag = _id(node.get("localId")), node.tag
        inverse, _, mode = _modifier(node, storage=tag=="coil", edge=tag in ("coil","contact"))
        if tag in _TRANSFERS:
            _only(node,*(["connectionPointIn"] if tag!="label" else []))
            _require(not (set(node.attrib)-{"label","localId","width","height","executionOrderId","globalId"}),
                     "unsupported LD control attributes")
            label = _name(node.get("label")).upper() if tag!="return" else ""
            _require(tag!="return" or "label" not in node.attrib, "return cannot target a label")
            test = self.read(node, optional=True)
            if test:
                self.model.check_value(test.text(),"BOOL")
            self.action(Step(tag,label,test))
        elif tag in ("connector", "continuation"):
            label = _name(node.get("name")).upper()
            _require(not inverse, "unsupported connector inversion")
            if tag == "connector":
                _only(node, "connectionPointIn")
                _require(label not in self.connector_names, "duplicate connector")
                self.connector_names.add(label)
                self.connectors[label] = self.read(node)
            else:
                _only(node, "connectionPointOut")
                _require(label in self.connectors, "missing or reused connector")
                self.put(key, self.connectors.pop(label))
        elif tag in ("inVariable","contact"):
            contact = tag=="contact"
            name = "variable" if contact else "expression"
            _only(node,name,"connectionPointOut",*(["connectionPointIn"] if contact else []))
            raw = _text(node,name)
            if not contact and len(_Model(raw).words)>1:
                self.model.validate_expression(raw)
                value = expression(raw)
            else:
                value = _atom(raw,self.model)
            if inverse or contact:
                self.model.check_value(value.text(),"BOOL")
            if inverse:
                value = Term("NOT",(value,))
            if contact:
                feed = self.read(node)
                self.model.check_value(feed.text(),"BOOL")
                value = self.edge(key, value)
                if feed != Term("TRUE"):
                    value = Term("AND",(feed,value))
            self.put(key,value)
        elif tag=="block":
            self.block(key,node)
        elif tag in ("outVariable","coil"):
            coil = tag=="coil"
            name = "variable" if coil else "expression"
            _only(node,name,"connectionPointIn",*(["connectionPointOut"] if coil else []))
            dest = _atom(_text(node,name),self.model,target=True).name
            expected = self.model.assignable_type(dest)
            if coil:
                self.coils.add(key)
            _require(expected=="BOOL" or not (coil or inverse), "non-Boolean coil or inversion")
            refs = _refs(node)
            if len(refs)==1 and getattr(self,"instance",None) and refs[0][0]==self.instance[0]:
                _,inst,ports = self.instance
                pin = refs[0][1]
                _require(pin in ports and self.steps[-1].kind=="call" and self.steps[-1].name==inst
                         and key not in self.edges and not inverse and mode=="none"
                         and pin not in dict(self.steps[-1].outputs), "invalid block output mapping")
                _require(expected==self.model.block_pins[self.model.types[inst]][pin], "block output type mismatch")
                call = self.steps.pop()
                self.action(replace(call, outputs=call.outputs+((pin,dest),)))
                return
            value = self.read(node)
            if inverse:
                value = Term("NOT",(value,))
            self.model.check_value(value.text(), expected)
            value = self.edge(key,value)
            if mode == "none":
                self.action(Step("write",dest,value))
            else:
                name = f"STORE{key}"
                self.action(Step("jump",name,Term("NOT",(value,))))
                self.action(Step("write",dest,Term("TRUE" if mode=="set" else "FALSE")))
                self.action(Step("label",name))
        else:
            raise LadderError(f"unsupported control-flow LD node {tag}")


def read_flow(root, pou, ld, name, map_io=False):
    """Read sanitized TC6 nodes and return header, declarations, mappings,
    ordered ST lines and number of recovered networks. No external calls.
    """
    from .plcopen_types import read_types
    try:
        header, fields, mappings = read_types(root, pou, name, map_io=map_io)
        edges = {}
        occupied = set(_Model(header).words)
        for node in ld:
            if node.tag not in ("contact","coil") or node.get("edge","none")=="none":
                continue
            _require(pou.get("pouType")!="function", "FUNCTION cannot store edge state")
            key = _id(node.get("localId"))
            kind = {"rising":"R_TRIG","falling":"F_TRIG"}.get(node.get("edge"))
            _require(kind and len(edges)<128, "invalid or excessive edge elements")
            instance = f"LDEDGE{key}"
            while instance in occupied:
                instance += "X"
                _require(len(instance)<=63, "no available edge instance identifier")
            edges[key] = instance
            occupied.add(instance)
            fields[instance] = _Field(instance, "VAR", kind)
            header += f"VAR\n    {instance} : {kind};\nEND_VAR\n"
        steps = _Reader(ld, _environment(header),edges).steps
        body = Lift(steps).source()
        restored = _export_graph(header+"\n"+body+"\nEND_PROGRAM", TypedEditor)
        _require(all(n["kind"]!="st" for n in restored["networks"]), "could not validate reconstructed LD actions")
        return header, fields, mappings, body.splitlines(), len(restored["networks"])
    except (KeyError, IndexError, RecursionError, TypeError, AttributeError):
        raise LadderError("invalid or oversized PLCopen control graph") from None


def export_flow(source, program_name=None, *, signals=None):
    """Export a single periodic ST program as ordered TC6 XML, SVG and summary.

    signals optionally supplies explicit project input/output directions.
    Re-import the XML as a check, without running or installing the program.
    Unsupported graph shapes, missing declarations or uncertain semantics
    raise ValueError. The caller owns the original ST and output paths.
    """
    from .plcopen_types import write_types
    try:
        from . import plcopen_pous
        if not plcopen_pous.active() and set(_Model(source).words).intersection({"FUNCTION", "FUNCTION_BLOCK"}):
            return plcopen_pous.export_pous(source, program_name, signals=signals)
        native = _export_graph(source, TypedEditor)
        before = _Model(native["prefix"])
        start = before.words.index("PROGRAM")
        name = _name(program_name if program_name is not None else before.words[start+1])
        graph = _Drawing(name)
        original, header = write_types(source, graph, signals=signals)
        task_reader = _TaskReader(native["suffix"], original)
        task_reader.take("END_PROGRAM")
        task = task_reader.task()
        steps = Lower(native).lower()
        writer = _Writer(graph, _environment(header))
        if not any(step.kind in _TRANSFERS for step in steps):
            writer.operation(Step("label","ENTRY"))
        for step in steps:
            writer.operation(step)
        xml, svg = graph.finish({}, task)
        _require(len(xml.encode()) <= 4*1024*1024, "LD XML exceeds 4 MiB")
        parsed = parse_ld(xml)
        model = {"schema":"plcidf.ladder.flow.v1","program":name,
                 "source_sha256":hashlib.sha256(source.encode()).hexdigest(),
                 "source_cycle_ms":task[4] if task else None, "task_exported":bool(task),
                 "networks":graph.networks, "execution":"ordered-control-flow",
                 "variables":{k:parsed[k] for k in ("inputs","outputs","locals")},
                 "reimport_sha256":hashlib.sha256(parsed["source"].encode()).hexdigest(),
                 "vendor_import_verified":False,"device_compilation_verified":False}
        return {"xml":xml,"svg":svg,"model":model}
    except (KeyError, IndexError, RecursionError, TypeError, AttributeError):
        raise LadderError("invalid or oversized IEC control flow") from None


def export_plcopen(source, program_name=None, *, signals=None):
    """Produce TC6 LD, SVG and a checked summary for an in-memory ST program.

    Use direct control transfers for branches and loops. Preserve operator
    precedence and explicit function-call boundaries in all profiles. Validate
    each result by reading the XML again. No compiler, device or file access.
    """
    return export_flow(source, program_name, signals=signals)
