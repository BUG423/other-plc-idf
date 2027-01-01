"""Easy521 project watch catalog and optional, local AutoShop symbol bindings.

The CSV supplies opaque operands, never guessed from terminal numbers. A local
JSON file restricts discovery to selected symbols. Read values describe
process images. They cannot verify physical actuation.
Only the two joint v2 FB declarations are parsed, including zero-based arrays.
"""
import json
import math
import re
import secrets
import struct
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "application/variants/open_linux/bess_joint_pq"
FORMATS = {"BYTE": "B", "SINT": "b", "USINT": "B", "UINT": "H", "DWORD": "I", "UDINT": "I", "BOOL": "B", "INT": "h", "WORD": "H", "DINT": "i", "REAL": "f"}
BASE = {f"{side}{i}": "BOOL" for side in "XY" for i in range(8)}


def declarations():
    """Return qualified scalar types in joint FB source order, rejecting layout drift."""
    result = {}
    for file in ("main.st", "safety.st"):
        text = re.sub(r"\(\*.*?\*\)", "", (SOURCE / file).read_text("utf8"), flags=re.S)
        fb = text.split("END_FUNCTION_BLOCK")[0]
        name = re.search(r"FUNCTION_BLOCK\s+(\w+)", fb)[1]
        for body in re.findall(r"\bVAR(?:_INPUT|_OUTPUT)?\b(.*?)END_VAR", fb, re.S):
            for field in body.split(";"):
                if not field.strip():
                    continue
                match = re.fullmatch(r"(\w+)\s*:\s*(?:ARRAY\[0\.\.(\d+)\] OF )?(\w+)",
                                     field.split(":=")[0].strip())
                if not match or match[3] not in FORMATS:
                    raise ValueError("不支持的 ST 声明 " + field)
                key = name + "." + match[1]
                if match[2]:
                    for i in range(int(match[2])+1):
                        result[f"{key}[{i}]"] = match[3]
                else:
                    result[key] = match[3]
    return result


ST = declarations()
# Mirrors the actual q/s assignments and publish() in the joint adapter.
ALIASES = {
    "PQ": dict(zip("rVpu rPline rQline rLoading rSOC rPess rQess rPrevP rPrevQ rDtS rPcmd rQcmd iStatus".split(),
                   "LAST_VOLTAGE_PU LAST_LINE_P_PU LAST_LINE_Q_PU LAST_LOADING_PU SOC_RATIO FEEDBACK_P_PU FEEDBACK_Q_PU PREVIOUS_ACK_P_PU PREVIOUS_ACK_Q_PU DECISION_DT_S OPTIMIZER_P_PU OPTIMIZER_Q_PU SOLVER_STATUS".split(), strict=True)),
    "SAFETY": dict(zip("rSOC rLastAckP rLastAckQ rCandidateP rCandidateQ rPcmd rQcmd iStatus".split(),
                       "SOC_RATIO PREVIOUS_ACK_P_PU PREVIOUS_ACK_Q_PU OPTIMIZER_P_PU OPTIMIZER_Q_PU CALCULATED_P_PU CALCULATED_Q_PU SAFETY_STATUS".split(), strict=True)),
}


def _unique(fields):
    data = dict(fields)
    if len(data) != len(fields):
        raise ValueError("硬件点位配置存在重复名称")
    return data


def load_map(directory):
    """Read local symbol bindings and display metadata, without USB access.

    Read an optional explicit allowlist or discover exact local symbols.
    Device-specific profiles need a read-back MAC and are skipped offline.
    """
    from .discovery import discover
    mapping, info = discover(directory)
    return mapping, info["metadata"]


def _bind(spec, symbols, types):
    """Validate declared types against each exact, separately exported operand."""
    from .discovery import CHANNEL, _CARD_CHANNELS, _FIELDS, _FAMILIES, _member

    if not isinstance(spec, dict):
        raise ValueError("points.json 需要点位对象")
    result, metadata = {}, {}
    for label, item in spec.items():
        member = _member(label)
        card_channel = bool(member and member[2] in _CARD_CHANNELS)
        global_var = label.startswith("GV.") and label[3:].casefold() in types
        if label not in BASE and not CHANNEL.fullmatch(label) and not member and not global_var:
            raise ValueError("未知硬件点 " + label)
        if isinstance(item, list) and len(item)==2:
            item = {"symbol": item[0], "type": item[1]}
        allowed = {"symbol","type","description","unit","gain","offset"}
        if not isinstance(item,dict) or item.keys()-allowed:
            raise ValueError("点位字段不合法 " + label)
        symbol, kind = item.get("symbol"), item.get("type")
        if not isinstance(symbol,str) or symbol.casefold() not in symbols:
            raise ValueError("导出表缺少对应符号 " + label)
        if not isinstance(kind,str) or kind not in FORMATS:
            raise ValueError("不支持的类型 " + label)
        row = symbols[symbol.casefold()]
        width = 1 if kind == "BOOL" else struct.calcsize("<"+FORMATS[kind])*8
        key = symbol.casefold()
        if key in types and kind != types[key]:
            raise ValueError("GVT 类型不符 " + label)
        if member:
            family, slot, field, expected = member
            if kind != expected or label != f"{family}[{slot}].{field}":
                raise ValueError("槽位字段类型或名称不符 " + label)
            item = {**item, "slot": f"{_FAMILIES[family]} [{slot}]", "field":field,
                    "description":_FIELDS.get(field, "扩展卡通道 "+field)}
        if global_var and key != label[3:].casefold():
            raise ValueError("全局变量与符号名称不一致 " + label)
        digital = label in BASE or label.split(".")[-1].startswith(("DI", "DO"))
        if (not (member or global_var) and digital != (kind == "BOOL")) or row["width_bits"] != width:
            raise ValueError("点位类型或位宽不符 " + label)
        gain, offset = item.get("gain",1), item.get("offset",0)
        if (any(type(v) not in (float,int) or not math.isfinite(v) for v in (gain,offset))
                or gain == 0 or ((digital or (member and not card_channel) or global_var)
                                 and {"gain","offset","unit"} & item.keys())):
            raise ValueError("点位换算配置不合法 " + label)
        if any(not isinstance(item.get(k,""),str) for k in ("description","unit")):
            raise ValueError("点位说明或单位不合法 " + label)
        result[label] = (row["address"], width, kind)
        origin = "CSV + GVT" if key in types else "CSV"
        category = "扩展模块" if member and not card_channel else "全局变量" if global_var else "端子"
        metadata[label] = {**item, "symbol":row["name"], "address":f"0x{row['address']:08X}",
                           "category":category, "origin":origin}
    return result, metadata


def bindings(directory):
    """Return only validated read selectors from the local directory."""
    return load_map(directory)[0]


def source_lines():
    """Expose only public joint FB source lines, never a user-specified path."""
    result = {}
    for name in ("main.st","safety.st"):
        text = (SOURCE/name).read_text("utf8")
        fb = re.search(r"(?m)^FUNCTION_BLOCK\s+(\w+)",text)
        lines = text[:text.index("END_FUNCTION_BLOCK",fb.end())].splitlines()
        result[fb[1]] = lines + ["END_FUNCTION_BLOCK"]
    return result


# Same selector 3 / op 1 / one item as easy521_memory_protocol. No write op.
def request(point, sequence):
    """Encode a point selected from the local export with a uint16 sequence."""
    address, bits, _ = point
    return struct.pack("<HBBHHBBIII", 22, 1, 3, sequence, 0, 1, 0, 1, address, bits)


def read_points(channel, mapping, deadline, *, errors=None):
    """Read configured points by monotonic deadline. Reject torn or foreign replies."""
    values = dict.fromkeys(BASE)
    for label, point in mapping.items():
        if time.monotonic() >= deadline:
            raise TimeoutError("点位读取超时")
        req = request(point, secrets.randbits(16))
        kind = point[2]
        size = 22 + struct.calcsize("<"+FORMATS[kind])
        reply = channel._read_reply(req, maximum=size, deadline=deadline)
        # Only a complete, correlated selector 3/op 15 error can be
        # isolated. A malformed frame invalidates the entire observation.
        if (errors is not None and len(reply)==14 and reply[:10] ==
                struct.pack("<H",14)+req[2:8]+b"\x0f"+req[9:10]):
            errors[label] = f"设备拒绝 0x{int.from_bytes(reply[10:], 'little'):08X}"
            values[label] = None
            continue
        if len(reply) != size or reply[:22] != struct.pack("<H", size)+req[2:8]+b"\x02"+req[9:]:
            raise ValueError("点位回复不匹配 " + label)
        value = struct.unpack("<"+FORMATS[kind], reply[22:])[0]
        if kind == "BOOL":
            value = {0: False, 1: True}.get(value)
        values[label] = value if value is not None and math.isfinite(value) else None
    return values


def enrich(sample, mapping=None):
    """Attach ST names only for matched decisions. Unknown is never a zero."""
    values = sample["values"]
    device = sample.get("version") == 4
    fields = sample.get("profile", {}).get("st", ST)
    st = dict.fromkeys(fields)
    trace = sample.pop("trace", {})
    running = "hardware" not in sample or sample["hardware"].get("CPU GCM") == "RUN"
    matched = running and values["CONTEXT_MATCHED"]
    if matched and not device:
        for block, aliases in ALIASES.items():
            for field, alias in aliases.items():
                st[f"FB_BESS_JOINT_{block}.{field}"] = values[alias]
        st["FB_BESS_JOINT_PQ.diCandidateCount"] = sample["registers"][1000][96]
    origin = "aliases" if matched and not device else "unavailable"
    if (matched and trace and trace["generation"] == values["GENERATION"]
            and trace["values"].keys() == fields.keys()):
        st.update(trace["values"])
        origin = "snapshot"
    sample["st"] = st
    sample["st_origin"] = origin
    sample["types"].update(fields, **BASE)
    sample["types"].update({k: v[2] for k, v in (mapping or {}).items()})
    sample["types"].update(sample.get("profile", {}).get("mapped", {}))
    return sample


# Debug v3 reserves byte 2200..3863 of the existing 4000-byte STORE.
# Candidate USB offsets use the native D bit encoding, unverified on target.
TRACE = tuple((0x00407D00 + offset*8, min(256, 3864-offset)*8, "bytes")
              for offset in range(2200, 3864, 256))


def layout_tag():
    """Identify the ordered scalar layout independently of the CPU image."""
    from .runtime import layout_tag as tag
    return tag(ST)


def snapshot_header():
    """Generate a MatIEC-only C capture header with 4-byte slots, little endian."""
    tag = layout_tag()
    if len(ST) != 413:
        raise ValueError("debug v3 layout changed")
    lines = ["""/* Generated by demo.points.snapshot_header for joint v3 only.
 * Reserve the tail of the native STORE. Guard both ends with the FC03
 * generation. Values describe FB exit, including unused array elements. */
extern volatile uint8_t PLCIDF_CLIENT_STORE[];
static void trace_put(unsigned slot, uint32_t bits) {
    volatile uint8_t *p=PLCIDF_CLIENT_STORE+2200+slot*4;
    for(unsigned j=0;j<4;j++) p[j]=(uint8_t)(bits>>(8*j));
}
static uint32_t trace_float(float x) {
    union {float f; uint32_t u;} v={.f=x}; return v.u;
}""", f"#define TRACE_LAYOUT {tag}u"]
    for block in ("FB_BESS_JOINT_PQ", "FB_BESS_JOINT_SAFETY"):
        lines.append(f"static void capture_{block}({block}_data__ *p, uint32_t gen) {{")
        if block.endswith("PQ"):
            lines.extend(["    (void)gen; trace_put(0,0); trace_put(415,0);", "    trace_put(1,TRACE_LAYOUT);"])
        for i, (key, kind) in enumerate(ST.items(), 2):
            owner, field = key.split(".")
            if owner != block:
                continue
            name = field.split("[")[0]
            value = "p->"+name.upper()+".value"
            slot = str(i)
            prefix = ""
            if "[" in field:
                if not field.endswith("[0]"):
                    continue
                count = sum(k.startswith(block+"."+name+"[") for k in ST)
                prefix = f"for(unsigned j=0;j<{count};j++) "
                value += ".table[j].value"
                slot += "+j"
            if kind == "REAL":
                value = f"trace_float({value})"
            lines.append(f"    {prefix}trace_put({slot},{value});")
        if block.endswith("SAFETY"):
            lines.append("    trace_put(415,gen); trace_put(0,gen);")
        lines.append("}")
    return "\n".join(lines)+"\n"


class ReadRejected(ValueError):
    """The PLC explicitly refused one correlated, read-only request."""


def read_image(channel, deadline, pages):
    """Read fixed byte pages with a shared monotonic deadline. No retry or write."""
    data = bytearray()
    for point in pages:
        if time.monotonic() >= deadline:
            raise TimeoutError("读取调试映像超时")
        req = request(point, secrets.randbits(16))
        size = 22 + point[1]//8
        reply = channel._read_reply(req, maximum=size, deadline=deadline)
        if (len(reply) == 14 and reply[:10] ==
                struct.pack("<H",14)+req[2:8]+b"\x0f"+req[9:10]):
            raise ReadRejected(f"设备拒绝读取 0x{int.from_bytes(reply[10:], 'little'):08X}")
        if len(reply) != size or reply[:22] != struct.pack("<H", size)+req[2:8]+b"\x02"+req[9:]:
            raise ValueError("调试映像回包不匹配")
        data.extend(reply[22:])
    return bytes(data)


def read_trace(channel, deadline, directory=None):
    """Decode guarded v3 slots using local names or a verified v4 directory."""
    data = read_image(channel, deadline, TRACE)
    fields = ST if directory is None else directory["st"]
    expected = layout_tag() if directory is None else directory["tag"]
    generation, tag = struct.unpack_from("<II", data)
    if not generation or data[:4] != data[-4:] or tag != expected:
        return {}
    values = {}
    for i, (key, kind) in enumerate(fields.items(), 2):
        value = struct.unpack_from("<"+FORMATS[kind], data, i*4)[0]
        if kind == "BOOL":
            value = {0: False, 1: True}.get(value)
        values[key] = value if value is not None and math.isfinite(value) else None
    return {"generation": generation, "values": values}
