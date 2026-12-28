BeforeAll {
    $repoRoot = Resolve-Path (Join-Path $PSScriptRoot '..')
    $scoopVersionFile = Join-Path $env:SCOOP_HOME 'lib/versions.ps1'
    . $scoopVersionFile
    . (Join-Path $PSScriptRoot 'excavator-version-guard.ps1')
}

Describe 'Excavator version guard with the actual Scoop comparator' {
    It 'permits <old> -> <new>' -TestCases @(
        @{ old = '1.9'; new = '1.10' }
        @{ old = '5.22.130.1019'; new = '5.22.166.1003' }
        @{ old = '1.30.0'; new = '2.0.0-dev' }
        @{ old = '0.4.0-rc.1'; new = '0.4.0' }
        @{ old = '0.6.0-beta'; new = '0.6.0' }
        @{ old = '163.0b7'; new = '163.0b8' }
        @{ old = '3.0.5.10_3'; new = '3.0.5.10_4' }
        @{ old = '1.5.0.1427b'; new = '1.5.0.1428b' }
        @{ old = '261021'; new = '261103' }
        @{ old = '1.2.3'; new = '1.2.3' }
    ) {
        param($old, $new)
        { Assert-ExcavatorVersionNotDowngraded $old $new } | Should -Not -Throw
    }

    It 'rejects a downgrade <old> -> <new>' -TestCases @(
        @{ old = '5.22.166.1003'; new = '5.22.130.1019' }
        @{ old = '1.10'; new = '1.9' }
        @{ old = '0.4.0'; new = '0.4.0-rc.1' }
        @{ old = '163.0b8'; new = '163.0b7' }
        @{ old = '3.0.5.10_4'; new = '3.0.5.10_3' }
    ) {
        param($old, $new)
        { Assert-ExcavatorVersionNotDowngraded $old $new } | Should -Throw '*Downgrade blocked*'
    }

    It 'rejects ambiguous version changes' {
        { Assert-ExcavatorVersionNotDowngraded '1.01' '1.1' } | Should -Throw '*Ambiguous version change*'
        { Assert-ExcavatorVersionNotDowngraded 'nightly-20261228' 'nightly-20261227' } | Should -Throw '*Ambiguous version change*'
        { Assert-ExcavatorVersionNotDowngraded '1.2.3' 'latest' } | Should -Throw '*Ambiguous version change*'
    }

    It 'uses the top-level version, not nested metadata' {
        (Read-ExcavatorManifestVersion '{"meta":{"version":"9.9"},"version":"1.2.3"}') | Should -Be '1.2.3'
    }

    It 'accepts UTF-8 BOM in a committed manifest' {
        (Read-ExcavatorManifestVersion ([string][char]0xFEFF + '{"version":"1.2.3"}')) | Should -Be '1.2.3'
    }

    It 'rejects invalid UTF-8 before parsing the manifest' {
        { ConvertFrom-ExcavatorUtf8 ([byte[]]@(0xFF, 0xFE)) } | Should -Throw '*Invalid manifest UTF-8*'
    }

    It 'rejects missing, non-string and malformed manifest versions' -TestCases @(
        @{ json = '{}' }
        @{ json = '{"version":null}' }
        @{ json = '{"version":123}' }
        @{ json = '{"version":["1.2"]}' }
        @{ json = '{"version":""}' }
        @{ json = '{"version":"1/2"}' }
        @{ json = '{"version":"..."}' }
        @{ json = '{"version":}' }
        @{ json = '[{"version":"1.2"}]' }
    ) {
        param($json)
        { Read-ExcavatorManifestVersion $json } | Should -Throw
    }
}

Describe 'Excavator wrapper isolated end-to-end' {
    It 'restores only downgrades and invalid manifests, commits other updates and reports failures' {
        # A private local fixture, no actual downloads, GitHub pushes or user checkout edits.
        $work = Join-Path $TestDrive 'work'
        $remote = Join-Path $TestDrive 'remote.git'
        $fakeScoop = Join-Path $TestDrive 'scoop'
        $fakeAction = Join-Path $TestDrive 'action'
        $reportPath = Join-Path $TestDrive 'report.json'
        foreach ($folder in @("$work/bin", "$work/bucket", "$fakeScoop/bin", "$fakeScoop/lib", "$fakeAction/src")) {
            New-Item -ItemType Directory -Path $folder -Force | Out-Null
        }
        Copy-Item "$repoRoot/bin/run-excavator.ps1" "$work/bin/"
        Copy-Item "$repoRoot/bin/excavator-version-guard.ps1" "$work/bin/"
        Copy-Item $scoopVersionFile "$fakeScoop/lib/versions.ps1"
        'function Install-Scoop { }; Export-ModuleMember -Function Install-Scoop' | Set-Content "$fakeAction/src/Scoop.psm1"
        'function Initialize-NeededConfiguration { }; Export-ModuleMember -Function Initialize-NeededConfiguration' | Set-Content "$fakeAction/src/Helpers.psm1"

        $originalVersions = @{ blocked = '5.22.166.1003'; bad = '1.0'; hash = '1.2.3'; upgrade = '1.30.0' }
        $originalBytes = @{}
        $description = 'Fixture ' + [char]0x4E2D + [char]0x6587
        foreach ($app in $originalVersions.Keys) {
            $file = "$work/bucket/$app.json"
            $json = @{ version = $originalVersions[$app]; hash = 'old'; description = $description; checkver = 'github' } | ConvertTo-Json
            [System.IO.File]::WriteAllText($file, $json, [System.Text.UTF8Encoding]::new($app -in @('blocked', 'hash')))
            $originalBytes[$app] = (Get-FileHash -Path $file -Algorithm SHA256).Hash
        }

        @'
param($App, $Dir, [switch]$Update, [switch]$SkipUpdated)
$versions = @{ blocked = '5.22.130.1019'; bad = '1/0'; hash = '1.2.3'; upgrade = '2.0.0-dev' }
foreach ($name in $versions.Keys) {
    $file = Join-Path $Dir "$name.json"
    $manifest = Get-Content $file -Raw | ConvertFrom-Json
    Write-Host "${name}: $($versions[$name]) (scoop version is $($manifest.version)) autoupdate available"
    $manifest.version = $versions[$name]
    $manifest.hash = 'new'
    $json = $manifest | ConvertTo-Json
    [System.IO.File]::WriteAllText($file, $json, [System.Text.UTF8Encoding]::new($name -in @('bad', 'upgrade')))
}
'@ | Set-Content "$fakeScoop/bin/checkver.ps1" -Encoding utf8

        & git init -q --bare $remote
        $LASTEXITCODE | Should -Be 0
        & git -C $work init -q -b master
        $LASTEXITCODE | Should -Be 0
        & git -C $work config user.name 'Version Guard Fixture'
        & git -C $work config user.email 'fixture@example.invalid'
        & git -C $work add .
        & git -C $work commit -q -m 'Fixture baseline'
        $LASTEXITCODE | Should -Be 0
        foreach ($app in $originalVersions.Keys) {
            $committed = Read-CommittedExcavatorManifest $work "bucket/$app.json"
            (ConvertFrom-Json ($committed.TrimStart([char]0xFEFF))).description | Should -Be $description
        }
        & git -C $work remote add origin $remote
        & git -C $work push -q -u origin master
        $LASTEXITCODE | Should -Be 0
        # Use actual child pwsh (also available on the WindowsPowerShell CI runner).
        $savedScoopHome = $env:SCOOP_HOME
        $savedTemp = $env:RUNNER_TEMP
        try {
            $env:SCOOP_HOME = $fakeScoop
            $env:RUNNER_TEMP = $TestDrive
            # Git writes successful push progress to stderr. Windows PowerShell
            # 5.1 turns redirected native stderr into RemoteException when
            # ErrorActionPreference is Stop. Redirect the child process to files
            # instead and assert its actual exit code independently of stderr.
            $stdoutPath = Join-Path $TestDrive 'wrapper.stdout.log'
            $stderrPath = Join-Path $TestDrive 'wrapper.stderr.log'
            $pwshPath = (Get-Command pwsh -CommandType Application -ErrorAction Stop | Select-Object -First 1).Path
            $arguments = '-NoProfile -NonInteractive -File "{0}" -ActionPath "{1}" -ReportPath "{2}"' -f `
                (Join-Path $work 'bin/run-excavator.ps1'), $fakeAction, $reportPath
            $process = Start-Process -FilePath $pwshPath -ArgumentList $arguments -Wait -PassThru `
                -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath
            $output = (Get-Content $stdoutPath -Raw) + "`n" + (Get-Content $stderrPath -Raw)
            $process.ExitCode | Should -Be 0 -Because $output
            $output | Should -Match 'Downgrade blocked'
        }
        finally {
            $env:SCOOP_HOME = $savedScoopHome
            $env:RUNNER_TEMP = $savedTemp
        }
        $report = Get-Content $reportPath -Raw | ConvertFrom-Json
        $report.checked | Should -Be 4
        $report.failed | Should -Be 2
        $report.updated | Should -Be 2
        ($report.results | Where-Object name -eq 'blocked').error | Should -Match 'Downgrade blocked'
        ($report.results | Where-Object name -eq 'bad').error | Should -Match 'Invalid or missing manifest version'
        foreach ($app in @('blocked', 'bad')) {
            (Get-FileHash "$work/bucket/$app.json" -Algorithm SHA256).Hash | Should -Be $originalBytes[$app]
        }
        (Get-Content "$work/bucket/hash.json" -Raw | ConvertFrom-Json).hash | Should -Be 'new'
        (Get-Content "$work/bucket/upgrade.json" -Raw | ConvertFrom-Json).version | Should -Be '2.0.0-dev'
        (Get-Content "$work/bucket/upgrade.json" -Raw | ConvertFrom-Json).description | Should -Be $description
        (& git -C $work status --porcelain) | Should -BeNullOrEmpty
        (& git -C $work rev-list --count HEAD) | Should -Be '3'
        (& git -C $work rev-parse HEAD) | Should -Be (& git --git-dir=$remote rev-parse refs/heads/master)
    }
}
