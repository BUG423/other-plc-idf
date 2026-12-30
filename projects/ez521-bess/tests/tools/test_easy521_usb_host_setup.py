"""Offline PowerShell policy/installation decisions; no USB or host changes.

The Windows PowerShell parser loads function and decision-branch AST text only.
Tests replace policy reads/adds with in-memory doubles, never execute the helper
entry point, request UAC, start usbipd, or claim a PLC. When PowerShell is absent
these tests explicitly skip; they are not evidence of real elevated installation.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest


HELPER = Path(__file__).parents[2] / "target/host_tools/setup_easy521_usb_host.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(POWERSHELL is None, reason="PowerShell is unavailable")
HEADER = "Policy rules:\r\nGUID                                  EFFECT  OPERATION  BUSID  VID:PID  \r\n"
GUID = "11223344-1234-1234-1234-123456789abc"


def policy(effect="Allow", *, busid="", hardware="0471:a531", guid=GUID):
    """Literal vendor v5.3 column widths, independent of the helper parser."""
    return f"{guid:36}  {effect:6}  {'AutoBind':9}  {busid:5}  {hardware:9}\r\n"


def run_powershell(body):
    if POWERSHELL.lower().endswith(".exe") and shutil.which('wslpath'):
        host_path = subprocess.check_output(["wslpath", "-w", str(HELPER)], text=True).strip()
    else:
        host_path = str(HELPER)
    # Base64 is data, not shell quoting, and avoids introducing a process shell.
    payload = base64.b64encode(host_path.encode()).decode()
    script = rf"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
$path = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{payload}'))
$tokens = $null; $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$errors)
if ($errors.Count) {{ throw ($errors | Out-String) }}
$ast.FindAll({{ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] }}, $false) | ForEach-Object {{
    Invoke-Expression $_.Extent.Text
}}
$script:hardwareId = '0471:a531'
{body}
"""
    # Large encoded arguments hit WSL/Windows interop limits before PowerShell
    # starts. Use a local test script; Bypass applies only to this child process.
    with tempfile.TemporaryDirectory(prefix='plcidf-ps-test-') as directory:
        path = Path(directory) / 'fixture.ps1'
        path.write_text(script, encoding='utf-8-sig')  # PS5.1 recognises UTF-8 via BOM.
        script_path = str(path)
        if POWERSHELL.lower().endswith('.exe') and shutil.which('wslpath'):
            script_path = subprocess.check_output(['wslpath', '-w', script_path], text=True).strip()
        result = subprocess.run(
            [POWERSHELL, '-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
             '-File', script_path], capture_output=True, timeout=15,
        )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert not result.stdout.startswith(b"\xef\xbb\xbf")
    return json.loads(result.stdout.decode("utf-8-sig"))


def ps_data(value):
    encoded = base64.b64encode(json.dumps(value).encode()).decode()
    return f"([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}')) | ConvertFrom-Json)"


def test_parser_validates_powershell_51_script_and_default_is_inspect():
    result = run_powershell("""
[ordered]@{ parse_errors = $errors.Count; default_action = $ast.ParamBlock.Parameters[0].DefaultValue.Value;
    timeout_min = $ast.ParamBlock.Parameters[2].Attributes[0].PositionalArguments[0].Value;
    timeout_max = $ast.ParamBlock.Parameters[2].Attributes[0].PositionalArguments[1].Value } | ConvertTo-Json -Compress
""")
    assert result == {"parse_errors": 0, "default_action": "Inspect", "timeout_min": 1, "timeout_max": 120}


def test_policy_parser_and_exact_rule_denial_assessment():
    cases = [
        (HEADER, False, []),
        (HEADER + policy(), True, []),
        (HEADER + policy(busid="2-1"), False, []),
        (HEADER + policy(hardware="0471:abcd"), False, []),
        (HEADER + policy("Deny"), False, [GUID]),
        (HEADER + policy("Deny", hardware="", busid="2-1"), False, [GUID]),
        (HEADER + policy("Deny", hardware="1234:abcd"), False, []),
        (HEADER + policy() + policy("Deny", busid="3-2"), True, [GUID]),
    ]
    result = run_powershell(f"""
$cases = {ps_data([case[0] for case in cases])}
$results = @($cases | ForEach-Object {{
    $rules = @(ConvertFrom-PolicyList $_)
    $a = Get-PolicyAssessment $rules
    [ordered]@{{ exact = $a.exact; blocking = @($a.blocking) }}
}})
ConvertTo-Json -InputObject $results -Depth 8 -Compress
""")
    assert result == [{"exact": exact, "blocking": blocking} for _, exact, blocking in cases]


def test_unknown_or_truncated_policy_output_fails_closed():
    fixtures = [
        "", "Policy rules:\nGUID EFFECT OPERATION BUSID VID:PID\n" + policy().replace("AutoBind", "Attach"),
        HEADER + policy().replace(GUID, "short-guid"),
        HEADER + policy(hardware=""),
        HEADER + policy() + "unknown trailing data\n",
        HEADER.replace("VID:PID", "HARDWARE") + policy(),
    ]
    result = run_powershell(f"""
$cases = {ps_data(fixtures)}
$results = @($cases | ForEach-Object {{
    try {{ $null = @(ConvertFrom-PolicyList $_); $false }} catch {{ $true }}
}})
ConvertTo-Json -InputObject $results -Compress
""")
    assert result == [True] * len(fixtures)


def test_install_decisions_add_once_and_require_readback():
    # This executes the helper's actual decision AST with in-memory command
    # substitutes. The helper entrypoint and all process/elevation code are idle.
    scenarios = [
        {"before": HEADER + policy(), "after": HEADER, "status": "already-installed", "calls": 0, "ok": True},
        {"before": HEADER + policy("Deny"), "after": HEADER, "status": "deny-conflict", "calls": 0, "ok": False},
        {"before": HEADER, "after": HEADER + policy(), "status": "installed", "calls": 1, "ok": True},
        {"before": HEADER + policy(busid="2-1"), "after": HEADER + policy(), "status": "installed", "calls": 1, "ok": True},
        {"before": HEADER, "after": HEADER, "status": "install-failed", "calls": 1, "ok": False},
        {"before": HEADER, "after": HEADER + policy() + policy("Deny"), "status": "deny-conflict", "calls": 1, "ok": False},
        # Readback, not merely exit code, establishes the precise installed rule.
        {"before": HEADER, "after": HEADER + policy(), "exit_code": 1, "status": "installed", "calls": 1, "ok": True},
    ]
    result = run_powershell(f"""
$scenarios = {ps_data(scenarios)}
$decision = $ast.FindAll({{ param($n)
    $n -is [Management.Automation.Language.IfStatementAst] -and
    $n.Extent.Text.StartsWith('if ($assessment.blocking.Count -gt 0)')
}}, $true)[0].Extent.Text
function Invoke-Usbipd([string[]]$Arguments, [switch]$Mutating) {{
    $script:calls++
    if (($Arguments -join ' ') -ne 'policy add --effect Allow --operation AutoBind --hardware-id 0471:a531' -or !$Mutating) {{ throw 'Unexpected command' }}
    $record.write_started = $true; $record.result_unknown = $true
    [pscustomobject]@{{ exit_code = $scenario.exit_code; stdout = ''; stderr = '' }}
}}
function Read-Policies {{ [pscustomobject]@{{ raw = $scenario.after; rules = @(ConvertFrom-PolicyList $scenario.after) }} }}
$results = @($scenarios | ForEach-Object {{
    $scenario = $_; $script:calls = 0; $Action = 'Install'; $administrator = $true
    $record = [ordered]@{{ ok = $false; status = 'error'; write_started = $false; result_unknown = $false }}
    $assessment = Get-PolicyAssessment @(ConvertFrom-PolicyList $scenario.before)
    Invoke-Expression $decision
    [ordered]@{{ status = $record.status; calls = $script:calls; ok = $record.ok; unknown = $record.result_unknown }}
}})
ConvertTo-Json -InputObject $results -Depth 8 -Compress
""")
    assert result == [{"status": s["status"], "calls": s["calls"], "ok": s["ok"], "unknown": False} for s in scenarios]


def test_argument_quoting_preserves_spaces_quotes_and_trailing_slashes():
    values = [r"C:\Program Files\usbipd-win\usbipd.exe", "literal\"quote", "trailing\\", "", "0471:a531"]
    result = run_powershell(f"""
$values = {ps_data(values)}
$quoted = @($values | ForEach-Object {{ ConvertTo-NativeArgument $_ }})
ConvertTo-Json -InputObject $quoted -Compress
""")
    assert result == [
        '"C:\\Program Files\\usbipd-win\\usbipd.exe"',
        '"literal\\"quote"', '"trailing\\\\"', '""', '"0471:a531"',
    ]


def test_only_exact_official_valid_signers_can_be_elevated():
    cases = [
        ("Valid", "Open Source Developer, Frans van Dorsselaer", True),
        ("Valid", "Frans van Dorsselaer", True),
        ("Valid", "Other publisher, Frans van Dorsselaer", False),
        ("Valid", "Other publisher", False),
        ("HashMismatch", "Open Source Developer, Frans van Dorsselaer", False),
        ("NotSigned", None, False),
    ]
    result = run_powershell(f"""
$cases = {ps_data([dict(status=status, name=name) for status, name, _ in cases])}
$results = @($cases | ForEach-Object {{
    $certificate = $null
    if ($null -ne $_.name) {{
        $certificate = [pscustomobject]@{{ display_name = $_.name }}
        $certificate | Add-Member -MemberType ScriptMethod -Name GetNameInfo -Value {{ param($kind, $issuer) $this.display_name }}
    }}
    Test-OfficialUsbipdSignature ([pscustomobject]@{{ Status = $_.status; SignerCertificate = $certificate }})
}})
ConvertTo-Json -InputObject $results -Compress
""")
    assert result == [expected for _, _, expected in cases]


def test_readback_timeout_after_add_is_unknown_and_never_replayed():
    result = run_powershell(f"""
$decision = $ast.FindAll({{ param($n)
    $n -is [Management.Automation.Language.IfStatementAst] -and
    $n.Extent.Text.StartsWith('if ($assessment.blocking.Count -gt 0)')
}}, $true)[0].Extent.Text
$mainTry = @($ast.EndBlock.Statements | Where-Object {{ $_ -is [Management.Automation.Language.TryStatementAst] }})[0]
$catchBody = $mainTry.CatchClauses[0].Body.Extent.Text
function Invoke-Usbipd([string[]]$Arguments, [switch]$Mutating) {{
    $script:calls++; $record.write_started = $true; $record.result_unknown = $true
    [pscustomobject]@{{ exit_code = 0; stdout = ''; stderr = '' }}
}}
function Read-Policies {{ throw [TimeoutException]::new('readback deadline') }}
$script:calls = 0; $Action = 'Install'; $administrator = $true; $ElevationBroker = $false
$script:ipcDirectory = ''; $record = [ordered]@{{ ok = $false; status = 'error'; installed = $false; write_started = $false; result_unknown = $false }}
$assessment = Get-PolicyAssessment @(ConvertFrom-PolicyList {ps_data(HEADER)})
try {{ Invoke-Expression $decision }} catch {{ Invoke-Expression ('& ' + $catchBody) }}
[ordered]@{{ status = $record.status; installed = $record.installed; unknown = $record.result_unknown; calls = $script:calls }} | ConvertTo-Json -Compress
""")
    assert result == {"status": "unknown", "installed": None, "unknown": True, "calls": 1}
