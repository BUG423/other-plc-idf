"""Resolve Easy521 profiles and read fixed, bounded system-variable prefixes.

No bus scans, I/O allocation, network, writes or library execution. Only
read_system uses the supplied USB channel. Local profiles describe expected
symbols, never prove the running application identity.
"""
import hashlib
import json
import re

from tools.inspect_vendor_variables import MAX_BYTES, parse_address_csv, parse_gvt

# AutoShop H5U/Easy programming guide §5.2.1 and system variable tables.
# Names and elementary widths only. No array stride, alignment, module-code
# lookup or physical channel numbering is implied by these declarations.
_FIELDS = {"ConfigModule": "组态型号代码", "MountedModule": "实装型号代码",
           "LogicVersion": "逻辑版本", "SWVersion": "软件版本",
           "Error": "模块故障", "bDisableSlot": "槽位禁用"}
_FAMILIES = {"_GL20_ExtSlt": "GL20", "_ExtCard": "扩展卡", "_ExtSlt": "本地扩展"}
_MEMBER = re.compile(r"(_GL20_ExtSlt|_ExtCard|_ExtSlt)\[([0-9]{1,4})\]\.([a-zA-Z0-9]+)", re.I | re.ASCII)
_CARD_CHANNELS = {**{f"{side}{i}":"BOOL" for side in ("DI", "DO") for i in range(4)},
                  "AD0":"INT", "AD1":"INT", "DA0":"INT"}
CHANNEL = re.compile(r"(?:S[0-9]+\.)?(?:AI|AO|DI|DO)[0-9]+")
_RAW = {8: "BYTE", 16: "WORD", 32: "DWORD"}


def _member(name):
    match = _MEMBER.fullmatch(name)
    if not match:
        return None
    family = next(k for k in _FAMILIES if k.lower() == match[1].lower())
    if family == "_ExtCard" and match[3].upper() in _CARD_CHANNELS:
        field = match[3].upper()
        return family, match[2], field, _CARD_CHANNELS[field]
    field = next((k for k in _FIELDS if k.lower() == match[3].lower()), None)
    if not field or (field == "bDisableSlot" and family == "_ExtCard"):
        return None
    if field in ("Error", "bDisableSlot"):
        kind = "BOOL"
    elif family == "_GL20_ExtSlt" or (family == "_ExtSlt" and field.endswith("Version")):
        kind = "DINT"
    else:
        kind = "INT"
    return family, match[2], field, kind


def _read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("需要本地普通文件，大小不超过 1 MiB")
    with path.open("rb") as handle:
        data = handle.read(MAX_BYTES+1)
    if len(data) > MAX_BYTES:
        raise ValueError("点位文件过大")
    return data


def _folder(directory, mac):
    devices = directory / "devices"
    if directory.is_symlink() or devices.is_symlink():
        raise ValueError("点位目录不支持符号链接")
    if not devices.exists():
        return directory, "通用配置 · 未绑定设备"
    if mac is None:
        return None, "等待设备 MAC 匹配"
    if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", mac) or (
            int(mac[:2], 16) & 1 or mac == "00:00:00:00:00:00"):
        return None, "无有效设备 MAC"
    folder = devices / mac.replace(":", "").lower()
    if folder.is_symlink() or not folder.is_dir():
        return None, "设备 MAC 无匹配点位表"
    return folder, "按 MAC 匹配本机配置"


def _typed(directory, symbols):
    paths = [directory/name for name in ("变量表.gvt", "variables.gvt") if (directory/name).exists()]
    if len(paths) > 1:
        raise ValueError("只允许一份全局变量表")
    return _checked_types(_read(paths[0]), symbols) if paths else {}


def _checked_types(gvt, symbols):
    types = {}
    for record in parse_gvt(gvt)["records"]:
        key = record["name"].casefold()
        row = symbols.get(key)
        if not row or any(row[field] != record[field] for field in ("width_bits", "address")):
            raise ValueError("GVT 与地址表不一致 " + record["name"])
        types[key] = record["type"]
    return types


def _automatic(symbols, types, base, info):
    spec = {}
    for key, row in symbols.items():
        name, bits = row["name"], row["width_bits"]
        label = name.upper()
        if not name.isascii():
            continue
        if label in base or CHANNEL.fullmatch(label):
            digital = label in base or label.split(".")[-1].startswith(("DI", "DO"))
            kind = ("BOOL" if bits == 1 else None) if digital else _RAW.get(bits)
            if not kind:
                info["notes"].append(f"{name} 位宽不匹配，未读取")
                continue
            spec[label] = {"symbol": name, "type": types.get(key, kind)}
        elif (member := _member(name)):
            family, slot, field, kind = member
            width = {"BOOL": 1, "INT": 16, "DINT": 32}[kind]
            if bits != width:
                info["notes"].append(f"{name} 位宽不匹配，未读取")
                continue
            spec[f"{family}[{slot}].{field}"] = {"symbol": name, "type": kind}
        elif key in types:
            spec["GV."+name] = {"symbol": name, "type": types[key]}
    return spec


def compiler_points(csv, gvt=None):
    """Select exact exported channels and cross-checked globals at build time.

    Both inputs are bytes frozen by the builder. Do not publish comments,
    unrelated system symbols or source files. A partial catalog is rejected.
    """
    from .points import BASE, _bind
    symbols = parse_address_csv(csv)
    types = _checked_types(gvt, symbols) if gvt is not None else {}
    spec = _automatic(symbols, types, BASE, {"notes":[]})
    mapping, _ = _bind(spec, symbols, types)
    rows = [[name, kind, address] for name, (address, _, kind) in mapping.items()]
    device_points(rows)
    return rows


def device_points(rows):
    """Validate compact v4 records as scalar read selectors only.

    Same rules as a local export, with a finite type/label vocabulary and
    no scaling, indirect operands, file paths or command fields.
    """
    from .points import _bind
    widths = {"BOOL":1, "INT":16, "DINT":32, "REAL":32, "BYTE":8, "WORD":16, "DWORD":32}
    if type(rows) is not list or len(rows)>64:
        raise ValueError("设备点位数超出目录容量")
    spec, symbols, types = {}, {}, {}
    for row in rows:
        if type(row) is not list or len(row)!=3:
            raise ValueError("设备点位格式错误")
        name, kind, address = row
        if (type(name) is not str or not name.isascii() or len(name)>66
                or type(kind) is not str or kind not in widths
                or type(address) is not int or not 0 <= address <= 0xffffffff):
            raise ValueError("设备点位字段错误")
        symbol = name.removeprefix("GV.")
        key = symbol.casefold()
        if key in symbols:
            raise ValueError("设备符号重复")
        if name.startswith("GV."):
            if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,62}", symbol) or kind not in ("BOOL","INT","REAL"):
                raise ValueError("不支持的设备全局变量")
            types[key] = kind
        symbols[key] = {"name":symbol, "address":address, "width_bits":widths[kind]}
        spec[name] = [symbol,kind]
    mapping, metadata = _bind(spec, symbols, types)
    for m in metadata.values():
        m["origin"] = "PLC 内置构建映射"
    return mapping, metadata


def discover(directory, mac=None):
    """Return validated request tuples and a browser-safe catalog, without USB.

    directory is the local watch root. mac is a colon-delimited read-back or
    None offline. A devices/ directory disables the shared fallback. Invalid
    exports raise ValueError/OSError. No global profile survives a reconnect.
    """
    from .points import BASE, _bind, _unique

    folder, scope = _folder(directory, mac)
    meta, mapping = {}, {}
    info = {"scope": scope, "metadata": meta, "mapped": {}, "notes": [],
            "auto_slots": folder is not None}
    if folder is not None:
        config = folder / "points.json"
        csv = folder / "VarNameAndAddr.csv"
        if not csv.exists() and not config.exists() and not config.is_symlink():
            info["allow_device_map"] = not (directory/"devices").exists()
            info["notes"].append("缺少 VarNameAndAddr.csv，等待本机点位表")
        else:
            symbols = parse_address_csv(_read(csv))
            types = _typed(folder, symbols)
            explicit = config.exists() or config.is_symlink()
            if explicit:
                info["auto_slots"] = False
                spec = json.loads(_read(config).decode("utf-8-sig"), object_pairs_hook=_unique)
                info["scope"] += " · 白名单"
            else:
                spec = _automatic(symbols, types, BASE, info)
                info["scope"] += " · 自动识别"
            mapping, validated = _bind(spec, symbols, types)
            meta.update(validated)
            for family, title in _FAMILIES.items():
                if family.casefold() in symbols and not any(k.startswith(family+"[") for k in meta):
                    info["notes"].append(f"{title} 仅发现结构符号，未绑定槽位成员")
            info["mapped"] = {k: v[2] for k, v in mapping.items()}
    # A profile change starts new trends even if both PLCs have the same scan
    # number. No MAC, export files or observations are persisted here.
    info["revision"] = hashlib.sha256(json.dumps([mac, info], allow_nan=False).encode()).hexdigest()
    return mapping, info


# VarNameAndAddr.csv SHA-256 ebdd331ebf5732c6377c09db368862d75ab73ad14b5f44d5a3776ee7a17e6e75
# lines 78, 93, 89 give the root operands and widths 192, 16384, 2048
# bits. Read only each root or its first numeric prefix. Inovance guide
# 19012249-SC A20 pp.177 and system module tables give field order/types.
# The USB little-endian interpretation is provisional. Do not derive array
# strides, bit packing, model strings or channel addresses from these bytes.
SYSTEM = {
    "_DevInfo": (0x06200000, 192, "bytes"),
    "_GL20_ExtSlt[0]": (0x06206000, 128, "bytes"),
    "_ExtCard[0]": (0x0620A200, 64, "bytes"),
}
_DEVICE = ("Device", "Vender", "HWVersion", "SWVersion", "FPGAVersion", "NSTDVersion", "KernelVersion")


def read_system(channel, deadline, *, slots=True):
    """Read model ID and optional slot-zero prefixes from one Easy52x session.

    Return numeric candidates, root addresses and correlated device errors.
    Transport, length and sequence faults invalidate the observation. No
    response, a zero code or matching codes cannot prove a module is present.
    """
    import struct
    from .points import ReadRejected, read_image

    result = {"device": {}, "slots": {}, "errors": {}, "roots": {}}
    for key, page in SYSTEM.items():
        if not slots and key != "_DevInfo":
            continue
        result["roots"][key] = f"0x{page[0]:08X}"
        try:
            data = read_image(channel, deadline, (page,))
        except ReadRejected as exc:
            result["errors"][key] = str(exc)
            continue
        if key == "_DevInfo":
            result["device"] = dict(zip(_DEVICE, struct.unpack("<hhiiiii", data), strict=True))
        else:
            fmt = "<iiii" if key.startswith("_GL20") else "<hhhh"
            keys = ("ConfigModule", "MountedModule", "LogicVersion", "SWVersion")
            result["slots"][key] = dict(zip(keys, struct.unpack(fmt, data), strict=True))
    return result
