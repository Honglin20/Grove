"""Atomic resource token and dynamic OS-probed TCP port pool (`ResourcePool`).

Implements `ResourcePoolProtocol` (grove-v3.md §3.5, §5.2; master-plan.md §4.1):
- Static token sets (`tokens: ["0", "1", ...]`) with `{tokens}`, `{token}`, `{count}` env templates.
- Dynamic OS-probed TCP port ranges (`port_range: [low, high]`) verifying BOTH real OS availability
  via `socket.bind(("127.0.0.1", port))` AND absence of active SQLite `LeaseRow` records.
- Deadlock-free lexicographical multi-pool & multi-token acquisition inside a single atomic
  SQLite `BEGIN IMMEDIATE` transaction (or `SAVEPOINT` when already inside an active transaction):
  either acquires ALL requested tokens across all pools or rolls back and returns `None`.
Contains zero domain-specific or method-specific vocabulary.
"""

from __future__ import annotations

import contextlib
import socket
import sqlite3
import time
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from grove.runtime._contracts import LeaseRow

_LEASES_DDL = """
CREATE TABLE IF NOT EXISTS leases (
    lease_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    pool_name TEXT NOT NULL,
    token TEXT NOT NULL,
    holder_kind TEXT NOT NULL,
    holder_id TEXT NOT NULL,
    acquired_at REAL NOT NULL,
    expires_at REAL,
    released_at REAL
)
"""


@dataclass(frozen=True, slots=True)
class _ParsedPoolSpec:
    name: str
    tokens: tuple[str, ...] | None
    port_range: tuple[int, int] | None
    env_templates: Mapping[str, str]


def _parse_single_pool_spec(raw_name: Any, raw_cfg: Any) -> _ParsedPoolSpec:
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise ValueError("Resource pool name must be a non-empty string")
    name = raw_name.strip()
    if not isinstance(raw_cfg, Mapping):
        raise TypeError(f"Pool configuration for {name!r} must be a mapping")

    has_tokens = raw_cfg.get("tokens") is not None
    has_ports = raw_cfg.get("port_range") is not None
    if has_tokens and has_ports:
        raise ValueError(f"Resource pool {name!r} cannot specify both 'tokens' and 'port_range'")
    if not has_tokens and not has_ports:
        raise ValueError(f"Resource pool {name!r} must define either 'tokens' or 'port_range'")

    tokens_tuple: tuple[str, ...] | None = None
    port_bounds: tuple[int, int] | None = None

    if has_tokens:
        raw_tokens = raw_cfg["tokens"]
        if isinstance(raw_tokens, (str, bytes)) or not hasattr(raw_tokens, "__iter__"):
            raise ValueError(f"Pool {name!r} 'tokens' must be a list of token strings")
        deduped: list[str] = []
        for tok in raw_tokens:
            s_tok = str(tok).strip()
            if not s_tok:
                raise ValueError(f"Pool {name!r} contains an empty token")
            if s_tok not in deduped:
                deduped.append(s_tok)
        if not deduped:
            raise ValueError(f"Pool {name!r} 'tokens' cannot be empty")
        tokens_tuple = tuple(deduped)
    else:
        raw_range = raw_cfg["port_range"]
        if isinstance(raw_range, (str, bytes)) or not hasattr(raw_range, "__len__") or len(raw_range) != 2:
            raise ValueError(f"Pool {name!r} 'port_range' must be [start_port, end_port]")
        low, high = int(raw_range[0]), int(raw_range[1])
        if low < 1 or high > 65535 or low > high:
            raise ValueError(f"Pool {name!r} 'port_range' [{low}, {high}] must satisfy 1 <= low <= high <= 65535")
        port_bounds = (low, high)

    raw_env = raw_cfg.get("env") or {}
    if not isinstance(raw_env, Mapping):
        raise TypeError(f"Pool {name!r} 'env' must be a mapping of VAR -> template")
    env_map = {str(k).strip(): str(v) for k, v in raw_env.items() if str(k).strip()}

    return _ParsedPoolSpec(
        name=name,
        tokens=tokens_tuple,
        port_range=port_bounds,
        env_templates=env_map,
    )


def _parse_pool_configs(pool_configs: Mapping[str, Any]) -> dict[str, _ParsedPoolSpec]:
    parsed: dict[str, _ParsedPoolSpec] = {}
    for raw_name, raw_cfg in (pool_configs or {}).items():
        spec = _parse_single_pool_spec(raw_name, raw_cfg)
        parsed[spec.name] = spec
    return parsed


def _is_tcp_port_available(port: int) -> bool:
    """Probe real OS TCP port availability on both `127.0.0.1` and `0.0.0.0` without `SO_REUSEADDR`.

    On Windows the probe sets ``SO_EXCLUSIVEADDRUSE``: otherwise a wildcard bind succeeds next to a
    listener that holds the port on one specific address of this host, and the port would be handed
    out twice.
    """
    for bind_host in ("127.0.0.1", "0.0.0.0"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                sock.bind((bind_host, port))
        except OSError:
            return False
    return True


def _render_pool_env(templates: Mapping[str, str], chosen_tokens: list[str]) -> dict[str, str]:
    if not templates or not chosen_tokens:
        return {}
    joined = ",".join(chosen_tokens)
    first = chosen_tokens[0]
    count_str = str(len(chosen_tokens))

    rendered: dict[str, str] = {}
    for var_name, tmpl in templates.items():
        val = (
            tmpl.replace("{tokens}", joined)
            .replace("{token}", first)
            .replace("{count}", count_str)
        )
        for idx, tok in enumerate(chosen_tokens):
            val = val.replace(f"{{token_{idx}}}", tok)
        rendered[var_name] = val
    return rendered


def _extract_live_connection(conn_or_store: Any) -> sqlite3.Connection | None:
    if isinstance(conn_or_store, sqlite3.Connection):
        return conn_or_store
    for attr in ("_active_conn", "conn", "_conn"):
        candidate = getattr(conn_or_store, attr, None)
        if isinstance(candidate, sqlite3.Connection):
            return candidate
    for tls_attr in ("_local", "_tls"):
        tls_obj = getattr(conn_or_store, tls_attr, None)
        if tls_obj is not None:
            candidate = getattr(tls_obj, "conn", None)
            if isinstance(candidate, sqlite3.Connection):
                return candidate
    return None


def _extract_db_path(conn_or_store: Any) -> Path | None:
    if isinstance(conn_or_store, (str, Path)):
        return Path(conn_or_store)
    for attr in ("db_path", "_db_path", "path"):
        val = getattr(conn_or_store, attr, None)
        if isinstance(val, (str, Path)):
            return Path(val)
    return None


def _select_pool_tokens(
    conn: sqlite3.Connection,
    spec: _ParsedPoolSpec,
    needed: int,
    now: float,
) -> list[str] | None:
    rows = conn.execute(
        "SELECT token FROM leases "
        "WHERE pool_name = ? AND released_at IS NULL "
        "AND (expires_at IS NULL OR expires_at > ?)",
        (spec.name, now),
    ).fetchall()
    active_tokens = {str(r[0]) for r in rows}

    selected: list[str] = []
    if spec.tokens is not None:
        for candidate_tok in spec.tokens:
            if candidate_tok not in active_tokens:
                selected.append(candidate_tok)
                if len(selected) == needed:
                    return selected
    elif spec.port_range is not None:
        low_port, high_port = spec.port_range
        for port in range(low_port, high_port + 1):
            tok_str = str(port)
            if tok_str not in active_tokens and _is_tcp_port_available(port):
                selected.append(tok_str)
                if len(selected) == needed:
                    return selected
    return None


def _insert_lease_row(conn: sqlite3.Connection, lease: LeaseRow) -> None:
    conn.execute(
        "INSERT INTO leases ("
        "lease_id, run_id, pool_name, token, holder_kind, holder_id, "
        "acquired_at, expires_at, released_at"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            lease.lease_id,
            lease.run_id,
            lease.pool_name,
            lease.token,
            lease.holder_kind,
            lease.holder_id,
            lease.acquired_at,
            lease.expires_at,
            lease.released_at,
        ),
    )


class ResourcePool:
    """Deadlock-free multi-pool atomic resource allocator backed by SQLite `leases`."""

    def __init__(self, conn_or_store: Any, pool_configs: Mapping[str, Any] = {}) -> None:
        self._target = conn_or_store
        self._pools = _parse_pool_configs(pool_configs)
        self._schema_verified = False

    @contextlib.contextmanager
    def _atomic_write_conn(self) -> Iterator[sqlite3.Connection]:
        live_conn = _extract_live_connection(self._target)
        owns_conn = False
        if live_conn is None:
            db_path = _extract_db_path(self._target)
            if db_path is not None:
                db_path.parent.mkdir(parents=True, exist_ok=True)
                live_conn = sqlite3.connect(
                    str(db_path),
                    isolation_level=None,
                    timeout=10.0,
                    check_same_thread=False,
                )
                live_conn.execute("PRAGMA journal_mode=WAL")
                live_conn.execute("PRAGMA busy_timeout=5000")
                owns_conn = True
            else:
                conn_fn = getattr(self._target, "connection", None)
                if callable(conn_fn):
                    maybe_ctx = conn_fn()
                    if isinstance(maybe_ctx, sqlite3.Connection):
                        live_conn = maybe_ctx
                    elif hasattr(maybe_ctx, "__enter__"):
                        with maybe_ctx as entered:
                            if isinstance(entered, sqlite3.Connection):
                                yield from self._run_in_tx_or_savepoint(entered)
                                return
                raise TypeError(
                    f"ResourcePool requires a sqlite3.Connection, DB Path, or SQLiteStore, "
                    f"got {type(self._target).__name__}"
                )

        try:
            yield from self._run_in_tx_or_savepoint(live_conn)
        finally:
            if owns_conn:
                live_conn.close()

    def _ensure_leases_table(self, conn: sqlite3.Connection) -> None:
        if self._schema_verified:
            return
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='leases'"
        ).fetchone()
        if row is None:
            conn.execute(_LEASES_DDL)
        self._schema_verified = True

    def _run_in_tx_or_savepoint(self, conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
        if conn.in_transaction:
            sp_name = f"grove_res_{uuid.uuid4().hex[:8]}"
            conn.execute(f"SAVEPOINT {sp_name}")
            try:
                self._ensure_leases_table(conn)
                yield conn
                conn.execute(f"RELEASE SAVEPOINT {sp_name}")
            except BaseException:
                conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                conn.execute(f"RELEASE SAVEPOINT {sp_name}")
                raise
        else:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._ensure_leases_table(conn)
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def _normalize_pool_requests(self, requests: Mapping[str, int] | None) -> dict[str, int]:
        normalized: dict[str, int] = {}
        for raw_pool, count in (requests or {}).items():
            pool_name = str(raw_pool).strip()
            if isinstance(count, bool) or not isinstance(count, int):
                raise TypeError(f"Resource request count for {pool_name!r} must be an integer")
            if count < 0:
                raise ValueError(f"Resource request count for {pool_name!r} must be >= 0, got {count}")
            if count == 0:
                continue
            if pool_name not in self._pools:
                raise ValueError(f"Unknown resource pool {pool_name!r}; configured pools: {sorted(self._pools)}")
            normalized[pool_name] = count
        return normalized

    def _persist_selected_leases(
        self,
        conn: sqlite3.Connection,
        sorted_pool_names: Sequence[str],
        chosen_by_pool: Mapping[str, list[str]],
        holder: tuple[str, str, str],
        now: float,
    ) -> tuple[list[LeaseRow], dict[str, str]]:
        run_id, holder_kind, holder_id = holder
        acquired_leases: list[LeaseRow] = []
        rendered_env: dict[str, str] = {}
        for pool_name in sorted_pool_names:
            spec = self._pools[pool_name]
            tokens_for_pool = chosen_by_pool[pool_name]
            rendered_env.update(_render_pool_env(spec.env_templates, tokens_for_pool))
            for tok in tokens_for_pool:
                lease = LeaseRow(
                    lease_id=f"l-{uuid.uuid4().hex[:12]}",
                    run_id=run_id,
                    pool_name=pool_name,
                    token=tok,
                    holder_kind=holder_kind,
                    holder_id=holder_id,
                    acquired_at=now,
                    expires_at=None,
                    released_at=None,
                )
                _insert_lease_row(conn, lease)
                acquired_leases.append(lease)
        return acquired_leases, rendered_env

    def try_acquire(
        self,
        *,
        run_id: str,
        holder_kind: str,
        holder_id: str,
        requests: Mapping[str, int],
    ) -> tuple[list[LeaseRow], dict[str, str]] | None:
        """Atomically acquire all requested tokens across pools in lexicographical pool-name order."""
        for label, value in (("run_id", run_id), ("holder_kind", holder_kind), ("holder_id", holder_id)):
            if not value or not value.strip():
                raise ValueError(f"{label} must be a non-empty string")

        normalized_requests = self._normalize_pool_requests(requests)
        if not normalized_requests:
            with self._atomic_write_conn():
                pass
            return ([], {})

        sorted_pool_names = sorted(normalized_requests.keys())
        with self._atomic_write_conn() as conn:
            now = time.time()
            chosen_by_pool: dict[str, list[str]] = {}
            for pool_name in sorted_pool_names:
                selected = _select_pool_tokens(
                    conn,
                    self._pools[pool_name],
                    normalized_requests[pool_name],
                    now,
                )
                if selected is None:
                    return None
                chosen_by_pool[pool_name] = selected

            return self._persist_selected_leases(
                conn,
                sorted_pool_names,
                chosen_by_pool,
                (run_id, holder_kind, holder_id),
                now,
            )

    def release_for_holder(self, *, run_id: str, holder_id: str) -> None:
        """Mark all unreleased leases held by `(run_id, holder_id)` as released."""
        if not run_id or not holder_id:
            return
        with self._atomic_write_conn() as conn:
            now = time.time()
            conn.execute(
                "UPDATE leases SET released_at = ? "
                "WHERE run_id = ? AND holder_id = ? AND released_at IS NULL",
                (now, run_id, holder_id),
            )


__all__ = ["ResourcePool"]
