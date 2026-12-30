# jari 명령을 Windows 와 WSL 에 등록하고, 창 프로그램 바로가기를 만든다. 이미 있으면 덮어쓴다.
$ErrorActionPreference = 'Stop'
$py = Join-Path $PSScriptRoot 'jari.py'
$bin = Join-Path $HOME '.local\bin'
New-Item -ItemType Directory -Force $bin | Out-Null
[IO.File]::WriteAllText((Join-Path $bin 'jari.cmd'), "@python `"$py`" %*`r`n")
"Windows: $bin\jari.cmd"

$pythonw = Join-Path (Split-Path (Get-Command python).Source) 'pythonw.exe'
$shell = New-Object -ComObject WScript.Shell
foreach ($place in 'Desktop', 'Programs') {
    $link = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath($place)) '자리.lnk'))
    $link.TargetPath = $pythonw
    $link.Arguments = "`"$(Join-Path $PSScriptRoot 'jari_gui.py')`""
    $link.WorkingDirectory = $HOME
    $link.IconLocation = Join-Path $PSScriptRoot 'jari.ico'
    $link.Description = '작업 폴더 지도'
    $link.Save()
    "바로가기: $($link.FullName)"
}

if (Get-Command wsl -ErrorAction SilentlyContinue) {
    # C: 드라이브는 WSL 에서 읽으면 느려서 Windows Python 으로 돌린다. WSL 안에 ~/workspace 가 있으면 그쪽을 정리한다.
    $toWsl = { '/mnt/' + $args[0].Substring(0, 1).ToLower() + $args[0].Substring(2).Replace('\', '/') }
    $exe = & $toWsl (Get-Command python).Source
    $wslPy = & $toWsl $py
    $sh = @"
#!/bin/sh
if [ -d "`$HOME/workspace" ]; then
    exec python3 '$wslPy' --root "`$HOME/workspace" "`$@"
fi
exec '$exe' '$py' "`$@"
"@.Replace("`r`n", "`n") + "`n"
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($sh))
    wsl -- sh -c "mkdir -p ~/.local/bin && echo $b64 | base64 -d > ~/.local/bin/jari && chmod +x ~/.local/bin/jari"
    if ($LASTEXITCODE -eq 0) { 'WSL: ~/.local/bin/jari' } else { 'WSL 등록 실패' }
}
