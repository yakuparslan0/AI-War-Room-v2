# 127.0.0.1:<Port> dinleyen ESKI bir uvicorn (python) surecini kapatir; baska hicbir sureci kapatmaz.
# Cikis kodu: 0 = port serbest, 2 = port baska bir uygulama tarafindan kullaniliyor (dokunulmadi).
param([int]$Port = 8080)

$conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if (-not $conns) { Write-Host "Port $Port serbest."; exit 0 }

$rc = 0
foreach ($id in ($conns.OwningProcess | Sort-Object -Unique)) {
    $p = Get-CimInstance Win32_Process -Filter "ProcessId=$id" -ErrorAction SilentlyContinue
    if ($p -and $p.Name -like 'python*' -and $p.CommandLine -match 'uvicorn') {
        Stop-Process -Id $id -Force -ErrorAction SilentlyContinue
        Write-Host "Eski uvicorn sureci kapatildi (PID $id)."
    } else {
        $ad = if ($p) { $p.Name } else { 'bilinmiyor' }
        Write-Host "UYARI: Port $Port baska bir uygulama tarafindan kullaniliyor: $ad (PID $id). Dokunulmadi."
        $rc = 2
    }
}

if ($rc -eq 0) {
    for ($i = 0; $i -lt 20; $i++) {
        if (-not (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)) { break }
        Start-Sleep -Milliseconds 250
    }
    if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
        Write-Host "UYARI: Port $Port hala dolu."; $rc = 2
    } else { Write-Host "Port $Port serbest birakildi." }
}
exit $rc
