"""Tartisma dongusu: durum makinesi, yakinsama kontrolu, kesme (durdur/araya gir/devam)."""
from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import aiosqlite

from app.drivers.base_driver import BaseWebAgent
from app.engine.context_builder import (
    IMPL_MARKER, agent_name, build_agent_prompt, build_fallback_implementation_prompt, build_meeting_summary,
    build_transfer, decision_part_of_partial, is_converged, split_decision)
from app.engine.roles import resolve_role
from app.engine.lock_manager import TabLockManager
from app.models import DriverResult, MessageStatus, RunMode, RunStatus

DEFAULT_ROUNDS = 2
MAX_ROUNDS = 4
CONVERGENCE_NOTE = "Modeller ortak noktada yakınsadı / tekrar başladı"
SYNTHESIS_PROMPT = (
    "Her iki ajanın tüm argümanlarını sentezleyerek, toplam 250 kelimeyi geçmeyen bir Ortak Karar yaz. "
    "Yalnızca şu 3 kısa bölümü kullan: (1) Nihai Karar & Gerekçe: 3-4 satır; "
    "(2) Uygulama Adımları: en fazla 4-5 net madde; (3) Kritik Risk & Önlem: en fazla 2-3 madde. "
    "Giriş, kapanış veya başka bölüm ekleme. "
    f"Ardından yeni bir satıra tam olarak {IMPL_MARKER} yaz ve bunun altına, Claude Code'un yerel proje klasöründe "
    "çalıştıracağı, dosya/kod odaklı hazır bir uygulama promptu yaz (en fazla 300 kelime): hangi dosyalar "
    "oluşturulacak/değiştirilecek, adım adım görevler, doğrulama komutları ve kabul kriterleri."
)
_MENTION_RE = re.compile(r"@(\w+)", re.UNICODE)

DEFAULT_CONFIG: dict[str, Any] = {
    "defaults": {"cooldown_seconds": 5, "timeout_seconds": 180, "max_transfer_chars": 1100},
    "providers": {},
}


def load_config(path: str | Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


@dataclass
class _Agent:
    id: int
    room_id: int
    provider: str
    role_name: str
    system_prompt: str
    provider_state: str
    role_key: str = "custom"


@dataclass
class _Control:
    resume_event: asyncio.Event = field(default_factory=asyncio.Event)
    stop: bool = False
    pause: bool = False
    accept_uncertain: bool = False
    interjects: list[str] = field(default_factory=list)
    task: asyncio.Task | None = None


class Orchestrator:
    def __init__(
        self,
        db: aiosqlite.Connection,
        drivers: dict[str, BaseWebAgent],
        locks: TabLockManager | None = None,
        config: dict[str, Any] | None = None,
        broadcast: Callable[[str, dict], Awaitable[None]] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.db = db
        self.drivers = drivers
        self.locks = locks or TabLockManager()
        self.config = config or DEFAULT_CONFIG
        self._broadcast = broadcast
        self._sleep = sleep
        self._clock = clock
        self._controls: dict[str, _Control] = {}
        self._last_call: dict[str, float] = {}
        self._run_room: dict[str, int] = {}

    # ---------- yapilandirma ----------
    def _cfg(self, provider: str, key: str) -> Any:
        p = self.config.get("providers", {}).get(provider, {})
        return p.get(key, self.config.get("defaults", {}).get(key, DEFAULT_CONFIG["defaults"].get(key)))

    # ---------- dis API ----------
    async def start_run(
        self, room_id: int, user_prompt: str, mode: RunMode = RunMode.sequential, max_rounds: int | None = None
    ) -> str:
        if mode == RunMode.sequential:
            rounds = 1
        elif mode == RunMode.targeted:
            rounds = 1
        else:
            rounds = max(1, min(max_rounds or DEFAULT_ROUNDS, MAX_ROUNDS))
        run_id = str(uuid.uuid4())
        await self.db.execute(
            "INSERT INTO runs (id, room_id, mode, max_rounds, current_round, status) VALUES (?,?,?,?,0,?)",
            (run_id, room_id, mode.value, rounds, RunStatus.running.value),
        )
        await self.db.commit()
        ctl = _Control()
        self._controls[run_id] = ctl
        self._run_room[run_id] = room_id
        ctl.task = asyncio.create_task(self._run(run_id, room_id, user_prompt, mode, rounds, ctl))
        return run_id

    async def wait(self, run_id: str) -> None:
        task = self._controls[run_id].task
        if task:
            await task

    def is_active(self, run_id: str) -> bool:
        ctl = self._controls.get(run_id)
        return bool(ctl and ctl.task and not ctl.task.done())

    def has_run(self, run_id: str) -> bool:
        return run_id in self._controls

    def forget_room(self, room_id: int) -> None:
        """Silinen odanin BITMIS calismalarina ait bellek kayitlarini birakir (aktif calisma varsa dokunmaz)."""
        for run_id in [r for r, rid in self._run_room.items() if rid == room_id]:
            if not self.is_active(run_id):
                self._controls.pop(run_id, None)
                self._run_room.pop(run_id, None)

    async def shutdown(self) -> None:
        for ctl in self._controls.values():
            if ctl.task and not ctl.task.done():
                ctl.stop = True
                ctl.resume_event.set()
        tasks = [c.task for c in self._controls.values() if c.task]
        if tasks:
            await asyncio.wait(tasks, timeout=5)

    def pause(self, run_id: str) -> None:
        ctl = self._controls[run_id]
        ctl.pause = True
        ctl.resume_event.clear()

    def resume(self, run_id: str, accept_uncertain: bool = False) -> None:
        ctl = self._controls[run_id]
        ctl.pause = False
        ctl.accept_uncertain = accept_uncertain
        ctl.resume_event.set()

    def stop(self, run_id: str) -> None:
        """Mevcut surucu cagrisi bitirilir (yari kalan sekme islemi kesilmez), sonra durur."""
        ctl = self._controls[run_id]
        ctl.stop = True
        ctl.resume_event.set()

    def interject(self, run_id: str, text: str) -> None:
        """Kullanici mesaji bir sonraki tur baslangicinda tartismaya girer."""
        self._controls[run_id].interjects.append(text)

    # ---------- DB yardimcilari ----------
    async def _emit(self, event: str, data: dict) -> None:
        if self._broadcast:
            try:
                await self._broadcast(event, data)
            except Exception:
                pass

    async def _set_run(self, run_id: str, status: RunStatus, **extra: Any) -> None:
        sets, vals = ["status=?"], [status.value]
        if status in (RunStatus.completed, RunStatus.aborted, RunStatus.error):
            sets.append("ended_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')")
        for k, v in extra.items():
            sets.append(f"{k}=?")
            vals.append(v)
        await self.db.execute(f"UPDATE runs SET {', '.join(sets)} WHERE id=?", (*vals, run_id))
        await self.db.commit()
        await self._emit("run_status", {"run_id": run_id, "room_id": self._run_room.get(run_id), "status": status.value})

    async def _add_message(
        self, run_id: str, room_id: int, round_no: int, sender: str, status: MessageStatus,
        raw: str = "", target: str | None = None, injected: str | None = None, kind: str = "normal",
    ) -> str:
        mid = str(uuid.uuid4())
        await self.db.execute(
            "INSERT INTO messages (id, run_id, room_id, round_number, sender_type, target_agent, "
            "raw_content, injected_prompt, status, kind) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (mid, run_id, room_id, round_no, sender, target, raw, injected, status.value, kind),
        )
        await self.db.commit()
        await self._emit("message", {
            "id": mid, "run_id": run_id, "room_id": room_id, "round_number": round_no, "sender_type": sender,
            "target_agent": target, "raw_content": raw, "status": status.value, "kind": kind,
            "summary_content": None, "error_detail": None, "latency_ms": None,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        return mid

    async def _update_message(self, mid: str, **cols: Any) -> None:
        keys = list(cols)
        await self.db.execute(
            f"UPDATE messages SET {', '.join(k + '=?' for k in keys)} WHERE id=?",
            (*[cols[k] for k in keys], mid),
        )
        await self.db.commit()
        await self._emit("message_update", {"id": mid, **cols})

    async def _load_agents(self, room_id: int) -> list[_Agent]:
        cur = await self.db.execute(
            "SELECT id, room_id, provider, role_name, system_prompt, provider_state, role_key FROM room_agents "
            "WHERE room_id=? AND is_active=1 ORDER BY turn_order, id", (room_id,),
        )
        return [_Agent(**dict(r)) for r in await cur.fetchall()]

    async def _set_provider_state(self, agent: _Agent, state: str) -> None:
        agent.provider_state = state
        await self.db.execute("UPDATE room_agents SET provider_state=? WHERE id=?", (state, agent.id))
        await self.db.commit()
        await self._emit("agent_state", {"room_id": agent.room_id, "provider": agent.provider, "state": state})

    # ---------- hedefleme ----------
    @staticmethod
    def resolve_targets(prompt: str, agents: list[_Agent]) -> list[_Agent]:
        names = {m.lower() for m in _MENTION_RE.findall(prompt)}
        return [a for a in agents if a.provider in names or (a.role_name and a.role_name.lower() in names)]

    # ---------- kontrol noktasi ----------
    async def _checkpoint(self, run_id: str, room_id: int, round_no: int, ctl: _Control, history: list[dict]) -> bool:
        """False donerse calisma durdurulmustur."""
        if ctl.pause and not ctl.stop:
            await self._set_run(run_id, RunStatus.paused)
            await ctl.resume_event.wait()
            if not ctl.stop:
                await self._set_run(run_id, RunStatus.running)
        if ctl.stop:
            return False
        while ctl.interjects:
            text = ctl.interjects.pop(0)
            await self._add_message(run_id, room_id, round_no, "user", MessageStatus.completed, raw=text)
            history.append({"type": "user", "text": text})
        return True

    async def _wait_for_user(self, run_id: str, ctl: _Control) -> bool:
        """waiting_for_user: resume() veya stop() bekler. False = durduruldu."""
        ctl.resume_event.clear()
        await self._set_run(run_id, RunStatus.waiting_for_user)
        await ctl.resume_event.wait()
        if ctl.stop:
            return False
        await self._set_run(run_id, RunStatus.running)
        return True

    # ---------- ana dongu ----------
    async def _run(self, run_id: str, room_id: int, user_prompt: str, mode: RunMode, rounds: int, ctl: _Control) -> None:
        try:
            await self._loop(run_id, room_id, user_prompt, mode, rounds, ctl)
        except asyncio.CancelledError:
            await self._set_run(run_id, RunStatus.aborted)
            raise
        except Exception as exc:  # beklenmeyen hata: calismayi 'error' yap
            await self._add_message(run_id, room_id, 0, "system", MessageStatus.failed, raw=f"Beklenmeyen hata: {exc!r}")
            await self._set_run(run_id, RunStatus.error)

    async def _loop(self, run_id: str, room_id: int, user_prompt: str, mode: RunMode, rounds: int, ctl: _Control) -> None:
        agents = await self._load_agents(room_id)
        cur = await self.db.execute("SELECT shared_context FROM rooms WHERE id=?", (room_id,))
        row = await cur.fetchone()
        shared = row["shared_context"] if row else ""
        cur = await self.db.execute("SELECT name FROM rooms WHERE id=?", (room_id,))
        nrow = await cur.fetchone()
        room_name = nrow["name"] if nrow else ""
        cur = await self.db.execute(
            "SELECT content FROM decisions WHERE room_id=? AND decision_type='goal' ORDER BY id", (room_id,))
        goals = [r["content"] for r in await cur.fetchall()]

        if mode == RunMode.targeted:
            agents = self.resolve_targets(user_prompt, agents)
        if not agents:
            await self._add_message(run_id, room_id, 0, "system", MessageStatus.failed, raw="Hedef/aktif ajan bulunamadı.")
            await self._set_run(run_id, RunStatus.waiting_for_user)
            return

        await self._add_message(run_id, room_id, 0, "user", MessageStatus.completed, raw=user_prompt)
        history: list[dict] = []
        round_texts: list[str] = []

        # Otonom modda son adimi (sentez) Claude yapar; yoksa son ajan. Tek ajanla sentez yapilmaz.
        synth = None
        if mode == RunMode.autonomous and len(agents) >= 2:
            synth = (next((a for a in agents if a.role_key == "manager"), None)
                     or next((a for a in agents if a.provider == "claude"), None) or agents[-1])
        # Her turda TUM aktif ajanlar sirayla konusur (son tur dahil); ardindan sentez AYRI bir adim olarak calisir.
        total = rounds * len(agents) + (1 if synth is not None else 0)
        step = 0
        ctx = {"shared": shared, "goals": goals, "user_prompt": user_prompt, "order": [a.provider for a in agents],
               "room_name": room_name}
        await self._emit("progress", {"run_id": run_id, "room_id": room_id, "step": 0, "total": total})
        round_no = 0

        for round_no in range(1, rounds + 1):
            await self.db.execute("UPDATE runs SET current_round=? WHERE id=?", (round_no, run_id))
            await self.db.commit()
            this_round: list[str] = []

            for agent in agents:
                if not await self._checkpoint(run_id, room_id, round_no, ctl, history):
                    await self._set_run(run_id, RunStatus.aborted)
                    return
                if agent.provider_state == "rate_limited":
                    await self._add_message(run_id, room_id, round_no, "system", MessageStatus.cancelled,
                                            raw=f"{agent.provider} rate_limited; atlandı.", target=agent.provider)
                    continue

                step += 1
                await self._emit("progress", {"run_id": run_id, "room_id": room_id, "step": step, "total": total,
                                              "phase": "agent", "provider": agent.provider})
                outcome = await self._turn(run_id, room_id, round_no, agent, ctx, history, ctl)
                if outcome == "stop":
                    await self._set_run(run_id, RunStatus.aborted)
                    return
                if outcome == "error":
                    await self._set_run(run_id, RunStatus.error)
                    return
                if isinstance(outcome, str) and outcome.startswith("text:"):
                    this_round.append(outcome[5:])

            if round_no == rounds:
                break
            joined = "\n\n".join(this_round)
            if round_texts and joined and is_converged(round_texts[-1], joined):
                await self._add_message(run_id, room_id, round_no, "system", MessageStatus.completed, raw=CONVERGENCE_NOTE)
                await self._emit("convergence", {"run_id": run_id, "round": round_no})
                break
            round_texts.append(joined)

        if synth is not None:
            if not await self._checkpoint(run_id, room_id, round_no, ctl, history):
                await self._set_run(run_id, RunStatus.aborted)
                return
            if synth.provider_state == "rate_limited":
                await self._add_message(run_id, room_id, round_no, "system", MessageStatus.cancelled,
                                        raw=f"{synth.provider} rate_limited; ortak karar sentezi atlandı.", target=synth.provider)
            else:
                await self._emit("progress", {"run_id": run_id, "room_id": room_id, "step": total, "total": total,
                                              "phase": "synthesis", "provider": synth.provider})
                outcome = await self._turn(run_id, room_id, round_no, synth, ctx, history, ctl,
                                           closing=SYNTHESIS_PROMPT, kind="final_decision")
                if outcome == "stop":
                    await self._set_run(run_id, RunStatus.aborted)
                    return
                if outcome == "error":
                    await self._set_run(run_id, RunStatus.error)
                    return

        await self._set_run(run_id, RunStatus.completed)

    async def _turn(
        self, run_id: str, room_id: int, round_no: int, agent: _Agent, ctx: dict,
        history: list[dict], ctl: _Control,
        closing: str | None = None, kind: str = "normal",
    ) -> str:
        """Donus: 'text:<yanit>' | 'skip' | 'stop' | 'error'."""
        driver = self.drivers.get(agent.provider)
        if driver is None:
            await self._add_message(run_id, room_id, round_no, "system", MessageStatus.failed,
                                    raw=f"{agent.provider} için sürücü yok.", target=agent.provider)
            return "error"

        if kind == "final_decision":  # sentez adiminda ajan, secili rolunden bagimsiz olarak Sentezci gibi davranir
            role_label, role_text = resolve_role("manager", "", "", agent_name(agent.provider))
        else:
            role_label, role_text = resolve_role(agent.role_key, agent.role_name, agent.system_prompt,
                                                 agent_name(agent.provider))
        prompt = build_agent_prompt(
            provider=agent.provider, role_name=role_label, system_prompt=role_text,
            shared=ctx["shared"], goals=ctx["goals"], user_prompt=ctx["user_prompt"],
            history=history, order=ctx["order"], closing=closing)
        mid = await self._add_message(run_id, room_id, round_no, agent.provider, MessageStatus.queued,
                                      target=agent.provider, injected=prompt, kind=kind)

        while True:
            await self._cooldown(agent.provider)
            await self._update_message(mid, status=MessageStatus.sending.value)
            started = self._clock()
            async with self.locks.acquire(agent.provider):
                await self._update_message(mid, status=MessageStatus.generating.value)
                async def _live(text: str, _mid: str = mid) -> None:  # akis sirasinda canli kismi metin (DB'ye yazilmaz)
                    shown = decision_part_of_partial(text) if kind == "final_decision" else text
                    await self._emit("message_update", {"id": _mid, "status": MessageStatus.generating.value, "raw_content": shown})

                try:
                    res: DriverResult = await driver.send_and_receive(
                        prompt, timeout=float(self._cfg(agent.provider, "timeout_seconds")), on_progress=_live)
                except Exception as exc:
                    res = DriverResult(status=MessageStatus.failed, error_detail=repr(exc))
            self._last_call[agent.provider] = self._clock()
            latency = res.latency_ms or int((self._clock() - started) * 1000)
            limit = int(self._cfg(agent.provider, "max_transfer_chars"))

            if res.rate_limited:
                await self._set_provider_state(agent, "rate_limited")
                await self._update_message(mid, status=MessageStatus.failed.value, raw_content=res.text,
                                           error_detail=res.error_detail or "rate_limited", latency_ms=latency)
                return "skip"  # otomatik tekrar yok

            if res.blocked:
                await self._update_message(mid, status=MessageStatus.failed.value, raw_content=res.text,
                                           error_detail=res.error_detail or "blocked", latency_ms=latency)
                if not await self._wait_for_user(run_id, ctl):
                    return "stop"
                await self._update_message(mid, status=MessageStatus.queued.value, error_detail=None)
                continue  # kullanici cozdu: ayni tur yeniden denenir

            if res.status in (MessageStatus.completion_uncertain, MessageStatus.send_uncertain):
                await self._update_message(mid, status=res.status.value, raw_content=res.text,
                                           error_detail=res.error_detail, latency_ms=latency)
                if not await self._wait_for_user(run_id, ctl):
                    return "stop"
                if res.status == MessageStatus.completion_uncertain and ctl.accept_uncertain and res.text:
                    return await self._accept_async(agent, round_no, res.text, limit, history, mid, latency, kind=kind, ctx=ctx)
                return "skip"  # aktarilmaz

            if res.status == MessageStatus.completed:
                return await self._accept_async(agent, round_no, res.text, limit, history, mid, latency, res.error_detail, kind, ctx)

            await self._set_provider_state(agent, "error")
            await self._update_message(mid, status=MessageStatus.failed.value, raw_content=res.text,
                                       error_detail=res.error_detail, latency_ms=latency)
            return "error"

    async def _accept_async(self, agent, round_no, text, limit, history, mid, latency, note=None, kind="normal", ctx=None) -> str:
        impl = None
        if kind == "final_decision":
            text, impl = split_decision(text)  # karar kismi arayuzde gorunur; uygulama promptu ayri saklanir
            if not impl and text.strip():
                c = ctx or {}
                impl = build_fallback_implementation_prompt(
                    text, room_name=c.get("room_name", ""), shared=c.get("shared", ""), goals=c.get("goals"))
        summary = build_transfer(text, limit)
        cols = dict(status=MessageStatus.completed.value, raw_content=text, summary_content=summary,
                    latency_ms=latency, error_detail=note, meeting_summary=build_meeting_summary(text))
        if kind == "final_decision":
            cols["implementation_prompt"] = impl
        await self._update_message(mid, **cols)
        if kind != "final_decision":  # sentez ciktisi baska bir ajanin istemine girmez
            history.append({"type": "agent", "provider": agent.provider, "round": round_no, "text": summary})
        return "text:" + text

    async def _cooldown(self, provider: str) -> None:
        last = self._last_call.get(provider)
        if last is None:
            return
        wait = float(self._cfg(provider, "cooldown_seconds")) - (self._clock() - last)
        if wait > 0:
            await self._sleep(wait)
