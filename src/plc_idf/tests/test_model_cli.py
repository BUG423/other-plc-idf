"""Source-only model CLI checks: explicit export, no execution or replacement."""
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import pytest

from plc_idf import cli


@pytest.fixture
def model(tmp_path):
    source = tmp_path / 'fixture.slx'
    root = ET.Element('ModelInformation')
    m = ET.SubElement(root, 'Model')
    ET.SubElement(m, 'P', Name='InitFcn').text = "error('callback must stay inert')"
    system = ET.SubElement(m, 'System')
    ET.SubElement(system, 'Block', BlockType='Inport', Name='measurement', SID='1')
    chart = ET.Element('Stateflow')
    c = ET.SubElement(chart, 'chart', id='7')
    state = ET.SubElement(c, 'state', SSID='1')
    eml = ET.SubElement(state, 'eml')
    script = 'function y = controller(u)\ny = min(1.0, u);\nend'
    ET.SubElement(eml, 'P', Name='script').text = script
    with ZipFile(source, 'w') as archive:
        archive.writestr('simulink/blockdiagram.xml', ET.tostring(root))
        archive.writestr('simulink/stateflow/chart_7.xml', ET.tostring(chart))
    return source, script


def forbid_execution(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('static inspection attempted process/network execution')
    monkeypatch.setattr(subprocess, 'run', forbidden)
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    monkeypatch.setattr(socket, 'socket', forbidden)


def test_model_inspect_exports_exact_source_and_identical_json(model, tmp_path, monkeypatch, capsys):
    forbid_execution(monkeypatch)
    source, script = model
    before = source.read_bytes()
    output, export = tmp_path / 'results/report.json', tmp_path / 'sources'
    assert cli.main(['model', 'inspect', str(source), '--json', '--output', str(output),
                     '--extract-dir', str(export)]) == 0
    rendered = capsys.readouterr().out
    report = json.loads(rendered)
    assert output.read_text() == rendered
    assert report['source_sha256'] == hashlib.sha256(before).hexdigest()
    assert report['evidence_scope'] == 'static-only'
    assert source.read_bytes() == before
    manifest = json.loads((export / 'manifest.json').read_text())
    assert manifest['model_executed'] is manifest['matlab_used'] is manifest['device_access'] is False
    assert len(manifest['files']) == 1
    item = manifest['files'][0]
    assert (export / item['path']).read_bytes() == script.encode('utf-8')
    assert item['sha256'] == hashlib.sha256(script.encode('utf-8')).hexdigest()
    assert item['source_xml'] == 'simulink/stateflow/chart_7.xml'


@pytest.mark.parametrize('output_kind', ['source', 'existing-report', 'symlink'])
def test_model_output_never_overwrites_files(model, tmp_path, monkeypatch, capsys, output_kind):
    forbid_execution(monkeypatch)
    source, _ = model
    output = source
    if output_kind == 'existing-report':
        output = tmp_path / 'keep.json'
        output.write_text('original report')
    elif output_kind == 'symlink':
        output = tmp_path / 'alias.json'
        output.symlink_to(source)
    before = output.read_bytes()
    assert cli.main(['model', 'inspect', str(source), '--json', '--output', str(output)]) == 2
    assert output.read_bytes() == before
    assert json.loads(capsys.readouterr().out)['ok'] is False


def test_model_inspect_rejects_existing_export_directory(model, tmp_path, monkeypatch, capsys):
    forbid_execution(monkeypatch)
    export = tmp_path / 'existing'
    export.mkdir()
    keep = export / 'keep.m'
    keep.write_text('original')
    assert cli.main(['model', 'inspect', str(model[0]), '--json', '--extract-dir', str(export)]) == 2
    assert keep.read_text() == 'original'
    assert not (export / 'manifest.json').exists()
    capsys.readouterr()


def test_model_output_and_export_are_separate(model, tmp_path, monkeypatch, capsys):
    forbid_execution(monkeypatch)
    export = tmp_path / 'sources'
    assert cli.main(['model', 'inspect', str(model[0]), '--json', '--extract-dir', str(export),
                     '--output', str(export / 'manifest.json')]) == 2
    assert not export.exists()
    capsys.readouterr()


def test_model_export_cannot_create_a_directory_at_the_report_path(model, tmp_path, monkeypatch, capsys):
    forbid_execution(monkeypatch)
    output = tmp_path / 'result.json'
    export = output / 'source'
    assert cli.main(['model', 'inspect', str(model[0]), '--json', '--extract-dir', str(export),
                     '--output', str(output)]) == 2
    assert not output.exists()
    capsys.readouterr()


def test_invalid_archive_has_no_export_side_effects(tmp_path, monkeypatch, capsys):
    forbid_execution(monkeypatch)
    source, output, export = tmp_path / 'broken.slx', tmp_path / 'report.json', tmp_path / 'sources'
    source.write_bytes(b'not a ZIP model')
    assert cli.main(['model', 'inspect', str(source), '--json', '--output', str(output),
                     '--extract-dir', str(export)]) == 2
    assert not output.exists() and not export.exists()
    assert json.loads(capsys.readouterr().out)['ok'] is False
