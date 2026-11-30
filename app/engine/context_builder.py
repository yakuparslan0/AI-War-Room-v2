"""Aktarim baglami: kod bloklarini koruyan kural tabanli ozet, benzerlik ve yenilik tespiti."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

_FENCE_RE = re.compile(r"```[^\n]*\n.*?```", re.DOTALL)
_BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.+)$")
_WORD_RE = re.compile(r"\w+", re.UNICODE)

SIMILARITY_THRESHOLD = 0.75
MAX_TOKENS = 1500


def extract_code_blocks(text: str) -> list[str]:
    return [m.group(0) for m in _FENCE_RE.finditer(text)]


def _strip_code(text: str) -> str:
    return _FENCE_RE.sub("", text)


def extract_bullets(text: str) -> list[str]:
    """Kod bloklari disindaki madde isaretli satirlar (karar/risk/cozum maddeleri)."""
    out = []
    for line in _strip_code(text).splitlines():
        m = _BULLET_RE.match(line)
        if m:
            out.append(m.group(1).strip())
    return out


TRANSFER_LIMIT = 1100  # ajanlar arasi aktarilan her blok icin ust sinir (karakter)

_FILLER_RE = re.compile(
    r"^\s*(elbette|tabii( ki)?|harika|merhaba|selam|umarım|umarim|iyi çalışmalar|başarılar|sonuç olarak|özetle|"
    r"kısacası|bu doğrultuda|yardımcı olabilirim|başka bir|başka sorunuz|memnuniyetle|rica ederim|şimdi|aşağıda|"
    r"yukarıda|öncelikle|bu soruyu|isterseniz|dilerseniz)\b", re.IGNORECASE)
_WARN_RE = re.compile(
    r"(?<!\w)(risk|dikkat|uyarı|uyari|kritik|önemli|mutlaka|asla|sakın|yapma(?:yın|yınız)?(?!\w)|tehlike|zorunlu|hata|warning|caution|danger|"
    r"must|never|yanlış|bozul|yan[ıi]k|aşırı)", re.IGNORECASE)
_TECH_RE = re.compile(
    r"(?<!\w)(?:[A-Z][A-Z0-9]{1,}|[A-Za-z]+\d+[A-Za-z0-9]*|[a-z]+_[a-z0-9_]+|\w+\(\)|0x[0-9a-fA-F]+)(?!\w)")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+(?=[\"'(\[A-ZÇĞİÖŞÜ0-9])")


def _units(prose: str) -> list[dict]:
    """Duzyaziyi cumle/madde birimlerine ayirir; her birime onem puani verir."""
    units: list[dict] = []
    for raw_line in prose.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        bullet = bool(_BULLET_RE.match(line))
        heading = line.startswith("#")
        pieces = [line] if (bullet or heading) else _SENT_SPLIT_RE.split(line)
        for piece in pieces:
            piece = piece.strip()
            if not piece:
                continue
            tech = len(_TECH_RE.findall(piece))
            has_num = bool(re.search(r"\d", piece))
            warn = bool(_WARN_RE.search(piece))
            score = (2 if bullet else 0) + (1 if heading else 0) + (3 if warn else 0) \
                + (2 if has_num else 0) + min(3, tech) - (1 if len(piece) > 240 else 0)
            filler = bool(_FILLER_RE.match(piece)) and not (warn or has_num or tech >= 2)
            units.append({"text": piece, "score": score, "order": len(units), "filler": filler})
    return units


def _shrink_code(block: str, budget: int) -> str:
    """Kod blogunu satir sinirinda kisaltir (cit korunur); butce yetmezse isaretli sekilde keser."""
    if len(block) <= budget:
        return block
    lines = block.split("\n")
    head, body = lines[0], lines[1:-1] if lines[-1].strip().startswith("```") else lines[1:]
    tail = "```"
    marker_room = 48
    keep: list[str] = []
    used = len(head) + len(tail) + 2 + marker_room
    for ln in body:
        if used + len(ln) + 1 > budget:
            break
        keep.append(ln)
        used += len(ln) + 1
    dropped = len(body) - len(keep)
    return "\n".join([head, *keep, f"… ({dropped} satır daha, tam kod kayıtlı)", tail])


def build_transfer(text: str, limit: int = TRANSFER_LIMIT) -> str:
    """Sonraki ajana aktarilacak YOGUNLASTIRILMIS teknik ozet (en fazla `limit` karakter).

    - Limit icindeyse ham metin aynen doner.
    - Tekrar eden cumleler ve giris/kapanis kalibi cumleler budanir.
    - Kod bloklari, rakam/birim iceren, teknik isim (UART, I2C, ESP32, 5V, 0x3C...) iceren ve uyari/risk
      maddeleri onceliklidir; kalan butce puana gore dagitilir, metin sirasi korunur.
    - Kodlar butcenin en fazla ~%55'ini alir; sigmazsa satir sinirinda isaretle kisaltilir. Tam yanit her zaman DB'dedir.
    """
    if len(text) <= limit:
        return text

    blocks = list(dict.fromkeys(extract_code_blocks(text)))  # ayni kod blogunu iki kez tasima
    prose = _strip_code(text)
    suffix = f"\n[özet: {len(text)}→ ≤{limit} krk; tam yanıt kayıtlı]"
    room = limit - len(suffix)

    code_budget = int(room * 0.55) if blocks else 0
    shrunk: list[str] = []
    if blocks:
        total = sum(len(b) for b in blocks)
        for b in blocks:
            share = max(120, int(code_budget * len(b) / total)) if total > code_budget else len(b)
            shrunk.append(_shrink_code(b, share))
        # paylasim sonrasi hala tasiyorsa son care: sirayla daha siki kisalt
        while sum(len(b) for b in shrunk) + 2 * (len(shrunk) - 1) > code_budget and any(len(b) > 120 for b in shrunk):
            i = max(range(len(shrunk)), key=lambda k: len(shrunk[k]))
            shrunk[i] = _shrink_code(blocks[i], max(100, len(shrunk[i]) - 120))
    code_part = "\n\n".join(shrunk)
    prose_budget = room - len(code_part) - (2 if code_part else 0)

    units = [u for u in _units(prose)]
    seen: set[str] = set()
    cand: list[dict] = []
    for u in units:
        key = _norm(u["text"])
        if not key or key in seen:
            continue
        seen.add(key)
        if u["filler"]:
            continue
        cand.append(u)
    if cand and cand[-1]["score"] == 0 and len(cand) > 1 and cand[-1]["text"].rstrip().endswith("?"):
        cand.pop()  # "Baska bir sorunuz var mi?" gibi kapanis

    # Puani sifir olan genel cumleler dolgudur: yalniz hic degerli birim yoksa ilk iki cumle alinir.
    valuable = [u for u in cand if u["score"] > 0]
    cand = valuable or cand[:2]
    picked: list[dict] = []
    used = 0
    for u in sorted(cand, key=lambda x: (-x["score"], x["order"])):
        cost = len(u["text"]) + 1
        if used + cost <= prose_budget:
            picked.append(u)
            used += cost
        elif used + 80 <= prose_budget and u["score"] > 0:  # degerli ama uzun birim: kelime sinirinda kirp
            room_left = prose_budget - used - 2
            cut = u["text"][:room_left].rsplit(" ", 1)[0].rstrip(",;:") + "…"
            picked.append({**u, "text": cut})
            used += len(cut) + 1
    picked.sort(key=lambda x: x["order"])
    prose_part = "\n".join(u["text"] for u in picked)

    out = prose_part + (("\n\n" if prose_part else "") + code_part if code_part else "")
    out = (out.strip() + suffix)[: max(limit, 0)]
    return out


def _norm(text: str) -> str:
    return " ".join(w.lower() for w in _WORD_RE.findall(text))


def similarity(a: str, b: str) -> float:
    """0..1: kelime Jaccard ile kelime-dizisi difflib oraninin buyugu.

    Karakter duzeyi difflib tekrarli metinlerde ussel yavaslar ve olay dongusunu bloke eder;
    bu yuzden kelime duzeyinde ve ilk MAX_TOKENS kelime uzerinde calisir.
    """
    ta, tb = _norm(a).split()[:MAX_TOKENS], _norm(b).split()[:MAX_TOKENS]
    if not ta and not tb:
        return 1.0
    if not ta or not tb:
        return 0.0
    sa, sb = set(ta), set(tb)
    jaccard = len(sa & sb) / len(sa | sb)
    ratio = SequenceMatcher(None, ta, tb, autojunk=False).ratio()
    return max(jaccard, ratio)


def has_novelty(prev: str, curr: str) -> bool:
    """Yeni kod blogu veya yeni madde (risk/karar) var mi?"""
    prev_blocks = {_norm(b) for b in extract_code_blocks(prev)}
    if any(_norm(b) not in prev_blocks for b in extract_code_blocks(curr)):
        return True
    prev_bul = {_norm(b) for b in extract_bullets(prev)}
    return any(_norm(b) not in prev_bul for b in extract_bullets(curr))


def is_converged(prev: str, curr: str, threshold: float = SIMILARITY_THRESHOLD) -> bool:
    """Yakinsama/tekrar: benzerlik >= esik VE yenilik yok."""
    return similarity(prev, curr) >= threshold and not has_novelty(prev, curr)


# ---------------------------------------------------------------------------
# Capraz-ajan istem olusturucu
# ---------------------------------------------------------------------------
BREVITY_RULE = ("Yanıtını en fazla 150-180 kelimeyle, doğrudan teknik gerekçeler ve maddeler halinde yaz; "
                "gereksiz giriş/kapanış cümleleri kurma.")
NAMES = {"gemini": "Gemini", "claude": "Claude", "chatgpt": "ChatGPT"}
POSSESSIVE = {"gemini": "Gemini'nin", "claude": "Claude'un", "chatgpt": "ChatGPT'nin"}


def agent_name(provider: str) -> str:
    return NAMES.get(provider, provider.capitalize())


def _poss(provider: str) -> str:
    return POSSESSIVE.get(provider, f"{agent_name(provider)}'nin")


def _latest(history: list[dict], provider: str) -> dict | None:
    return next((e for e in reversed(history) if e["type"] == "agent" and e["provider"] == provider), None)


def build_agent_prompt(
    *,
    provider: str,
    role_name: str,
    system_prompt: str,
    shared: str,
    goals: list[str],
    user_prompt: str,
    history: list[dict],
    order: list[str],
    closing: str | None = None,
) -> str:
    """Bir ajanin o anki turu icin istemi kurar.

    Her ajan yalnizca KENDI rol yonergesini, kendi onceki yanitini ve karsi tarafin ETIKETLI yanitini gorur.
    history girdileri: {"type": "agent", "provider", "round", "text"} | {"type": "user", "text"}.
    closing verilirse (ortak karar sentezi) tum ajan yanitlari kronolojik ve etiketli eklenir.
    """
    idx = order.index(provider) if provider in order else 0
    role = (role_name or "").strip() or agent_name(provider)
    head = f"[Rolün: {role}]"
    if (system_prompt or "").strip():
        head += "\n" + system_prompt.strip()
    parts = [head]
    if (shared or "").strip():
        parts.append(f"[Ortak Proje Bağlamı]\n{shared.strip()}")
    if goals:
        parts.append("[Proje Hedefleri]\n" + "\n".join(f"- {g.strip()}" for g in goals))
    parts.append(f"[Kullanıcı Görevi]\n{user_prompt.strip()}")
    for e in history:
        if e["type"] == "user":
            parts.append(f"[Kullanıcı Müdahalesi: {e['text'].strip()}]")

    if closing:
        for e in history:
            if e["type"] != "agent":
                continue
            kind = "Yanıtı" if order.index(e["provider"]) == 0 else "Eleştirisi"
            parts.append(f"[{_poss(e['provider'])} {e['round']}. Tur {kind}: {e['text'].strip()}]")
        parts.append(f"[Yönerge: {closing}]")
        return "\n\n".join(parts)

    own = _latest(history, provider)  # (asagida kisa-yanit kurali eklenir)
    others = [e for p in order if p != provider and (e := _latest(history, p))]
    if own:
        parts.append(f"[Senin Önceki Yanıtın]\n{own['text'].strip()}")
    for e in others:
        if order.index(e["provider"]) == 0:
            parts.append(f"[{_poss(e['provider'])} {e['round']}. Tur Yanıtı: {e['text'].strip()}]")
        else:
            parts.append(f"[{_poss(e['provider'])} Eleştirisi: {e['text'].strip()}]")

    if others:
        who = " ve ".join(_poss(e["provider"]) for e in others)
        if idx == 0 and own:
            d = (f"{who} eleştirilerine yanıt ver; haklı olduğu noktaları kabul edip tasarımını güncelle, "
                 "katılmadığın noktaları gerekçelendir.")
        elif idx == 0:
            d = f"{who} yukarıdaki yanıtını değerlendir ve kendi çözümünü sun."
        elif own:
            d = (f"{who} güncellenmiş yanıtını kendi önceki eleştirinle karşılaştır; giderilen noktaları onayla, "
                 "hâlâ açık kalan riskleri belirt.")
        else:
            d = (f"{who} yukarıdaki çözümünü teknik açıdan denetle; güçlü yönlerini onayla, eksik bıraktığı "
                 "noktaları ve potansiyel riskleri eleştirerek kendi karşı görüşünü sun.")
        parts.append(f"[Yönerge: {d}]")
    elif own:
        parts.append("[Yönerge: Önceki yanıtını gözden geçirip gerekirse güncelle.]")
    parts.append(f"[Yanıt Biçimi: {BREVITY_RULE}]")
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Toplanti ozeti (2-3 cumle) ve karardan uygulamaya promptu
# ---------------------------------------------------------------------------
IMPL_MARKER = "===UYGULAMA_PROMPTU==="
_IMPL_SPLIT_RE = re.compile(r"^[ \t>*_`#-]*={3,}\s*UYGULAMA[ _]PROMPTU\s*={3,}[ \t*_`]*$", re.IGNORECASE | re.MULTILINE)
_PARTIAL_MARK_RE = re.compile(r"\n[ \t>*_`#-]*=[=UYGULAMA_PROMPTU \t*`]*$", re.IGNORECASE)


def split_decision(text: str) -> tuple[str, str | None]:
    """Sentez ciktisini (karar, uygulama_promptu) olarak ayirir; isaretci yoksa promptu None doner."""
    m = _IMPL_SPLIT_RE.search(text)
    if not m:
        return text.strip(), None
    return text[: m.start()].strip(), (text[m.end():].strip() or None)


def decision_part_of_partial(text: str) -> str:
    """Akis sirasindaki kismi metinden yalniz karar kismini dondurur (yarim kalmis isaretciyi de gizler)."""
    decision, impl = split_decision(text)
    if impl is not None or decision != text.strip():
        return decision
    return _PARTIAL_MARK_RE.sub("", decision)


def build_meeting_summary(text: str, max_sentences: int = 3, max_chars: int = 340) -> str:
    """Toplanti balonu icin 2-3 cumlelik yogun ozet (kod bloklari ve dolgu cumleleri haric).

    Ilk anlamli cumle konumu geregi bonus alir; rakam/teknik isim/uyari iceren cumleler one cikar.
    """
    prose = re.sub(r"[*`#>]+", "", _strip_code(text))
    seen: set[str] = set()
    cand: list[dict] = []
    for u in _units(prose):
        key = _norm(u["text"])
        if not key or key in seen:
            continue
        seen.add(key)
        if u["filler"]:
            continue
        cand.append({**u, "text": re.sub(r"^\s*(?:[-•]|\d+[.)])\s+", "", u["text"]).strip()})
    cand = [c for c in cand if c["text"]]
    if not cand:
        return ""
    cand[0]["score"] += 2
    top = sorted(sorted(cand, key=lambda x: (-x["score"], x["order"]))[:max_sentences], key=lambda x: x["order"])
    out: list[str] = []
    budget = max_chars
    for i, u in enumerate(top):
        t = u["text"]
        per = max(60, budget // (len(top) - i))
        if len(t) > per:
            t = t[:per].rsplit(" ", 1)[0].rstrip(",;:") + "…"
        out.append(t)
        budget -= len(t) + 1
    return " ".join(out)


def build_fallback_implementation_prompt(decision: str, *, room_name: str = "", shared: str = "",
                                         goals: list[str] | None = None) -> str:
    """Sentez ajani uygulama promptu uretmediyse, karardan deterministik bir Claude Code promptu kurar."""
    parts = ["Bu klasörde (proje kökü) aşağıdaki ortak karara göre uygulamayı yap."
             + (f" Proje: {room_name.strip()}." if room_name.strip() else "")]
    if (shared or "").strip():
        parts.append("## Teknik Bağlam\n" + shared.strip())
    if goals:
        parts.append("## Hedefler\n" + "\n".join(f"- {g.strip()}" for g in goals))
    parts.append("## Ortak Karar\n" + decision.strip())
    parts.append(
        "## Çalışma Kuralları\n"
        "- Önce projedeki mevcut dosyaları incele ve kısa bir plan çıkar; kapsam dışına çıkma.\n"
        "- Kararın \"Uygulama Adımları\" sırasını izle; küçük adımlarla ilerle.\n"
        "- Her adımdan sonra çalıştırılabilir bir doğrulama yap (test, derleme veya çalıştırma).\n"
        "- \"Kritik Risk & Önlem\" maddelerini koda ve yorumlara yansıt.\n"
        "- Bitince değişen dosyaları ve çalıştırdığın doğrulamaları özetle.")
    return "\n\n".join(parts)
