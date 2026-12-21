"""Red-Green-Refactor TDD suite for Grove resource pools (`ResourcePool`) and 4D budget accounting (`BudgetTracker`).

Covers:
- Protocol conformance (`ResourcePoolProtocol`, `BudgetTrackerProtocol`)
- Multi-token static pools (`{tokens}`, `{token}`, `{count}` env template rendering)
- Dynamic OS-probed free TCP port pools (`port_range` skipping OS-bound sockets AND active SQLite leases)
- Deadlock-free lexicographical all-or-nothing multi-pool acquisition & concurrent thread stress safety
- Nested transaction safety (`BEGIN IMMEDIATE` outside vs `SAVEPOINT` when connection is already in a transaction)
- Exact 1D interval union `active_seconds` (`merge_intervals`) excluding offline gaps and collapsing parallel overlaps
- `agent_seconds` summation and multi-token `resource_seconds` overlap accounting
  (immune to delayed offline lease release)
- `exceeded_reason` checks across `walltime`, `active_time`, and `tasks`
"""

from __future__ import annotations

import socket
import sqlite3
import threading
from pathlib import Path

import pytest

from grove.runtime._contracts import (
    BudgetTrackerProtocol,
    DispatchRow,
    FourDimMetrics,
    JobRow,
    LeaseRow,
    ResourcePoolProtocol,
)
from grove.spec import DispatchStatus, JobStatus


@pytest.fixture(autouse=True)
def _hermetic_grove_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))


def _make_sqlite_conn(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), isolation_level=None, timeout=10.0, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


class TestResourcePoolLeasing:
    def test_protocol_conformance_and_static_multi_token_env_rendering(self, tmp_path: Path) -> None:
        from grove.runtime.resources import ResourcePool

        conn = _make_sqlite_conn(tmp_path / "res.db")
        try:
            pool_cfg = {
                "accel": {
                    "tokens": ["0", "1", "2", "3"],
                    "env": {
                        "VISIBLE_SLOTS": "{tokens}",
                        "PRIMARY_SLOT": "{token}",
                        "SLOT_COUNT": "{count}",
                    },
                }
            }
            pool = ResourcePool(conn, pool_cfg)
            assert isinstance(pool, ResourcePoolProtocol)

            # Empty request acquires nothing and succeeds
            empty_res = pool.try_acquire(run_id="r-1", holder_kind="job", holder_id="j-0", requests={})
            assert empty_res == ([], {})

            # Job 1 leases 2 tokens -> "0", "1"
            acq1 = pool.try_acquire(run_id="r-1", holder_kind="job", holder_id="j-1", requests={"accel": 2})
            assert acq1 is not None
            leases1, env1 = acq1
            assert [lease.token for lease in leases1] == ["0", "1"]
            assert env1 == {
                "VISIBLE_SLOTS": "0,1",
                "PRIMARY_SLOT": "0",
                "SLOT_COUNT": "2",
            }

            # Job 2 leases 2 tokens -> "2", "3"
            acq2 = pool.try_acquire(run_id="r-1", holder_kind="job", holder_id="j-2", requests={"accel": 2})
            assert acq2 is not None
            leases2, env2 = acq2
            assert [lease.token for lease in leases2] == ["2", "3"]
            assert env2["VISIBLE_SLOTS"] == "2,3"
            assert env2["PRIMARY_SLOT"] == "2"

            # Pool exhausted -> Job 3 gets None
            acq3 = pool.try_acquire(run_id="r-1", holder_kind="job", holder_id="j-3", requests={"accel": 1})
            assert acq3 is None

            # Release Job 1 -> tokens "0", "1" become available again
            pool.release_for_holder(run_id="r-1", holder_id="j-1")
            acq3_retry = pool.try_acquire(run_id="r-1", holder_kind="job", holder_id="j-3", requests={"accel": 1})
            assert acq3_retry is not None
            assert [lease.token for lease in acq3_retry[0]] == ["0"]
        finally:
            conn.close()

    def test_dynamic_os_probed_tcp_port_pool_skips_bound_and_leased_ports(self, tmp_path: Path) -> None:
        from grove.runtime.resources import ResourcePool

        # Bind a real OS listening socket on 127.0.0.1 to occupy a concrete port
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied_sock:
            occupied_sock.bind(("127.0.0.1", 0))
            occupied_sock.listen(1)
            occupied_port = occupied_sock.getsockname()[1]

            # Find a small contiguous window starting at occupied_port
            port_low = occupied_port
            port_high = occupied_port + 4

            conn = _make_sqlite_conn(tmp_path / "ports.db")
            try:
                pool = ResourcePool(
                    conn,
                    {
                        "port": {
                            "port_range": [port_low, port_high],
                            "env": {"MASTER_PORT": "{token}", "PORT_LIST": "{tokens}"},
                        }
                    },
                )

                acq1 = pool.try_acquire(run_id="r-1", holder_kind="job", holder_id="j-p1", requests={"port": 2})
                assert acq1 is not None
                leases1, env1 = acq1
                leased_ports_1 = [int(lease.token) for lease in leases1]
                assert len(leased_ports_1) == 2
                assert len(set(leased_ports_1)) == 2
                # Must NOT lease the OS-occupied port!
                assert occupied_port not in leased_ports_1
                assert env1["MASTER_PORT"] == str(leased_ports_1[0])
                assert env1["PORT_LIST"] == f"{leased_ports_1[0]},{leased_ports_1[1]}"

                # Next caller must ALSO skip already-leased ports even though j-p1 has not opened sockets on them yet
                acq2 = pool.try_acquire(run_id="r-1", holder_kind="job", holder_id="j-p2", requests={"port": 1})
                assert acq2 is not None
                port_2 = int(acq2[0][0].token)
                assert port_2 != occupied_port
                assert port_2 not in leased_ports_1
            finally:
                conn.close()

    def test_all_or_nothing_multi_pool_contention_and_nested_transaction_support(self, tmp_path: Path) -> None:
        from grove.runtime.resources import ResourcePool

        db_path = tmp_path / "multi.db"
        conn = _make_sqlite_conn(db_path)
        try:
            cfg = {
                "zeta_compute": {
                    "tokens": ["c0", "c1"],
                    "env": {"COMPUTE_IDS": "{tokens}"},
                },
                "alpha_channel": {
                    "tokens": ["ch0", "ch1", "ch2"],
                    "env": {"CHANNEL_ID": "{token}"},
                },
            }
            pool = ResourcePool(conn, cfg)

            # Hold 1 zeta_compute so only 1 remains free
            first = pool.try_acquire(
                run_id="r-1",
                holder_kind="job",
                holder_id="j-holder",
                requests={"zeta_compute": 1},
            )
            assert first is not None

            # Request 1 alpha_channel (succeeds lexicographically first!) + 2 zeta_compute (fails!)
            # MUST return None and leave ZERO alpha_channel leases in SQLite!
            contended = pool.try_acquire(
                run_id="r-1",
                holder_kind="job",
                holder_id="j-contended",
                requests={"zeta_compute": 2, "alpha_channel": 1},
            )
            assert contended is None

            active_alpha = conn.execute(
                "SELECT COUNT(*) FROM leases WHERE pool_name = 'alpha_channel' AND released_at IS NULL"
            ).fetchone()[0]
            assert active_alpha == 0

            # Also verify try_acquire works cleanly when caller ALREADY opened BEGIN IMMEDIATE on conn!
            conn.execute("BEGIN IMMEDIATE")
            in_tx = pool.try_acquire(
                run_id="r-1",
                holder_kind="job",
                holder_id="j-nested",
                requests={"zeta_compute": 1, "alpha_channel": 1},
            )
            assert conn.in_transaction is True
            conn.execute("COMMIT")
            assert in_tx is not None
            _, nested_env = in_tx
            assert nested_env == {"CHANNEL_ID": "ch0", "COMPUTE_IDS": "c1"}

            # Also verify store-wrapper / Path compatibility
            class DummyStoreWrapper:
                def __init__(self, path: Path) -> None:
                    self.db_path = path

            pool_via_store = ResourcePool(DummyStoreWrapper(db_path), cfg)
            pool_via_store.release_for_holder(run_id="r-1", holder_id="j-nested")
            reacquired = pool_via_store.try_acquire(
                run_id="r-1",
                holder_kind="job",
                holder_id="j-after-store-release",
                requests={"zeta_compute": 1},
            )
            assert reacquired is not None and reacquired[0][0].token == "c1"
        finally:
            conn.close()

    def test_concurrent_multithreaded_sqlite_contention_never_double_leases(self, tmp_path: Path) -> None:
        from grove.runtime.resources import ResourcePool

        db_path = tmp_path / "race.db"
        cfg = {"slot": {"tokens": ["s0", "s1"], "env": {"SLOT": "{token}"}}}
        # Initialize schema once
        init_pool = ResourcePool(db_path, cfg)
        assert init_pool.try_acquire(run_id="r-race", holder_kind="job", holder_id="noop", requests={}) == ([], {})

        barrier = threading.Barrier(8)
        results: list[tuple[str, str] | None] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def worker(idx: int) -> None:
            local_conn = _make_sqlite_conn(db_path)
            try:
                local_pool = ResourcePool(local_conn, cfg)
                barrier.wait(timeout=5.0)
                res = local_pool.try_acquire(
                    run_id="r-race",
                    holder_kind="job",
                    holder_id=f"j-{idx}",
                    requests={"slot": 1},
                )
                with lock:
                    if res is None:
                        results.append(None)
                    else:
                        results.append((f"j-{idx}", res[0][0].token))
            except BaseException as exc:  # pragma: no cover
                with lock:
                    errors.append(exc)
            finally:
                local_conn.close()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

        assert errors == []
        winners = [r for r in results if r is not None]
        assert len(winners) == 2
        assert {tok for _, tok in winners} == {"s0", "s1"}


class TestFourDimBudgetAccounting:
    def test_union_interval_active_seconds_with_overlaps_and_offline_gaps(self) -> None:
        from grove.runtime.budget import BudgetTracker, merge_intervals

        tracker = BudgetTracker()
        assert isinstance(tracker, BudgetTrackerProtocol)

        # Direct merge_intervals check
        assert merge_intervals([(10.0, 20.0), (10.0, 20.0), (15.0, 25.0), (40.0, 50.0)]) == [
            (10.0, 25.0),
            (40.0, 50.0),
        ]

        # 4 overlapping parallel tasks on [10, 20] -> 10.0s active (NOT 40.0s!),
        # followed by a 100,000s weekend offline gap [20, 100020],
        # followed by an active job on [100020, 100035] (still running at now=100035).
        dispatches = [
            DispatchRow(
                run_id="r-1",
                task_id=f"t-{i}",
                dispatch=1,
                status=DispatchStatus.OK,
                order_path=f"/tmp/t-{i}/order.md",
                started_at=10.0,
                finished_at=20.0,
                duration_seconds=10.0,
            )
            for i in range(4)
        ]
        jobs = [
            JobRow(
                job_id="j-live",
                run_id="r-1",
                task_id="t-eval",
                status=JobStatus.RUNNING,
                argv_json='["python", "run.py"]',
                cwd="/tmp",
                started_at=100020.0,
                finished_at=None,
            )
        ]
        # Waiter singleton lease MUST NOT inflate resource_seconds
        leases = [
            LeaseRow(
                lease_id="l-waiter",
                run_id="r-1",
                pool_name="__waiter__",
                token="singleton",
                holder_kind="waiter",
                holder_id="grove-waiter",
                acquired_at=10.0,
                released_at=100035.0,
            ),
            LeaseRow(
                lease_id="l-s0",
                run_id="r-1",
                pool_name="accel",
                token="0",
                holder_kind="job",
                holder_id="j-live",
                acquired_at=100020.0,
                released_at=None,
            ),
            LeaseRow(
                lease_id="l-s1",
                run_id="r-1",
                pool_name="accel",
                token="1",
                holder_kind="job",
                holder_id="j-live",
                acquired_at=100020.0,
                released_at=None,
            ),
        ]

        metrics = tracker.compute_metrics(
            created_at=0.0,
            now=100035.0,
            dispatches=dispatches,
            jobs=jobs,
            leases=leases,
        )
        assert metrics.wall_seconds == pytest.approx(100035.0)
        assert metrics.active_seconds == pytest.approx(25.0)  # 10s + 15s!
        assert metrics.agent_seconds == pytest.approx(40.0)   # 4 * 10s sum of business dispatches!
        assert dict(metrics.resource_seconds) == {"accel": pytest.approx(30.0)}  # 2 tokens * 15s!

    def test_resource_seconds_offline_release_clamping_and_job_fallback(self) -> None:
        from grove.runtime.budget import BudgetTracker

        tracker = BudgetTracker()

        # Job finished at t=130.0 (30s runtime), but user laptop slept until t=50000.0 when reconcile released lease
        jobs = [
            JobRow(
                job_id="j-1",
                run_id="r-1",
                task_id="t-1",
                status=JobStatus.EXITED,
                argv_json='["python", "eval.py"]',
                cwd="/tmp",
                resources_json='{"accel": 2, "port": 1}',
                started_at=100.0,
                finished_at=130.0,
            ),
            # Job 2 has resources_json but no explicit LeaseRow entries passed -> fallback accounting
            JobRow(
                job_id="j-2",
                run_id="r-1",
                task_id="t-2",
                status=JobStatus.EXITED,
                argv_json='["python", "eval.py"]',
                cwd="/tmp",
                resources_json='{"compute": 4}',
                started_at=200.0,
                finished_at=210.0,
            ),
        ]
        leases = [
            LeaseRow(
                lease_id="l-1",
                run_id="r-1",
                pool_name="accel",
                token="0",
                holder_kind="job",
                holder_id="j-1",
                acquired_at=100.0,
                released_at=50000.0,
            ),
            LeaseRow(
                lease_id="l-2",
                run_id="r-1",
                pool_name="accel",
                token="1",
                holder_kind="job",
                holder_id="j-1",
                acquired_at=100.0,
                released_at=50000.0,
            ),
            LeaseRow(
                lease_id="l-3",
                run_id="r-1",
                pool_name="port",
                token="29500",
                holder_kind="job",
                holder_id="j-1",
                acquired_at=100.0,
                released_at=50000.0,
            ),
        ]

        m = tracker.compute_metrics(
            created_at=100.0,
            now=50000.0,
            dispatches=[],
            jobs=jobs,
            leases=leases,
        )
        # j-1 ran 30s (NOT 49900s!) and MUST NOT be double-counted with resources_json!
        assert dict(m.resource_seconds) == {
            "accel": pytest.approx(60.0),
            "port": pytest.approx(30.0),
            "compute": pytest.approx(40.0),
        }

    def test_exceeded_reason_checks_walltime_active_time_and_tasks(self) -> None:
        from grove.runtime.budget import BudgetTracker

        tracker = BudgetTracker()
        # Run has 80h walltime (weekend offline gap!) but only 2h active_time and 15 tasks
        m = FourDimMetrics(
            wall_seconds=80 * 3600.0,
            active_seconds=2 * 3600.0,
            agent_seconds=1200.0,
            resource_seconds={"accel": 3600.0},
        )

        # Unconstrained
        assert tracker.exceeded_reason(metrics=m, total_tasks=15, budget_config={}) is None

        # Only active_time=48h configured -> NOT exceeded despite 80h wall_seconds!
        assert (
            tracker.exceeded_reason(
                metrics=m,
                total_tasks=15,
                budget_config={"active_time": "48h", "tasks": 100},
            )
            is None
        )

        # walltime=72h exceeded
        wall_reason = tracker.exceeded_reason(
            metrics=m,
            total_tasks=15,
            budget_config={"walltime": "72h", "active_time": "48h"},
        )
        assert wall_reason is not None and "walltime" in wall_reason

        # active_time=90m exceeded
        active_reason = tracker.exceeded_reason(
            metrics=m,
            total_tasks=15,
            budget_config={"active_time": "90m"},
        )
        assert active_reason is not None and "active_time" in active_reason

        # tasks=15 reached/exceeded
        tasks_reason = tracker.exceeded_reason(
            metrics=m,
            total_tasks=15,
            budget_config={"tasks": 15},
        )
        assert tasks_reason is not None and "tasks" in tasks_reason

    def test_cross_slice_integration_with_real_sqlite_store_and_validation_edges(
        self, tmp_path: Path
    ) -> None:
        from grove.runtime.budget import BudgetTracker
        from grove.runtime.resources import ResourcePool
        from grove.runtime.store import SQLiteStore

        store = SQLiteStore(tmp_path / "grove.db")
        try:
            pool = ResourcePool(
                store,
                {
                    "compute": {"tokens": ["0", "1"], "env": {"COMP": "{tokens}"}},
                    "port": {"port_range": [39100, 39120], "env": {"PORT": "{token}"}},
                },
            )

            # Nested inside store.transaction() (`BEGIN IMMEDIATE` -> `SAVEPOINT`)
            with store.transaction():
                acquired = pool.try_acquire(
                    run_id="r-store",
                    holder_kind="job",
                    holder_id="j-store-1",
                    requests={"port": 1, "compute": 2},
                )
                assert acquired is not None
                leases, env = acquired
                assert len(leases) == 3
                assert env["COMP"] == "0,1"
                assert 39100 <= int(env["PORT"]) <= 39120

            active = store.list_active_leases()
            assert len(active) == 3

            pool.release_for_holder(run_id="r-store", holder_id="j-store-1")
            assert store.list_active_leases() == []

            # Validation guards
            with pytest.raises(ValueError, match="Unknown resource pool"):
                pool.try_acquire(
                    run_id="r-store",
                    holder_kind="job",
                    holder_id="j-bad",
                    requests={"nonexistent": 1},
                )
            with pytest.raises(ValueError):
                ResourcePool(store, {"bad": {"tokens": ["0"], "port_range": [1000, 1001]}})
            with pytest.raises(ValueError):
                ResourcePool(store, {"bad": {"port_range": [9000, 8000]}})

            # Empty run & contiguous live dispatch accounting
            tracker = BudgetTracker()
            zero_m = tracker.compute_metrics(created_at=10.0, now=10.0, dispatches=[], jobs=[], leases=[])
            assert zero_m.to_dict() == {
                "wall_seconds": 0.0,
                "active_seconds": 0.0,
                "agent_seconds": 0.0,
                "resource_seconds": {},
            }

            live_disp = DispatchRow(
                run_id="r-store",
                task_id="t-live",
                dispatch=1,
                status=DispatchStatus.RUNNING,
                order_path="/tmp/order.md",
                started_at=100.0,
                finished_at=None,
                duration_seconds=None,
            )
            live_m = tracker.compute_metrics(
                created_at=90.0,
                now=125.0,
                dispatches=[live_disp],
                jobs=[],
                leases=[],
            )
            assert live_m.wall_seconds == pytest.approx(35.0)
            assert live_m.active_seconds == pytest.approx(25.0)
            assert live_m.agent_seconds == pytest.approx(25.0)

            # Boolean budget.tasks MUST raise TypeError (consistent with parse_duration_seconds)
            with pytest.raises(TypeError, match="boolean"):
                tracker.exceeded_reason(metrics=live_m, total_tasks=5, budget_config={"tasks": True})
            with pytest.raises(TypeError, match="boolean"):
                tracker.exceeded_reason(metrics=live_m, total_tasks=5, budget_config={"tasks": False})
        finally:
            store.close()

    def test_wildcard_non_loopback_ip_port_conflict_is_detected(self) -> None:
        from grove.runtime.resources import _is_tcp_port_available

        # Discover a non-loopback IPv4 address on this host (e.g. eth0 container IP)
        non_loopback_ip: str | None = None
        try:
            host_ips = socket.gethostbyname_ex(socket.gethostname())[2]
            for ip in host_ips:
                if not ip.startswith("127."):
                    non_loopback_ip = ip
                    break
        except OSError:
            non_loopback_ip = None

        if non_loopback_ip is not None:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as ext_sock:
                ext_sock.bind((non_loopback_ip, 0))
                ext_sock.listen(1)
                bound_port = ext_sock.getsockname()[1]
                # Even though 127.0.0.1:bound_port is unbound, 0.0.0.0:bound_port conflicts!
                assert _is_tcp_port_available(bound_port) is False

        # Also verify free ephemeral port passes both 127.0.0.1 and 0.0.0.0 probes
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("0.0.0.0", 0))
            free_port = probe.getsockname()[1]
        assert _is_tcp_port_available(free_port) is True

