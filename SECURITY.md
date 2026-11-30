# Güvenlik Politikası / Security Policy

AI War Room **yalnızca yerel kullanım** için tasarlanmıştır; uzak sunucuya açılmamalıdır.
*AI War Room is designed for local use only; do not expose it to a network.*

## Güvenlik sınırları / Security boundaries

- **Yerel arayüz izolasyonu:** Sunucu yalnızca `127.0.0.1` üzerinde dinler. İstekler `Host` ve `Origin` doğrulamasından geçer; yanıtlara sıkı bir `Content-Security-Policy` eklenir (satır içi betik/stil yok, harici kaynak yok).
- **WebSocket oturum token'ı:** Her sunucu açılışında bellekte rastgele bir token üretilir (`secrets.token_urlsafe`). Tarayıcı bağlantıdan sonra ilk mesajda token'ı göndermek zorundadır (3 sn içinde); aksi halde bağlantı kapatılır. Token diske yazılmaz, URL'de taşınmaz.
- **İzole Chrome profili:** `baslat.bat`, günlük Chrome profilinizi kullanmaz; ayrı bir `AI_WarRoom_Chrome` profili açar. CDP portu (9222) yalnızca `127.0.0.1`'e bağlanır. Bu profilde oturum açtığınız hesaplar yalnızca bu profilde kalır; **profili asla paylaşmayın/commit etmeyin.**
- **Yerel klasör seçici / görev aktarımı:** Yalnızca doğrulanmış WebSocket komutlarından çağrılır. Kabuk kullanılmaz, yol komut satırına gömülmez; disk kökü ve sistem klasörleri reddedilir; yazılan tek dosya `<proje>/.warroom_task.md`'dir (sembolik bağlar reddedilir). Uygulama promptu **otomatik çalıştırılmaz**.
- **API anahtarı yok:** Proje hiçbir API anahtarı veya parola saklamaz; yalnızca sizin tarayıcı oturumlarınızı kullanır.

## Sorumluluk notu

Gemini, Claude ve ChatGPT web arayüzlerini otomatikleştirmek ilgili hizmetlerin kullanım koşullarına tabi olabilir; kullanım sorumluluğu size aittir.

## Açık bildirimi / Reporting a vulnerability

Lütfen açığı herkese açık issue olarak **paylaşmayın**. GitHub'daki *Security → Report a vulnerability* (private advisory) özelliğini kullanın. Please use GitHub's private vulnerability reporting rather than a public issue.
