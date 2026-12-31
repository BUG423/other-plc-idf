"""PLCopen TC6 2.01 LD exchange with real jumps, labels and typed operands.

This profile uses ordered, statement-local data trees. No XML extension,
hidden program, layout heuristic or external service is needed to recover
execution flow. An input outside this profile is rejected rather than run.
Graph-only scalar LD with shared wires uses the existing DAG importer.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
import hashlib
import re

from .edit_instructions import TypedEditor
from .ladder import LadderError
from .ladder_import import (_Field, _id, _modifier, _name, _one, _only,
                            _refs, _require, _text, parse_ld)
from .plcopen_flow import Lift, Lower, Step, Term, expression, pins
from .plcopen_pous import signature
from .structured_ld import _export_graph
from .typed_ladder import _Drawing, _TaskReader
from .watch_logic import _Model, _independent_writes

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


def _references(model, kind, params, outputs=()):
    """Validate each reference as one distinct, statically writable slot."""
    sig = signature(kind)
    refs = sig.inouts if sig else {}
    bound = set()
    for key, expected in refs.items():
        term = params.get(key)
        _require(term and not term.args and not model.is_dynamic(term.name) and model.writable(term.name)
                 and model.assignable_type(term.name)==expected and term.name not in bound,
                 f"{kind}.{key} needs a distinct writable {expected} variable")
        bound.add(term.name)
    _require(_independent_writes((*bound, *(dest for _, dest in outputs))),
             "block outputs and VAR_IN_OUT bindings must be independent")
    return refs


def _effects(step):
    """Do not duplicate, conditionally move or alias a mutable function call."""
    def visit(term, root=False):
        if not term or not term.args:
            return
        sig = signature(term.name)
        if sig and sig.inouts:
            _require(root and step.kind=="write", "VAR_IN_OUT function requires a standalone assignment")
            refs = [v.name for k,v in zip(pins(term.name, len(term.args)), term.args, strict=True) if k in sig.inouts]
            _require(_independent_writes((step.name, *refs)),
                     "function result conflicts with its VAR_IN_OUT binding")
        for child in term.args:
            visit(child)
    visit(step.value,True)
    for _,value in step.inputs:
        visit(value)


class _Writer:
    def __init__(self, graph, model):
        self.graph = graph
        self.model = model

    def emit(self, term):
        if term.args or term.function:
            name = term.name
            if term.args and (term.function or name == "-"):
                kind = _operand_type(self.model,term)
                # A TC6 inVariable may contain an expression. Keep unary
                # minus (including signed zero) and context-typed calls
                # exact when no concrete typed block is available.
                if not kind or not _TYPED.fullmatch(f"{name}_{kind}") or name=="EXPT":
                    return self.graph.leaf(term.text(), "")
                name += "_"+kind
            params = dict(zip(pins(term.name,len(term.args)),term.args,strict=True))
            refs = _references(self.model,name,params)
            args = self.arguments(params,refs)
            # The destination and the declared pin types constrain the result.
            # No converted runtime value is substituted for a wire.
            return self.graph.block(name, args, {"OUT":""},inouts=refs)["OUT"]
        text = term.name
        _atom(text, self.model)
        bit = self.model.assignable_type(text) == "BOOL"
        return self.graph.leaf(text, "BOOL" if bit else "", bit=bit)

    def arguments(self,params,refs):
        return {k:self.graph.leaf(v.name,refs[k],reference=True) if k in refs else self.emit(v)
                for k,v in params.items()}

    def operation(self, step):
        _effects(step)
        graph = self.graph
        if step.kind == "write":
            _atom(step.name, self.model, target=True)
            typ = self.model.assignable_type(step.name)
            self.model.check_value(step.value.text(), typ)
            wire = self.emit(step.value)
            graph.write(step.name, replace(wire, kind=typ))
        elif step.kind == "call":
            procedure = step.name in self.model.procedures
            kind = step.name if procedure else self.model.types[step.name]
            _require(kind in self.model.block_outputs, "unsupported block signature")
            refs = _references(self.model,kind,dict(step.inputs),step.outputs)
            inputs = self.arguments(dict(step.inputs),refs)
            sig = signature(kind)
            _require(inputs or (sig and not sig.inputs and sig.outputs),
                     "LD call requires connected inputs or a declared output-only block")
            outputs = {k:t for k,t in self.model.block_pins[kind].items() if k in self.model.block_outputs[kind]}
            wires = graph.block(kind, inputs, outputs, None if procedure else step.name, inouts=refs)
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
        self.references = set()
        self.variables = set()
        self.connectors = {}
        self.connector_names = set()
        self.wires = {}
        self.rails, self.coils, self.seen = set(), set(), set()
        self.steps = []
        _require(0 < len(ld) <= 8192, "invalid LD node count")
        # Generated coil-storage labels are private. Never let an XML
        # jump bind to one merely because a real destination is missing.
        self.labels = {_name(n.get("label")).upper() for n in ld if n.tag == "label"}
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
        # A link from a named FB's output can denote the value already
        # stored in that instance. A combinational loop has no such state.
        # Only explicit scan order or a self-input fixes the read boundary.
        self.instances = {}
        self.ordered = bool(any(ranks))
        for block in ld.findall("block"):
            instance = block.get("instanceName")
            if instance:
                ports = {v.get("formalParameter","").upper()
                         for v in block.findall("outputVariables/variable")}
                self.instances[_id(block.get("localId"))] = (instance.upper(), ports)
        self.call_counts = Counter(name for name, _ in self.instances.values())
        for _, node in sorted(zip(ranks,ordered),key=lambda pair:pair[0]):
            self.current = _id(node.get("localId"))
            self.node(node)
        for node in ld:
            if node.tag == "rightPowerRail":
                _only(node,"connectionPointIn")
                _require(all(ref in self.coils and not pin for ref,pin in _refs(node)),
                         "right power rail must terminate coils")
            elif node.tag.endswith("PowerRail"):
                _require(node.tag=="leftPowerRail", "unknown power rail")
        _require(not self.wires and not self.connectors and self.steps, "unused LD data or missing actions")

    def read(self, node, *, optional=False, reference=False):
        if optional and not node.findall("connectionPointIn"):
            return None
        parts = []
        for ref,pin in _refs(node):
            _require(not reference or ref in self.references or ref in self.variables,
                     "read/write pin requires a direct variable reference")
            _require(reference or ref not in self.references,
                     "inOutVariable must feed a matching read/write pin")
            if ref in self.rails:
                _require(not pin, "unsupported named power output")
                parts.append(Term("TRUE"))
                continue
            if node.tag=="variable" and ref in self.instances and not reference:
                instance, ports = self.instances[ref]
                _require(ref == self.current or (self.ordered and self.call_counts[instance] == 1),
                         "ambiguous FB feedback: use a single ordered call or explicit variable")
                _require(pin and pin in ports, "feedback requires an explicit FB output")
                parts.append(_atom(instance+"."+pin, self.model))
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
        _effects(step)
        _require(not self.wires and not self.connectors, "a wire cannot cross a control, call or write boundary")
        _require(len(self.steps)<1024, "too many LD actions")
        self.steps.append(step)

    def block(self, key, node):
        _only(node,"inputVariables","outputVariables","inOutVariables")
        _require(_modifier(node)==(False,"none","none"), "unsupported LD block modifier")
        name = node.get("typeName","").upper()
        sig = signature(name)
        procedure = name in self.model.procedures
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
        bidir = _one(node,"inOutVariables",optional=True)
        mutable = {}
        if bidir is not None:
            _only(bidir,"variable")
            for port in bidir:
                _only(port,"connectionPointIn","connectionPointOut")
                _one(port,"connectionPointOut",optional=True)
                keyname = port.get("formalParameter","").upper()
                _require(keyname not in mutable.keys() | inputs.keys() | outputs.keys()
                         and _modifier(port)==(False,"none","none") and len(_refs(port))==1,
                         "duplicate, modified or ambiguous read/write pin")
                mutable[keyname] = self.read(port, reference=True)
        _require(mutable.keys()==(sig.inouts.keys() if sig else set()), "unexpected or missing VAR_IN_OUT pin")
        inputs.update(mutable)
        _references(self.model,name,inputs)
        if procedure or node.get("instanceName"):
            instance = name if procedure else _name(node.get("instanceName")).upper()
            _require(name in self.model.block_outputs and
                     (not node.get("instanceName") if procedure else self.model.types.get(instance)==name),
                     "mismatched LD instance")
            _require(procedure or instance not in self.model.readonly,
                     "stateful LD block requires a writable instance")
            _require(not procedure or inputs.keys()==sig.inputs.keys(), "incomplete procedure inputs")
            _require((inputs or (sig and not sig.inputs and outputs)) and
                     outputs.keys() <= self.model.block_outputs[name] and
                     inputs.keys() <= self.model.block_pins[name].keys()-self.model.block_outputs[name], "unknown block pin")
            for pin, term in inputs.items():
                self.model.check_value(term.text(), self.model.block_pins[name][pin])
            self.action(Step("call", instance, inputs=tuple(inputs.items())))
            self.instance = (key,instance,outputs,name)
        else:
            typed = _TYPED.fullmatch(name)
            if typed:
                name = typed[1]
            order = pins(name,len(inputs))
            _require(set(inputs)==set(order) and list(outputs) in (["OUT"],[""]), "invalid LD function pins")
            _require(inputs or (sig and sig.min_inputs == 0), "undeclared zero-input function")
            term = Term(name,tuple(inputs[p] for p in order),function=not inputs or bool(typed))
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
            _require(tag != "jump" or label in self.labels, "missing LD jump target")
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
        elif tag=="inOutVariable":
            _only(node,"expression","connectionPointOut")
            _one(node,"connectionPointOut")
            _require(not inverse, "a read/write reference cannot be inverted")
            self.references.add(key)
            self.put(key,_atom(_text(node,"expression"),self.model,target=True))
        elif tag in ("inVariable","contact"):
            contact = tag=="contact"
            if not contact and not inverse:
                self.variables.add(key)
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
                _,inst,ports,block = self.instance
                pin = refs[0][1]
                _require(pin in ports and self.steps[-1].kind=="call" and self.steps[-1].name==inst
                         and key not in self.edges and not inverse and mode=="none"
                         and pin not in dict(self.steps[-1].outputs), "invalid block output mapping")
                _require(expected==self.model.block_pins[block][pin], "block output type mismatch")
                call = self.steps.pop()
                outputs = call.outputs + ((pin, dest),)
                _references(self.model, block, dict(call.inputs), outputs)
                self.action(replace(call, outputs=outputs))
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
                while name in self.labels:
                    name += "X"
                    _require(len(name) <= 63, "no available coil-storage label")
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
        # An external jump condition may already read e.g. LDEDGE5.Q,
        # even when no such instance was declared. An implicit edge
        # detector must never make that unresolved reference valid.
        for item in ld.iter():
            raw = item.text if item.tag in ("variable", "expression") else item.get("instanceName")
            if raw:
                occupied.update(re.findall(r"\bLDEDGE\d+X*\b", raw.upper(), re.ASCII))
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
        from .plcopen_flow import same_flow
        from .plcopen_jumps import explicit_body, lower_jumps, validate_steps
        # Preserve explicitly named user destinations. Generated structural
        # targets can be folded only when their actual control edges match.
        labels = [s.name for s in steps if s.kind=="label"]
        direct = any(not re.fullmatch(
            r"ENTRY|(?:CASEEND|CASENEXT|IFEND|IFNEXT|FORHEAD|WHILEHEAD|REPEATHEAD|LOOPEND|STORE)\d+",
            label) for label in labels)
        if any(s.kind=="jump" for s in steps):
            validate_steps(steps)
        # A structurally plausible label name is no proof of a compiler
        # pattern. Re-lower the candidate, checking actual XML transfers and
        # action order before removing labels. The one synthetic ENTRY on a
        # straight-line export and private coil storage are not user edges.
        controls = any(n.tag=="jump" or n.tag=="label" and
                       (n.get("label", "").upper() != "ENTRY" or steps[0].kind!="label")
                       for n in ld)
        if not direct:
            try:
                body = Lift(steps).source()
                restored = _export_graph(header+"\n"+body+"\nEND_PROGRAM", TypedEditor)
                if controls:
                    direct = not same_flow(steps, Lower(restored).lower())
            except ValueError:
                if not controls:
                    raise
                direct = True
        if direct:
            body = explicit_body(steps)
            restored, roundtrip = lower_jumps(header+"\n"+body+"\nEND_PROGRAM")
            _require(same_flow(steps, roundtrip), "explicit LD transfer or action changed on reconstruction")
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
        from .plcopen_jumps import has_jumps, lower_jumps
        if has_jumps(source):
            native, steps = lower_jumps(source)
        else:
            native = _export_graph(source, TypedEditor)
            steps = Lower(native).lower()
        before = _Model(native["prefix"])
        start = before.words.index("PROGRAM")
        name = _name(program_name if program_name is not None else before.words[start+1])
        graph = _Drawing(name)
        original, header = write_types(source, graph, signals=signals)
        task_reader = _TaskReader(native["suffix"], original)
        task_reader.take("END_PROGRAM")
        task = task_reader.task()
        writer = _Writer(graph, _environment(header))
        if not any(step.kind in _TRANSFERS for step in steps):
            writer.operation(Step("label","ENTRY"))
        for step in steps:
            writer.operation(step)
        xml, svg = graph.finish({}, task)
        _require(len(xml.encode()) <= 4*1024*1024, "LD XML exceeds 4 MiB")
        from .plcopen_vendor import catalog_hash, vendor_signatures
        catalog = vendor_signatures()
        if catalog:
            # Optional TC6 header metadata binds external pin order and types,
            # without embedding a library, hidden code or custom graph nodes.
            from xml.etree import ElementTree as ET
            root = ET.fromstring(xml)
            root.find("{*}fileHeader").set("contentDescription",
                                         "plcidf.vendor.v1:"+catalog_hash(catalog))
            xml = ET.tostring(root, encoding="unicode", xml_declaration=True)
        parsed = parse_ld(xml)
        model = {"schema":"plcidf.ladder.flow.v1","program":name,
                 "source_sha256":hashlib.sha256(source.encode()).hexdigest(),
                 "source_cycle_ms":task[4] if task else None, "task_exported":bool(task),
                 "networks":graph.networks, "execution":"ordered-control-flow",
                 "variables":{k:parsed[k] for k in ("inputs","outputs","locals")},
                 "reimport_sha256":hashlib.sha256(parsed["source"].encode()).hexdigest(),
                 "vendor_import_verified":False,"device_compilation_verified":False}
        if parsed.get("explicit_jumps"):
            model["explicit_jumps"] = True
        if catalog:
            model.update(vendor_catalog_sha256=catalog_hash(catalog), vendor_execution_verified=False)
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
