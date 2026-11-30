import asyncio

from app.engine import context_builder as cb
from app.engine.lock_manager import TabLockManager


async def test_same_key_serialized_different_keys_parallel():
    lm = TabLockManager()
    active, peak = 0, 0

    async def work(key):
        nonlocal active, peak
        async with lm.acquire(key):
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1

    await asyncio.gather(work("claude"), work("claude"), work("claude"))
    assert peak == 1
    active = peak = 0
    await asyncio.gather(work("claude"), work("gemini"))
    assert peak == 2


async def test_lock_released_on_exception():
    lm = TabLockManager()
    try:
        async with lm.acquire("k"):
            raise ValueError
    except ValueError:
        pass
    assert not lm.is_locked("k")


def test_short_text_unchanged():
    assert cb.build_transfer("kisa metin", 4000) == "kisa metin"


def test_long_text_keeps_code_and_bullets():
    code = "```python\ndef f():\n    return 42\n```"
    text = "Giriş paragrafı.\n\n" + ("dolgu cümlesi. " * 600) + "\n\n- RISK: race condition var\n- Karar: WAL kullan\n\n" + code
    out = cb.build_transfer(text, 1000)
    assert code in out
    assert "RISK: race condition var" in out and "Karar: WAL kullan" in out
    assert "dolgu cümlesi. dolgu" not in out
    assert len(out) < len(text)


def test_oversized_code_is_shortened_on_line_boundary_with_marker_and_closed_fence():
    code = "```js\n" + "x();\n" * 400 + "```"
    out = cb.build_transfer("a " * 3000 + code, 500)
    assert len(out) <= 500
    assert "```js\nx();" in out and out.count("```") == 2  # cit acik/kapali dengeli
    assert "satır daha, tam kod kayıtlı" in out


def test_similarity_and_convergence():
    a = "Önerim PostgreSQL yerine SQLite WAL kullanmak, çünkü tek kullanıcılı yerel çalışma."
    assert cb.similarity(a, a) == 1.0
    assert cb.similarity(a, "tamamen alakasız bir cümle burada") < 0.5
    assert cb.is_converged(a, a)


def test_similarity_fast_on_pathological_repetitive_text():
    import time
    a, b = "ab " * 3000, "ab " * 2900 + "cd " * 100
    t = time.perf_counter()
    cb.similarity(a, b)
    cb.similarity("g" * 20000 + " x", "g" * 19000 + " y")
    assert time.perf_counter() - t < 2.0


def test_novelty_blocks_convergence():
    base = "Aynı metin tekrar.\n- madde bir\n"
    new_bullet = base + "- YENİ RİSK: veri kaybı\n"
    assert cb.has_novelty(base, new_bullet)
    assert not cb.is_converged(base, new_bullet)
    new_code = base + "```py\nprint(1)\n```"
    assert cb.has_novelty(base, new_code)
    assert not cb.has_novelty(new_code, new_code)


# ---------------- yogunlastirilmis teknik ozet (<= 1100 krk) ----------------
SAMPLE = """Elbette, bu konuda size yardımcı olabilirim! Arduino Nano ile ultrasonik sensör ve servo kontrolü için mimariyi öneriyorum.

Öncelikle donanım tarafında HC-SR04 sensörünü 5V hattından beslemelisiniz. Trig pini D9, Echo pini D10 olmalıdır. Servo için D3 PWM pini kullanılmalı ve servo harici 5V/2A kaynaktan beslenmelidir.

## Yazılım Mimarisi
- Ölçüm döngüsü millis() tabanlı non-blocking olmalı; delay() kullanmayın.
- Seri haberleşme 115200 baud, UART üzerinden JSON paketleri gönderin.
- Her ölçüm 60 ms aralıkla yapılmalı, aksi halde eko örtüşmesi oluşur.
- DİKKAT: Servoyu doğrudan Nano'nun 5V pininden beslemek regülatörü aşırı ısıtır ve kartı bozabilir.

```cpp
const int TRIG = 9, ECHO = 10;
long readCm() { digitalWrite(TRIG, HIGH); delayMicroseconds(10); digitalWrite(TRIG, LOW); return pulseIn(ECHO, HIGH, 25000) / 58; }
```

Bu mimari modülerdir ve ileride genişletilebilir. Bu mimari modülerdir ve ileride genişletilebilir. Ayrıca okunabilirliği yüksektir.
Ek olarak genel bir değerlendirme yapmak gerekirse sistem oldukça esnektir ve çeşitli senaryolarda kullanılabilir.
Umarım bu açıklama işinize yarar. Başka bir sorunuz olursa yardımcı olmaktan memnuniyet duyarım. Başarılar dilerim!
""" * 2


def test_condensed_transfer_keeps_critical_facts_and_drops_filler():
    out = cb.build_transfer(SAMPLE, 1100)
    assert len(out) <= 1100 and len(out) < len(SAMPLE) * 0.5
    for must in ("HC-SR04", "5V", "D9", "D10", "5V/2A", "115200", "UART", "60 ms", "DİKKAT", "millis()", "```cpp",
                 "pulseIn(ECHO, HIGH, 25000) / 58"):
        assert must in out, must
    for filler in ("Elbette", "Umarım", "Başka bir sorunuz", "Başarılar dilerim", "genel bir değerlendirme", "modülerdir"):
        assert filler not in out, filler
    assert out.count("const int TRIG") == 1  # ayni kod blogu tekrar tasinmaz
    assert out.count("```") == 2 and "tam yanıt kayıtlı" in out


def test_closing_phrase_with_duyarim_is_not_mistaken_for_a_warning():
    assert not cb._WARN_RE.search("memnuniyet duyarım")
    assert not cb._WARN_RE.search("bir değerlendirme yapmak gerekirse")
    assert cb._WARN_RE.search("Bunu sakın yapma") and cb._WARN_RE.search("UYARI: 12V bağlamayın")


@__import__("pytest").mark.parametrize("n", [1101, 1500, 2500, 6000, 20000])
def test_transfer_never_exceeds_limit_for_any_input_size(n):
    prose = " ".join(f"Madde {i}: ESP32 GPIO{i} pini {i * 3}mA çeker, dikkat edilmeli." for i in range(n // 40))
    code = "```python\n" + "\n".join(f"x{i} = {i}" for i in range(n // 30)) + "\n```"
    for text in (prose + "\n" + code, "çok " * (n // 4), code, prose):
        text = text[:n] if len(text) > n else text
        for limit in (1100, 600):
            out = cb.build_transfer(text, limit)
            assert len(out) <= limit
            if out.count("```"):
                assert out.count("```") % 2 == 0  # cit hicbir zaman acik kalmaz


def test_short_reply_passes_through_untouched():
    t = "Kısa ve net yanıt: 5V, UART 9600."
    assert cb.build_transfer(t, 1100) == t


async def test_transferred_blocks_in_prompts_are_capped_at_1100_chars_but_full_text_is_stored(db):
    from app.drivers.mock_driver import MockWebDriver
    from app.engine.orchestrator import Orchestrator
    from app.models import RunMode
    from tests.conftest import make_room
    room = await make_room(db)
    await db.execute("UPDATE room_agents SET role_name = CASE provider WHEN 'gemini' THEN 'Gemini' ELSE 'Claude' END")
    await db.commit()
    long_a = SAMPLE + "\nUNIQUE-A-TAIL"
    long_b = SAMPLE.replace("HC-SR04", "VL53L0X") + "\nUNIQUE-B-TAIL"
    g, c = MockWebDriver("gemini", [long_a, long_a + " v2"]), MockWebDriver("claude", [long_b, "SENTEZ"])
    cfg = {"defaults": {"cooldown_seconds": 0, "timeout_seconds": 5, "max_transfer_chars": 1100}, "providers": {}}
    o = Orchestrator(db, {"gemini": g, "claude": c}, config=cfg)
    rid = await o.start_run(room, "Soru", RunMode.autonomous, 2)
    await o.wait(rid)
    import re
    block = re.search(r"\[Gemini'nin 1\. Tur Yanıtı: (.*?)\]\n\n\[Yönerge", c.prompts[0], re.S).group(1)
    assert len(block) <= 1100 and "HC-SR04" in block and "5V/2A" in block
    crit = re.search(r"\[Claude'un Eleştirisi: (.*?)\]\n\n\[Yönerge", g.prompts[1], re.S).group(1)
    assert len(crit) <= 1100 and "VL53L0X" in crit
    cur = await db.execute("SELECT raw_content, summary_content FROM messages WHERE sender_type='gemini' AND round_number=1")
    row = await cur.fetchone()
    assert row["raw_content"] == long_a and "UNIQUE-A-TAIL" in row["raw_content"]  # tam yanit eksiksiz saklanir
    assert len(row["summary_content"]) <= 1100 and row["summary_content"] != row["raw_content"]
