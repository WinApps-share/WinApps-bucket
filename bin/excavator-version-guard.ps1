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
