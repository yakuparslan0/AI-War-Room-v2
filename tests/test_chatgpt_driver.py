"""ChatGPT yanit yakalama (v2.0): yanit ekranda var ama seciciler kaciriyor / yeni donus indeksi senaryolari."""
import pytest

from app.drivers.chatgpt_driver import ChatGPTDriver, strip_thought_header
from app.drivers.factory import load_selectors
from app.models import MessageStatus
from tests.test_drivers import FakeClock, FakeProbe
from pathlib import Path

SEL = load_selectors(Path(__file__).parent.parent / "config" / "selectors.json")["chatgpt"]


class GPTProbe(FakeProbe):
    """asst_count: eski 'assistant_message' seciciler; turn_count: article donusleri; turn_text/chain_text: okunabilir metin."""

    def __init__(self, clock, update=None):
        super().__init__(clock, update)
        self.turn_count = 0
        self.turn_text = ""      # son donus icinde bulunan metin
        self.chain_text = ""     # last_text fallback zincirinin buldugu metin

    async def count(self, key):
        if key == "assistant_turn":
            return self.turn_count
        if key == "user_bubble":
            return self.user_count
        if key == "copy_button":
            return getattr(self, "copy_count", 0)
        return await super().count(key)

    async def last_turn_text(self, turn_key, text_key):
        return self.turn_text if self.turn_count else ""

    async def last_text(self, key):
        return self.chain_text


def make(update, **kw):
    clock = FakeClock()
    probe = GPTProbe(clock, update)
    drv = ChatGPTDriver(probe, SEL, clock=clock, sleep=clock.sleep, poll_interval=0.5, **kw)
    return drv, probe


def test_strip_thought_header():
    assert strip_thought_header("Thought for 12 seconds\n\nMerhaba dünya") == "Merhaba dünya"
    assert strip_thought_header("12 saniye düşündü\nCevap") == "Cevap"
    assert strip_thought_header("Thought for 3 seconds") == ""
    assert strip_thought_header("Thought for x is a phrase\nmetin").startswith("Thought for x")  # gercek icerik korunur


@pytest.mark.asyncio
async def test_reply_visible_but_old_selectors_miss_it_new_turn_index_catches():
    """Eski seciciler (asst_count) hic artmaz; yalniz yeni donus indeksi/zincir metni artar -> yine yakalanir."""
    def upd(p, t):
        if t >= 1:
            p.turn_count, p.turn_text = 2, "Thought for 4 seconds\nBu, ChatGPT yanıtının tam metnidir ve ekranda görünür."
        if t >= 3:
            p.stop = False
        else:
            p.stop = t >= 1
    drv, probe = make(upd)
    res = await drv.send_and_receive("selam", timeout=60)
    assert res.status == MessageStatus.completed and probe.sent == 1
    assert res.text == "Bu, ChatGPT yanıtının tam metnidir ve ekranda görünür."  # basliksiz
    assert res.latency_ms < 10_000  # zaman asimina dusmedi


@pytest.mark.asyncio
async def test_stop_gone_stable_text_captured_after_floor_even_if_loading_stuck():
    """Durdur butonu kaybolur, 'loading' takili kalir: 2.5 sn sabit metinle yanit sisteme duser."""
    def upd(p, t):
        p.turn_count, p.turn_text, p.asst_count = 2, "Kısa ama anlamlı yanıt metni burada.", 1
        p.stop, p.loading = False, True
    drv, _ = make(upd)
    res = await drv.send_and_receive("x", timeout=60)
    assert res.status == MessageStatus.completed and res.text == "Kısa ama anlamlı yanıt metni burada."
    assert 2500 <= res.latency_ms <= 6000


@pytest.mark.asyncio
async def test_old_assistant_text_not_mistaken_for_new_reply():
    """Gonderimden onceki balon sayisi/metni degismedikce yanit 'yeni' sayilmaz -> zaman asimi, bos yanit."""
    clock = FakeClock()
    probe = GPTProbe(clock)
    probe.turn_count, probe.asst_count = 1, 1
    probe.turn_text = probe.chain_text = "Eski yanıt"
    probe.html = "<p>Eski yanıt</p>"
    drv = ChatGPTDriver(probe, SEL, clock=clock, sleep=clock.sleep, poll_interval=0.5)
    res = await drv.send_and_receive("x", timeout=10)
    assert res.status == MessageStatus.completion_uncertain and res.text == ""


@pytest.mark.asyncio
async def test_reused_node_same_index_but_text_changed_is_new_reply():
    """Indeks artmaz (sanal liste) ama son balonun metni degisti -> yeni yanit."""
    clock = FakeClock()
    probe = GPTProbe(clock)
    probe.turn_count = probe.asst_count = 1
    probe.turn_text = "Eski yanıt"

    def upd(p, t):
        if t >= 1:
            p.turn_text = "Tamamen yeni ve anlamlı bir yanıt metni."
    probe.update = upd
    drv = ChatGPTDriver(probe, SEL, clock=clock, sleep=clock.sleep, poll_interval=0.5)
    res = await drv.send_and_receive("x", timeout=60)
    assert res.status == MessageStatus.completed and res.text.startswith("Tamamen yeni")


@pytest.mark.asyncio
async def test_fallback_chain_text_used_when_turn_scoped_read_is_empty():
    def upd(p, t):
        if t >= 1:
            p.turn_count, p.turn_text, p.chain_text = 2, "", "Zincirden okunan yanıt metni (seçici kaçırdı)."
    drv, _ = make(upd)
    res = await drv.send_and_receive("x", timeout=60)
    assert res.status == MessageStatus.completed and "Zincirden" in res.text


@pytest.mark.asyncio
async def test_stop_visible_blocks_early_completion():
    def upd(p, t):
        p.turn_count, p.turn_text = 2, "Akan yanıt ilk parça…"
        p.stop = t < 8
    drv, _ = make(upd)
    res = await drv.send_and_receive("x", timeout=60)
    assert res.status == MessageStatus.completed and res.latency_ms >= 8000


def test_selectors_have_fallback_chain():
    assert "[data-message-author-role='assistant'] .markdown" in SEL["assistant_text"]
    assert "article[data-turn='assistant'] .markdown" in SEL["assistant_text"]
    assert any(s.startswith("article[data-testid^='conversation-turn-']") for s in SEL["assistant_turn"])


# ======================================================================== v2.0.1: attribute'suz Turkce DOM
from app.drivers.chatgpt_driver import clean_reply  # noqa: E402
from app.drivers.probe import PlaywrightProbe  # noqa: E402


class DomFreeProbe(GPTProbe):
    """data-message-author-role / data-testid yok: yalniz reply_after_last_user (+ composer_idle) calisir."""

    def __init__(self, clock, update=None):
        super().__init__(clock, update)
        self.dom_text, self.dom_actions, self.idle = "", False, False

    async def count(self, key):
        if key in ("user_message", "user_bubble"):
            return self.user_count
        if key == "copy_button":
            return getattr(self, "copy_count", 0)
        return 0  # asistan seciciler hicbir sey bulamaz

    async def is_visible(self, key):
        if key == "composer_idle":
            return self.idle
        return await super().is_visible(key)

    async def reply_after_last_user(self, user_key):
        return {"found": True, "text": self.dom_text, "actions": self.dom_actions}


def make_free(update, **kw):
    clock = FakeClock()
    probe = DomFreeProbe(clock, update)
    return ChatGPTDriver(probe, SEL, clock=clock, sleep=clock.sleep, poll_interval=0.5, **kw), probe


REPLY = "Bu yanıt, attribute içermeyen yeni DOM'dan okundu."


def test_clean_reply_strips_labels_header_and_thinking_placeholder():
    assert clean_reply(f"Kopyala\nDüzenle\n12 saniye düşündü\n{REPLY}\nKopyala\nSesli oku\nGeri bildirim\nPaylaş") == REPLY
    assert clean_reply("Thought for 3 seconds\nAnswer\nCopy\nRead aloud") == "Answer"
    assert clean_reply("Düşünüyor…") == "" and clean_reply("Düşünme") == ""
    assert clean_reply("a\nKopyala\nb") == "a\nKopyala\nb"  # yanit ortasindaki satir korunur
    assert clean_reply("Yanıt\nChatGPT hata yapabilir. Önemli bilgileri kontrol edin.") == "Yanıt"


@pytest.mark.asyncio
async def test_domfree_reply_completes_with_end_signal_after_floor():
    def upd(p, t):
        p.stop = t < 1
        if t >= 1:
            p.dom_text = f"12 saniye düşündü\n{REPLY}\nKopyala\nSesli oku"
            p.dom_actions, p.idle = True, True
    drv, probe = make_free(upd)
    res = await drv.send_and_receive("selam", timeout=60)
    assert res.status == MessageStatus.completed and res.text == REPLY and probe.sent == 1
    assert res.latency_ms <= 3000  # Durdur kalkinca + bitis sinyali -> anında (sabitlik beklenmez)


@pytest.mark.asyncio
async def test_domfree_thinking_placeholder_is_not_a_reply():
    def upd(p, t):
        p.dom_text, p.idle = "Düşünüyor…", True
    drv, _ = make_free(upd)
    res = await drv.send_and_receive("x", timeout=10)
    assert res.status == MessageStatus.completion_uncertain and res.text == ""


@pytest.mark.asyncio
async def test_domfree_without_end_signal_completes_after_3s_stable():
    """Durdur yok, bitis sinyali yok: metin 3 sn sabit kalinca tamamlanir (30 sn beklenmez)."""
    def upd(p, t):
        p.dom_text = REPLY
    drv, _ = make_free(upd)
    res = await drv.send_and_receive("x", timeout=120)
    assert res.status == MessageStatus.completed and res.text == REPLY and 3000 <= res.latency_ms <= 5000


@pytest.mark.asyncio
async def test_domfree_composer_idle_alone_is_end_signal():
    def upd(p, t):
        p.dom_text, p.idle = REPLY, True  # aksiyon cubugu yok, yalniz 'Sesli iletisimi baslat' gorunur
    drv, _ = make_free(upd)
    res = await drv.send_and_receive("x", timeout=60)
    assert res.status == MessageStatus.completed and res.latency_ms < 6000


@pytest.mark.asyncio
async def test_domfree_stop_visible_blocks_completion():
    def upd(p, t):
        p.dom_text, p.idle, p.dom_actions = REPLY, True, True
        p.stop = t < 9
    drv, _ = make_free(upd)
    res = await drv.send_and_receive("x", timeout=60)
    assert res.status == MessageStatus.completed and res.latency_ms >= 9000


def test_selectors_v201_exact_lists():
    assert SEL["user_message"] == ["[class*='bg-user-message']", ".group\\/user-message", "[data-message-author-role='user']"]
    assert SEL["send_button"][:5] == ["button[aria-label='Gönder']", "button[aria-label*='Gönder' i]", "button[aria-label='Send prompt']",
                                      "button[aria-label*='Send' i]", "[data-testid='send-button']"]
    assert "form button[type='submit']" in SEL["send_button"][5:] and "div[contenteditable='true'] ~ * button" in SEL["send_button"][5:]
    assert SEL["stop_button"] == ["button[aria-label='Durdur']", "button[aria-label*='Durdur' i]", "button[aria-label='Stop streaming']",
                                  "button[aria-label*='Stop' i]", "[data-testid='stop-button']"]
    assert "button[aria-label='Sesli iletişimi başlat']" in SEL["composer_idle"]


# ---- gercek Chromium: Turkce ChatGPT DOM'u (data-message-author-role / data-testid YOK) ----
def _page_html(reply_block: str, stop: bool = False) -> str:
    return f"""<html><body><main>
<div class="thread">
  <div class="turn"><div class="group/user-message"><div class="bg-user-message">Önceki soru</div>
     <div><button aria-label="Kopyala"><svg width="12" height="12"></svg></button></div></div></div>
  <div class="turn"><div><div class="markdown">Eski cevap</div><div><button aria-label="Kopyala"><svg width="12" height="12"></svg></button><button aria-label="Sesli oku"><svg width="12" height="12"></svg></button></div></div></div>
  <div class="turn"><div class="group/user-message"><div class="bg-user-message">Son soru</div>
     <div style="display:none"><button aria-label="Kopyala"><svg width="12" height="12"></svg></button></div></div></div>
  {reply_block}
</div>
<div class="composer-wrap"><form><div contenteditable="true" role="textbox" class="ProseMirror"></div>
  <button aria-label="Düşünme">Düşünme</button>
  {'<button aria-label="Durdur">■</button>' if stop else '<button aria-label="Sesli iletişimi başlat">V</button>'}</form>
  <div>ChatGPT hata yapabilir. Önemli bilgileri kontrol edin.</div></div>
</main></body></html>"""


DONE_REPLY = """<div class="turn"><div><div>12 saniye düşündü</div><div class="markdown"><p>Merhaba!</p><p>İşte yanıt.</p></div>
<div><button aria-label="Kopyala"><svg width="12" height="12"></svg></button><button aria-label="Geri bildirim"><svg width="12" height="12"></svg></button><button aria-label="Sesli oku"><svg width="12" height="12"></svg></button><button aria-label="Paylaş"><svg width="12" height="12"></svg></button></div></div></div>"""


@pytest.fixture
async def chromium_page():
    pw = pytest.importorskip("playwright.async_api")
    p = await pw.async_playwright().start()
    try:
        browser = await p.chromium.launch()
    except Exception:
        await p.stop()
        pytest.skip("chromium yok")
    page = await browser.new_page()
    yield page
    await browser.close()
    await p.stop()


@pytest.mark.asyncio
async def test_real_dom_reads_reply_after_last_user_without_attributes(chromium_page):
    await chromium_page.set_content(_page_html(DONE_REPLY))
    probe = PlaywrightProbe(chromium_page, SEL)
    assert await probe.count("user_message") >= 2 and await probe.count("assistant_message") == 0
    r = await probe.reply_after_last_user("user_message")
    assert r["found"] and r["actions"] is True
    assert clean_reply(r["text"]) == "Merhaba!\n\nİşte yanıt."  # 'Eski cevap' ve etiketler YOK
    assert not await probe.is_visible("stop_button")  # 'Düşünme' modu butonu uretim gostergesi degil
    assert await probe.is_visible("composer_idle")


@pytest.mark.asyncio
async def test_real_dom_thinking_and_generating_states(chromium_page):
    probe = PlaywrightProbe(chromium_page, SEL)
    await chromium_page.set_content(_page_html('<div class="turn"><div>Düşünüyor…</div></div>', stop=True))
    r = await probe.reply_after_last_user("user_message")
    assert r["found"] and clean_reply(r["text"]) == "" and r["actions"] is False
    assert await probe.is_visible("stop_button") and not await probe.is_visible("composer_idle")
    await chromium_page.set_content(_page_html(""))  # kullanici mesaji var, yanit henuz yok
    r = await probe.reply_after_last_user("user_message")
    assert r["found"] and clean_reply(r["text"]) == ""


@pytest.mark.asyncio
async def test_real_probe_new_chat_navigates_to_clean_page_and_waits_for_input(chromium_page):
    await chromium_page.set_content(_page_html(DONE_REPLY))  # eski sohbet dolu
    probe = PlaywrightProbe(chromium_page, SEL)
    assert await probe.count("user_message") >= 2
    clean = "data:text/html,<main><div contenteditable='true' role='textbox' class='ProseMirror'></div></main>"
    assert await probe.new_chat(clean, timeout=10) is True
    assert await probe.count("user_message") == 0  # eski gecmis gitti
    assert await probe.new_chat("data:text/html,<p>girdi yok</p>", timeout=1.5) is False  # giris kutusu yoksa False


# ======================================================================== v2.0.3: cok turlu DOM izolasyonu
class TwoTurnProbe(DomFreeProbe):
    """1. tur sayfada tamam (bubble=1, Kopyala=1). Gonderimde yeni kullanici balonu eklenir (balon sayisi +1, ama
    '.group/user-message' mesaj basina 2 oge oldugundan 'user_message' sayaci +2 artar); yanit sonradan gelir."""

    OLD = "Birinci turun eski yanıtı, tamamlanmış."

    def __init__(self, clock, update=None):
        super().__init__(clock, update)
        self.user_count, self.copy_count = 1, 1
        self.dom_text, self.dom_actions, self.idle = self.OLD, True, True  # 1. turun yanit+aksiyon cubugu

    async def count(self, key):
        if key == "user_message":
            return self.user_count * 2
        return await super().count(key)

    async def click_send(self):
        self.sent += 1
        self.send_at = self.clock.t
        self.input = ""
        self.user_count += 1
        self.dom_text, self.dom_actions, self.idle = "", False, False  # yeni balondan sonra henuz bir sey yok
        self.stop = True
        return True


def make_two(update):
    clock = FakeClock()
    probe = TwoTurnProbe(clock, update)
    return ChatGPTDriver(probe, SEL, clock=clock, sleep=clock.sleep, poll_interval=0.5), probe


NEW = "İkinci turun yeni yanıtı: yalnızca bu metin dönmeli."


@pytest.mark.asyncio
async def test_second_turn_ignores_first_turn_reply_and_copy_button_until_own_copy_added():
    def upd(p, t):
        if 1 <= t:
            p.dom_text = NEW
        if t >= 3:
            p.stop = False            # uretim bitti; ama kendi 'Kopyala' butonu daha YOK (copy_count hala 1)
        if t >= 8:
            p.copy_count = 2          # 2. turun kendi Kopyala butonu DOM'a eklendi -> kesin bitis sinyali
    drv, probe = make_two(upd)
    res = await drv.send_and_receive("ikinci soru", timeout=60)
    assert res.status == MessageStatus.completed and res.text == NEW and TwoTurnProbe.OLD not in res.text
    assert res.latency_ms < 10_000  # eski turun Kopyala'si sinyal sayilmadi; 3 sn sabitlikle biter


@pytest.mark.asyncio
async def test_second_turn_does_not_complete_on_old_buttons_alone_uses_3s_stability():
    def upd(p, t):
        p.dom_text = NEW
        p.stop = False                 # kopya sayisi 1'de kaldi, composer dolu degil, aksiyon cubugu yok
    drv, _ = make_two(upd)
    res = await drv.send_and_receive("x", timeout=120)
    assert res.status == MessageStatus.completed and res.text == NEW and 3000 <= res.latency_ms <= 5000


@pytest.mark.asyncio
async def test_second_turn_composer_voice_button_back_is_end_signal():
    def upd(p, t):
        p.dom_text = NEW
        p.stop = t < 2
        p.idle = t >= 2                # 'Sesli iletisimi baslat' geri geldi
    drv, _ = make_two(upd)
    res = await drv.send_and_receive("x", timeout=60)
    assert res.status == MessageStatus.completed and res.text == NEW and res.latency_ms < 8000


@pytest.mark.asyncio
async def test_user_bubble_count_used_not_double_group_counter():
    """user_message (mesaj basina 2 oge) yerine user_bubble sayilir: dogrulama yalniz +1 balonla gecer."""
    clock = FakeClock()
    probe = TwoTurnProbe(clock)
    drv = ChatGPTDriver(probe, SEL, clock=clock, sleep=clock.sleep)
    assert await drv._user_count() == 1 and await probe.count("user_message") == 2


# ---- gercek Chromium: iki turlu sayfa, mesaj basina 2 '.group/user-message', iki ayri Kopyala/Sesli oku ----
TWO_TURNS = """<html><body><main><div class="thread">
 <div class="turn"><div class="group/user-message"><div class="group/user-message"><div class="bg-user-message">Soru 1</div></div></div></div>
 <div class="turn"><div><div class="markdown">Yanıt 1</div><div><button aria-label="Kopyala"><svg width="8" height="8"></svg></button><button aria-label="Sesli oku"><svg width="8" height="8"></svg></button></div></div></div>
 <div class="turn"><div class="group/user-message"><div class="group/user-message"><div class="bg-user-message">Soru 2</div></div></div></div>
 {second}
</div>
<form><div contenteditable="true" role="textbox" class="ProseMirror"></div><button aria-label="Sesli iletişimi başlat" type="button">V</button></form>
</main></body></html>"""
SECOND = """<div class="turn"><div><div class="markdown">Yanıt 2</div><div><button aria-label="Kopyala"><svg width="8" height="8"></svg></button><button aria-label="Sesli oku"><svg width="8" height="8"></svg></button></div></div></div>"""


@pytest.mark.asyncio
async def test_real_two_turn_dom_reads_only_last_reply_and_counts(chromium_page):
    probe = PlaywrightProbe(chromium_page, SEL)
    await chromium_page.set_content(TWO_TURNS.format(second=""))   # 2. tur gonderildi, yanit henuz yok
    assert await probe.count("user_bubble") == 2 and await probe.count("user_message") == 4  # 2 balon, 4 '.group/user-message'
    assert await probe.count("copy_button") == 1                    # yalniz 1. turun butonu
    r = await probe.reply_after_last_user("user_message")
    assert r["found"] and clean_reply(r["text"]) == "" and r["actions"] is False  # 1. turun 'Yanıt 1' metni OKUNMAZ
    await chromium_page.set_content(TWO_TURNS.format(second=SECOND))
    assert await probe.count("copy_button") == 2                    # copy_count + 1
    r = await probe.reply_after_last_user("user_message")
    assert clean_reply(r["text"]) == "Yanıt 2" and r["actions"] is True


FORM_PAGE = """<form id="f"><div contenteditable="true" role="textbox" class="ProseMirror" id="ed"></div>
 <button type="button" aria-label="Sesli iletişimi başlat" id="voice">V</button><button type="submit" id="sub" style="display:none">G</button></form><div id="log"></div>
<script>
const ed=document.getElementById('ed'),voice=document.getElementById('voice'),sub=document.getElementById('sub'),log=document.getElementById('log');
ed.addEventListener('input',()=>{const has=ed.innerText.trim().length>0; voice.style.display=has?'none':''; sub.style.display=has?'':'none';});
voice.addEventListener('click',()=>{log.textContent+='voice;';});
document.getElementById('f').addEventListener('submit',(e)=>{e.preventDefault();log.textContent+='submit;';ed.innerText='';sub.style.display='none';voice.style.display='';});
</script>"""


@pytest.mark.asyncio
async def test_real_send_uses_composer_submit_button_never_voice(chromium_page):
    """Gonder butonunun aria-label'i yok: 'form button[type=submit]' yedegi; sesli iletisim butonuna ASLA tiklanmaz."""
    await chromium_page.set_content(FORM_PAGE)
    probe = PlaywrightProbe(chromium_page, SEL)
    assert await probe._send_target() is None                      # yazmadan once yalniz sesli buton var -> hedef yok
    await probe.type_prompt("merhaba")
    assert await probe.click_send() is True
    assert await chromium_page.inner_text("#log") == "submit;"


# ======================================================================== kurşun geçirmez bitis (4 senaryo)
LONG = "Bu, ChatGPT'nin urettigi yeterince uzun ve anlamli bir yanit metnidir."


@pytest.mark.asyncio
async def test_stop_button_disappearing_ends_immediately():
    """Durdur kalkar + composer'da Sesli geri gelir + >=15 karakter -> sabitlik beklemeden biter."""
    def upd(p, t):
        p.dom_text = LONG
        p.stop = t < 2
        p.idle = t >= 2
    drv, _ = make_free(upd)
    res = await drv.send_and_receive("x", timeout=60)
    assert res.status == MessageStatus.completed and res.text == LONG
    assert res.latency_ms < 2500  # 2.5/3 sn sabitlik kilidi beklenmedi


@pytest.mark.asyncio
async def test_short_text_under_15_chars_not_instant_done():
    def upd(p, t):
        p.dom_text, p.idle, p.stop = "Kısa yanıt", True, False
    drv, _ = make_free(upd)
    res = await drv.send_and_receive("x", timeout=60)
    assert res.status == MessageStatus.completed and res.latency_ms >= 3000  # <15 karakter: anında bitmez


@pytest.mark.asyncio
async def test_thinking_header_and_answer_block_read_together(chromium_page):
    """'X saniye düşündü' özeti (kapalı) + altındaki asıl yanıt ayrı kardeş bloklar: ikisi de okunur, başlık ayıklanır."""
    html = _page_html(
        '<div class="turn"><details><summary>12 saniye düşündü</summary></details></div>'
        '<div class="turn"><div class="markdown"><p>Asıl yanıt burada.</p></div>'
        '<div><button aria-label="Kopyala"><svg width="8" height="8"></svg></button></div></div>')
    await chromium_page.set_content(html)
    probe = PlaywrightProbe(chromium_page, SEL)
    r = await probe.reply_after_last_user("user_message")
    assert "düşündü" in r["text"] and "Asıl yanıt burada." in r["text"]
    assert clean_reply(r["text"]) == "Asıl yanıt burada."


@pytest.mark.asyncio
async def test_thinking_header_block_with_answer_in_driver():
    def upd(p, t):
        p.dom_text = f"12 saniye düşündü\n{LONG}"
        p.stop, p.idle = t < 1, t >= 1
    drv, _ = make_free(upd)
    res = await drv.send_and_receive("x", timeout=60)
    assert res.status == MessageStatus.completed and res.text == LONG


@pytest.mark.asyncio
async def test_stable_text_3s_without_stop_completes_without_other_signals():
    """Bitis sinyali (Sesli/Kopyala) yok, Durdur yok: metin 3.0 sn degismediyse biter."""
    def upd(p, t):
        p.dom_text = LONG
    drv, _ = make_free(upd)
    res = await drv.send_and_receive("x", timeout=60)
    assert res.status == MessageStatus.completed and res.text == LONG
    assert 3000 <= res.latency_ms <= 4500


@pytest.mark.asyncio
async def test_growing_text_does_not_trigger_stability_fallback():
    def upd(p, t):
        p.dom_text = LONG + "x" * (int(t * 2) + 1)   # her poll'da 1 karakter uzar
        p.stop = t < 12
    drv, _ = make_free(upd)
    res = await drv.send_and_receive("x", timeout=60)
    assert res.status == MessageStatus.completed and res.latency_ms >= 12_000


@pytest.mark.asyncio
async def test_timeout_recovers_visible_text_instead_of_failing():
    """Durdur takili + metin surekli degisiyor: zaman asiminda ekrandaki >30 karakter yanit kurtarilir."""
    def upd(p, t):
        p.stop = True
        p.dom_text = LONG + "." * int(t)
    drv, _ = make_free(upd)
    res = await drv.send_and_receive("x", timeout=10)
    assert res.status == MessageStatus.completed and res.text.startswith(LONG) and len(res.text) > 30
    assert "zaman asimi" in (res.error_detail or "")


@pytest.mark.asyncio
async def test_timeout_with_zero_chars_still_errors():
    def upd(p, t):
        p.stop, p.dom_text = True, ""
    drv, _ = make_free(upd)
    res = await drv.send_and_receive("x", timeout=10)
    assert res.status == MessageStatus.completion_uncertain and res.text == ""
