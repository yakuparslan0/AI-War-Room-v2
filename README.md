# AI War Room v2

**Gemini, Claude ve ChatGPT'yi tek toplantı odasında konuşturun — API anahtarı ve API ücreti olmadan.**
*Run Gemini, Claude and ChatGPT in one meeting room — zero API keys, zero API cost.*

[![CI](https://github.com/yakuparslan0/AI-War-Room-v2/actions/workflows/ci.yml/badge.svg)](https://github.com/yakuparslan0/AI-War-Room-v2/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

<p align="center">
  <img src="docs/studio-roles.png" alt="Canlı 2.5D İzometrik Stüdyo ve ajan rolleri" width="100%">
</p>

| Ortak Proje Bağlamı & Hedefler | Tartışma Akışı (Toplantı Odası) |
|---|---|
| ![Bağlam ve hedefler](docs/context-goals.png) | ![Tartışma akışı](docs/discussion-decision.png) |

<p align="center">
  <img src="docs/decision-handoff.png" alt="Ortak Karar kartı ve VS Code Claude Code'a doğrudan gönderme" width="100%">
</p>

<sub>Ekran görüntüleri, geçici bir demo veritabanındaki örnek bir mühendislik oturumundan alınmıştır.</sub>

> 🇬🇧 English summary is at the [bottom](#english-summary).

---

## 🆕 v2.0.0 Yenilikleri

- **Görev & Bağlam Mimarı (Task Architect):** Doğal dille yazdığınız fikri, ekstra API anahtarı kullanmadan **Ortak Bağlam, Hedefler, Tartışma İstemi ve Ajan Rollerine** dönüştürür. İstek, bağlı sekmedeki seçili ajana otomatik **temiz sohbet (`new_chat`) izolasyonuyla** gönderilir; yanıt katı ayraçlarla ayrıştırılır, önizlemede düzenleyip **Odaya Uygula** ile kaydedersiniz.
- **Çok Turlu & DOM-Bağımsız ChatGPT Sürücüsü:** `data-testid` / `data-message-author-role` özniteliklerine bağımlı değildir.
  - Yanıt, **son kullanıcı mesajı çapasından** sonraki içerikten okunur (düşünme başlığı ayıklanır, altındaki asıl yanıt dahil edilir).
  - Üretim bitişi **Durdur butonu** takibiyle belirlenir; composer'da `form` ile sınırlı "Sesli iletişimi başlat/Gönder" algılaması bitiş sinyalidir.
  - Durdur yokken metin **3 sn** değişmezse yanıt tamamlanır.
  - **Zaman aşımı kurtarma:** süre dolsa bile ekrandaki anlamlı yanıt atılmaz; yalnızca 0 karakter varsa hata verilir.

| Görev & Bağlam Mimarı | War Room: çok turlu tartışma ve Ortak Karar |
|---|---|
| ![Görev & Bağlam Mimarı](docs/screenshots/v2-task-architect.png) | ![War Room akışı](docs/screenshots/v2-war-room-flow.png) |

<sub>v2 ekran görüntüleri sahte sürücülü, geçici bir demo veritabanından alınmıştır; kişisel veri içermez.</sub>

## Nedir?

AI War Room, tarayıcınızda zaten açık olan **Gemini, Claude ve ChatGPT** abonelik oturumlarını **Playwright + Chrome DevTools Protocol (CDP)** ile yönetir. Her yapay zekâya bir rol verir, aralarında tur tur tartışma yürütür ve sonunda ortak bir karar üretir. Sonucu tek tıkla **VS Code + Claude Code**'a görev olarak aktarabilirsiniz.

### 💸 Sıfır API Maliyeti

- Hiçbir **API anahtarı** gerekmez ve hiçbir yerde saklanmaz.
- Uygulama, `baslat.bat` ile açılan **izole bir Chrome profilindeki** kendi giriş yaptığınız Gemini / Claude / ChatGPT sekmelerine CDP (`127.0.0.1:9222`) üzerinden bağlanır; mesajları sekmelere yazar, yanıtları sayfadan okur.
- Dolayısıyla yalnızca mevcut abonelikleriniz kullanılır; token başına ücret ödemezsiniz.

## Özellikler

- **2.5D Canlı Stüdyo:** Ajanların konuşurken/düşünürken canlandığı SVG sahne.
- **Toplantı Odası diyalog akışı:** Ajanlar sırayla birbirinin yanıtlarını görerek tartışır; tur sırası ve duraklat / durdur / devam et kontrolleri vardır.
- **Dinamik rol atama:** *Yazılımcı / Mimar*, *Eleştirmen / Testçi*, *Araştırmacı / Analist*, *Proje Yöneticisi / Sentezci* veya **özel rol**; roller toplantı sırasında değiştirilebilir.
- **3 katmanlı ortak karar sentezi:** Bağlam üç katmanda (paylaşılan hedef/bağlam → tur geçmişi → son yanıtlar) derlenir ve tartışma tek bir karara bağlanır.
- **VS Code + Claude Code görev aktarımı:** Karar, seçtiğiniz proje klasörüne `.warroom_task.md` olarak yazılır ve VS Code'daki Claude Code paneline hazır prompt olarak gönderilir. Prompt **otomatik çalıştırılmaz**; Enter'a siz karar verirsiniz.
- **Yerel ve güvenli:** Yalnızca `127.0.0.1`, oturum token'lı WebSocket, sıkı CSP. Ayrıntı: [SECURITY.md](SECURITY.md).
- Markdown dışa aktarma, oda yönetimi, tema/ölçek tercihleri.

## Mimari

```
Tarayıcı arayüzü (static/)  ──WebSocket (token)──►  FastAPI (app/main.py, 127.0.0.1:8080)
                                                      │
                          Orkestratör (app/engine) ◄──┤──► SQLite (data/warroom.db, yerel)
                                                      ▼
                       Sürücüler (app/drivers) ── Playwright ──CDP 9222──► İzole Chrome
                                                                          (Gemini · Claude · ChatGPT)
```

## Kurulum ve İlk Çalıştırma (`baslat.bat`)

### Ön koşullar

| Gereksinim | Not |
|---|---|
| Windows 10/11 | `baslat.bat` ve PowerShell betikleri Windows içindir |
| **Python 3.12+** | |
| **Google Chrome** | Kurulu olmalı (Program Files veya LocalAppData) |
| **VS Code + Claude Code eklentisi** | Yalnızca görev aktarımı özelliği için |
| Gemini / Claude / ChatGPT hesapları | Web arayüzünde giriş yapabileceğiniz abonelikler |

### Adımlar

```powershell
git clone https://github.com/yakuparslan0/AI-War-Room-v2.git
cd AI-War-Room-v2
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m playwright install chromium   # CDP için zorunlu değil; isteğe bağlı
```

Ardından **`baslat.bat`**'a çift tıklayın. Betik sırasıyla:

1. **Port 8080'i temizler** — yalnızca eski uvicorn sürecini kapatır, başka uygulamalara dokunmaz.
2. **İzole Chrome profilini açar** (`%USERPROFILE%\AI_WarRoom_Chrome`) — `--remote-debugging-port=9222` ile Gemini, Claude ve ChatGPT sekmelerini birlikte açar. Chrome kapalıyken eski oturum/sekme kayıtlarını **otomatik temizler**, böylece sekmeler çiftlenmez (giriş bilgileriniz silinmez). Chrome zaten açıksa yeniden başlatılmaz.
3. **Sunucuyu başlatır** (`127.0.0.1:8080`).
4. **Kontrol panelini** Edge'de (yoksa varsayılan tarayıcıda) açar.

### İlk toplantı

1. Açılan **izole Chrome**'da Gemini, Claude (ve isterseniz ChatGPT) sekmelerinde **bir kez giriş yapın**. Oturum profilde kalır.
2. Kontrol panelinde **Yeni Oda** oluşturun, hedef/bağlamı yazın.
3. **Sekmeleri Tara** ile açık yapay zekâ sekmelerini bulun; her ajana bir **rol** atayın (ChatGPT varsayılan olarak pasiftir, ihtiyaç halinde etkinleştirin).
4. Toplantıyı başlatın; Toplantı Odası'nda diyaloğu ve Stüdyo'da sahneyi izleyin. İstediğiniz an duraklatın / durdurun.
5. Karar çıkınca proje klasörünüzü seçip **VS Code + Claude Code**'a aktarın.

### Testler

```powershell
.venv\Scripts\python.exe -m pytest -q
```

## Sınırlamalar

- Web arayüzlerini otomatikleştirmek ilgili hizmetlerin kullanım koşullarına tabi olabilir; sorumluluk size aittir.
- Sitelerin arayüzü değişirse seçiciler (`config/selectors.json`) güncelleme gerektirebilir.

## Lisans

[MIT](LICENSE) © 2026 Yakup Arslan

---

## English summary

**AI War Room** orchestrates your existing **Gemini, Claude and ChatGPT browser subscriptions** through **Playwright + CDP** — no API keys, no per-token cost. It assigns each AI a role (Architect / Critic / Researcher / Synthesizer / custom), runs a round-based discussion in a meeting-room UI with a 2.5D live studio scene, builds a 3-layer shared context to synthesize one joint decision, and hands that decision to **VS Code + Claude Code** as a task (never auto-executed).

**Quick start (Windows):** install Python 3.12+, Google Chrome and (optionally) VS Code + Claude Code → create a venv and `pip install -r requirements.txt` → double-click `baslat.bat`. It frees port 8080, opens an isolated Chrome profile (`AI_WarRoom_Chrome`, CDP port 9222, stale sessions auto-cleaned), starts the server on `127.0.0.1:8080` and opens the dashboard. Log in to each AI once in the isolated Chrome, create a room, scan tabs, assign roles, and start your first meeting.

Local-only by design: see [SECURITY.md](SECURITY.md). Licensed under [MIT](LICENSE).
