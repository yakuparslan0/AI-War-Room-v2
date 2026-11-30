"""Hazir rol sablonlari. Sablon talimati her turda ajanin [Rolün: ...] basligina dinamik olarak enjekte edilir."""
from __future__ import annotations

ROLE_TEMPLATES: list[dict[str, str]] = [
    {"id": "architect", "label": "Yazılımcı / Mimar", "short": "Mimar",
     "instruction": "Temiz mimari, uygun veri yapıları ve doğrudan uygulanabilir kod odaklı çalış; "
                    "somut modül/dosya yapısı ve kısa kod parçaları öner."},
    {"id": "critic", "label": "Eleştirmen / Testçi (QA & Güvenlik)", "short": "Eleştirmen",
     "instruction": "Riskler, kenar durumları ve donanım/yazılım/güvenlik açıkları odaklı denetle; "
                    "her eleştiriye somut bir önlem öner."},
    {"id": "researcher", "label": "Araştırmacı / Analist", "short": "Araştırmacı",
     "instruction": "Alternatif protokolleri, kütüphaneleri ve yaklaşımları maliyet/performans açısından kıyasla; "
                    "ölçülebilir kriterler ve rakamlar kullan."},
    {"id": "manager", "label": "Proje Yöneticisi / Sentezci", "short": "Sentezci",
     "instruction": "Önceliklendir, çelişkileri çöz ve tartışmayı uygulanabilir tek bir karara bağla; "
                    "belirsizlikleri net kararlara çevir."},
    {"id": "custom", "label": "Özel Rol", "short": "", "instruction": ""},
]
ROLE_IDS = {r["id"] for r in ROLE_TEMPLATES}
_BY_ID = {r["id"]: r for r in ROLE_TEMPLATES}

# Yeni odalar icin varsayilan rol dagilimi
DEFAULT_ROLE_KEYS = {"gemini": "architect", "claude": "critic", "chatgpt": "researcher"}
DEFAULT_ACTIVE = {"gemini": 1, "claude": 1, "chatgpt": 0}  # ChatGPT, kullanici secene kadar pasif


def template(role_key: str) -> dict[str, str]:
    return _BY_ID.get(role_key, _BY_ID["custom"])


def resolve_role(role_key: str, role_name: str, system_prompt: str, provider_label: str) -> tuple[str, str]:
    """(baslikta gorunecek rol adi, ajana verilecek talimat metni).

    Sablonlu rollerde baslik sablon etiketidir ve sablon talimati + kullanicinin ek talimati birlesir.
    'Özel Rol'de baslik kullanicinin yazdigi ad (bos ise ajan adi), talimat yalniz serbest metindir.
    """
    extra = (system_prompt or "").strip()
    t = template(role_key)
    if t["id"] == "custom":
        return (role_name or "").strip() or provider_label, extra
    return t["label"], "\n".join(x for x in (t["instruction"], extra) if x)


def badge_short(role_key: str, role_name: str, provider_label: str) -> str:
    """'Gemini • Mimar' rozetindeki kisa rol adi (bos olabilir)."""
    t = template(role_key)
    if t["id"] != "custom":
        return t["short"]
    name = (role_name or "").strip()
    return "" if not name or name.lower() == provider_label.lower() else name
