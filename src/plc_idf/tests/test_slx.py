"""Synthetic static-SLX evidence and adversarial-archive checks; no model runtime."""

from hashlib import sha256
from html import escape
import json
from pathlib import Path
import stat
import struct
from zipfile import ZIP_BZIP2, ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from plc_idf.slx import SlxInspectionError, SlxLimits, inspect_slx


SCRIPT = "function [y,z] = control(u,p)\n% <decoded> & intact\ny = u < p;\nz = 0;\nend\n"
SYSTEM_RELATIONSHIP_TYPE = "http://schemas.mathworks.com/simulink/2010/relationships/system"


def _relationships(*entries: tuple[str, str]) -> str:
    return '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(
        f'<Relationship Id="{name}" Target="{target}" Type="{SYSTEM_RELATIONSHIP_TYPE}"/>' for name, target in entries
    ) + "</Relationships>"


def _fixture_members(callback: str = "never_execute()") -> dict[str, str | bytes]:
    return {
        "simulink/blockdiagram.xml": f'''<ModelInformation Version="1.0"><Model>
            <P Name="InitFcn">{escape(callback)}</P>
            <P Name="DataDictionary">missing.sldd</P>
            <ModelWorkspace><P Name="DataSource">MAT-File</P><P Name="FileName">missing.mat</P></ModelWorkspace>
            <System Ref="system_root"/>
            </Model></ModelInformation>''',
        "simulink/_rels/blockdiagram.xml.rels": _relationships(("system_root", "systems/system_root.xml")),
        "simulink/systems/system_root.xml": '''<System>
            <Block BlockType="SubSystem" Name="Controller" SID="1"><System Ref="system_1"/></Block>
            <Block BlockType="Constant" Name="Input" SID="10"><P Name="Value">workspace_gain*2</P></Block>
            <Block BlockType="Outport" Name="OutputA" SID="20"/>
            <Block BlockType="Outport" Name="OutputB" SID="21"/>
            <Line><P Name="Src">10#out:1</P><P Name="Name">shared</P>
              <Branch><P Name="Dst">20#in:1</P></Branch>
              <Branch><P Name="Points">[1 2]</P><Branch><P Name="Dst">21#in:1</P></Branch></Branch>
            </Line>
            </System>''',
        "simulink/systems/_rels/system_root.xml.rels": _relationships(("system_1", "system_1.xml")),
        "simulink/systems/system_1.xml": '''<System>
            <Block BlockType="UnitDelay" Name="State" SID="11">
              <P Name="SampleTime">Ts</P><P Name="InitialCondition">[0 0]</P>
            </Block>
            <Block BlockType="SubSystem" Name="MATLAB Step" SID="12">
              <P Name="SFBlockType">MATLAB Function</P><PortCounts in="2" out="2"/>
              <System><Block BlockType="Inport" Name="u" SID="12::1"/></System>
            </Block>
            </System>''',
        "simulink/stateflow/machine.xml": '''<Stateflow><machine id="1"><Children><chart Ref="chart_13"/></Children></machine>
            <instance id="14"><P Name="chart">13</P><P Name="name">Controller/MATLAB Step</P></instance></Stateflow>''',
        "simulink/stateflow/chart_13.xml": f'''<chart id="13"><P Name="name">Controller/MATLAB Step</P>
            <P Name="type">EML_CHART</P><Children><state SSID="1"><eml><P Name="script">{escape(SCRIPT)}</P></eml></state>
            <data SSID="2" name="u"><P Name="scope">INPUT_DATA</P><P Name="dataType">Inherit: Same as Simulink</P>
              <props><array><P Name="size">-1</P></array><unit><P Name="name">inherit</P></unit></props></data>
            <data SSID="3" name="y"><P Name="scope">OUTPUT_DATA</P></data>
            <data SSID="4" name="z"><P Name="scope">OUTPUT_DATA</P></data>
            <data SSID="5" name="p"><P Name="scope">PARAMETER_DATA</P></data>
            </Children></chart>''',
        "simulink/configSet0.xml": '''<ConfigSet><Object ClassName="Simulink.SolverCC">
            <P Name="FixedStep">Ts</P><P Name="SolverName">ode3</P><P Name="StopTime">4.5</P>
            </Object></ConfigSet>''',
        "metadata/coreProperties.xml": '<properties><version>R2022b</version><revision>21.2</revision></properties>',
        "simulink/modelDictionary.xml": '<MF0><System><property name="not_a_diagram"/></System></MF0>',
        "metadata/thumbnail.png": b"not-executed-binary",
    }


def _archive(tmp_path: Path, members: dict | None = None, *, compression=ZIP_DEFLATED) -> Path:
    path = tmp_path / "fixture.slx"
    with ZipFile(path, "w", compression=compression) as archive:
        for name, content in (members if members is not None else _fixture_members()).items():
            archive.writestr(name, content)
    return path


def test_split_and_inline_systems_scripts_interfaces_and_sources(tmp_path):
    members = _fixture_members()
    path = _archive(tmp_path, members)
    report = inspect_slx(path)
    assert report["schema_version"] == 1
    assert report["evidence_scope"] == "static-only"
    assert report["source_sha256"] == sha256(path.read_bytes()).hexdigest()
    assert report["summary"]["system_count"] == 3
    assert report["summary"]["block_count"] == 7
    assert [system["path"] for system in report["systems"]] == ["", "Controller", "Controller/MATLAB Step"]
    assert report["systems"][2]["parent_system_id"] == report["systems"][1]["id"]
    assert report["systems"][2]["parent_block_sid"] == "12"
    function, = report["matlab_functions"]
    assert function["script"] == SCRIPT
    assert function["script_sha256"] == sha256(SCRIPT.encode()).hexdigest()
    assert function["source_xml"] == "simulink/stateflow/chart_13.xml"
    assert function["source_locator"].endswith("/eml[1]/P[1]")
    assert function["instance_paths"] == ["Controller/MATLAB Step"]
    assert function["chart_id"] == "13"
    assert function["declarations"][0]["function_name"] == "control"
    assert function["declarations"][0]["inputs_text"] == "u,p"
    assert [entry["name"] for entry in function["inputs"]] == ["u"]
    assert [entry["name"] for entry in function["outputs"]] == ["y", "z"]
    assert [entry["name"] for entry in function["parameters"]] == ["p"]
    assert function["inputs"][0]["parameters"]["dataType"] == "Inherit: Same as Simulink"
    assert any(entry["name"] == "size" and entry["value"] == "-1" for entry in function["inputs"][0]["properties"])
    for entry in report["members"]:
        original = members[entry["path"]]
        assert entry["sha256"] == sha256(original.encode() if isinstance(original, str) else original).hexdigest()
    assert json.loads(json.dumps(report, ensure_ascii=False))["evidence_scope"] == "static-only"


def test_nested_line_branches_expand_and_retain_endpoint_evidence(tmp_path):
    report = inspect_slx(_archive(tmp_path))
    root = report["systems"][0]
    assert len(root["lines"]) == 1
    assert len(root["connections"]) == 2
    assert [entry["source"]["raw"] for entry in root["connections"]] == ["10#out:1", "10#out:1"]
    assert [entry["destination"]["block_path"] for entry in root["connections"]] == ["OutputA", "OutputB"]
    assert root["connections"][1]["parameters"]["Name"] == "shared"
    assert root["connections"][1]["source_locator"].endswith("/Branch[2]/Branch[1]")
    assert root["lines"][0]["branches"][1]["branches"][0]["parameters"]["Dst"] == "21#in:1"


def test_sample_solver_workspace_external_and_expression_values_are_not_inferred(tmp_path):
    members = _fixture_members()
    members["simulink/systems/system_1.xml"] = members["simulink/systems/system_1.xml"].replace(
        '<P Name="SampleTime">Ts</P>', '<P Name="SampleTime">Ts</P><P Name="OutPortSampleTime">0.005</P>')
    members["_rels/.rels"] = '''<Relationships><Relationship Id="outside" Target="https://example.invalid/model"
        TargetMode="External" Type="untrusted"/></Relationships>'''
    report = inspect_slx(_archive(tmp_path, members))
    solver = {entry["name"]: entry["value"] for entry in report["configuration"]["solver"]}
    assert solver == {"FixedStep": "Ts", "SolverName": "ode3", "StopTime": "4.5"}
    assert report["configuration"]["sample_times"][0]["value"] == "Ts"
    assert report["configuration"]["sample_times"][0]["resolution"] == "not_evaluated"
    assert any(entry["name"] == "OutPortSampleTime" and entry["value"] == "0.005"
               for entry in report["configuration"]["sample_times"])
    assert any(entry.get("value") == "workspace_gain*2" and entry["resolution"] == "not_evaluated" for entry in report["unresolved"])
    assert any(entry.get("value") == "missing.sldd" and entry["resolution"] == "not_resolved" for entry in report["external_references"])
    assert any(entry.get("target") == "https://example.invalid/model" for entry in report["external_references"])
    assert any(entry["kind"] == "ModelWorkspace" for entry in report["workspaces"])
    assert all(entry["execution_status"] == "not_executed" for entry in report["callbacks"])


def test_reader_does_not_execute_callbacks_scripts_or_modify_model(tmp_path):
    sentinel = tmp_path / "executed"
    callback = f"__import__('pathlib').Path({str(sentinel)!r}).write_text('unsafe')"
    members = _fixture_members(callback)
    members["simulink/stateflow/chart_13.xml"] = members["simulink/stateflow/chart_13.xml"].replace(
        escape(SCRIPT), escape(f"system('touch {sentinel}');\n"))
    path = _archive(tmp_path, members)
    before = path.read_bytes(), path.stat().st_mtime_ns
    files_before = set(tmp_path.iterdir())
    report = inspect_slx(path)
    assert callback in [entry["value"] for entry in report["callbacks"]]
    assert not sentinel.exists()
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert set(tmp_path.iterdir()) == files_before


def test_missing_relationship_stays_unresolved_instead_of_guessing_filename(tmp_path):
    members = _fixture_members()
    del members["simulink/systems/_rels/system_root.xml.rels"]
    report = inspect_slx(_archive(tmp_path, members))
    assert any(entry["kind"] == "system_reference" and entry["ref"] == "system_1" for entry in report["unresolved"])
    assert any(system["association"] == "unlinked_definition" and system["path"] is None for system in report["systems"])
    assert not any(block["path"] == "Controller/MATLAB Step" for block in report["blocks"])


def test_duplicate_block_sid_in_same_system_is_rejected(tmp_path):
    members = _fixture_members()
    members["simulink/systems/system_root.xml"] = members["simulink/systems/system_root.xml"].replace(
        'Name="OutputB" SID="21"', 'Name="OutputB" SID="20"')
    with pytest.raises(SlxInspectionError, match="duplicate block SID '20' in one system"):
        inspect_slx(_archive(tmp_path, members))


def test_same_sid_in_different_systems_remains_separate(tmp_path):
    members = _fixture_members()
    members["simulink/systems/system_1.xml"] = members["simulink/systems/system_1.xml"].replace(
        'Name="State" SID="11"', 'Name="State" SID="10"')
    report = inspect_slx(_archive(tmp_path, members))
    assert {block["path"] for block in report["blocks"] if block["sid"] == "10"} == {"Input", "Controller/State"}
    assert report["systems"][0]["connections"][0]["source"]["block_path"] == "Input"


@pytest.mark.parametrize("mode", ["Bogus", "", "internal"])
def test_unsupported_relationship_target_mode_is_rejected(tmp_path, mode):
    members = _fixture_members()
    name = "simulink/systems/_rels/system_root.xml.rels"
    members[name] = members[name].replace('Type="', f'TargetMode="{mode}" Type="')
    with pytest.raises(SlxInspectionError, match="unsupported relationship TargetMode"):
        inspect_slx(_archive(tmp_path, members))


def test_explicit_internal_target_mode_is_supported(tmp_path):
    members = _fixture_members()
    name = "simulink/systems/_rels/system_root.xml.rels"
    members[name] = members[name].replace('Type="', 'TargetMode="Internal" Type="')
    report = inspect_slx(_archive(tmp_path, members))
    assert [system["path"] for system in report["systems"]] == ["", "Controller", "Controller/MATLAB Step"]


@pytest.mark.parametrize("relationship_type", ["unrelated-thumbnail", "", None])
def test_unverified_relationship_type_does_not_establish_system_hierarchy(tmp_path, relationship_type):
    members = _fixture_members()
    name = "simulink/systems/_rels/system_root.xml.rels"
    original = f' Type="{SYSTEM_RELATIONSHIP_TYPE}"'
    replacement = f' Type="{relationship_type}"' if relationship_type is not None else ""
    members[name] = members[name].replace(original, replacement)
    report = inspect_slx(_archive(tmp_path, members))
    assert any(entry["kind"] == "system_reference" and entry["reason"] == "unsupported_relationship_type"
               for entry in report["unresolved"])
    assert not any(system["path"] == "Controller" for system in report["systems"])
    assert any(system["source_xml"] == "simulink/systems/system_1.xml"
               and system["association"] == "unlinked_definition" for system in report["systems"])


def test_non_system_package_relationship_type_is_not_globally_rejected(tmp_path):
    members = _fixture_members()
    members["_rels/.rels"] = '''<Relationships><Relationship Id="thumbnail" Target="metadata/thumbnail.png"
        Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"/></Relationships>'''
    assert inspect_slx(_archive(tmp_path, members))["summary"]["system_count"] == 3


def test_cyclic_system_reference_is_reported_and_bounded(tmp_path):
    members = _fixture_members()
    members["simulink/systems/system_1.xml"] = '<System><Block Name="loop" SID="99"><System Ref="self"/></Block></System>'
    members["simulink/systems/_rels/system_1.xml.rels"] = _relationships(("self", "system_1.xml"))
    report = inspect_slx(_archive(tmp_path, members))
    assert any(entry["kind"] == "cyclic_system_reference" for entry in report["unresolved"])
    assert report["summary"]["system_count"] == 2


@pytest.mark.parametrize("name", ["../escape.xml", "/absolute.xml", "C:evil.xml", "dir\\evil.xml", "dir/../evil.xml", "a//b.xml"])
def test_unsafe_zip_member_paths_rejected(tmp_path, name):
    members = _fixture_members()
    members[name] = "<bad/>"
    with pytest.raises(SlxInspectionError, match="unsafe ZIP member path"):
        inspect_slx(_archive(tmp_path, members))
    assert not (tmp_path.parent / "escape.xml").exists()


def test_duplicate_zip_members_rejected(tmp_path):
    path = _archive(tmp_path)
    with ZipFile(path, "a") as archive, pytest.warns(UserWarning, match="Duplicate name"):
        archive.writestr("simulink/blockdiagram.xml", "<bad/>")
    with pytest.raises(SlxInspectionError, match="duplicate ZIP member"):
        inspect_slx(path)


def test_encrypted_member_flag_rejected_before_read(tmp_path):
    path = _archive(tmp_path)
    data = bytearray(path.read_bytes())
    local = data.index(b"PK\x03\x04")
    central = data.index(b"PK\x01\x02")
    for offset in [local + 6, central + 8]:
        flags = struct.unpack_from("<H", data, offset)[0]
        struct.pack_into("<H", data, offset, flags | 1)
    path.write_bytes(data)
    with pytest.raises(SlxInspectionError, match="encrypted ZIP members"):
        inspect_slx(path)


def test_zip_symlink_rejected(tmp_path):
    path = _archive(tmp_path)
    link = ZipInfo("link.xml")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with ZipFile(path, "a") as archive:
        archive.writestr(link, "../outside")
    with pytest.raises(SlxInspectionError, match="symbolic-link"):
        inspect_slx(path)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_dtd_and_entity_declarations_rejected_in_supported_encodings(tmp_path, encoding):
    members = _fixture_members()
    members["unsafe.xml"] = ('<?xml version="1.0" encoding="' + encoding + '"?>'
        '<!DOCTYPE model [<!ENTITY payload "never expand">]><model>&payload;</model>').encode(encoding)
    with pytest.raises(SlxInspectionError, match="unsafe.xml: DTD/entity declarations"):
        inspect_slx(_archive(tmp_path, members))


def test_malformed_xml_diagnostic_names_member_and_position(tmp_path):
    members = _fixture_members()
    members["broken.xml"] = "<model>\n<broken></model>"
    with pytest.raises(SlxInspectionError, match=r"broken.xml: malformed XML:.*line 2, column"):
        inspect_slx(_archive(tmp_path, members))


@pytest.mark.parametrize("limits,reason", [
    (SlxLimits(max_archive_bytes=10), "archive size"),
    (SlxLimits(max_members=2), "member count"),
    (SlxLimits(max_member_bytes=10), "member size"),
    (SlxLimits(max_total_uncompressed_bytes=1200), "total uncompressed"),
    (SlxLimits(max_xml_nodes=2), "XML node"),
    (SlxLimits(max_total_xml_nodes=2), "total XML node"),
    (SlxLimits(max_xml_depth=2), "XML depth"),
    (SlxLimits(max_system_instances=1), "system instance graph"),
    (SlxLimits(max_graph_nodes=2), "expanded graph XML node"),
    (SlxLimits(max_graph_records=2), "expanded graph record"),
    (SlxLimits(max_members=0), "positive integers"),
])
def test_resource_limits_fail_explicitly(tmp_path, limits, reason):
    with pytest.raises(SlxInspectionError, match=reason):
        inspect_slx(_archive(tmp_path), limits=limits)


@pytest.mark.parametrize("limits", ["wrong-type", 3, {}, False])
def test_invalid_limits_type_has_precise_error(tmp_path, limits):
    with pytest.raises(SlxInspectionError, match="limits must be a SlxLimits"):
        inspect_slx(_archive(tmp_path), limits=limits)


def test_repeated_system_dag_cannot_amplify_output_without_budget(tmp_path):
    members = _fixture_members()
    members["simulink/systems/system_root.xml"] = '<System>' + ''.join(
        f'<Block Name="copy{index}" SID="{index}"><System Ref="system_1"/></Block>'
        for index in range(20)) + '</System>'
    path = _archive(tmp_path, members)
    # The source is small; repeated instance materialization incurs a separate
    # budget even when neither source node count nor instance count is exceeded.
    with pytest.raises(SlxInspectionError, match="expanded graph XML node"):
        inspect_slx(path, limits=SlxLimits(max_graph_nodes=150))


@pytest.mark.parametrize("script_count,instance_count,extra_parameter_count", [(30, 30, 0), (1, 1, 40)])
def test_script_instance_paths_and_parameter_copies_consume_output_budget(
        tmp_path, script_count, instance_count, extra_parameter_count):
    members = {
        "simulink/blockdiagram.xml": "<ModelInformation><Model><System/></Model></ModelInformation>",
        "simulink/stateflow/chart_13.xml": '<chart id="13"><Children><state><eml>'
        + '<P Name="script">function y = f(x)\ny=x;\nend\n</P>' * script_count
        + '</eml></state></Children></chart>',
        "simulink/stateflow/machine.xml": '<Stateflow>' + ''.join(
            f'<instance id="{index}"><P Name="chart">13</P><P Name="name">block{index}</P>'
            + ''.join(f'<P Name="extra{field}">raw</P>' for field in range(extra_parameter_count))
            + '</instance>' for index in range(instance_count)) + '</Stateflow>',
    }
    path = _archive(tmp_path, members)
    report = inspect_slx(path)
    assert len(report["matlab_functions"]) == script_count
    assert all(len(function["instance_paths"]) == instance_count for function in report["matlab_functions"])
    with pytest.raises(SlxInspectionError, match="expanded graph record"):
        inspect_slx(path, limits=SlxLimits(max_graph_records=40))


def test_repeated_chart_properties_consume_output_budget(tmp_path):
    members = {
        'simulink/blockdiagram.xml': '<ModelInformation><Model><System/></Model></ModelInformation>',
        'simulink/stateflow/chart_13.xml': '<chart id="13">'
        + ''.join(f'<P Name="parameter{i}">raw</P>' for i in range(30))
        + '<Children><state><eml>'
        + '<P Name="script">function y=f(x)\ny=x;\nend</P>' * 30
        + '</eml></state></Children></chart>',
    }
    path = _archive(tmp_path, members)
    assert len(inspect_slx(path)['matlab_functions']) == 30
    with pytest.raises(SlxInspectionError, match='expanded graph record'):
        inspect_slx(path, limits=SlxLimits(max_graph_records=40))


def test_compression_ratio_limit(tmp_path):
    members = _fixture_members()
    members["large.bin"] = b"0" * 100_000
    with pytest.raises(SlxInspectionError, match="compression ratio"):
        inspect_slx(_archive(tmp_path, members), limits=SlxLimits(max_compression_ratio=100))


def test_unsupported_compression_and_non_slx_zip_rejected(tmp_path):
    with pytest.raises(SlxInspectionError, match="unsupported ZIP compression"):
        inspect_slx(_archive(tmp_path, compression=ZIP_BZIP2))
    with pytest.raises(SlxInspectionError, match="definition missing"):
        inspect_slx(_archive(tmp_path, {"something.xml": "<something/>"}))


def test_corrupt_zip_rejected(tmp_path):
    path = tmp_path / "corrupt.slx"
    path.write_bytes(b"not a zip")
    with pytest.raises(SlxInspectionError, match="invalid/unreadable ZIP"):
        inspect_slx(path)


def test_corrupt_deflate_stream_has_inspection_error(tmp_path):
    path = _archive(tmp_path)
    data = bytearray(path.read_bytes())
    header = data.index(b"PK\x03\x04")
    filename_size, extra_size = struct.unpack_from("<HH", data, header + 26)
    payload = header + 30 + filename_size + extra_size
    # DEFLATE block type 3 is reserved, so the first block cannot decompress.
    data[payload] = (data[payload] & ~7) | 7
    path.write_bytes(data)
    with pytest.raises(SlxInspectionError, match="invalid/unreadable ZIP"):
        inspect_slx(path)


def test_nul_in_original_zip_member_name_is_rejected(tmp_path):
    path = _archive(tmp_path, {**_fixture_members(), "badXname.xml": "<model/>"})
    # Construct the actual archive bytes: ZipInfo would otherwise truncate NUL
    # before writing and fail to exercise its original-name handling on read.
    path.write_bytes(path.read_bytes().replace(b"badXname.xml", b"bad\x00name.xml"))
    with pytest.raises(SlxInspectionError, match="unsafe ZIP member path"):
        inspect_slx(path)
