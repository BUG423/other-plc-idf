"""Explicit local SLX inspection/export, without MATLAB or device access.

The reader owns the ZIP/XML checks; this CLI only renders its static report and
optionally saves source-text files with a completion manifest. Exports are not
PLC programs or evidence of Simulink execution. Existing paths are never replaced.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys


def configure_parser(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Add inspect arguments without file I/O; return the action parser."""
    actions = parser.add_subparsers(dest='model_action', required=True)
    inspect = actions.add_parser('inspect', help='只读解析 SLX 结构、MATLAB 函数与配置；不运行模型')
    inspect.add_argument('path', type=Path, help='原始 .slx 文件')
    inspect.add_argument('--json', action='store_true', help='输出静态分析 JSON')
    inspect.add_argument('--output', type=Path, help='保存同一 JSON 到新文件')
    inspect.add_argument('--extract-dir', type=Path, help='将函数原文与来源清单写入新目录')
    return inspect


def run_args(args: argparse.Namespace) -> int:
    """Inspect locally, optionally export, print a report and return zero.

    Input is the explicit SLX path. Output/extract-dir must not already exist;
    a separate output file cannot be nested in the export directory. File and
    parse errors propagate to the calling CLI. Only explicitly requested local
    output paths are created. No subprocess, model callback or PLC is invoked.
    The export manifest is written last; absence means export is incomplete.
    """
    from .slx import inspect_slx
    source = args.path.resolve()
    output = args.output.absolute() if args.output is not None else None
    destination = args.extract_dir.absolute() if args.extract_dir is not None else None
    for path in (output, destination):
        if path is not None and (path.exists() or path.is_symlink()):
            raise ValueError('model output/extract paths must be new; existing files are preserved')
    if output is not None and output.resolve() == source:
        raise ValueError('model output must not replace the input SLX')
    if output is not None and destination is not None:
        if (output.resolve().is_relative_to(destination.resolve())
                or destination.resolve().is_relative_to(output.resolve())):
            raise ValueError('--output and --extract-dir must be separate, nonnested paths')
    report = inspect_slx(source)
    if destination is not None:
        # Generated names never incorporate untrusted block paths. Exact UTF-8
        # script text is retained, including the source's final-newline choice.
        scripts = []
        for number, function in enumerate(report['matlab_functions'], 1):
            identifier = str(function.get('chart_id', ''))
            suffix = f'-chart-{identifier}' if re.fullmatch(r'[0-9]{1,16}', identifier) else ''
            data = function['script'].encode('utf-8')
            scripts.append((f'{number:03d}{suffix}.m', data, function))
        destination.mkdir(parents=True, mode=0o700)
        files = []
        for name, data, function in scripts:
            with (destination / name).open('xb') as stream:
                stream.write(data)
            files.append({'path': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                          'chart_id': function.get('chart_id'), 'source_xml': function.get('source_xml'),
                          'source_locator': function.get('source_locator'),
                          'instance_paths': function.get('instance_paths', [])})
        manifest = {'schema': 'plcidf.slx-source-export.v1', 'evidence_scope': 'static-only',
                    'source': report['source'], 'files': files,
                    'model_executed': False, 'matlab_used': False, 'device_access': False}
        with (destination / 'manifest.json').open('x', encoding='utf-8') as stream:
            stream.write(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    rendered = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open('x', encoding='utf-8') as stream:
            stream.write(rendered)
    if args.json:
        sys.stdout.write(rendered)
    else:
        print(f"[plcidf] static SLX: {report['source']['name']}")
        print(f"SHA-256: {report['source_sha256']}")
        print(f"MATLAB functions: {len(report['matlab_functions'])}; blocks: {len(report['blocks'])}")
        print('Scope: static structure/source only; model and PLC have not been executed.')
        if output is not None:
            print(f'Report: {output}')
        if destination is not None:
            print(f'Source export: {destination}')
    return 0
