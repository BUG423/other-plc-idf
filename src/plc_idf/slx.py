"""Read bounded SLX archives as static evidence, without MATLAB or model execution.

Inputs are ZIP-packaged Simulink XML files; output is a JSON-compatible inventory.
The supported evidence is XML text, archive membership and explicit relationships,
including split systems and Stateflow MATLAB Function scripts. No expression,
callback, workspace, library, sample-time inheritance or physical model is
evaluated. This is neither a simulator nor a PLC application/firmware converter.
All paths in the report identify archive members or XML locations, not files to
load. The reader never extracts members, writes files or contacts a device.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
from typing import Any, Iterator
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib


# Observed verbatim in the old ieee33_bess_adaptive_R2022b.slx (SHA-256
# eee447e181b93f988a6ea37353e24e524a3a250769b3d526569a323d4ea33feb)
# and data/ieee33_bess_adaptiveys_R2022b.slx (SHA-256
# 829e870b793acd9cc83b1605c44e8d8b24caa2d6ddd76fc88f230d2ff63b32ee).
# This allowlist is evidence for those system relationships, not a claim that
# every Simulink release uses the same URI. Other types remain unresolved.
_SYSTEM_RELATIONSHIP_TYPES = frozenset({
    "http://schemas.mathworks.com/simulink/2010/relationships/system",
})


class SlxInspectionError(ValueError):
    """The archive is unsafe, exceeds a limit, or contains malformed XML."""


@dataclass(frozen=True)
class SlxLimits:
    """Resource limits in bytes/counts; all must be positive.

    Limits apply before decompression where ZIP metadata permits, and again
    while reading. XML depth/node and graph-instance limits bound later walks.
    """

    max_archive_bytes: int = 64 * 1024 * 1024
    max_members: int = 4096
    max_member_bytes: int = 16 * 1024 * 1024
    max_total_uncompressed_bytes: int = 128 * 1024 * 1024
    max_compression_ratio: int = 1000
    max_xml_nodes: int = 250_000
    max_total_xml_nodes: int = 500_000
    max_xml_depth: int = 128
    max_system_instances: int = 8192
    max_graph_nodes: int = 500_000
    max_graph_records: int = 100_000


def _tag(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _walk(root: ET.Element) -> Iterator[tuple[ET.Element, str, tuple[ET.Element, ...]]]:
    """Iteratively yield stable, sibling-indexed XML locations and ancestors."""
    stack = [(root, f"/{_tag(root)}[1]", ())]
    while stack:
        element, location, ancestors = stack.pop()
        yield element, location, ancestors
        counts: dict[str, int] = {}
        children = []
        for child in element:
            name = _tag(child)
            counts[name] = counts.get(name, 0) + 1
            children.append((child, f"{location}/{name}[{counts[name]}]", ancestors + (element,)))
        stack.extend(reversed(children))


def _children(element: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in element if _tag(child) == name]


def _text(element: ET.Element) -> str:
    return "".join(element.itertext())


def _params(element: ET.Element) -> dict[str, str]:
    return {child.get("Name", ""): _text(child) for child in _children(element, "P")}


def _safe_member(name: str) -> bool:
    # ZIP names use POSIX separators. Reject Windows aliases as well; no name
    # is ever passed to extract(), but reports must not suggest unsafe outputs.
    if not name or "\\" in name or "\x00" in name or name.startswith("/"):
        return False
    parts = name.rstrip("/").split("/")
    return all(part not in {"", ".", ".."} and ":" not in part for part in parts)


def _xml(data: bytes, member: str, limits: SlxLimits) -> tuple[ET.Element, int]:
    # Removing NULs also detects ASCII declarations in UTF-16/UTF-32 XML.
    # ElementTree is not allowed to process even an unused DTD/entity declaration.
    if re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b", data.replace(b"\x00", b""), re.I):
        raise SlxInspectionError(f"{member}: DTD/entity declarations are forbidden")
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise SlxInspectionError(f"{member}: malformed XML: {exc}") from exc
    count = 0
    stack = [(root, 1)]
    while stack:
        element, depth = stack.pop()
        count += 1
        if count > limits.max_xml_nodes:
            raise SlxInspectionError(f"{member}: XML node limit exceeded")
        if depth > limits.max_xml_depth:
            raise SlxInspectionError(f"{member}: XML depth limit exceeded")
        stack.extend((child, depth + 1) for child in element)
    return root, count


def _load_archive(path: Path, limits: SlxLimits) -> tuple[bytes, list[dict], dict[str, ET.Element]]:
    with path.open("rb") as source:
        data = source.read(limits.max_archive_bytes + 1)
    if len(data) > limits.max_archive_bytes:
        raise SlxInspectionError("archive size limit exceeded")
    members: list[dict] = []
    documents: dict[str, ET.Element] = {}
    try:
        with ZipFile(BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > limits.max_members:
                raise SlxInspectionError("ZIP member count limit exceeded")
            seen: set[str] = set()
            total = 0
            for info in infos:
                name = info.filename
                if name in seen:
                    raise SlxInspectionError(f"{name}: duplicate ZIP member")
                seen.add(name)
                if not _safe_member(name) or not _safe_member(info.orig_filename):
                    raise SlxInspectionError(f"{name!r}: unsafe ZIP member path")
                if stat.S_ISLNK(info.external_attr >> 16):
                    raise SlxInspectionError(f"{name}: symbolic-link ZIP members are forbidden")
                if info.flag_bits & 1:
                    raise SlxInspectionError(f"{name}: encrypted ZIP members are forbidden")
                if info.compress_type not in {ZIP_STORED, ZIP_DEFLATED}:
                    raise SlxInspectionError(f"{name}: unsupported ZIP compression method")
                if info.file_size > limits.max_member_bytes:
                    raise SlxInspectionError(f"{name}: uncompressed member size limit exceeded")
                total += info.file_size
                if total > limits.max_total_uncompressed_bytes:
                    raise SlxInspectionError("ZIP total uncompressed size limit exceeded")
                if info.file_size > max(1, info.compress_size) * limits.max_compression_ratio:
                    raise SlxInspectionError(f"{name}: ZIP compression ratio limit exceeded")
            actual_total = 0
            total_xml_nodes = 0
            for info in infos:
                name = info.filename
                digest = sha256()
                chunks: list[bytes] = []
                is_xml = name.lower().endswith(".xml")
                is_relationship = name.lower().endswith(".rels")
                size = 0
                with archive.open(info) as stream:
                    while chunk := stream.read(min(65536, limits.max_member_bytes - size + 1)):
                        size += len(chunk)
                        actual_total += len(chunk)
                        if size > limits.max_member_bytes or actual_total > limits.max_total_uncompressed_bytes:
                            raise SlxInspectionError(f"{name}: expanded ZIP read limit exceeded")
                        digest.update(chunk)
                        if is_xml or is_relationship:
                            chunks.append(chunk)
                if size != info.file_size:
                    raise SlxInspectionError(f"{name}: ZIP member size mismatch")
                members.append({"path": name, "sha256": digest.hexdigest(), "size_bytes": size,
                                "compressed_size_bytes": info.compress_size, "is_xml": is_xml,
                                "is_relationship": is_relationship})
                if is_xml or is_relationship:
                    root, node_count = _xml(b"".join(chunks), name, limits)
                    total_xml_nodes += node_count
                    if total_xml_nodes > limits.max_total_xml_nodes:
                        raise SlxInspectionError(f"{name}: total XML node limit exceeded")
                    documents[name] = root
    except SlxInspectionError:
        raise
    except (BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError, UnicodeError, zlib.error) as exc:
        raise SlxInspectionError(f"invalid/unreadable ZIP archive: {exc}") from exc
    return data, members, documents


def _relationship_owner(member: str) -> str | None:
    if member == "_rels/.rels":
        return ""
    prefix, separator, filename = member.rpartition("/_rels/")
    return f"{prefix}/{filename[:-5]}" if separator and filename.endswith(".rels") else None


def _declarations(script: str) -> list[dict]:
    """Lexical declaration hints only; XML data remains the interface evidence."""
    declarations = []
    lines = script.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if not re.match(r"^\s*function\s+", line):
            index += 1
            continue
        start = index
        raw = [line]
        while raw[-1].rstrip().endswith("...") and index + 1 < len(lines):
            index += 1
            raw.append(lines[index])
        joined = " ".join(part.replace("...", " ").strip() for part in raw)
        signature = joined.split("%", 1)[0]
        match = re.match(r"\s*function\s+(?:(\[[^\]]*\]|\w+)\s*=\s*)?(\w+)\s*(?:\(([^)]*)\))?", signature)
        declarations.append({"text": "\n".join(raw), "line": start + 1,
                             "function_name": match.group(2) if match else None,
                             "inputs_text": match.group(3) if match else None,
                             "outputs_text": match.group(1) if match else None,
                             "evidence_scope": "lexical-only"})
        index += 1
    return declarations


def inspect_slx(path: str | Path, *, limits: SlxLimits | None = None) -> dict[str, Any]:
    """Return a JSON-compatible static inventory of an SLX file, with no writes.

    ``path`` is a local source archive; ``limits`` controls byte/count bounds.
    Text values and expressions retain their XML-decoded spelling, including
    MATLAB scripts (SHA-256 is over that text encoded as UTF-8). XML normalizes
    line endings as required by XML, so script hashes are distinct from member
    hashes. Unknown/inherited/runtime values remain unresolved. No callbacks,
    scripts, external references, model simulation or device I/O are executed.
    Raises ``SlxInspectionError`` for rejected ZIP/XML content and invalid limits;
    ordinary source-file access failures are reported as ``OSError``.
    """
    limits = limits if limits is not None else SlxLimits()
    if not isinstance(limits, SlxLimits):
        raise SlxInspectionError("limits must be a SlxLimits instance")
    if any(type(value) is not int or value <= 0 for value in asdict(limits).values()):
        raise SlxInspectionError("all SLX limits must be positive integers")
    source_path = Path(path)
    raw, members, documents = _load_archive(source_path, limits)
    model_document = documents.get("simulink/blockdiagram.xml")
    if model_document is None or not any(_tag(node) in {"Model", "Library"} for node in model_document):
        raise SlxInspectionError("SLX model/library definition missing from simulink/blockdiagram.xml")
    digest = sha256(raw).hexdigest()
    locators = {member: {id(node): locator for node, locator, _ in _walk(root)}
                for member, root in documents.items()}
    member_names = {entry["path"] for entry in members}
    unresolved: list[dict] = []
    external: list[dict] = []
    callbacks: list[dict] = []
    workspaces: list[dict] = []
    relationships: dict[str, dict[str, dict]] = {}

    def evidence(member: str, node: ET.Element) -> dict:
        return {"source_xml": member, "source_locator": locators[member][id(node)]}

    def records(member: str, element: ET.Element, *, owned: bool = False) -> list[dict]:
        result = []
        for node, _, ancestors in _walk(element):
            if owned and any(_tag(parent) in {"System", "Block"} for parent in ancestors[1:]):
                continue
            if _tag(node) == "P":
                result.append({"name": node.get("Name", ""), "value": _text(node), **evidence(member, node)})
        return result

    for member, root in documents.items():
        owner = _relationship_owner(member)
        if owner is None:
            continue
        relation_map = relationships.setdefault(owner, {})
        for node in root:
            if _tag(node) != "Relationship":
                continue
            target = node.get("Target", "")
            entry = {"id": node.get("Id", ""), "target": target, "type": node.get("Type", ""),
                     "target_mode": node.get("TargetMode", "Internal"), **evidence(member, node)}
            if entry["id"] in relation_map:
                raise SlxInspectionError(f"{member}: duplicate relationship Id {entry['id']!r}")
            if entry["target_mode"] not in {"Internal", "External"}:
                raise SlxInspectionError(f"{member}: unsupported relationship TargetMode {entry['target_mode']!r}")
            normalized = posixpath.normpath(posixpath.join(posixpath.dirname(owner), target))
            if entry["target_mode"] == "External" or not _safe_member(normalized):
                entry.update(resolution="not_resolved", resolved_member=None)
                external.append({"kind": "package_relationship", **entry})
            else:
                entry.update(resolved_member=normalized,
                             resolution="archive_member" if normalized in member_names else "missing_member")
                if normalized not in member_names:
                    unresolved.append({"kind": "missing_package_member", **entry})
            relation_map[entry["id"]] = entry

    expression_names = {"Value", "Gain", "InitialCondition", "InitialStates", "Numerator", "Denominator",
                        "SampleTime", "SampleTimeValue", "Dimensions", "UpperLimit", "LowerLimit",
                        "VariableName", "Inputs", "OutputDimensions", "Parameters"}
    reference_names = {"SourceBlock", "LibrarySourceBlock", "ModelName", "ModelFile", "DataDictionary",
                       "FileName", "Filename", "MATFileName", "FunctionName", "SFunctionName",
                       "ReferencedSubsystem", "ModelDependencies", "SimUserSources", "SimUserLibraries",
                       "SimUserIncludeDirs", "CustomSource", "CustomLibrary", "CustomInclude"}
    sample_times: list[dict] = []
    configuration: list[dict] = []
    metadata: list[dict] = []
    for member, root in documents.items():
        if member.endswith(".rels"):
            continue
        for node, _, ancestors in _walk(root):
            tag = _tag(node)
            if member.startswith("metadata/") and len(node) == 0:
                metadata.append({"name": tag, "value": _text(node), "attributes": dict(node.attrib),
                                 **evidence(member, node)})
            if tag in {"ModelWorkspace", "Workspace", "MATLABWorkspace"}:
                workspaces.append({"kind": tag, "attributes": dict(node.attrib),
                                   "properties": records(member, node), "resolution": "not_evaluated",
                                   **evidence(member, node)})
            if tag != "P":
                continue
            name, value = node.get("Name", ""), _text(node)
            entry = {"name": name, "value": value, **evidence(member, node)}
            if name in {"SampleTime", "SampleTimeValue", "SystemSampleTime", "SampleTimeProperty",
                        "OutPortSampleTime", "InPortSampleTime", "OutportSampleTime", "InportSampleTime",
                        "InputSampleTime", "OutputSampleTime"}:
                sample_times.append({**entry, "resolution": "not_evaluated"})
            if PurePosixPath(member).name.startswith("configSet"):
                configuration.append(entry)
            if value and (name.endswith("Fcn") or "Callback" in name or name in {"MaskInitialization", "InitializationCommands"}):
                callbacks.append({**entry, "execution_status": "not_executed"})
            if value and (name in reference_names or name.endswith("FileName")):
                external.append({"kind": "parameter_reference", **entry, "resolution": "not_resolved"})
            if name in expression_names:
                unresolved.append({"kind": "parameter_expression", **entry, "resolution": "not_evaluated"})
            if value and name in {"DataSource", "MATLABCode", "WorkspaceData", "WorkspaceSource"}:
                workspaces.append({"kind": "workspace_property", **entry, "resolution": "not_evaluated"})

    # Resolve only explicit Ref relationships; a matching filename is not proof
    # that an unlinked XML system is the intended subsystem.
    definitions: dict[tuple[str, int], ET.Element] = {}
    for member, root in documents.items():
        # modelDictionary.xml also contains an MF0/System element; it is a
        # dictionary schema object, not a diagram subsystem definition.
        if member != "simulink/blockdiagram.xml" and not member.startswith("simulink/systems/"):
            continue
        for node, _, _ in _walk(root):
            if _tag(node) == "System" and not node.get("Ref"):
                definitions[(member, id(node))] = node

    def resolve_system(member: str, node: ET.Element) -> tuple[str, ET.Element] | None:
        ref = node.get("Ref")
        if not ref:
            return member, node
        relation = relationships.get(member, {}).get(ref)
        target = relation.get("resolved_member") if relation else None
        root = documents.get(target) if target else None
        supported_type = relation is not None and relation["type"] in _SYSTEM_RELATIONSHIP_TYPES
        if supported_type and root is not None and _tag(root) == "System":
            return target, root
        unresolved.append({"kind": "system_reference", "ref": ref, "resolution": "not_resolved",
                           "reason": "unsupported_relationship_type" if relation and not supported_type
                                     else "missing_or_unsupported_system_target",
                           "relationship": relation, **evidence(member, node)})
        return None

    roots = []
    for member, root in documents.items():
        if not member.endswith("blockdiagram.xml"):
            continue
        for node, _, ancestors in _walk(root):
            if _tag(node) == "System" and ancestors and _tag(ancestors[-1]) in {"Model", "Library"}:
                resolved = resolve_system(member, node)
                if resolved:
                    roots.append(resolved)
    systems: list[dict] = []
    blocks: list[dict] = []
    reached: set[tuple[str, int]] = set()
    queue: list[tuple[str, ET.Element, list[str] | None, str | None, str | None, tuple]] = [
        (member, node, [], None, None, ()) for member, node in roots]

    def endpoint(raw_endpoint: str | None, local_blocks: dict[str, dict]) -> dict | None:
        if raw_endpoint is None:
            return None
        match = re.fullmatch(r"([^#]+)#([^:]+):(.+)", raw_endpoint)
        sid = match.group(1) if match else None
        block = local_blocks.get(sid) if sid else None
        return {"raw": raw_endpoint, "sid": sid, "port_kind": match.group(2) if match else None,
                "port": match.group(3) if match else None, "block_path": block["path"] if block else None,
                "resolution": "local_block" if block else "not_resolved"}

    queue_index = 0
    graph_nodes = 0
    graph_records = 0
    graph_costs: dict[tuple[str, int], int] = {}

    def consume_graph_record(amount: int = 1) -> None:
        nonlocal graph_records
        graph_records += amount
        if graph_records > limits.max_graph_records:
            raise SlxInspectionError("expanded graph record limit exceeded")

    def consume_graph_nodes(member: str, node: ET.Element) -> None:
        nonlocal graph_nodes
        key = (member, id(node))
        if key not in graph_costs:
            graph_costs[key] = sum(1 for _ in node.iter())
        graph_nodes += graph_costs[key]
        if graph_nodes > limits.max_graph_nodes:
            raise SlxInspectionError("expanded graph XML node budget exceeded")

    while queue_index < len(queue) or len(reached) < len(definitions):
        if queue_index >= len(queue):
            key = next(key for key in definitions if key not in reached)
            queue.append((key[0], definitions[key], None, None, None, ()))
        member, node, components, parent_id, parent_sid, ancestry = queue[queue_index]
        queue_index += 1
        if queue_index > limits.max_system_instances:
            raise SlxInspectionError("system instance graph limit exceeded")
        key = (member, id(node))
        reached.add(key)
        if key in ancestry:
            unresolved.append({"kind": "cyclic_system_reference", **evidence(member, node)})
            continue
        # A small DAG can instantiate a large source subtree many times. Charge
        # its entire XML subtree per instance, before constructing output data.
        # Counting inline child systems twice is conservative and deliberate.
        consume_graph_nodes(member, node)
        consume_graph_record()
        system_id = f"system:{len(systems) + 1}"
        system_path = "/".join(components) if components is not None else None
        system = {"id": system_id, "path": system_path, "path_components": components,
                  "parent_system_id": parent_id, "parent_block_sid": parent_sid,
                  "association": "model_hierarchy" if components is not None else "unlinked_definition",
                  "parameters": _params(node), "blocks": [], "lines": [], "connections": [],
                  **evidence(member, node)}
        systems.append(system)
        local_blocks = {}
        for block_node in _children(node, "Block"):
            consume_graph_record()
            block_components = components + [block_node.get("Name", "")] if components is not None else None
            block = {"sid": block_node.get("SID"), "name": block_node.get("Name", ""),
                     "block_type": block_node.get("BlockType"), "system_id": system_id,
                     "parent_system_path": system_path,
                     "path": "/".join(block_components) if block_components is not None else None,
                     "path_components": block_components, "parameters": _params(block_node),
                     "parameter_records": records(member, block_node, owned=True),
                     "port_counts": [dict(port.attrib) for port in _children(block_node, "PortCounts")],
                     "child_system_refs": [dict(child.attrib) for child in _children(block_node, "System")],
                     **evidence(member, block_node)}
            system["blocks"].append(block)
            blocks.append(block)
            if block["sid"]:
                if block["sid"] in local_blocks:
                    raise SlxInspectionError(
                        f"{member}:{locators[member][id(node)]}: duplicate block SID {block['sid']!r} in one system")
                local_blocks[block["sid"]] = block
            for child in _children(block_node, "System"):
                resolved = resolve_system(member, child)
                if resolved:
                    queue.append((*resolved, block_components, system_id, block["sid"], ancestry + (key,)))
        for line_node in _children(node, "Line"):
            consume_graph_record()
            line = {"parameters": _params(line_node), "branches": [], **evidence(member, line_node)}
            system["lines"].append(line)
            stack = [(line_node, {}, line["branches"])]
            while stack:
                branch_node, inherited, branches = stack.pop()
                own = _params(branch_node)
                combined = {**inherited, **own}
                if "Dst" in own:
                    consume_graph_record()
                    system["connections"].append({"source": endpoint(combined.get("Src"), local_blocks),
                                                   "destination": endpoint(own["Dst"], local_blocks),
                                                   "parameters": combined, **evidence(member, branch_node)})
                inherited_next = {name: value for name, value in combined.items() if name != "Dst"}
                children = []
                for child in _children(branch_node, "Branch"):
                    consume_graph_record()
                    record = {"parameters": _params(child), "branches": [], **evidence(member, child)}
                    branches.append(record)
                    children.append((child, inherited_next, record["branches"]))
                stack.extend(reversed(children))

    instances: dict[str, list[dict]] = {}
    for member, root in documents.items():
        for node, _, _ in _walk(root):
            if _tag(node) == "instance":
                properties = _params(node)
                instances.setdefault(properties.get("chart", ""), []).append(
                    {"id": node.get("id"), "path": properties.get("name"), "parameters": properties,
                     **evidence(member, node)})
    functions = []
    for member, root in documents.items():
        for chart, _, _ in _walk(root):
            if _tag(chart) != "chart" or chart.get("Ref"):
                continue
            consume_graph_nodes(member, chart)
            chart_id = chart.get("id", "")
            chart_properties = _params(chart)
            data = []
            for declaration, _, _ in _walk(chart):
                if _tag(declaration) == "data":
                    properties = _params(declaration)
                    data.append({"name": declaration.get("name", properties.get("name")),
                                 "id": declaration.get("id"), "ssid": declaration.get("SSID"),
                                 "scope": properties.get("scope"), "parameters": properties,
                                 "properties": records(member, declaration), **evidence(member, declaration)})
            for script_node, _, ancestors in _walk(chart):
                if _tag(script_node) != "P" or script_node.get("Name") != "script":
                    continue
                # Multiple scripts can share interfaces and chart instances.
                # Charge each exported interface, instance, instance parameter
                # and path before copying: JSON serializes shared objects again.
                # Source XML limits alone cannot bound that repeated output.
                chart_instances = instances.get(chart_id, [])
                consume_graph_record(
                    1 + len(chart_properties) + sum(1 + len(entry["properties"]) for entry in data)
                    + sum(2 + len(instance["parameters"]) for instance in chart_instances))
                script = _text(script_node)
                functions.append({"chart_id": chart_id, "chart_name": chart_properties.get("name"),
                                  "chart_type": chart_properties.get("type"), "chart_parameters": chart_properties,
                                  "instances": chart_instances,
                                  "instance_paths": [instance["path"] for instance in chart_instances],
                                  "script": script, "script_sha256": sha256(script.encode("utf-8")).hexdigest(),
                                  "script_encoding": "utf-8-xml-decoded-text", "data": data,
                                  "inputs": [entry for entry in data if entry["scope"] == "INPUT_DATA"],
                                  "outputs": [entry for entry in data if entry["scope"] == "OUTPUT_DATA"],
                                  "parameters": [entry for entry in data if entry["scope"] == "PARAMETER_DATA"],
                                  "declarations": _declarations(script), **evidence(member, script_node)})
    solver_names = {"Solver", "SolverName", "SolverType", "FixedStep", "StartTime", "StopTime",
                    "InitialStep", "MaxStep", "MinStep", "RelTol", "AbsTol", "EnableMultiTasking"}
    return {"schema_version": 1, "evidence_scope": "static-only", "source_sha256": digest,
            "source": {"path": str(source_path), "name": source_path.name, "sha256": digest,
                       "size_bytes": len(raw)}, "limits": asdict(limits), "members": members,
            "metadata": metadata,
            "configuration": {"parameters": configuration,
                              "solver": [entry for entry in configuration if entry["name"] in solver_names],
                              "sample_times": sample_times},
            "systems": systems, "blocks": blocks, "matlab_functions": functions,
            "callbacks": callbacks, "workspaces": workspaces, "external_references": external,
            "unresolved": unresolved,
            "summary": {"member_count": len(members), "xml_member_count": sum(m["is_xml"] for m in members),
                        "relationship_member_count": sum(m["is_relationship"] for m in members),
                        "system_count": len(systems), "block_count": len(blocks),
                        "line_count": sum(len(system["lines"]) for system in systems),
                        "connection_count": sum(len(system["connections"]) for system in systems),
                        "matlab_function_count": len(functions), "callback_count": len(callbacks),
                        "external_reference_count": len(external), "unresolved_count": len(unresolved)},
            "limitations": ["Static ZIP/XML evidence only; no MATLAB/Simulink model was run.",
                            "Expressions, callbacks, workspaces and external dependencies were not evaluated or loaded.",
                            "Inherited/default sample times, types, units and solver settings are not inferred.",
                            "Function declarations are lexical hints; XML interfaces retain unresolved inherited properties.",
                            "No simulation, code-generation, PLC deployment or device-state result is established."]}
