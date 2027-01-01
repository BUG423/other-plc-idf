"""Self-describing joint v4 symbol directory. No PLC file operations.

The application publishes its own declarations in a fixed, reserved part of
the existing D2000 STORE. ST slots have fixed addresses. Compiler point
records can select scalar reads only. Scan values use the v3 trace guard.
Only the joint 32-bit scalar/zero-based array ABI is covered.
"""
from collections import Counter
import hashlib
import json
import re
import struct
import zlib

# Native D bit operands follow the same project binding as points.TRACE.
# The offsets are our STORE ABI, not general AutoShop memory addresses.
START = 1080
SIZE = 1120
PAGES = tuple((0x00407D00 + (START+i)*8, 224*8, "bytes") for i in range(0, SIZE, 224))
_HEADER = struct.Struct("<4sHHI32s")
_TAGS = {"!":"BOOL", "#":"INT", "%":"DINT", "~":"REAL"}
_TOKEN = re.compile(r"([@!#%~])([A-Za-z_][A-Za-z0-9_]{0,62})(?:\[([1-9][0-9]{0,2})\])?")


def source_hash():
    """Return the SHA-256 of the local combined MatIEC input, safety first."""
    from .points import SOURCE
    return hashlib.sha256((SOURCE/"safety.st").read_bytes()+b"\n"+(SOURCE/"main.st").read_bytes()).digest()


def layout_tag(fields):
    """Return the little-endian 32-bit layout tag used by the v3 trace."""
    return int.from_bytes(hashlib.sha256(json.dumps(fields).encode()).digest()[:4], "little")


def _declarations():
    from .points import ST
    tags = {v:k for k, v in _TAGS.items()}
    counts = Counter(key.partition("[")[0] for key in ST)
    owner = None
    for path, kind in ST.items():
        base, _, index = path.partition("[")
        if index and index != "0]":
            continue
        block, field = base.split(".")
        if block != owner:
            yield "@"+block
            owner = block
        yield tags[kind]+field+(f"[{counts[base]}]" if index else "")


def _expand(payload):
    fields, names, owners = {}, set(), set()
    owner, cursor = None, 0
    while cursor < len(payload):
        m = _TOKEN.match(payload, cursor)
        if m is None:
            raise ValueError("符号目录中有未知标记")
        cursor = m.end()
        tag, name, count = m.groups()
        if tag == "@":
            if count or name.upper() in owners or (owner and not names):
                raise ValueError("功能块声明无效")
            owners.add(name.upper())
            owner, names = name, set()
            continue
        if not owner or name.upper() in names or len(fields)+int(count or 1) > 413:
            raise ValueError("符号重复或超出快照容量")
        names.add(name.upper())
        base = owner+"."+name
        if count:
            for i in range(int(count)):
                fields[f"{base}[{i}]"] = _TAGS[tag]
        else:
            fields[base] = _TAGS[tag]
    if not names:
        raise ValueError("符号目录不完整")
    return fields


def decode(data):
    """Validate one 1120-byte directory. Return names, source identity and tag.

    CRC protects transport consistency only. A source digest identifies the
    declared ST input, never the firmware or the physical controller.
    """
    if len(data) != SIZE:
        raise ValueError("符号目录长度错误")
    magic, length, count, tag, digest = _HEADER.unpack_from(data)
    end = _HEADER.size + length
    if (magic != b"ST04" or end > SIZE-4 or not 1 <= count <= 413 or any(data[end:-4])
            or zlib.crc32(data[:-4]) != int.from_bytes(data[-4:], "little")):
        raise ValueError("符号目录版本或校验不匹配")
    payload = data[_HEADER.size:end]
    rows = []
    if payload.startswith(b"Z"):
        try:
            decoder = zlib.decompressobj()
            content = decoder.decompress(payload[1:], 8193)
            if not decoder.eof or decoder.unused_data or len(content)>8192:
                raise ValueError("符号目录压缩长度错误")
            payload, records = content.split(b"\n", 1)
            rows = json.loads(records.decode("ascii"))
        except (zlib.error, RecursionError) as exc:
            raise ValueError("符号目录压缩数据无效") from exc
    from .discovery import device_points
    device_points(rows)
    fields = _expand(payload.decode("ascii"))
    if len(fields) != count or layout_tag(fields) != tag:
        raise ValueError("符号目录与采样布局不符")
    return {"st": fields, "tag": tag, "source_sha256": digest.hex(), "points":rows}


def directory_bytes(csv=None, gvt=None):
    """Pack the ST sources and optional frozen AutoShop exports, offline."""
    from .points import ST
    from .discovery import compiler_points
    body = "".join(_declarations()).encode("ascii")
    rows = compiler_points(csv, gvt) if csv is not None else []
    if rows:
        records = json.dumps(rows, separators=(",",":")).encode("ascii")
        body = b"Z"+zlib.compress(body+b"\n"+records,9)
    data = _HEADER.pack(b"ST04", len(body), len(ST), layout_tag(ST), source_hash()) + body
    if len(data) > SIZE-4:
        raise ValueError("调试目录容量不足")
    data = data.ljust(SIZE-4, b"\0")
    data += struct.pack("<I", zlib.crc32(data))
    result = decode(data)
    if list(result["st"].items()) != list(ST.items()) or result["points"] != rows:
        raise ValueError("符号顺序不一致")
    return data


def directory_header(csv=None, gvt=None):
    """Generate C for the v4 directory with optional frozen export bytes."""
    data = directory_bytes(csv, gvt)
    lines = [
        "/* Generated by demo.runtime.directory_header from joint ST.",
        " * Publish the magic last. The scan loop never depends on USB. */",
        f'#define JOINT_SYMBOL_OFFSET {START}u',
        f'#define JOINT_SYMBOL_SIZE {SIZE}u',
        'static const unsigned char joint_symbols[JOINT_SYMBOL_SIZE] = {',
    ]
    for i in range(0, SIZE, 16):
        lines.append("    "+",".join(str(b) for b in data[i:i+16])+",")
    lines += [
        "};",
        'static void publish_symbols(volatile uint8_t *store) {',
        '    volatile uint8_t *p=store+JOINT_SYMBOL_OFFSET;',
        '    for (unsigned i=0;i<4;i++) p[i]=0;',
        '    for (unsigned i=4;i<JOINT_SYMBOL_SIZE;i++) p[i]=joint_symbols[i];',
        '    for (unsigned i=0;i<4;i++) p[i]=joint_symbols[i];',
        '}',
    ]
    return "\n".join(lines)+"\n"


def observe(channel, deadline, version, profile):
    """Attach the device's declarations and read its guarded values.

    The caller has verified the joint STORE magic/version. Unavailable or
    invalid v4 declarations never fall back to local variable names. Protocol
    corruption propagates to the connection owner. No file writes or caching.
    """
    from . import points
    directory = None
    if version == 4:
        profile.update(st={}, source_match=False, source_sha256=None)
        try:
            raw = points.read_image(channel, deadline, PAGES)
        except points.ReadRejected as exc:
            profile["notes"].append(str(exc))
            return {}
        try:
            directory = decode(raw)
        except ValueError:
            profile["notes"].append("PLC 符号目录校验失败，暂停 ST 数值关联")
            return {}
        match = (directory["source_sha256"] == source_hash().hex()
                 and list(directory["st"].items()) == list(points.ST.items()))
        profile.update(st=directory["st"], source_match=match,
                       directory_id=hashlib.sha256(raw).hexdigest(),
                       source_sha256=directory["source_sha256"])
        if match and profile.get("allow_device_map") and directory["points"]:
            from .discovery import device_points
            mapping, metadata = device_points(directory["points"])
            profile.update(metadata=metadata, mapped={k:v[2] for k,v in mapping.items()},
                           scope="设备内置点位表 · 未核对接线", notes=[])
            profile["_device_reads"] = mapping
        if not match:
            profile["notes"].append("ST 源或布局与本机不同，按设备目录显示，隐藏源码标注")
    if version not in (3, 4):
        return {}
    try:
        return points.read_trace(channel, deadline, directory)
    except points.ReadRejected as exc:
        profile["notes"].append(str(exc))
        return {}
