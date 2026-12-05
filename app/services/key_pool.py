"""Thread-safe provider clients; only opaque ids and suffixes leave this module."""
import hashlib
import threading
from contextlib import contextmanager
from pathlib import Path

from pydantic import SecretStr

from app.config import Settings
from app.paths import user_dir
from app.db import tx_immediate
from app.services.gemini import FakeGeminiClient, GeminiClient, RealGeminiClient
from app.services.rate_limiter import runtime_settings, set_runtime


def key_id(raw: str) -> str:
    return "key:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def valid_key(raw: str) -> bool:
    return len(raw) >= 20 and not any(c.isspace() or c in "\x00,#" for c in raw)


class KeyPool:
    def __init__(self, settings: Settings, client_factory=None):
        self.settings = settings
        self.env_path = user_dir() / ".env"
        self._factory = client_factory or (lambda raw: FakeGeminiClient() if settings.GEMINI_MOCK else RealGeminiClient(settings, api_key=raw))
        self._lock = threading.RLock()
        self._clients = {}
        self._raw = {}
        self._secrets = set()
        self._swap(settings.api_keys())

    @classmethod
    def single(cls, settings, client):
        pool = cls(settings, client_factory=lambda raw: client)
        # Injection remains a single client even if the host config has many keys.
        with pool._lock:
            ident = next(iter(pool._clients), "key:mock" if settings.GEMINI_MOCK else "key:injected")
            raw = pool._raw.get(ident, "")
            pool._clients = {ident: client}
            pool._raw = {ident: raw}
            pool._factory = lambda raw: FakeGeminiClient() if settings.GEMINI_MOCK else RealGeminiClient(settings, api_key=raw)
        return pool

    @contextmanager
    def selection(self):
        """Pin membership until reservation and client lookup finish, never during IO."""
        with self._lock:
            yield self

    def ids(self) -> list[str]:
        with self._lock:
            return list(self._clients)

    def client(self, ident: str) -> GeminiClient:
        with self._lock:
            return self._clients[ident]

    def last4(self, ident: str) -> str | None:
        with self._lock:
            return self._raw.get(ident, "")[-4:] or None

    def redact(self, text):
        with self._lock:
            for raw in self._secrets:
                if raw:
                    text = text.replace(raw, "[REDACTED]")
        return text

    def _swap(self, keys):
        keys = list(dict.fromkeys(k.strip() for k in keys if k.strip()))
        raw = {key_id(k): k for k in keys}
        self._secrets.update(keys)
        clients = {ident: self._clients[ident] if ident in self._clients else self._factory(k) for ident, k in raw.items()}
        if not clients and self.settings.GEMINI_MOCK:
            clients, raw = {"key:mock": self._clients.get("key:mock") or self._factory("")}, {"key:mock": ""}
        self._clients, self._raw = clients, raw

    def _clear_states(self, ids, *, disabled_only=False, active_ids=None):
        if not self.settings.db_path.exists():
            return
        with tx_immediate(settings=self.settings) as conn:
            runtime = runtime_settings(conn)
            states = runtime.get("key_state", {})
            for ident in ids:
                if not disabled_only or states.get(ident, {}).get("disabled"):
                    states.pop(ident, None)
            set_runtime(conn, "key_state", states)
            active_ids = self.ids() if active_ids is None else active_ids
            if runtime.get("queue_pause_reason") == "keys_auth" and any(not states.get(ident, {}).get("disabled") for ident in active_ids):
                set_runtime(conn, "queue_paused", False)
                set_runtime(conn, "queue_pause_reason", None)

    def reload(self, keys: list[str]) -> None:
        with self._lock:
            self._swap(keys)
            self._clear_states(self.ids(), disabled_only=True)
            self.settings.GEMINI_API_KEYS = SecretStr(",".join(raw for raw in self._raw.values() if raw))
            self.settings.GEMINI_API_KEY = SecretStr("")

    def replace(self, keys: list[str], *, reset_ids=None) -> None:
        keys = list(dict.fromkeys(k.strip() for k in keys))
        if any(not valid_key(k) for k in keys):
            raise ValueError("Invalid API key")
        # Construct before persisting; a factory failure leaves the old pool intact.
        with self._lock:
            old_clients, old_raw = self._clients, self._raw
            self._swap(keys)
            clients, raw = self._clients, self._raw
            self._clients, self._raw = old_clients, old_raw
            from app.services.env_file import atomic_env_setting
            atomic_env_setting(self.env_path, "GEMINI_API_KEYS", ",".join(keys), additional={"GEMINI_API_KEY": ""})
            self._clear_states(clients if reset_ids is None else reset_ids, disabled_only=True, active_ids=clients)
            self.settings.GEMINI_API_KEYS = SecretStr(",".join(keys))
            self.settings.GEMINI_API_KEY = SecretStr("")
            self._clients, self._raw = clients, raw

    def ingest_text(self, text: str) -> dict[str, int]:
        tokens = [token.strip() for line in text.splitlines() for token in line.split("#", 1)[0].split(",") if token.strip()]
        with self._lock:
            keys = [raw for raw in self._raw.values() if raw]
            seen = set(keys)
            added = duplicates = invalid = 0
            for token in tokens:
                if not valid_key(token):
                    invalid += 1
                elif token in seen:
                    duplicates += 1
                else:
                    keys.append(token)
                    seen.add(token)
                    added += 1
            # Duplicate ingests explicitly re-enable the submitted keys as well.
            self.replace(keys, reset_ids=[key_id(token) for token in tokens if valid_key(token)])
            return dict(added=added, duplicates=duplicates, invalid=invalid, total=len(keys))

    def remove(self, ident: str) -> None:
        with self._lock:
            if ident not in self._clients:
                raise KeyError(ident)
            self.replace([raw for other, raw in self._raw.items() if other != ident and raw], reset_ids=[])

    def reset(self, ident: str) -> None:
        with self._lock:
            if ident not in self._clients:
                raise KeyError(ident)
            self._clear_states([ident])
