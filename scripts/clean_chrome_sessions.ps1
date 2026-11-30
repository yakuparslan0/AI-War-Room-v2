# Chrome'un "onceki oturumu geri yukle" davranisini onler (yalniz Chrome KAPALIYKEN, ayni guvenlik kontrolleriyle):
#   1) Default\Sessions\Session_<sayi> ve Tabs_<sayi> dosyalarini siler  -> eski sekmeler geri yuklenip yeni sekmelerle CIFTLENMEZ.
#   2) Default\Preferences icindeki "exit_type":"Crashed" -> "exit_type":"Normal" yapar
#      -> beklenmedik kapanmadan sonra Chrome "Sayfalari geri yukle" balonunu/geri yuklemeyi gostermez.
#   3) BILGI (salt okunur): korumali 'acilista geri yukle' ayarinin etkin degerini raporlar. restore_on_startup ve
#      startup_urls Chrome'da KORUMALI ayarlardir (Secure Preferences + HMAC); Preferences'a yazmak etkisizdir veya
#      Chrome tarafindan sifirlanir. Bu yuzden script bunlari DEGISTIRMEZ; yalniz durumu bildirir.
# Giris bilgileri (cerezler vb.) bu dosyalarda DEGIL; silinmez/degismez.
#
# Cikis kodu: 0 = tamam (temizlendi veya yapilacak bir sey yok)
#             2 = profil baska bir Chrome sureci tarafindan kullaniliyor (HICBIR sey degistirilmedi)
#             3 = guvenlik reddi (beklenmeyen klasor adi veya Sessions baglanti/junction)
param(
    [string]$ProfileDir = (Join-Path $env:USERPROFILE 'AI_WarRoom_Chrome'),
    [string]$ProcessName = 'chrome'
)

# --- guvenlik: yalniz bu uygulamanin kendi profil klasoru ---
if ((Split-Path $ProfileDir -Leaf) -ne 'AI_WarRoom_Chrome') {
    Write-Host "UYARI: Beklenmeyen profil klasoru adi; hicbir sey degistirilmedi: $ProfileDir"
    exit 3
}
if (-not (Test-Path -LiteralPath $ProfileDir -PathType Container)) {
    Write-Host "Chrome profili henuz yok; yapilacak bir sey yok."
    exit 0
}

# --- guvenlik: calisan bir Chrome bu profili kullaniyorsa dosyalara dokunma (profili bozabilir) ---
$running = Get-CimInstance Win32_Process -Filter "Name='$ProcessName.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf($ProfileDir, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 }
if ($running) {
    Write-Host "UYARI: Bu profil acik bir Chrome tarafindan kullaniliyor; hicbir sey degistirilmedi. Once o Chrome'u kapatin."
    exit 2
}

# --- 1) eski oturum dosyalari ---
$sessions = Join-Path $ProfileDir 'Default\Sessions'
if (Test-Path -LiteralPath $sessions -PathType Container) {
    $item = Get-Item -LiteralPath $sessions -Force
    if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
        # baglanti baska bir yere isaret edebilir: dokunma
        Write-Host "UYARI: Sessions bir baglanti (junction/symlink); guvenlik nedeniyle dokunulmadi."
        exit 3
    }
    # yalniz Chrome'un oturum dosyalari: Session_<sayi>, Tabs_<sayi>
    $files = @(Get-ChildItem -LiteralPath $sessions -File -Force | Where-Object { $_.Name -match '^(Session|Tabs)_\d+$' })
    $ok = 0; $fail = 0
    foreach ($f in $files) {
        try { Remove-Item -LiteralPath $f.FullName -Force -ErrorAction Stop; $ok++ } catch { $fail++ }
    }
    if ($fail -gt 0) { Write-Host "UYARI: $fail oturum dosyasi silinemedi (kilitli olabilir)." }
    Write-Host "Eski Chrome oturumu temizlendi: $ok dosya silindi."
} else {
    Write-Host "Eski oturum klasoru yok; temizlenecek bir sey yok."
}

$utf8 = New-Object System.Text.UTF8Encoding($false)   # BOM'suz: Chrome JSON'u BOM ile okuyamaz

# --- 2) Preferences: exit_type Crashed -> Normal ---
$prefs = Join-Path $ProfileDir 'Default\Preferences'
if (Test-Path -LiteralPath $prefs -PathType Leaf) {
    $pi = Get-Item -LiteralPath $prefs -Force
    if ($pi.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
        Write-Host "UYARI: Preferences bir baglanti; dokunulmadi."
    } else {
        try {
            $text = [System.IO.File]::ReadAllText($prefs, $utf8)
            $new = [System.Text.RegularExpressions.Regex]::Replace($text, '"exit_type"\s*:\s*"Crashed"', '"exit_type":"Normal"')
            if ($new -ne $text) {
                $tmp = "$prefs.warroom.tmp"
                [System.IO.File]::WriteAllText($tmp, $new, $utf8)
                Move-Item -LiteralPath $tmp -Destination $prefs -Force   # atomik degistirme: yari yazilmis dosya kalmaz
                Write-Host "Preferences: exit_type Crashed -> Normal duzeltildi (geri yukleme balonu onlendi)."
            } else {
                Write-Host "Preferences: exit_type zaten Normal; degisiklik gerekmedi."
            }
        } catch {
            Write-Host "UYARI: Preferences guncellenemedi: $($_.Exception.Message)"
        }
    }
}

# --- 3) BILGI (salt okunur): korumali "acilista geri yukle" ayari ---
# Deger iki yerde olabilir: Hesap senkronizasyonundan gelen account_values.session.restore_on_startup (bu profilde boyle)
# veya dogrudan session.restore_on_startup. Ikisi de Secure Preferences icinde ve HMAC'lidir: script DEGISTIRMEZ.
$secure = Join-Path $ProfileDir 'Default\Secure Preferences'
if (Test-Path -LiteralPath $secure -PathType Leaf) {
    try {
        $st = [System.IO.File]::ReadAllText($secure, $utf8)
        $rx = [System.Text.RegularExpressions.Regex]
        $acc = $rx::Match($st, '"account_values"\s*:\s*\{\s*"session"\s*:\s*\{\s*"restore_on_startup"\s*:\s*(\d+)')
        $any = $rx::Match($st, '"restore_on_startup"\s*:\s*(\d+)')
        if ($acc.Success) { $val = [int]$acc.Groups[1].Value; $src = 'Google hesabindan senkronize edilen ayar (account_values)' }
        elseif ($any.Success) { $val = [int]$any.Groups[1].Value; $src = 'profil ayari (session)' }
        else { $val = $null }
        if ($null -eq $val) {
            Write-Host "Bilgi: Chrome 'acilista geri yukle' ayari varsayilan (acik bir deger yok); yinelenen sekmelerin nedeni bu ayar degil."
        } elseif ($val -in 1, 6) {
            Write-Host "UYARI: Chrome bu profilde 'kaldigin yerden devam et' ayarina sahip [$src]; eski sekmeler bu yuzden geri yuklenir."
            Write-Host "       Ayar korumali (HMAC) oldugu icin script degistirmez. Bu script her acilista Sessions dosyalarini sildigi icin (Chrome KAPALIYKEN) geri yukleme fiilen engellenir."
            Write-Host "       Kalici cozum: chrome://settings/onStartup > 'Yeni Sekme sayfasini ac'. DIKKAT: hesap senkronizasyonu aciksa bu degisiklik ayni Google hesabindaki diger cihazlara da yansiyabilir."
        } elseif ($val -eq 5) {
            Write-Host "Bilgi: Chrome 'acilista geri yukle' ayari = Yeni Sekme sayfasi (uygun) [$src]."
        } elseif ($val -eq 4) {
            Write-Host "Bilgi: Chrome 'acilista belirli sayfalari ac' ayarinda [$src]; baslangic sayfalari yeni sekmelerle birlesebilir. chrome://settings/onStartup"
        } else {
            Write-Host "Bilgi: Chrome 'acilista geri yukle' ayari = $val [$src]."
        }
    } catch { }   # salt okunur bilgi adimi: hata sonucu etkilemez
}
exit 0
