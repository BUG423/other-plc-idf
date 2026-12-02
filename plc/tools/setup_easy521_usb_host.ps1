<#
.SYNOPSIS
Inspect or install the one Easy521 usbipd AutoBind permission on Windows.
.DESCRIPTION
Windows PowerShell 5.1 helper for usbipd-win 5.3 policy output. Inspect (default)
only runs `policy list`; Install may request one UAC consent and add only
Allow/AutoBind/0471:a531 with no bus condition. This is host permission setup,
not USB attachment, driver takeover, PLC access, CPU control or deployment.

Source: https://github.com/dorssel/usbipd-win/wiki/New-design:-policies and
v5.3.0 Usbipd/CommandHandlersCli.cs (PolicyList). A matching Deny wins for
unbound devices. Bus-only denies are conservatively reported as conflicts
because this all-ports permission cannot promise availability on those ports.
No rule is removed, forced binding is not used, and existing applications,
UAC settings and firewall settings are never changed.

Input: Action Inspect|Install, absolute local usbipd.exe path, total budget in
seconds (1..120). Output: one UTF-8/no-BOM JSON object; ok means inspection or
confirmed permission installation succeeded, not that hardware is available.
Unknown install outcomes are never retried. A late elevated child/broker may
continue: retain its result directory and report known PIDs for reconciliation.
Internal switches only transport the same fixed action through local IPC.
#>
[CmdletBinding()]
param(
    [ValidateSet('Inspect', 'Install')][string]$Action = 'Inspect',
    [string]$UsbipdPath = 'C:\Program Files\usbipd-win\usbipd.exe',
    [ValidateRange(1, 120)][int]$TimeoutSeconds = 45,
    [switch]$ElevationBroker,
    [switch]$ElevatedChild,
    [string]$ResultDirectory = '',
    [string]$DeadlineUtc = ''
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $utf8
$script:hardwareId = '0471:a531'
$script:watch = [Diagnostics.Stopwatch]::StartNew()
$script:budgetMilliseconds = $TimeoutSeconds * 1000
$script:activeProcess = $null
$script:keepResults = $false
$script:ipcDirectory = ''
$child = $null
$record = [ordered]@{
    schema = 'plc-idf.easy521-usb-host-setup.v1'; action = $Action
    ok = $false; status = 'error'; installed = $null; privilege = 'unknown'
    hardware_id = $script:hardwareId; usbipd_path = $UsbipdPath
    elevation_requested = $false; write_started = $false; result_unknown = $false
    policy_before = @(); policy_after = @(); blocking_policy_guids = @()
    policy_before_raw = $null; policy_after_raw = $null
    child_pid = $null; broker_pid = $null; usbipd_pid = $null
    result_path = $null; error = $null
}

function Get-RemainingMilliseconds {
    # Shared absolute deadline prevents broker/child from resetting the budget.
    return [Math]::Max(0, [int]($script:budgetMilliseconds - $script:watch.ElapsedMilliseconds))
}

function ConvertTo-NativeArgument([string]$Value) {
    # CommandLineToArgvW quoting, including embedded quotes and trailing slashes.
    return '"' + [regex]::Replace([regex]::Replace($Value, '(\\*)"', '$1$1\"'), '(\\+)$', '$1$1') + '"'
}

function Write-AtomicJson([string]$Path, $Value) {
    # Same-directory rename makes a complete JSON document the IPC completion marker.
    $staging = $Path + '.' + $PID + '.tmp'
    [IO.File]::WriteAllText($staging, ($Value | ConvertTo-Json -Depth 12 -Compress), $utf8)
    [IO.File]::Move($staging, $Path)
}

function ConvertFrom-PolicyList([string]$Text) {
    # Fail closed on changed formats, truncated GUIDs, unknown operations/selectors.
    $lines = @($Text -split '\r?\n' | Where-Object { $_.Trim() -ne '' })
    if ($lines.Count -lt 2 -or $lines[0].Trim() -ne 'Policy rules:' -or
        $lines[1].Trim() -notmatch '^GUID\s+EFFECT\s+OPERATION\s+BUSID\s+VID:PID$') {
        throw 'Unsupported usbipd policy list format; no installation attempted.'
    }
    $rules = @()
    for ($i = 2; $i -lt $lines.Count; $i++) {
        $pattern = '^(?<guid>[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12})\s+(?<effect>Allow|Deny)\s+(?<operation>AutoBind)\s*(?:(?<busid>[0-9]+-[0-9]+)\s*)?(?:(?<hardware>[0-9a-fA-F]{4}:[0-9a-fA-F]{4}))?\s*$'
        if ($lines[$i] -notmatch $pattern) { throw 'Unsupported usbipd policy row; no installation attempted.' }
        if (!$Matches.busid -and !$Matches.hardware) { throw 'Policy rule has no recognized condition.' }
        $rules += [pscustomobject]@{
            guid = $Matches.guid.ToLowerInvariant(); effect = $Matches.effect
            operation = $Matches.operation; busid = [string]$Matches.busid
            hardware_id = ([string]$Matches.hardware).ToLowerInvariant()
        }
    }
    return $rules
}

function Get-PolicyAssessment($Rules) {
    # Only an identical all-ports rule counts as already installed. A narrower
    # bus rule is not this capability. Preserve and report every possible Deny.
    $exact = @($Rules | Where-Object {
        $_.effect -eq 'Allow' -and $_.operation -eq 'AutoBind' -and
        $_.hardware_id -eq $script:hardwareId -and $_.busid -eq ''
    })
    $blocking = @($Rules | Where-Object {
        $_.effect -eq 'Deny' -and $_.operation -eq 'AutoBind' -and
        ($_.hardware_id -eq $script:hardwareId -or $_.hardware_id -eq '')
    } | ForEach-Object { $_.guid })
    return [pscustomobject]@{ exact = ($exact.Count -gt 0); blocking = $blocking }
}

function Invoke-Usbipd([string[]]$Arguments, [switch]$Mutating) {
    # Fixed callers below are the only commands. No shell interprets arguments.
    # Reads and writes share the deadline. A started write is never replayed or
    # killed on timeout; its PID remains evidence of a potentially live operation.
    $remaining = Get-RemainingMilliseconds
    if ($remaining -le 0) { throw [TimeoutException]::new('Host setup deadline elapsed before command start.') }
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $UsbipdPath
    $info.Arguments = ($Arguments | ForEach-Object { ConvertTo-NativeArgument $_ }) -join ' '
    $info.UseShellExecute = $false; $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true; $info.RedirectStandardError = $true
    $process = New-Object Diagnostics.Process
    $process.StartInfo = $info
    if ($Mutating) { $record.write_started = $true; $record.result_unknown = $true }
    if (!$process.Start()) { throw 'Could not start usbipd.' }
    $script:activeProcess = $process
    $record.usbipd_pid = $process.Id
    $stdout = $process.StandardOutput.ReadToEndAsync()
    $stderr = $process.StandardError.ReadToEndAsync()
    if (!$process.WaitForExit((Get-RemainingMilliseconds))) {
        throw [TimeoutException]::new('usbipd exceeded the total deadline; no replay was attempted.')
    }
    # ReadToEndAsync is drained asynchronously while the process is running.
    if (!$stdout.Wait((Get-RemainingMilliseconds)) -or !$stderr.Wait((Get-RemainingMilliseconds))) {
        throw [TimeoutException]::new('usbipd output did not complete before the deadline.')
    }
    $result = [pscustomobject]@{ exit_code = $process.ExitCode; stdout = $stdout.Result; stderr = $stderr.Result }
    $process.Dispose(); $script:activeProcess = $null
    return $result
}

function Read-Policies {
    $result = Invoke-Usbipd @('policy', 'list')
    if ($result.exit_code -ne 0) { throw ('usbipd policy list failed: ' + $result.stderr.Trim()) }
    return [pscustomobject]@{ raw = $result.stdout; rules = @(ConvertFrom-PolicyList $result.stdout) }
}

function Test-OfficialUsbipdSignature($Signature) {
    # Exact certificate display names observed on the official publisher; do
    # not accept a different publisher merely containing the developer's name.
    if ($Signature.Status -ne 'Valid' -or !$Signature.SignerCertificate) { return $false }
    $name = $Signature.SignerCertificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false)
    return $name -ceq 'Open Source Developer, Frans van Dorsselaer' -or $name -ceq 'Frans van Dorsselaer'
}

function Test-TrustedUsbipd {
    # Basename validation alone could elevate an arbitrary renamed executable.
    # Validate the official publisher before every Install, including the child.
    $signature = Get-AuthenticodeSignature -LiteralPath $UsbipdPath
    if (!(Test-OfficialUsbipdSignature $signature)) {
        throw 'Install requires a valid Authenticode signature from usbipd-win publisher Frans van Dorsselaer.'
    }
}

try {
    $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    $administrator = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    $record.privilege = if ($administrator) { 'administrator' } else { 'standard-user' }
    if ($UsbipdPath -notmatch '^[A-Za-z]:\\' -or $UsbipdPath -match '[\x00-\x1f"]' -or
        [IO.Path]::GetFileName($UsbipdPath) -ine 'usbipd.exe') {
        throw 'UsbipdPath must be an absolute local Windows path to usbipd.exe.'
    }
    $UsbipdPath = [IO.Path]::GetFullPath($UsbipdPath)
    $record.usbipd_path = $UsbipdPath
    if (!(Test-Path -LiteralPath $UsbipdPath -PathType Leaf)) { throw 'The selected usbipd.exe does not exist.' }
    if ($ElevationBroker -and $ElevatedChild) { throw 'Conflicting internal roles.' }
    if ($ElevationBroker -or $ElevatedChild) {
        if ($Action -ne 'Install') { throw 'Internal roles are restricted to Install.' }
        # IPC may only write these fixed JSON names in a local task temp folder.
        if ($ResultDirectory -notmatch '^[A-Za-z]:\\' -or $ResultDirectory -match '[\x00-\x1f"]' -or
            [IO.Path]::GetFileName($ResultDirectory) -notmatch '^plcidf-easy521-host-[0-9a-f]{32}$' -or
            [IO.Path]::GetFullPath($PSCommandPath) -ine ([IO.Path]::Combine($ResultDirectory, 'helper.ps1'))) {
            throw 'Invalid local IPC directory or helper path.'
        }
        $script:ipcDirectory = $ResultDirectory
        $record.result_path = [IO.Path]::Combine($ResultDirectory, 'result.json')
        $deadline = [DateTime]::ParseExact($DeadlineUtc, 'o', [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::RoundtripKind)
        $script:budgetMilliseconds = [Math]::Min($TimeoutSeconds * 1000, [Math]::Max(0, [int](($deadline.ToUniversalTime() - [DateTime]::UtcNow).TotalMilliseconds)))
    } elseif ($ResultDirectory -or $DeadlineUtc) { throw 'IPC parameters require an internal role.' }

    if ($Action -eq 'Install') { Test-TrustedUsbipd }
    if ($ElevationBroker) {
        # RunAs can block while UAC is on screen. A separate unprivileged broker
        # lets the parent bound that wait without pretending consent was refused.
        $args = @('-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', $PSCommandPath,
            '-Action', 'Install', '-UsbipdPath', $UsbipdPath, '-TimeoutSeconds', [string]$TimeoutSeconds,
            '-ElevatedChild', '-ResultDirectory', $ResultDirectory, '-DeadlineUtc', $DeadlineUtc)
        $child = Start-Process -FilePath ([IO.Path]::Combine($PSHOME, 'powershell.exe')) -Verb RunAs -WindowStyle Hidden -PassThru -ArgumentList (($args | ForEach-Object { ConvertTo-NativeArgument $_ }) -join ' ')
        Write-AtomicJson ([IO.Path]::Combine($ResultDirectory, 'broker.json')) @{ ok = $true; child_pid = $child.Id; broker_pid = $PID }
        return
    }
    if ($ElevatedChild -and !$administrator) { throw 'Elevated child did not receive administrator privileges.' }
    if ($ElevatedChild) { $record.child_pid = $PID }
    $before = Read-Policies
    $record.policy_before = $before.rules; $record.policy_before_raw = $before.raw
    $assessment = Get-PolicyAssessment $before.rules
    $record.installed = $assessment.exact
    $record.blocking_policy_guids = @($assessment.blocking)
    if ($assessment.blocking.Count -gt 0) {
        $record.status = 'deny-conflict'
        $record.error = 'An existing Deny can block Easy521 AutoBind; it was preserved and no Allow was added.'
    } elseif ($Action -eq 'Inspect') {
        $record.ok = $true; $record.status = if ($assessment.exact) { 'already-installed' } else { 'not-installed' }
    } elseif ($assessment.exact) {
        $record.ok = $true; $record.status = 'already-installed'
    } elseif ($administrator) {
        $added = Invoke-Usbipd @('policy', 'add', '--effect', 'Allow', '--operation', 'AutoBind', '--hardware-id', $script:hardwareId) -Mutating
        $record.add_exit_code = $added.exit_code; $record.add_stdout = $added.stdout; $record.add_stderr = $added.stderr
        # Even a nonzero add may have changed state. Only list readback decides
        # installed; failure to obtain that readback preserves unknown.
        $after = Read-Policies
        $record.policy_after = $after.rules; $record.policy_after_raw = $after.raw
        $verified = Get-PolicyAssessment $after.rules
        $record.installed = $verified.exact; $record.result_unknown = $false
        $record.blocking_policy_guids = @($verified.blocking)
        if ($verified.blocking.Count -gt 0) {
            $record.status = 'deny-conflict'; $record.error = 'A Deny conflicts with the rule after installation; no policy was removed.'
        } elseif ($verified.exact) {
            $record.ok = $true; $record.status = 'installed'
        } else {
            $record.status = 'install-failed'; $record.error = 'The exact Allow/AutoBind/0471:a531 rule was absent at readback; no retry.'
        }
    } else {
        if ((Get-RemainingMilliseconds) -le 0) { throw [TimeoutException]::new('Deadline elapsed before elevation.') }
        $script:ipcDirectory = [IO.Path]::Combine([IO.Path]::GetTempPath(), 'plcidf-easy521-host-' + [Guid]::NewGuid().ToString('N'))
        if ($script:ipcDirectory -notmatch '^[A-Za-z]:\\') { throw 'Elevation requires a Windows local temporary directory.' }
        [void][IO.Directory]::CreateDirectory($script:ipcDirectory)
        $localHelper = [IO.Path]::Combine($script:ipcDirectory, 'helper.ps1')
        [IO.File]::Copy($PSCommandPath, $localHelper)
        $record.result_path = [IO.Path]::Combine($script:ipcDirectory, 'result.json')
        $deadline = [DateTime]::UtcNow.AddMilliseconds((Get-RemainingMilliseconds)).ToString('o')
        $args = @('-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', $localHelper,
            '-Action', 'Install', '-UsbipdPath', $UsbipdPath, '-TimeoutSeconds', [string]$TimeoutSeconds,
            '-ElevationBroker', '-ResultDirectory', $script:ipcDirectory, '-DeadlineUtc', $deadline)
        $info = New-Object Diagnostics.ProcessStartInfo
        $info.FileName = [IO.Path]::Combine($PSHOME, 'powershell.exe')
        $info.Arguments = ($args | ForEach-Object { ConvertTo-NativeArgument $_ }) -join ' '
        $info.UseShellExecute = $false; $info.CreateNoWindow = $true
        $info.RedirectStandardOutput = $true; $info.RedirectStandardError = $true
        $broker = New-Object Diagnostics.Process; $broker.StartInfo = $info
        $script:keepResults = $true; $record.elevation_requested = $true
        # From broker start until a complete child result, execution is unknown.
        # The child rechecks the absolute deadline before starting policy add.
        $record.result_unknown = $true; $record.installed = $null
        if (!$broker.Start()) { throw 'Could not start the elevation broker.' }
        $record.broker_pid = $broker.Id
        $brokerOut = $broker.StandardOutput.ReadToEndAsync(); $brokerError = $broker.StandardError.ReadToEndAsync()
        while ((Get-RemainingMilliseconds) -gt 0) {
            $brokerPath = [IO.Path]::Combine($script:ipcDirectory, 'broker.json')
            if (Test-Path -LiteralPath $brokerPath -PathType Leaf) {
                $launch = [IO.File]::ReadAllText($brokerPath, $utf8) | ConvertFrom-Json
                if (!$launch.ok) {
                    if ($launch.result_unknown) {
                        $record.child_pid = $launch.child_pid
                    } else {
                        $record.result_unknown = $false; $record.installed = $false; $script:keepResults = $false
                    }
                    throw ('UAC/elevation failed: ' + $launch.error)
                }
                $record.child_pid = $launch.child_pid
            }
            if (Test-Path -LiteralPath $record.result_path -PathType Leaf) {
                $childRecord = [IO.File]::ReadAllText($record.result_path, $utf8) | ConvertFrom-Json
                if ($childRecord.schema -ne $record.schema -or $childRecord.hardware_id -ne $script:hardwareId -or $childRecord.action -ne 'Install') {
                    throw 'Unexpected elevated child result; installation outcome is unknown.'
                }
                # Keep the privileged readback and add launch provenance.
                $childRecord | Add-Member -NotePropertyName parent_privilege -NotePropertyValue $record.privilege
                $childRecord.elevation_requested = $true
                if ($record.child_pid) { $childRecord.child_pid = $record.child_pid }
                $childRecord.broker_pid = $record.broker_pid
                $record = $childRecord
                $script:keepResults = [bool]$record.result_unknown
                break
            }
            if ($broker.HasExited -and !(Test-Path -LiteralPath $brokerPath)) { throw 'Elevation broker exited without a launch result; outcome is unknown.' }
            Start-Sleep -Milliseconds ([Math]::Min(100, (Get-RemainingMilliseconds)))
        }
        if ($record.result_unknown) {
            $record.status = 'unknown'; $record.error = 'Total deadline elapsed; elevation or installation may still continue. Do not repeat Install; inspect policies and the retained result path.'
        }
        $broker.Dispose()
    }
} catch {
    $record.error = $_.Exception.Message
    if ($record.result_unknown -or $record.write_started) {
        $record.status = 'unknown'; $record.installed = $null; $record.result_unknown = $true
        $script:keepResults = ($script:ipcDirectory -ne '')
    } elseif ($_.Exception -is [TimeoutException]) { $record.status = 'timeout' }
    else { $record.status = 'error' }
    if ($ElevationBroker -and $script:ipcDirectory) {
        # Cancellation has no child. A reporting failure *after* successful
        # launch must retain that child and unknown, never imply no change.
        $launchedPid = if ($child) { $child.Id } else { $null }
        Write-AtomicJson ([IO.Path]::Combine($script:ipcDirectory, 'broker.json')) @{ ok = $false; child_pid = $launchedPid; broker_pid = $PID; result_unknown = [bool]$child; error = $record.error }
    }
} finally {
    if ($script:activeProcess -and $script:activeProcess.HasExited) { $script:activeProcess.Dispose() }
    if ($ElevatedChild -and $script:ipcDirectory) {
        Write-AtomicJson ([IO.Path]::Combine($script:ipcDirectory, 'result.json')) $record
    } elseif (!$ElevationBroker) {
        if ($script:ipcDirectory -and !$script:keepResults) {
            try {
                Remove-Item -LiteralPath $script:ipcDirectory -Recurse -Force
                $record.result_path = $null
            } catch { $record | Add-Member -NotePropertyName cleanup_error -NotePropertyValue $_.Exception.Message }
        }
        [Console]::WriteLine(($record | ConvertTo-Json -Depth 12 -Compress))
    }
}
