"""
src/chatbot/memory/store.py
Conversation & investigation session memory with pluggable in-memory and JSON persistence.
"""

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class MemoryTurn(BaseModel):
    role: str
    content: str
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    intent: Optional[str] = None


class SessionMemory(BaseModel):
    session_id: str
    turns: List[MemoryTurn] = Field(default_factory=list)
    active_alert_id: Optional[str] = None
    active_customer_id: Optional[str] = None
    active_page_type: str = "standalone"
    last_investigation_id: Optional[str] = None
    entities: Dict[str, Any] = Field(default_factory=dict)
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class ConversationMemoryStore:
    """Manages short-term conversational memory and active entity context per session."""

    def __init__(self, storage_path: Optional[Path] = None, max_turns: int = 30):
        self._lock = threading.Lock()
        self._sessions: Dict[str, SessionMemory] = {}
        self._storage_path = storage_path
        self._max_turns = max_turns
        if self._storage_path and self._storage_path.exists():
            self._load_from_disk()

    def get_session(self, session_id: str) -> SessionMemory:
        with self._lock:
            if session_id not in self._sessions:
                self._sessions[session_id] = SessionMemory(session_id=session_id)
            return self._sessions[session_id]

    def append_turn(
        self,
        session_id: str,
        role: str,
        content: str,
        intent: Optional[str] = None,
    ) -> SessionMemory:
        with self._lock:
            sess = self._sessions.setdefault(session_id, SessionMemory(session_id=session_id))
            sess.turns.append(MemoryTurn(role=role, content=content[:4000], intent=intent))
            if len(sess.turns) > self._max_turns:
                sess.turns = sess.turns[-self._max_turns :]
            sess.updated_at = datetime.now(timezone.utc).isoformat()
            self._persist()
            return sess

    def update_entities(
        self,
        session_id: str,
        alert_id: Optional[str] = None,
        customer_id: Optional[str] = None,
        page_type: Optional[str] = None,
        investigation_id: Optional[str] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> SessionMemory:
        with self._lock:
            sess = self._sessions.setdefault(session_id, SessionMemory(session_id=session_id))
            if alert_id:
                sess.active_alert_id = alert_id
            if customer_id:
                sess.active_customer_id = customer_id
            if page_type:
                sess.active_page_type = page_type
            if investigation_id:
                sess.last_investigation_id = investigation_id
            if extra:
                sess.entities.update(extra)
            sess.updated_at = datetime.now(timezone.utc).isoformat()
            self._persist()
            return sess

    def clear_session(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)
            self._persist()

    def format_history(self, session_id: str, limit: int = 10) -> str:
        sess = self.get_session(session_id)
        recent = sess.turns[-limit:]
        return "\n".join(f"{t.role.title()}: {t.content}" for t in recent)

    def _persist(self) -> None:
        if not self._storage_path:
            return
        try:
            self._storage_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {sid: s.model_dump() for sid, s in self._sessions.items()}
            self._storage_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _load_from_disk(self) -> None:
        if not self._storage_path or not self._storage_path.exists():
            return
        try:
            raw = json.loads(self._storage_path.read_text(encoding="utf-8"))
            for sid, data in raw.items():
                self._sessions[sid] = SessionMemory(**data)
        except Exception:
            pass
