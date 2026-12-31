"""Resolve local Easy521 monitoring profiles against a read-back Ethernet MAC.

No bus scans, I/O allocation, network, register access or library execution.
Only use individual operands supplied by matching local exports. A profile
describes expected symbols, never proves the running application identity.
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
_MEMBER = re.compile(r"(_GL20_ExtSlt|_ExtCard|_ExtSlt)\[([0-9]{1,4})\]\.([a-zA-Z]+)", re.I | re.ASCII)
CHANNEL = re.compile(r"(?:S[0-9]+\.)?(?:AI|AO|DI|DO)[0-9]+")
_RAW = {8: "BYTE", 16: "WORD", 32: "DWORD"}


def _member(name):
    match = _MEMBER.fullmatch(name)
    if not match:
        return None
    family = next(k for k in _FAMILIES if k.lower() == match[1].lower())
    field = next((k for k in _FIELDS if k.lower() == match[3].lower()), None)
    if not field or (field == "bDisableSlot" and family != "_GL20_ExtSlt"):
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
    types = {}
    if paths:
        for record in parse_gvt(_read(paths[0]))["records"]:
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


def discover(directory, mac=None):
    """Return validated request tuples and a browser-safe catalog, without USB.

    directory is the local watch root. mac is a colon-delimited read-back or
    None offline. A devices/ directory disables the shared fallback. Invalid
    exports raise ValueError/OSError. No global profile survives a reconnect.
    """
    from .points import BASE, _bind, _unique

    folder, scope = _folder(directory, mac)
    meta, mapping = {}, {}
    info = {"scope": scope, "metadata": meta, "mapped": {}, "notes": []}
    if folder is not None:
        config = folder / "points.json"
        csv = folder / "VarNameAndAddr.csv"
        if not csv.exists() and not config.exists() and not config.is_symlink():
            info["notes"].append("缺少 VarNameAndAddr.csv，等待本机点位表")
        else:
            symbols = parse_address_csv(_read(csv))
            types = _typed(folder, symbols)
            explicit = config.exists() or config.is_symlink()
            if explicit:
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
