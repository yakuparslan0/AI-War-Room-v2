# VS Code'daki Claude Code paneline promptu gonderir (harici terminal/PowerShell penceresi ACMAZ).
#
# Akis:
#   1) Basliginda klasor adi + "Visual Studio Code" gecen, sahibi Code.exe olan gorunur pencereyi bulur ve ONE GETIRIR.
#   2) On plandaki pencerenin gercekten o pencere oldugunu DOGRULAR. Dogrulanamazsa HICBIR tus gonderilmez (cikis 4).
#   3) -Uri verilmisse Claude Code eklentisinin resmi derin baglantisini (vscode://anthropic.claude-code/open?prompt=...)
#      Windows'un kayitli komutuyla (Code.exe --open-url -- "<uri>") acar: panel acilir ve prompt kutuya DOLDURULUR.
#   4) Gondermeden HEMEN ONCE odagi yeniden dogrular; yalnizca tek bir {ENTER} gonderir (-NoEnter ile gonderilmez).
# Metin ASLA tuslarla yazilmaz; panoya da bagimli degildir.
#
# Cikis kodu: 0 = tamam (gonderildi / -NoEnter ile hazir / -DryRun ile dogrulandi)
#             3 = gecersiz parametre
#             4 = hedef pencere bulunamadi veya on plana getirilemedi (HICBIR tus gonderilmedi)
#             5 = derin baglanti (vscode://) acilamadi (HICBIR tus gonderilmedi)
#             6 = baglanti acildi ama gondermeden once odak degisti: prompt hazir, Enter BASILMADI
param(
    [Parameter(Mandatory = $true)][string]$Folder,
    [string]$CodeExe = '',
    [string]$Uri = '',
    [string]$ProcessName = 'Code',
    [string]$TitleSuffix = 'Visual Studio Code',
    [double]$TimeoutSec = 40,
    [double]$SettleSec = 3.0,
    [switch]$NoEnter,
    [switch]$DryRun
)

$leaf = Split-Path -Path $Folder.TrimEnd('\', '/') -Leaf
if ([string]::IsNullOrWhiteSpace($leaf)) { Write-Host "HATA: gecersiz klasor yolu."; exit 3 }

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName Microsoft.VisualBasic
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class WarWin {
    delegate bool EnumProc(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc cb, IntPtr l);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder sb, int n);
    [DllImport("user32.dll")] static extern int GetWindowTextLength(IntPtr h);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    public static List<IntPtr> TopWindows() {
        var l = new List<IntPtr>();
        EnumWindows(delegate (IntPtr h, IntPtr p) { l.Add(h); return true; }, IntPtr.Zero);
        return l;
    }
    public static string Title(IntPtr h) {
        int n = GetWindowTextLength(h);
        if (n <= 0) return "";
        var sb = new StringBuilder(n + 1);
        GetWindowText(h, sb, sb.Capacity);
        return sb.ToString();
    }
    public static uint Pid(IntPtr h) { uint p; GetWindowThreadProcessId(h, out p); return p; }
}
'@

function Test-TitleMatch([string]$title) {
    return ($title.IndexOf($leaf, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) -and
           $title.EndsWith($TitleSuffix, [System.StringComparison]::OrdinalIgnoreCase)
}

function Find-Target {
    $pids = @{}
    Get-Process -Name $ProcessName -ErrorAction SilentlyContinue | ForEach-Object { $pids[[uint32]$_.Id] = $true }
    if ($pids.Count -eq 0) { return $null }
    $fg = [WarWin]::GetForegroundWindow()
    $hits = @()
    foreach ($h in [WarWin]::TopWindows()) {
        if (-not [WarWin]::IsWindowVisible($h)) { continue }
        $owner = [WarWin]::Pid($h)
        if (-not $pids.ContainsKey($owner)) { continue }
        if (Test-TitleMatch ([WarWin]::Title($h))) { $hits += [pscustomobject]@{ H = $h; Owner = $owner } }
    }
    if ($hits.Count -eq 0) { return $null }
    $already = $hits | Where-Object { $_.H -eq $fg } | Select-Object -First 1
    if ($already) { return $already }
    return $hits[0]
}

function Test-Foreground($target) {
    $fg = [WarWin]::GetForegroundWindow()
    return ($fg -eq $target.H) -and [WarWin]::IsWindow($target.H) -and (Test-TitleMatch ([WarWin]::Title($target.H)))
}

function Invoke-Activate($target) {
    if ([WarWin]::IsIconic($target.H)) { [void][WarWin]::ShowWindow($target.H, 9) }   # SW_RESTORE
    [void][WarWin]::SetForegroundWindow($target.H)
    if ([WarWin]::GetForegroundWindow() -ne $target.H) {
        try { [Microsoft.VisualBasic.Interaction]::AppActivate([int]$target.Owner) } catch { }
    }
}

# --- 1+2) hedef pencereyi bul, one getir, DOGRULA ---
$deadline = (Get-Date).AddSeconds($TimeoutSec)
$target = $null
while ((Get-Date) -lt $deadline) {
    $t = Find-Target
    if ($t) {
        Invoke-Activate $t
        Start-Sleep -Milliseconds 300
        if (Test-Foreground $t) { $target = $t; break }
    }
    Start-Sleep -Milliseconds 400
}
if (-not $target) {
    Write-Host "HATA: '$leaf' klasorunu gosteren $ProcessName penceresi bulunamadi veya on plana getirilemedi; HICBIR tus gonderilmedi."
    exit 4
}
if ($DryRun) { Write-Host "DRYRUN: hedef pencere on planda ve dogrulandi; tus gonderilmedi."; exit 0 }

# --- 3) Claude Code derin baglantisi: panel acilir, prompt kutuya doldurulur ---
if ($Uri) {
    if (-not $CodeExe -or -not (Test-Path -LiteralPath $CodeExe)) { Write-Host "HATA: Code.exe yolu gecersiz; baglanti acilamadi."; exit 5 }
    try {
        # Windows'un vscode:// icin kayitli komutuyla ayni: Code.exe --open-url -- "<uri>"
        Start-Process -FilePath $CodeExe -ArgumentList @('--open-url', '--', ('"{0}"' -f $Uri)) -WindowStyle Hidden
    } catch {
        Write-Host "HATA: vscode:// baglantisi acilamadi: $($_.Exception.Message)"
        exit 5
    }
}

# --- 4) panelin yuklenmesini bekle, odagi YENIDEN dogrula, yalniz {ENTER} gonder ---
Start-Sleep -Milliseconds ([int]($SettleSec * 1000))
if (-not (Test-Foreground $target)) {
    Write-Host "UYARI: gondermeden once odak/pencere degisti; Enter BASILMADI (prompt Claude Code'da hazir olabilir)."
    exit 6
}
if ($NoEnter) { Write-Host "HAZIR: prompt panele dolduruldu; Enter basilmadi."; exit 0 }
[System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
Write-Host "GONDERILDI: hedef pencere dogrulandi ve Enter gonderildi."
exit 0
