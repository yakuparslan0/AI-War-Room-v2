import json
from pathlib import Path

import pytest

from app.drivers.claude_driver import ClaudeDriver
from app.drivers.gemini_driver import GeminiDriver
from app.models import MessageStatus

SELECTORS = json.loads((Path(__file__).parent.parent / "config" / "selectors.json").read_text(encoding="utf-8"))


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.on_tick = None

    def __call__(self):
        return self.t

    async def sleep(self, s):
        self.t += s
        if self.on_tick:
            self.on_tick(self.t)


class FakeProbe:
    """Zamana bagli senaryo: update(probe, t_since_send)."""

    def __init__(self, clock, update=None, bubble=True):
        self.clock, self.update, self.bubble = clock, update, bubble
        self.user_count = self.asst_count = 0
        self.html = ""
        self.stop = self.loading = self.captcha = False
        self.send_enabled = True
        self.input = ""
        self.notice = ""
        self._url = "https://claude.ai/chat/abc"
        self.sent = 0
        self.typed: list[str] = []
        self.send_at = None
        self.fail_type = False
        clock.on_tick = self._tick

    def _tick(self, t):
        if self.send_at is not None and self.update:
            self.update(self, t - self.send_at)

    async def count(self, key):
        return self.user_count if key == "user_message" else self.asst_count

    async def last_html(self, key):
        return self.html if self.asst_count else None

    async def is_visible(self, key):
        return {"stop_button": self.stop, "loading": self.loading, "captcha": self.captcha}.get(key, False)

    async def is_enabled(self, key):
        return self.send_enabled

    async def input_text(self):
        return self.input

    async def notice_text(self):
        return self.notice

    async def url(self):
        return self._url

    async def type_prompt(self, text):
        if self.fail_type:
            raise RuntimeError("secici yok")
        self.typed.append(text)
        self.input = text

    async def click_send(self):
        self.sent += 1
        self.send_at = self.clock.t
        self.input = ""
        if self.bubble:
            self.user_count += 1
        return True


def make(update=None, bubble=True, cls=ClaudeDriver, **kw):
    clock = FakeClock()
    probe = FakeProbe(clock, update, bubble)
    sel = SELECTORS["claude" if cls is ClaudeDriver else "gemini"]
    kw.setdefault("stable_seconds", 1.5)
    drv = cls(probe, sel, clock=clock, sleep=clock.sleep, poll_interval=0.5, **kw)
    return drv, probe


def streaming(t_start=1.0, t_end=2.5, final="<p>Merhaba <strong>dünya</strong></p>"):
    def upd(p, t):
        if t >= t_start and p.asst_count == 0:
            p.asst_count = 1
            p.html = "<p>Merha</p>"
            p.stop = True
        if t >= (t_start + t_end) / 2:
            p.html = "<p>Merhaba</p>" if t < t_end else final
        if t >= t_end:
            p.stop = False
    return upd


async def test_happy_path_completed_after_stable_window():
    drv, p = make(streaming())
    r = await drv.send_and_receive("selam", timeout=60)
    assert r.status == MessageStatus.completed
    assert r.text == "Merhaba **dünya**"
    assert p.sent == 1 and p.typed == ["selam"]
    assert 4000 <= r.latency_ms < 5000  # son degisim (2.5 sn) + 1.5 sn sabitlik; 3 sn degil


async def test_code_block_preserved_in_result():
    html = '<p>Kod:</p><pre><code class="language-python">print(1)\n</code></pre>'
    drv, _ = make(streaming(final=html))
    r = await drv.send_and_receive("x", timeout=60)
    assert r.status == MessageStatus.completed
    assert "```python\nprint(1)\n```" in r.text


async def test_gemini_driver_same_flow():
    drv, p = make(streaming(), cls=GeminiDriver)
    r = await drv.send_and_receive("x", timeout=60)
    assert r.status == MessageStatus.completed and drv.provider == "gemini"


async def test_no_user_bubble_is_send_uncertain_and_never_resent():
    drv, p = make(bubble=False)
    r = await drv.send_and_receive("x", timeout=60)
    assert r.status == MessageStatus.send_uncertain
    assert p.sent == 1  # tekrar gonderim yok


async def test_type_failure_is_send_uncertain():
    drv, p = make()
    p.fail_type = True
    r = await drv.send_and_receive("x")
    assert r.status == MessageStatus.send_uncertain and p.sent == 0


async def test_text_still_changing_at_timeout_is_accepted_not_uncertain():
    """Gercek yanit varsa sure dolunca bekletme yok: completed + uyari notu."""
    def upd(p, t):
        p.asst_count = 1
        p.html = f"<p>sürekli değişen {int(t * 10)}</p>"
    drv, _ = make(upd)
    r = await drv.send_and_receive("x", timeout=20)
    assert r.status == MessageStatus.completed and r.text.startswith("sürekli")
    assert "zaman asimi" in r.error_detail and "eksik olabilir" in r.error_detail


async def test_html_noise_does_not_prevent_completion():
    """Kok neden: animasyon/durum ogeleri ham HTML'i surekli degistirir; sabitlik METIN uzerinden olculur."""
    def upd(p, t):
        p.asst_count = 1
        p.html = f'<div class="x ng-tns-c{int(t * 7)} anim-{int(t * 3)}" data-t="{t}"><p>Sabit metin</p><span class="sr-only">{t}</span></div>'
    drv, _ = make(upd)
    r = await drv.send_and_receive("x", timeout=60)
    assert r.status == MessageStatus.completed and r.text == "Sabit metin"
    assert r.latency_ms < 5000 and r.error_detail is None


REPLY = "<p>Bu, tamamlanmis ve anlamli bir yanit metnidir: HC-SR04 icin 5V besleme.</p>"  # >= 20 karakter


async def test_stuck_loading_indicator_alone_completes_after_4_5_seconds():
    """Gemini/Claude: yanit bitti ama aria-busy / data-is-streaming takili. Durdur butonu YOK -> ~4.5 sn'de tamam (30 sn degil)."""
    def upd(p, t):
        p.asst_count = 1
        p.html = REPLY
        p.loading = True     # sonsuza kadar takili
    drv, p = make(upd)
    r = await drv.send_and_receive("x", timeout=180)
    assert r.status == MessageStatus.completed and r.error_detail is None   # uyari gurultusu yok
    assert 4500 <= r.latency_ms < 6000 and r.text.startswith("Bu, tamamlanmis")


async def test_default_indicator_wait_is_4_5s_not_30s_and_stop_wait_stays_30s():
    drv, _ = make()
    assert drv.indicator_stuck_seconds == 4.5 and drv.stop_stuck_seconds == 30.0 and drv.min_meaningful_chars == 20


async def test_visible_stop_button_keeps_waiting_even_if_loading_is_stale():
    """Durdur butonu gorunuyorsa uretim gercektir: metin sabit olsa bile 4.5 sn'de KESILMEZ (uzun duraksama)."""
    def upd(p, t):
        p.asst_count = 1
        p.html = REPLY
        p.stop = True
        p.loading = True
    drv, _ = make(upd, stop_stuck_seconds=12.0)
    r = await drv.send_and_receive("x", timeout=180)
    assert r.status == MessageStatus.completed and "durdur butonu" in r.error_detail
    assert 12000 <= r.latency_ms < 14000


async def test_pause_in_the_middle_of_a_real_generation_is_not_cut_short():
    """Metin 4 sn duraksar ama durdur butonu gorunur; sonra devam eder -> tum metin alinir."""
    def upd(p, t):
        p.asst_count = 1
        p.stop = t < 9
        p.html = "<p>Ilk bolum, yeterince uzun bir metin parcasi burada.</p>" if t < 7 else \
                 "<p>Ilk bolum, yeterince uzun bir metin parcasi burada.</p><p>Ikinci bolum duraksamadan sonra geldi.</p>"
    drv, _ = make(upd)
    r = await drv.send_and_receive("x", timeout=60)
    assert r.status == MessageStatus.completed and "Ikinci bolum" in r.text and r.error_detail is None


async def test_stop_button_disappearing_first_then_stale_loading_completes_quickly():
    def upd(p, t):
        p.asst_count = 1
        p.html = REPLY
        p.stop = t < 3
        p.loading = True
    drv, _ = make(upd)
    r = await drv.send_and_receive("x", timeout=60)
    assert r.status == MessageStatus.completed and r.error_detail is None
    assert 4500 <= r.latency_ms < 6500


async def test_too_short_text_does_not_trigger_the_stale_shortcut():
    """Anlamli metin yoksa (ornegin dusunme asamasinda kisa durum metni) gosterge bekletir; kisayol devreye girmez."""
    def upd(p, t):
        p.asst_count = 1
        p.html = "<p>Dusunuyor</p>"   # 10 karakter
        p.loading = True
    drv, _ = make(upd)
    r = await drv.send_and_receive("x", timeout=20)
    assert r.latency_ms >= 20000 and "zaman asimi" in r.error_detail          # kisayol yok: sure dolunca kabul


async def test_loading_indicator_delays_completion_until_it_disappears():
    """Gosterge 4.5 sn'den ONCE kayboluyorsa normal yol: kayboldugu an (metin zaten sabit) biter."""
    def upd(p, t):
        p.asst_count = 1
        p.html = REPLY
        p.loading = t < 3
    drv, _ = make(upd)
    r = await drv.send_and_receive("x", timeout=60)
    assert r.status == MessageStatus.completed and r.error_detail is None
    assert 3000 <= r.latency_ms < 4000


async def test_text_still_growing_resets_the_stale_timer():
    """Metin buyudukce sayac sifirlanir: akis suren yanit (loading takili) ortasinda kesilmez."""
    def upd(p, t):
        p.asst_count = 1
        p.loading = True
        p.html = "<p>" + "kelime " * (6 + int(t) * 3) + "</p>" if t < 10 else "<p>" + "kelime " * 36 + "</p>"
    drv, _ = make(upd)
    r = await drv.send_and_receive("x", timeout=60)
    assert r.status == MessageStatus.completed and r.text.count("kelime") == 36   # son haline kadar beklendi
    assert 14500 <= r.latency_ms < 16500                                           # son degisim ~10 sn + 4.5 sn


async def test_progress_callback_streams_partial_markdown():
    chunks = []

    async def cb(text):
        chunks.append(text)

    drv, _ = make(streaming(t_start=1.0, t_end=3.0))
    r = await drv.send_and_receive("x", timeout=60, on_progress=cb)
    assert r.status == MessageStatus.completed
    assert chunks[0] == "Merha" and chunks[-1] == r.text == "Merhaba **dünya**"
    assert len(chunks) == len(set(chunks)) >= 3  # yalniz degisimde, tekrar yok


async def test_progress_callback_error_does_not_break_reading():
    async def bad(text):
        raise RuntimeError("ws koptu")

    drv, _ = make(streaming())
    assert (await drv.send_and_receive("x", timeout=60, on_progress=bad)).status == MessageStatus.completed


async def test_no_assistant_node_is_completion_uncertain():
    drv, _ = make()
    r = await drv.send_and_receive("x", timeout=10)
    assert r.status == MessageStatus.completion_uncertain and "olusmadi" in r.error_detail


async def test_send_button_and_composer_state_are_ignored():
    """Gonder butonu/giris kutusu durumu bitis icin bekletici degil."""
    def upd(p, t):
        p.asst_count = 1
        p.html = "<p>sabit</p>"
        p.send_enabled = False
        p.input = "kutuda artik metin var"
    drv, _ = make(upd)
    r = await drv.send_and_receive("x", timeout=15)
    assert r.status == MessageStatus.completed and r.error_detail is None and r.latency_ms < 3000


async def test_disabled_send_with_empty_input_counts_as_ready():
    def upd(p, t):
        p.asst_count = 1
        p.html = "<p>bitti</p>"
        p.send_enabled = False  # bos kutuda pasif buton = bosta
    drv, _ = make(upd)
    assert (await drv.send_and_receive("x", timeout=30)).status == MessageStatus.completed


async def test_empty_response_not_completed():
    def upd(p, t):
        p.asst_count = 1
        p.html = ""
    drv, _ = make(upd)
    assert (await drv.send_and_receive("x", timeout=15)).status == MessageStatus.completion_uncertain


async def test_pre_send_rate_limit():
    drv, p = make()
    p.notice = "You've reached your usage limit for today"
    r = await drv.send_and_receive("x")
    assert r.rate_limited and p.sent == 0


async def test_pre_send_captcha_and_login_url_blocked():
    drv, p = make()
    p.captcha = True
    r = await drv.send_and_receive("x")
    assert r.blocked and p.sent == 0
    drv, p = make()
    p._url = "https://claude.ai/login?x=1"
    r = await drv.send_and_receive("x")
    assert r.blocked and "url" in r.error_detail and p.sent == 0


async def test_blocked_text_in_notice():
    drv, p = make()
    p.notice = "Your Session Expired, please log in"  # buyuk/kucuk harf duyarsiz
    r = await drv.send_and_receive("x")
    assert r.blocked and p.sent == 0
    drv, p = make()
    p.notice = "Rastgele zararsiz bildirim"
    assert not (await drv.send_and_receive("x", timeout=3)).blocked


async def test_post_send_rate_limit_reported_without_resend():
    def upd(p, t):
        if t >= 1:
            p.asst_count = 1
            p.html = "<p>kısmi</p>"
        if t >= 2:
            p.notice = "Rate limit exceeded, too many messages"
    drv, p = make(upd)
    r = await drv.send_and_receive("x", timeout=30)
    assert r.rate_limited and r.status == MessageStatus.failed and p.sent == 1 and r.text == "kısmi"


async def test_post_send_captcha_is_uncertain_not_blocked():
    def upd(p, t):
        if t >= 1:
            p.captcha = True
    drv, p = make(upd)
    r = await drv.send_and_receive("x", timeout=30)
    assert r.status == MessageStatus.completion_uncertain and not r.blocked and p.sent == 1


async def test_assistant_text_mentioning_limit_is_not_a_rate_limit():
    # yanit govdesi 'rate limit' dese de bildirim alani bos oldugu surece kota sayilmaz
    drv, _ = make(streaming(final="<p>API rate limit hakkında: usage limit nedir?</p>"))
    assert (await drv.send_and_receive("x", timeout=60)).status == MessageStatus.completed


@pytest.mark.parametrize("prov", ["gemini", "claude"])
def test_selectors_json_complete(prov):
    s = SELECTORS[prov]
    for key in ("input", "send_button", "stop_button", "user_message", "assistant_message", "notice",
                "captcha", "rate_limit_text", "blocked_text", "blocked_url_patterns"):
        assert isinstance(s[key], list) and s[key], f"{prov}.{key}"
