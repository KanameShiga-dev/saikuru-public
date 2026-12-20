# This script receives only a generated environment id and a fixed operation.
$ErrorActionPreference = 'Stop'
if ($key -cnotmatch '^[0-9a-f]{32}$') { exit 80 }
$root = 'C:\AI_WorkSpace\Saikuru\Work\software-factory\vm-lab'
$base = Join-Path $root 'base.vhdx'
$name = "Saikuru-WBS-$key"
$folder = Join-Path $root $name
$disk = Join-Path $folder 'guest.vhdx'
$marker = "Saikuru managed WBS $key"

function Read-Guest {
    $machines = @(Get-VM | Where-Object Name -eq $name)
    if (!$machines.Count) { return }
    $machine = $machines[0]
    if ($machine.Notes -ne $marker -or $machine.Path -ne $folder) { throw 'Identity mismatch' }
    $drives = @(Get-VMHardDiskDrive -VMName $name)
    if ($drives.Count -ne 1 -or $drives[0].Path -ne $disk) { throw 'Disk mismatch' }
    return $machine
}

function Test-Disk {
    if ((Get-Item -LiteralPath $disk).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked disk' }
    if ((Get-VHD -Path $disk).ParentPath -ne $base) { throw 'Parent mismatch' }
}

try {
    $dir = $folder
    while ($dir) {
        if ((Test-Path -LiteralPath $dir) -and ((Get-Item -LiteralPath $dir).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Linked directory'
        }
        $dir = Split-Path -Parent $dir
    }
    $vm = Read-Guest
    if ($operation -eq 'create') {
        if ($vm -or (Test-Path -LiteralPath $folder)) { throw 'Collision' }
        if ((Get-VM -Name 'Saikuru-Ubuntu2404-Base').State -ne 'Off') { throw 'Base active' }
        if ((Get-FileHash -LiteralPath $base).Hash -ne '89ADA3FC3387AD245A1664483E0E503F736548B74735826ECE021C133DD03573') { throw 'Base changed' }
        New-Item -ItemType Directory -Path $folder | Out-Null
        New-VHD -Path $disk -ParentPath $base -Differencing | Out-Null
        $new = New-VM -Name $name -Generation 2 -MemoryStartupBytes 2GB -Path $root -VHDPath $disk
        try {
            Set-VM -VM $new -Notes $marker -ProcessorCount 2 -AutomaticStartAction Nothing -AutomaticStopAction ShutDown -AutomaticCheckpointsEnabled $false -CheckpointType Disabled
            Get-VMNetworkAdapter -VMName $name | Remove-VMNetworkAdapter
            Set-VMFirmware -VMName $name -EnableSecureBoot On -SecureBootTemplate MicrosoftUEFICertificateAuthority -FirstBootDevice (Get-VMHardDiskDrive -VMName $name)
            $vm = Read-Guest
        } catch {
            Remove-VM -VM $new -Force
            throw
        }
    }
    if ($operation -in 'start','run','agent') {
        if (!$vm -or $vm.State -ne 'Off') { throw 'Not stopped' }
        Test-Disk
        if ((Get-VMNetworkAdapter -VMName $name) -or (Get-VMDvdDrive -VMName $name)) { throw 'Unexpected device' }
        if ((Get-VMFirmware -VMName $name).SecureBoot -ne 'On') { throw 'Secure Boot required' }
        if ($operation -in 'run','agent') {
            $cancel = Join-Path $folder "cancel-$run"
            if ($operation -eq 'agent' -and (Test-Path -LiteralPath $cancel)) { exit 14 }
            $media = Join-Path $folder 'job.iso'
            if ((Get-Item -LiteralPath $media).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked media' }
            Add-VMDvdDrive -VMName $name -Path $media
            try {
                Set-VMFirmware -VMName $name -FirstBootDevice (Get-VMHardDiskDrive -VMName $name)
                Start-VM -Name $name
                for ($i=0; $i -lt 165; $i++) {
                    Start-Sleep -Seconds 2
                    if ((Get-VM -Name $name).State -eq 'Off') { break }
                    if ($operation -eq 'agent' -and (Test-Path -LiteralPath $cancel)) {
                        Stop-VM -Name $name -Confirm:$false
                        break
                    }
                }
                if ((Get-VM -Name $name).State -ne 'Off') {
                    Stop-VM -Name $name -Confirm:$false
                    throw 'Job did not finish'
                }
            } finally {
                Get-VMDvdDrive -VMName $name | Where-Object Path -eq $media | Remove-VMDvdDrive
            }
            if ($operation -eq 'agent' -and (Test-Path -LiteralPath $cancel) -and
                (Get-VM -Name $name).State -eq 'Off') { exit 14 }
        } else {
            Start-VM -VM $vm
        }
    }
    if ($operation -eq 'stop' -and $vm -and $vm.State -eq 'Running') {
        Stop-VM -VM $vm -Confirm:$false
    }
    if ($operation -eq 'destroy') {
        if ($vm -and $vm.State -ne 'Off') { throw 'Stop required' }
        if (Test-Path -LiteralPath $disk) { Test-Disk }
        if ($vm) { Remove-VM -VM $vm -Force }
        if (Read-Guest) { throw 'Still registered' }
        if (Test-Path -LiteralPath $disk) { Remove-Item -LiteralPath $disk }
        foreach ($directory in @((Join-Path $folder 'Virtual Machines'), $folder)) {
            if ((Test-Path -LiteralPath $directory -PathType Container) -and
                !((Get-Item -LiteralPath $directory).Attributes -band [IO.FileAttributes]::ReparsePoint) -and
                !(Get-ChildItem -LiteralPath $directory -Force)) {
                [IO.Directory]::Delete($directory, $false)
            }
        }
    }
    $vm = Read-Guest
    if (!$vm) {
        if (Test-Path -LiteralPath $disk) { exit 13 }
        exit 12
    }
    if ($vm.State -eq 'Off') {
        if ($operation -in 'status','stop') {
            Test-Disk
            if (Get-VMDvdDrive -VMName $name) { exit 81 }
        }
        exit 10
    }
    if ($vm.State -eq 'Running') { exit 11 }
    exit 81
} catch {
    exit 82
}
