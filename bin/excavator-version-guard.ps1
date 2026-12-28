function ConvertFrom-ExcavatorUtf8 {
    param([Parameter(Mandatory)][AllowEmptyCollection()][byte[]]$Bytes)
    try { return [System.Text.UTF8Encoding]::new($false, $true).GetString($Bytes) }
    catch { throw 'Invalid manifest UTF-8; version comparison refused' }
}

function Read-CommittedExcavatorManifest {
    param(
        [Parameter(Mandatory)][string]$RepositoryRoot,
        [Parameter(Mandatory)][string]$ManifestPath
    )

    # Read the Git blob byte-for-byte; console/OEM encoding may corrupt UTF-8 BOM or text.
    $info = [System.Diagnostics.ProcessStartInfo]::new()
    $info.FileName = (Get-Command git -CommandType Application -ErrorAction Stop | Select-Object -First 1).Path
    $info.WorkingDirectory = $RepositoryRoot
    $info.Arguments = 'cat-file blob "HEAD:{0}"' -f $ManifestPath
    $info.UseShellExecute = $false
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $process = [System.Diagnostics.Process]::new()
    $process.StartInfo = $info
    $buffer = [System.IO.MemoryStream]::new()
    try {
        if (-not $process.Start()) { throw 'Could not start Git to read committed manifest' }
        $stderr = $process.StandardError.ReadToEndAsync()
        $process.StandardOutput.BaseStream.CopyTo($buffer)
        $process.WaitForExit()
        $null = $stderr.GetAwaiter().GetResult()
        if ($process.ExitCode -ne 0) { throw 'Could not read committed manifest' }
        return (ConvertFrom-ExcavatorUtf8 ($buffer.ToArray()))
    }
    finally {
        $buffer.Dispose()
        $process.Dispose()
    }
}

# Retain Scoop's ordering for numeric, prerelease and vendor-specific versions.
# Fail closed if malformed data or an ambiguous comparison cannot prove an upgrade.
function Read-ExcavatorManifestVersion {
    param([Parameter(Mandatory)][string]$Json)

    # Git may return a UTF-8 BOM that Get-Content would otherwise strip.
    $Json = $Json.TrimStart([char]0xFEFF)
    if ($Json -notmatch '^\s*\{') { throw 'Invalid manifest JSON; version comparison refused' }
    try {
        $manifest = ConvertFrom-Json -InputObject $Json -ErrorAction Stop
    }
    catch {
        throw 'Invalid manifest JSON; version comparison refused'
    }
    if ($manifest -is [array] -or $manifest.version -isnot [string] -or
        $manifest.version -notmatch '^[A-Za-z0-9_.+\-]+\z' -or $manifest.version -notmatch '[A-Za-z0-9]') {
        throw 'Invalid or missing manifest version; version comparison refused'
    }
    return $manifest.version
}

function Assert-ExcavatorVersionNotDowngraded {
    param(
        [Parameter(Mandatory)][string]$PreviousVersion,
        [Parameter(Mandatory)][string]$CandidateVersion
    )

    # Same version may legitimately need a changed URL or checksum.
    if ($CandidateVersion -ceq $PreviousVersion) { return }

    # Scoop considers distinct nightly labels equal by default; do not allow an
    # automatic change when their chronological order is unknown. Unversioned
    # labels also cannot establish an upgrade.
    if ($PreviousVersion -match '^nightly' -or $CandidateVersion -match '^nightly' -or
        $PreviousVersion -notmatch '\d' -or $CandidateVersion -notmatch '\d') {
        throw "Ambiguous version change: $PreviousVersion -> $CandidateVersion; manual review required"
    }

    $comparison = Compare-Version -ReferenceVersion $PreviousVersion -DifferenceVersion $CandidateVersion
    if ($comparison -eq -1) {
        throw "Downgrade blocked: $PreviousVersion -> $CandidateVersion"
    }
    if ($comparison -ne 1) {
        throw "Ambiguous version change: $PreviousVersion -> $CandidateVersion; manual review required"
    }
}
