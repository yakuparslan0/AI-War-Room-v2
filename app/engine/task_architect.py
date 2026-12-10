"""Gorev & Baglam Mimari (v2.0): dogal dil istegini, bagli bir tarayici ajaninin yanitiyla yapilandirilmis plana cevirir.

Ek API anahtari yok: meta-istem mevcut bagli sekmeye (temiz sohbette) gonderilir. Yanit KATI AYRACLARLA ayristirilir;
model ciktisi yalnizca metin olarak ele alinir (istemci textContent ile gosterir)."""
from __future__ import annotations

import re
from typing import Any

from app.engine.roles import ROLE_IDS, ROLE_TEMPLATES

SECTIONS = ("CONTEXT", "GOALS", "PROMPT", "ROLES")
MAX_GOALS, MAX_GOAL_LEN = 12, 2000
MAX_CONTEXT, MAX_PROMPT, MAX_ROLE_PROMPT = 20_000, 20_000, 4000

_N = r"(CONTEXT|GOALS|PROMPT|ROLES|END)"
_NOISE = r"[\s>*#_\-`'\"~]*"          # satir basindaki susleme (kod citi, **, ###, > ...)
_TRAIL = r"[ \t*_`'\"~]*"             # ayractan sonra ayni satirdaki susleme (icerik DEGIL; '-' madde isareti korunur)
# 1) Satir basi ayraci: buyuk/kucuk harf duyarsiz; '=CONTEXT= icerik', '===CONTEXT' (yalniz satir), '[CONTEXT]', '```text =CONTEXT='.
_LINE_DELIM = re.compile(
    rf"^{_NOISE}(?:(?<=`)(?:text|markdown|md|plaintext)[ \t]*)?"
    rf"(?:={{1,6}}[ \t]*{_N}[ \t]*(?:={{1,6}}|(?={_TRAIL}$))|\[[ \t]*{_N}[ \t]*\]){_TRAIL}",
    re.IGNORECASE | re.MULTILINE)
# 2) Cumle ortasi ayraci (tek paragraf): '... metin. =GOALS= - a - b =PROMPT= ...'. Yanlis eslesmeyi onlemek icin
#    BUYUK HARF ve kapanis '=' (veya [..]) zorunlu; solunda kelime karakteri/'=' olamaz.
_INLINE_DELIM = re.compile(
    rf"(?<![\w=])(?-i:={{1,6}}[ \t]*{_N}[ \t]*={{1,6}}|\[[ \t]*{_N}[ \t]*\]){_TRAIL}")
_FENCE = re.compile(r"^\s*`{3,}[\w+-]*\s*$")
_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
_NUMBERED = re.compile(r"(?:^|\s)(\d{1,2})[.)]\s+(?=\S)")
_DASH_SPLIT = re.compile(r"\s+[-•*–—]\s+(?=\S)")
_ROLE_SPLIT = re.compile(r"\s+(?=(?:gemini|claude|chatgpt)\s*\|)", re.IGNORECASE)


class ArchitectParseError(ValueError):
    pass


def build_meta_prompt(request: str) -> str:
    """Secilen ajana gonderilecek, katı ayracli meta-istem."""
    roles = "\n".join(f"- {r['id']}: {r['label']}" for r in ROLE_TEMPLATES if r["id"] != "custom")
    return (
        "Sen bir Gorev & Baglam Mimarisin. Asagidaki gunluk dildeki istegi, birden fazla yapay zeka ajaninin "
        "calisacagi bir ekip odasi icin yapilandirilmis TEKNIK PLANA donustur. Yanitini YALNIZCA asagidaki 4 ayracli "
        "bolumle ver; ayraclari aynen kullan, bolumlerin disinda hicbir sey yazma, kod blogu (```) kullanma.\n\n"
        "===CONTEXT===\n(Her turda tum ajanlara giden kalici teknik baglam: donanim/yazilim kisitlari, teknoloji yigini, varsayimlar. Duz metin.)\n"
        "===GOALS===\n(Olculebilir proje hedefleri; her satir '- ' ile baslayan tek hedef. En az 1, en fazla 8 hedef.)\n"
        "===PROMPT===\n(Ajanlara gonderilecek ilk tartisma/gorev mesaji; net, eyleme donuk.)\n"
        "===ROLES===\n(Her satir: saglayici | rol_kodu | ek talimat. Saglayici: gemini, claude, chatgpt. Rol kodlari:\n"
        f"{roles}\n- custom: Ozel Rol (bu durumda 4. alan olarak rol adini yaz: saglayici | custom | rol adi | ek talimat))\n"
        "===END===\n\n"
        "KATI KONTROL KURALI (uymazsan yanit gecersiz sayilir ve reddedilir):\n"
        "1) ===CONTEXT===, ===GOALS===, ===PROMPT===, ===ROLES=== basliklarinin DORDU DE yanitta bulunmali; her baslik KENDI AYRI SATIRINDA olmali.\n"
        "2) CONTEXT, GOALS (en az 1 hedef) ve PROMPT bolumleri ASLA bos birakilmamali; hepsi eksiksiz doldurulmali.\n"
        "3) Her hedef ayri satirda '- ' ile; her ajan rolu ayri satirda yazilmali. Hicbir seyi tek paragrafa birlestirme.\n"
        "4) Son satir ===END=== olmali; ondan once ve sonra aciklama yazma.\n\n"
        "KULLANICI ISTEGI:\n" + request.strip()
    )


def _marks(text: str) -> list[re.Match]:
    allm = sorted([*_LINE_DELIM.finditer(text), *_INLINE_DELIM.finditer(text)], key=lambda m: m.start())
    kept: list[re.Match] = []
    for m in allm:
        if kept and m.start() < kept[-1].end():  # ayni ayrac iki desenle yakalandiysa ilki gecerli
            continue
        kept.append(m)
    return kept


def _tidy(body: str) -> str:
    lines = [ln for ln in body.splitlines() if not _FENCE.match(ln)]  # ```text / ``` satirlari
    out = "\n".join(lines).strip()
    if out.endswith("**") and out.count("**") % 2 == 1:  # '**=GOALS=**' onundeki acilmamis kalin isareti
        out = out[:-2].rstrip()
    return out


def _sections(text: str) -> dict[str, str]:
    marks = _marks(text)
    out: dict[str, str] = {}
    for i, m in enumerate(marks):
        name = (m.group(1) or m.group(2)).upper()
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        if name != "END" and name not in out:  # ilk gecen bolum gecerli
            out[name] = _tidy(text[m.end():end])
    return out


def _split_goal_line(line: str) -> list[str]:
    """Tek satirda bitisik hedefleri ('1. a 2. b' veya '- a - b') ayirir."""
    ms = list(_NUMBERED.finditer(line))
    nums = [int(m.group(1)) for m in ms]
    if len(ms) >= 2 and all(b == a + 1 for a, b in zip(nums, nums[1:])):
        prefix = line[:ms[0].start()].strip()
        parts = [prefix] if prefix and not prefix.endswith(":") else []  # 'Hedefler:' gibi baslik hedef degildir
        for k, m in enumerate(ms):
            parts.append(line[m.end(): ms[k + 1].start() if k + 1 < len(ms) else len(line)].strip())
        return parts
    if _BULLET.match(line):
        return _DASH_SPLIT.split(_BULLET.sub("", line))
    return [line]


def _parse_goals(body: str) -> list[str]:
    lines = [ln for ln in body.splitlines() if ln.strip()]
    pieces: list[str] = []
    if len(lines) == 1:  # yalniz tek satirlik govdede bitisik madde ayirma (cok satirlida ' - ' hedef icinde gecebilir)
        pieces = _split_goal_line(lines[0].strip())
    else:
        pieces = [_BULLET.sub("", ln).strip() for ln in lines]
    goals = []
    for g in pieces:
        g = _BULLET.sub("", g).strip()
        if g and not re.fullmatch(r"[-*•]+|\d+[.)]", g):
            goals.append(g[:MAX_GOAL_LEN])
    return goals[:MAX_GOALS]


def _parse_roles(body: str) -> list[dict[str, str]]:
    from app.commands import PROVIDERS  # dairesel ice aktarimi onlemek icin yerel
    roles: dict[str, dict[str, str]] = {}
    chunks = [c for ln in body.splitlines() for c in _ROLE_SPLIT.split(_BULLET.sub("", ln).strip())]  # bitisik roller ayri
    for line in chunks:
        line = _BULLET.sub("", line).strip()
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 2 or parts[0].lower() not in PROVIDERS:
            continue
        prov, key = parts[0].lower(), parts[1].lower().replace("-", "_")
        if key in ROLE_IDS and key != "custom":
            name, extra = "", " | ".join(parts[2:])
        else:  # bilinmeyen kod veya 'custom': ozel rol
            key = "custom"
            if parts[1].lower() == "custom":
                name, extra = (parts[2] if len(parts) > 2 else ""), " | ".join(parts[3:])
            else:
                name, extra = parts[1], " | ".join(parts[2:])
        roles[prov] = {"provider": prov, "role_key": key, "role_name": name[:100], "system_prompt": extra[:MAX_ROLE_PROMPT]}
    return list(roles.values())


def parse_architect_response(text: str) -> dict[str, Any]:
    """{'context','goals','prompt','roles'}. CONTEXT, en az 1 GOALS maddesi ve PROMPT zorunludur; eksikse aciklayici hata."""
    sec = _sections(text or "")
    raw = " ".join((text or "").split())[:200] or "(boş yanıt)"
    if not sec:
        raise ArchitectParseError(f"Yanıtta CONTEXT/GOALS/PROMPT ayraçları bulunamadı; ajan formatı izlemedi. Ham yanıt (ilk 200 karakter): {raw}")
    plan = {
        "context": sec.get("CONTEXT", "")[:MAX_CONTEXT],
        "goals": _parse_goals(sec.get("GOALS", "")),
        "prompt": sec.get("PROMPT", "")[:MAX_PROMPT],
        "roles": _parse_roles(sec.get("ROLES", "")),
    }
    missing = [label for key, label in (("context", "CONTEXT"), ("goals", "GOALS (en az 1 hedef)"), ("prompt", "PROMPT")) if not plan[key]]
    if missing:
        raise ArchitectParseError(
            f"Plan eksik: {', '.join(missing)} bölümü boş veya bulunamadı (bulunan bölümler: {', '.join(sorted(sec)) or '-'}). "
            f"Ham yanıt (ilk 200 karakter): {raw}")
    return plan
