"""new_chat sonrasi gonderilmeden kalan mesaj: ikinci gonderim yedegi, odak ve bekleme."""
import json
from pathlib import Path

import pytest

from app.drivers.chatgpt_driver import ChatGPTDriver
from app.drivers.gemini_driver import GeminiDriver
from app.models import MessageStatus
from tests.test_drivers import FakeClock, FakeProbe

SEL = json.loads((Path(__file__).parent.parent / "config" / "selectors.json").read_text(encoding="utf-8"))


class StuckProbe(FakeProbe):
    """Ilk `ignore` tiklama giris kutusunu dolu birakir ve balon olusturmaz (yeni sohbet sonrasi yutulan tiklama)."""

    def __init__(self, clock, ignore=1, clear_input_when_ignored=False):
        super().__init__(clock)
        self.ignore, self.clear_when_ignored = ignore, clear_input_when_ignored
        self.sends = 0

    async def click_send(self):
        self.sends += 1
        self.send_at = self.clock.t
        if self.sends <= self.ignore:
            if self.clear_when_ignored:
                self.input = ""
            return True  # tetiklendi ama hicbir sey olmadi
        self.input = ""
        self.user_count += 1
        self.asst_count, self.html = 1, "<p>Yanıt metni burada, yeterince uzun.</p>"
        return True


def make(cls=GeminiDriver, key="gemini", **probe_kw):
    clock = FakeClock()
    probe = StuckProbe(clock, **probe_kw)
    return cls(probe, SEL[key], clock=clock, sleep=clock.sleep, poll_interval=0.5), probe, clock


@pytest.mark.asyncio
async def test_unsent_message_is_retriggered_once_after_1_5s_when_input_still_filled():
    drv, probe, _ = make()
    res = await drv.send_and_receive("selam", timeout=60)
    assert probe.sends == 2 and probe.typed == ["selam"]  # tek yazma, iki tetikleme
    assert res.status == MessageStatus.completed and "Yanıt" in res.text


@pytest.mark.asyncio
async def test_no_retry_when_input_was_cleared_message_may_have_been_sent():
    drv, probe, _ = make(clear_input_when_ignored=True)
    res = await drv.send_and_receive("selam", timeout=60)
    assert probe.sends == 1  # kutu bos: tekrar gonderim YOK (cift mesaj riski)
    assert res.status == MessageStatus.send_uncertain


@pytest.mark.asyncio
async def test_retry_happens_only_once_and_not_before_1_5s():
    drv, probe, clock = make(ignore=99)
    res = await drv.send_and_receive("selam", timeout=60)
    assert probe.sends == 2 and res.status == MessageStatus.send_uncertain
    assert res.latency_ms >= 10_000  # dogrulama suresi dolana kadar bekledi


@pytest.mark.asyncio
async def test_normal_send_has_no_retry():
    drv, probe, _ = make(ignore=0)
    res = await drv.send_and_receive("selam", timeout=60)
    assert probe.sends == 1 and res.status == MessageStatus.completed


@pytest.mark.asyncio
async def test_new_chat_waits_then_focuses_input():
    clock = FakeClock()
    calls = []

    class P:
        async def new_chat(self, url):
            calls.append(("nav", url, clock.t))
            return True

        async def focus_input(self):
            calls.append(("focus", clock.t))
            return True
    drv = ChatGPTDriver(P(), SEL["chatgpt"], clock=clock, sleep=clock.sleep)
    assert await drv.new_chat() is True
    assert [c[0] for c in calls] == ["nav", "focus"] and calls[1][1] - calls[0][2] >= 0.5  # 500-800 ms oturma bekleme
    gem = GeminiDriver(P(), SEL["gemini"], clock=clock, sleep=clock.sleep)
    assert await gem.new_chat() is True


def test_gemini_send_button_selectors_include_requested_ones():
    sb = SEL["gemini"]["send_button"]
    for s in ("button[aria-label*='send message' i]", "button[aria-label*='Send' i]", "button.send-button"):
        assert s in sb
    assert any("gönder" in x.lower() for x in sb)


# ---- gercek Chromium: tiklama / Enter / Ctrl+Enter yedegi ----
from app.drivers.probe import PlaywrightProbe  # noqa: E402

GEM_SEL = SEL["gemini"]


@pytest.fixture
async def page():
    pw = pytest.importorskip("playwright.async_api")
    p = await pw.async_playwright().start()
    try:
        browser = await p.chromium.launch()
    except Exception:
        await p.stop()
        pytest.skip("chromium yok")
    pg = await browser.new_page()
    yield pg
    await browser.close()
    await p.stop()


PAGE = """<rich-textarea><div class="ql-editor" contenteditable="true" role="textbox" id="ed"></div></rich-textarea>
<div class="send-button-container"><button aria-label="Mesaj gönder" id="send" disabled>G</button></div>
<div id="log"></div>
<script>
const ed=document.getElementById('ed'), send=document.getElementById('send'), log=document.getElementById('log');
ed.addEventListener('input',()=>{ send.disabled = MODE.enable ? !ed.innerText.trim() : true; });
function submit(how){ if(!ed.innerText.trim()) return; log.textContent += how+';'; ed.innerText=''; send.disabled=true; }
send.addEventListener('click',()=>submit('click'));
ed.addEventListener('keydown',e=>{ if(e.key==='Enter'){ if(MODE.enter && !e.ctrlKey) {e.preventDefault(); submit('enter');} else if(MODE.ctrl && e.ctrlKey){e.preventDefault(); submit('ctrl');} else if(!e.ctrlKey){ /* satir ekler */ } }});
</script>"""


async def _setup(page, enable, enter, ctrl):
    await page.set_content(f"<script>var MODE={json.dumps({'enable': enable, 'enter': enter, 'ctrl': ctrl})}</script>" + PAGE)
    probe = PlaywrightProbe(page, GEM_SEL)
    await probe.type_prompt("merhaba")
    return probe


@pytest.mark.asyncio
async def test_real_click_waits_for_button_to_become_enabled(page):
    probe = await _setup(page, enable=True, enter=False, ctrl=False)
    assert await probe.click_send() is True
    assert (await page.inner_text("#log")) == "click;"


@pytest.mark.asyncio
async def test_real_falls_back_to_enter_when_button_stays_disabled(page):
    probe = await _setup(page, enable=False, enter=True, ctrl=False)
    assert await probe.click_send(wait_enabled=0.5) is True
    assert (await page.inner_text("#log")) == "enter;"


@pytest.mark.asyncio
async def test_real_falls_back_to_ctrl_enter_when_enter_does_not_submit(page):
    probe = await _setup(page, enable=False, enter=False, ctrl=True)
    assert await probe.click_send(wait_enabled=0.5) is True
    assert (await page.inner_text("#log")) == "ctrl;"


@pytest.mark.asyncio
async def test_real_focus_input_focuses_editor(page):
    await page.set_content("<script>var MODE={}</script>" + PAGE)
    probe = PlaywrightProbe(page, GEM_SEL)
    assert await probe.focus_input() is True
    assert await page.evaluate("document.activeElement.id") == "ed"
