"""Pydantic modelleri ve durum Enum'lari."""
from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class Provider(str, Enum):
    gemini = "gemini"
    claude = "claude"
    chatgpt = "chatgpt"


class ProviderState(str, Enum):
    ready = "ready"
    rate_limited = "rate_limited"
    error = "error"


class TabStatus(str, Enum):
    bound = "bound"
    needs_rebind = "needs_rebind"
    disconnected = "disconnected"


class RunMode(str, Enum):
    sequential = "sequential"
    autonomous = "autonomous"
    targeted = "targeted"


class RunStatus(str, Enum):
    running = "running"
    paused = "paused"
    waiting_for_user = "waiting_for_user"
    completed = "completed"
    aborted = "aborted"
    interrupted = "interrupted"
    error = "error"


class MessageStatus(str, Enum):
    queued = "queued"
    sending = "sending"
    generating = "generating"
    completed = "completed"
    completion_uncertain = "completion_uncertain"
    send_uncertain = "send_uncertain"
    failed = "failed"
    cancelled = "cancelled"
    interrupted = "interrupted"


class SenderType(str, Enum):
    user = "user"
    gemini = "gemini"
    claude = "claude"
    chatgpt = "chatgpt"
    system = "system"


class DecisionCategory(str, Enum):
    consensus = "consensus"
    disagreement = "disagreement"
    risk = "risk"
    solution = "solution"
    open_question = "open_question"


class RoomCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    project_path: str | None = None
    shared_context: str = ""


class AgentConfig(BaseModel):
    provider: Provider
    role_name: str = ""
    system_prompt: str = ""
    is_active: bool = True
    turn_order: int = 0


class DriverResult(BaseModel):
    """Bir surucunun tek bir gonder/yanit dongusunun sonucu."""
    status: MessageStatus
    text: str = ""
    error_detail: str | None = None
    rate_limited: bool = False
    blocked: bool = False  # CAPTCHA / oturum dusmesi / ag kopmasi
    latency_ms: int = 0
