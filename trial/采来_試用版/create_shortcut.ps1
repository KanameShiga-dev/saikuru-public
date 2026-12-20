$ErrorActionPreference='Stop'
$folder=$PSScriptRoot
$python=(Get-Command pythonw.exe -CommandType Application | Select-Object -First 1).Source
$link=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $folder '采来 試用版を開く.lnk'))
$link.TargetPath=$python
$link.Arguments='-B -X utf8 "'+(Join-Path $folder 'controller.py')+'"'
$link.WorkingDirectory=$folder
$link.Description='采来 試用版の起動と終了'
$link.IconLocation="$env:SystemRoot\System32\shell32.dll,137"
$link.Save()
