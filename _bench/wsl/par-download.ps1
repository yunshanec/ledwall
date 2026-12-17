# Parallel ranged download, resumable. ASCII only (PS 5.1 reads non-BOM UTF-8 as ANSI).
$ErrorActionPreference = "Continue"
$env:https_proxy = "http://127.0.0.1:33210"
$env:http_proxy  = "http://127.0.0.1:33210"

$DL = "E:\Project\ledwall\_bench\wsl\dl"
$N  = 6
$CHUNK = 16MB

function Get-RemoteSize([string]$url) {
    $h = & curl.exe -sS -I -L --max-time 40 $url 2>&1
    $line = $h | Select-String -Pattern '^content-length' | Select-Object -Last 1
    if (-not $line) { return 0 }
    return [int64](($line -split ':')[1].Trim())
}

function Part-Path($dir, $i) { Join-Path $dir ("{0:D4}" -f $i) }

function Fetch-Parallel([string]$url, [string]$out, [string]$tag) {
    $total = Get-RemoteSize $url
    if ($total -le 0) { Write-Host "[$tag] cannot get length"; return $false }
    $dir = Join-Path $DL ("$tag" + ".parts")
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $parts = [math]::Ceiling($total / $CHUNK)
    Write-Host ("[{0}] total={1:N1} MB parts={2}" -f $tag, ($total/1MB), $parts)

    for ($round = 1; $round -le 12; $round++) {
        $missing = @()
        foreach ($i in 1..$parts) {
            $start = ($i - 1) * $CHUNK
            $end   = [math]::Min($start + $CHUNK - 1, $total - 1)
            $want  = $end - $start + 1
            $pf = Part-Path $dir $i
            $have = if (Test-Path $pf) { (Get-Item $pf).Length } else { 0 }
            if ($have -ne $want) { $missing += $i }
        }
        if ($missing.Count -eq 0) { break }
        Write-Host ("[{0}] round {1}: {2} parts missing" -f $tag, $round, $missing.Count)

        for ($b = 0; $b -lt $missing.Count; $b += $N) {
            $batch = $missing[$b..([math]::Min($b + $N - 1, $missing.Count - 1))]
            $procs = @()
            foreach ($i in $batch) {
                $start = ($i - 1) * $CHUNK
                $end   = [math]::Min($start + $CHUNK - 1, $total - 1)
                $pf    = Part-Path $dir $i
                if (Test-Path $pf) { Remove-Item $pf -Force }
                $procs += Start-Process -PassThru -NoNewWindow curl.exe -ArgumentList @(
                    "-sS", "-L", "--fail", "--retry", "3", "--retry-delay", "1",
                    "--speed-time", "40", "--speed-limit", "3000",
                    "--max-time", "300", "-r", "$start-$end", "-o", $pf, $url)
            }
            $procs | Wait-Process -Timeout 260 -ErrorAction SilentlyContinue
            Start-Sleep -Milliseconds 200
        }
    }

    $missing = @()
    foreach ($i in 1..$parts) {
        $start = ($i - 1) * $CHUNK
        $end   = [math]::Min($start + $CHUNK - 1, $total - 1)
        $want  = $end - $start + 1
        $pf = Part-Path $dir $i
        $have = if (Test-Path $pf) { (Get-Item $pf).Length } else { 0 }
        if ($have -ne $want) { $missing += $i }
    }
    if ($missing.Count -gt 0) { Write-Host ("[{0}] FAILED parts: {1}" -f $tag, ($missing -join ',')); return $false }

    Write-Host ("[{0}] joining..." -f $tag)
    if (Test-Path $out) { Remove-Item $out -Force }
    $fs = [IO.File]::Create($out)
    foreach ($i in 1..$parts) {
        $bytes = [IO.File]::ReadAllBytes((Part-Path $dir $i))
        $fs.Write($bytes, 0, $bytes.Length)
    }
    $fs.Close()
    Remove-Item $dir -Recurse -Force
    Write-Host ("[{0}] done {1:N1} MB" -f $tag, ((Get-Item $out).Length/1MB))
    return $true
}

$ok1 = Fetch-Parallel "https://github.com/YosysHQ/oss-cad-suite-build/releases/download/2024-02-14/oss-cad-suite-linux-x64-20240214.tgz" "$DL\oss-cad-suite-linux-x64-20240214.tgz" "oss"
$ok2 = Fetch-Parallel "https://github.com/xpack-dev-tools/riscv-none-elf-gcc-xpack/releases/download/v13.2.0-2/xpack-riscv-none-elf-gcc-13.2.0-2-linux-x64.tar.gz" "$DL\xpack-riscv-none-elf-gcc-13.2.0-2-linux-x64.tar.gz" "xpack"
"RESULT oss=$ok1 xpack=$ok2"

