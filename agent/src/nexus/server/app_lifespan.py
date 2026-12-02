from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC
from pathlib import Path
from typing import Any

from fastapi import FastAPI

log = logging.getLogger(__name__)


def _startup_local_migration(mutable_state: dict[str, Any], agent: Any) -> None:
    try:
        from ..local_migration import run as _run_local_migration
        migrated = _run_local_migration()
        if migrated.get("config_changed"):
            from ..config_file import load as _load_cfg
            from .routes.config import _rebuild_registry
            _rebuild_registry(_load_cfg(), mutable_state, agent)
    except Exception:
        log.exception("local migration failed")


def _setup_nexus_logging() -> None:
    _nexus_logger = logging.getLogger("nexus")
    if not _nexus_logger.handlers:
        _handler = logging.StreamHandler()
        _handler.setLevel(logging.INFO)
        _nexus_logger.addHandler(_handler)
    _nexus_logger.setLevel(logging.INFO)


def _startup_event_bus() -> None:
    try:
        from . import event_bus
        event_bus.set_loop(asyncio.get_running_loop())
    except Exception:
        log.exception("event_bus setup failed")


def _start_vault_cache_listener() -> asyncio.Task[None]:
    async def _vault_cache_listener() -> None:
        from ..vault_datatable_index import invalidate_cache as _inv_dt
        from . import event_bus as _eb
        q = _eb.subscribe()
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=30.0)
                except TimeoutError:
                    continue
                if ev.get("type") in ("vault.indexed", "vault.removed"):
                    _inv_dt()
                    try:
                        from ..server.routes.workflows import _CACHE as _wf_cache
                        _wf_cache.clear()
                    except Exception:
                        pass
        except asyncio.CancelledError:
            pass
        finally:
            _eb.unsubscribe(q)

    return asyncio.create_task(_vault_cache_listener())


def _startup_tunnel_cleanup() -> None:
    try:
        from ..tunnel import cloudflared_provider
        killed = cloudflared_provider.cleanup_orphans()
        if killed:
            log.info("cleaned up %d orphan cloudflared process(es) on startup", killed)
    except Exception:
        log.exception("cloudflared orphan cleanup failed")


def _startup_vault_watcher(nexus_cfg: Any) -> None:
    if not getattr(nexus_cfg, "vault", None) or not nexus_cfg.vault.watch:
        return
    try:
        from .. import vault_watch as _vault_watch
        _vault_watch.start_default(loop=asyncio.get_running_loop())
    except Exception:
        log.exception("vault watcher start failed")


def _shutdown_vault_watcher() -> None:
    try:
        from .. import vault_watch as _vault_watch
        _vault_watch.stop_default()
    except Exception:
        log.exception("vault watcher stop failed")


def _startup_tmp_dir_sweep() -> None:
    # Sweep orphaned import temp dirs. vault_import tracks these in an
    # in-memory dict that's lost on restart, so any crashed/abandoned
    # import leaves a full extracted tree under ~/.nexus/tmp/ forever.
    # The import flow recreates subdirs on demand, so removing the whole
    # tmp root is safe.
    try:
        import shutil

        from .. import home as _home
        _tmp_root = _home.root() / "tmp"
        if _tmp_root.exists():
            shutil.rmtree(_tmp_root, ignore_errors=True)
    except Exception:
        log.exception("tmp dir sweep failed")


async def _startup_local_llm(mutable_state: dict[str, Any], agent: Any) -> None:
    skip_local_llm = bool(os.environ.get("NEXUS_SKIP_LOCAL_LLM_RESTART"))

    if not skip_local_llm:
        try:
            from ..local_llm import manager as _local_mgr
            reaped = await asyncio.to_thread(_local_mgr.reap_orphans)
            if reaped:
                log.info("[local_llm] reaped %d orphan(s): %s", len(reaped), reaped)
        except Exception:
            log.exception("local_llm orphan reap failed")

    if not skip_local_llm:
        try:
            from ..local_llm.binary_update import check_latest
            await asyncio.to_thread(check_latest)
        except Exception:
            pass

    if not skip_local_llm:
        try:
            from ..local_llm import manager as _local_mgr

            def _restart_blocking() -> int:
                return _local_mgr.restart_local_models()

            started = await asyncio.to_thread(_restart_blocking)
            if started > 0:
                from ..config_file import load as _load_cfg
                from .routes.config import _rebuild_registry
                _rebuild_registry(_load_cfg(), mutable_state, agent)
                log.info("[local_llm] restarted %d local model(s) at startup", started)
            else:
                _local_mgr.cleanup_stale_config()
        except Exception:
            log.exception("local_llm restart failed")


async def _startup_ocr() -> None:
    try:
        from ..ocr_server import (
            cleanup_config_entries,
            download_if_missing,
            migrate_from_local_llm,
        )
        from ..ocr_server import (
            start as ocr_start,
        )

        def _ocr_bootstrap() -> None:
            migrated = migrate_from_local_llm()
            if migrated:
                cleanup_config_entries()
            download_if_missing()
            ocr_start()

        await asyncio.to_thread(_ocr_bootstrap)
    except Exception:
        log.exception("[ocr_server] bootstrap failed")


def _startup_hitl_sweep(sessions: Any) -> None:
    try:
        from datetime import datetime

        from .events import SessionEvent as _SE

        now_iso = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
        re_published = 0

        def _sweep_store(store: Any) -> None:
            nonlocal re_published
            for row in store.list_all_pending():
                deadline = row.get("deadline_at")
                if deadline and deadline < now_iso:
                    store.cancel_hitl_pending(
                        row["request_id"], reason="expired",
                    )
                    store.publish(
                        row["session_id"],
                        _SE(
                            kind="user_request_cancelled",
                            data={
                                "request_id": row["request_id"],
                                "reason": "expired",
                            },
                        ),
                    )
                    continue
                ev_data: dict[str, Any] = {
                    "request_id": row["request_id"],
                    "prompt": row["prompt"],
                    "kind": row["kind"],
                    "choices": row.get("choices"),
                    "default": row.get("default"),
                    "timeout_seconds": row.get("timeout_seconds"),
                }
                if row.get("kind") == "form":
                    ev_data["fields"] = row.get("fields")
                    ev_data["form_title"] = row.get("form_title")
                    ev_data["form_description"] = row.get("form_description")
                store.publish(
                    row["session_id"], _SE(kind="user_request", data=ev_data),
                )
                re_published += 1
            store.trim_hitl_pending(keep_days=30)
            store.trim_hitl_events()
            cleaned_errs = store.cleanup_old_llm_errors(keep_days=90)
            if cleaned_errs:
                log.info("cleaned up %d old llm_errors rows (>90d)", cleaned_errs)
            # Rate-limit parks whose resume timer died with a restart and
            # whose window is long past — the parking turn (sweep) re-runs
            # on its own schedule, so an ancient park is just stale state.
            expired_parks = store.expire_stale_parks(max_age_hours=24)
            if expired_parks:
                log.info("expired %d stale rate-limit park(s) (>24h)", expired_parks)

        _sweep_store(sessions)
        if re_published:
            log.info(
                "[hitl] re-published %d parked request(s) at startup",
                re_published,
            )
    except Exception:
        log.exception("hitl parked sweep failed")


async def _startup_graphrag(graphrag_cfg: Any, nexus_cfg: Any) -> None:
    if graphrag_cfg is not None:
        try:
            from ..agent.graphrag_manager import initialize

            log.info("Initializing GraphRAG engine...")
            await initialize(nexus_cfg)
            log.info("GraphRAG engine initialized")
        except Exception:
            log.exception("GraphRAG initialization failed")

        async def _prefetch_builtin() -> None:
            try:
                from ..agent.builtin_embedder import get_builtin_embedder
                await get_builtin_embedder().embed(["__warmup__"])
                log.info("[startup] builtin embedder cache warm")
            except Exception:
                log.warning("[startup] builtin embedder prefetch failed", exc_info=True)

        asyncio.create_task(_prefetch_builtin())

        try:
            from ..tts.voice_setup import bootstrap_default_voices
            asyncio.create_task(bootstrap_default_voices())
        except Exception:
            log.warning("[startup] piper voice prefetch failed", exc_info=True)

        def _warm_list_caches() -> None:
            try:
                from ..vault_datatable_index import warm_cache as _warm_dt
                _warm_dt()
            except Exception:
                log.debug("[startup] datatable cache warm failed", exc_info=True)
            try:
                from ..server.routes.workflows import _CACHE as _wf_cache
                _wf_cache.get_all()
            except Exception:
                log.debug("[startup] workflow cache warm failed", exc_info=True)

        try:
            loop = asyncio.get_running_loop()
            loop.run_in_executor(None, _warm_list_caches)
        except Exception:
            pass


def _quarantine_db(db_path: Any) -> None:
    """Rename a corrupt SQLite DB (plus -wal/-shm) aside so a fresh one is
    recreated. Syncthing-synced WAL files made this the #1 bootstrap killer."""
    from datetime import datetime as _dt
    import sys

    ts = _dt.now().strftime("%Y%m%d-%H%M%S")
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if not p.exists():
            continue
        try:
            p.rename(p.with_name(f"{p.name}.corrupt-{ts}"))
        except OSError as e:
            log.warning("quarantine rename failed for %s: %s", p.name, e)
            # On Windows a held lock makes rename fail; try unlink, then
            # fall back to a unique name so the next attempt doesn't collide.
            try:
                p.unlink(missing_ok=True)
            except OSError as e2:
                log.warning("quarantine unlink also failed for %s: %s", p.name, e2)
                if sys.platform == "win32":
                    # Uniquely-named fallback so we don't retry the same locked file
                    import uuid
                    fallback = p.with_name(f"{p.name}.locked-{uuid.uuid4().hex[:8]}")
                    try:
                        p.rename(fallback)
                        log.info("quarantined %s to %s", p.name, fallback.name)
                    except OSError as e3:
                        log.error("all quarantine attempts failed for %s: %s", p.name, e3)


def _open_heartbeat_store(cls: Any, db_path: Path, label: str) -> Any:
    """Open a heartbeat-related SQLite store, self-healing corruption:
    quarantine the bad file and retry (up to 3 attempts) instead of leaving
    the whole scheduler dead."""
    import sqlite3

    last_exc: Exception | None = None
    for attempt in range(3):
        # Pre-validate the file with a throwaway connection that we properly
        # close, so the handle is ours to release before quarantining. Without
        # this, loom's HeartbeatStore.__init__ leaves self._db open and
        # unreferenced when the PRAGMA raises, and on Windows the file lock
        # persists — making quarantine fail silently and the scheduler stay dead.
        if db_path.exists():
            conn = None
            try:
                conn = sqlite3.connect(db_path, timeout=5.0)
                conn.execute("PRAGMA quick_check").fetchone()
            except sqlite3.DatabaseError as pre_exc:
                log.warning(
                    "heartbeat %s store pre-validation failed (%s) — quarantining",
                    label, pre_exc,
                )
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
                _quarantine_db(db_path)
                continue
            finally:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass

        try:
            return cls(db_path)
        except sqlite3.DatabaseError as exc:
            last_exc = exc
            log.error(
                "heartbeat %s store unusable (%s) — quarantining and retrying (attempt %d/3)",
                label, exc, attempt + 1,
            )
            _quarantine_db(db_path)
    assert last_exc is not None
    raise last_exc


async def _retry_heartbeat_bootstrap(
    app: Any, agent: Any, sessions: Any, job_tracker: Any, publish_job_event: Any,
) -> None:
    """Keep retrying heartbeat bootstrap every 60s until it succeeds.

    The pre-existing behaviour was one silent failure at startup and zero
    scheduling until the next daemon restart — sometimes for days."""
    attempt = 0
    while True:
        await asyncio.sleep(60)
        attempt += 1
        try:
            scheduler = _startup_heartbeat_calendar(
                app, agent, sessions, job_tracker, publish_job_event,
            )
        except Exception:
            log.exception("heartbeat bootstrap retry %d crashed", attempt)
            scheduler = None
        if scheduler is not None:
            app.state.heartbeat_degraded = False
            log.info("heartbeat bootstrap recovered after %d retry(ies)", attempt)
            return
        log.warning("heartbeat bootstrap still failing (retry %d) — scheduling degraded", attempt)


def _startup_heartbeat_calendar(
    app: FastAPI,
    agent: Any,
    sessions: Any,
    job_tracker: Any,
    publish_job_event: Any,
) -> Any:
    scheduler = None
    try:
        from pathlib import Path

        from loom.heartbeat import (
            HeartbeatRegistry,
            HeartbeatScheduler,
            HeartbeatStore,
        )

        from .. import vault_calendar
        from ..calendar_runtime import (
            set_alarm_store as _set_cal_alarm_store,
        )
        from ..calendar_runtime import (
            set_dispatcher as _set_cal_dispatcher,
        )
        from ..calendar_runtime import (
            set_notifier as _set_cal_notifier,
        )
        from ..heartbeat_drivers import DRIVERS_DIR

        # Calendar bootstrap issues (bad markdown, tz edge cases) must never
        # take the heartbeat scheduler down with them.
        try:
            vault_calendar.ensure_default_calendar()
            vault_calendar.sweep_missed(grace_minutes=5)
        except Exception:
            log.exception("calendar bootstrap (default calendar / missed sweep) failed — continuing")

        from .routes.vault_dispatch import _dispatch_impl as _cal_dispatch

        async def _calendar_dispatcher(
            *,
            path: str,
            event_id: str,
            mode: str = "background",
            occurrence_start: str | None = None,
        ) -> dict:
            import time as _time

            from .. import vault_calendar as _vc
            event_title = ""
            try:
                _cal = _vc.read_calendar(path)
                _found = _vc.find_event(_cal, event_id)
                if _found:
                    event_title = _found[0].title
            except Exception:
                pass
            _log_id = log_store.log_fire(
                heartbeat_id="calendar_trigger",
                event_id=event_id,
                event_title=event_title,
                calendar_path=path,
            )
            _t0 = _time.monotonic()
            _cal_job_id = job_tracker.start(
                type="calendar",
                label=event_title or "Calendar trigger",
                session_id=None,
                extra={"event_id": event_id, "calendar_path": path},
                publish_fn=publish_job_event,
            )
            try:
                result = await _cal_dispatch(
                    path=path, card_id=None, event_id=event_id,
                    mode=mode, a=agent, store=sessions,
                    occurrence_start=occurrence_start,
                )
                _sid = result.get("session_id")
                if _sid:
                    log_store.update_session_id(_log_id, _sid)
                log_store.update_status(
                    _log_id, status="done",
                    duration_ms=int((_time.monotonic() - _t0) * 1000),
                )
                return result
            except Exception as _dispatch_err:
                log_store.update_status(
                    _log_id, status="failed",
                    error=str(_dispatch_err),
                    duration_ms=int((_time.monotonic() - _t0) * 1000),
                )
                raise
            finally:
                job_tracker.done(_cal_job_id, publish_fn=publish_job_event)
        _set_cal_dispatcher(_calendar_dispatcher)

        from .events import SessionEvent

        def _calendar_notifier(payload: dict) -> None:
            # Route the SSE event kind from the payload type so the UI
            # can distinguish persistent alarm cards (calendar_alarm)
            # from fire-and-forget agent-fire alerts (calendar_alert).
            kind = "calendar_alarm" if payload.get("type") == "calendar_alarm" else "calendar_alert"
            event = SessionEvent(kind=kind, data=payload)
            sessions.publish("__calendar__", event)
        _set_cal_notifier(_calendar_notifier)

        heartbeats_dir = Path("~/.nexus/heartbeats").expanduser()
        heartbeats_dir.mkdir(parents=True, exist_ok=True)
        db_path = Path("~/.nexus/heartbeat.db").expanduser()
        registry = HeartbeatRegistry(
            heartbeats_dir=heartbeats_dir,
            additional_dirs=[DRIVERS_DIR],
        )
        registry.scan()
        store = _open_heartbeat_store(HeartbeatStore, db_path, "state")

        from ..heartbeat_log import HeartbeatLogStore
        log_store = _open_heartbeat_store(HeartbeatLogStore, db_path, "fire-log")

        from ..alarm_store import AlarmStore
        alarm_store = _open_heartbeat_store(AlarmStore, db_path, "alarm")
        _set_cal_alarm_store(alarm_store)

        async def _noop_run_fn(instructions: str, messages):
            from loom.loop import AgentTurn
            return AgentTurn(reply="", input_tokens=0, output_tokens=0, tool_calls=0)

        scheduler = HeartbeatScheduler(
            registry, store, run_fn=_noop_run_fn, tick_interval=60.0,
        )
        scheduler.start()
        app.state.heartbeat_scheduler = scheduler
        app.state.heartbeat_registry = registry
        app.state.heartbeat_store = store
        app.state.heartbeat_log_store = log_store
        app.state.alarm_store = alarm_store

        from loom.heartbeat import HeartbeatManager

        def _hb_manager_getter():
            return HeartbeatManager(registry=registry, store=store)

        agent._handlers.hb_manager_getter = _hb_manager_getter

        log.info("heartbeat scheduler started (calendar_trigger registered)")
        app.state.heartbeat_degraded = False
    except Exception:
        log.exception("heartbeat / calendar bootstrap failed — retrying every 60s in background")
        app.state.heartbeat_degraded = True
        try:
            app.state.heartbeat_bootstrap_task = asyncio.create_task(
                _retry_heartbeat_bootstrap(
                    app, agent, sessions, job_tracker, publish_job_event,
                )
            )
        except RuntimeError:
            pass  # no running event loop (unit tests) — nothing to retry on
    return scheduler


async def _startup_workflows(app: FastAPI, agent: Any, sessions: Any) -> None:
    try:
        from .. import home as _wf_home
        from ..workflows.engine import WorkflowEngine
        from ..workflows.store import WorkflowStore

        wf_db = str(_wf_home.workflow_runs_db())
        wf_store = WorkflowStore(wf_db)
        wf_engine = WorkflowEngine(wf_store)
        app.state.workflow_store = wf_store
        app.state.workflow_engine = wf_engine

        # Wire the workflow engine into the agent-facing trigger tools so
        # bots can run_now triggers from inside a turn.
        try:
            from nexus.tools.trigger_tool import set_engine_getter

            set_engine_getter(lambda: wf_engine)
        except Exception:
            log.debug("trigger tools: engine getter not wired", exc_info=True)

        reconciled = wf_store.reconcile_stale_runs()
        if reconciled:
            log.info("reconciled %d stale workflow runs", reconciled)
        cleaned = wf_store.cleanup_old_runs(30)
        if cleaned:
            log.info("cleaned up %d old workflow runs (>30d)", cleaned)

        if agent is not None:
            wf_engine._agent = agent
        if sessions is not None:
            wf_engine._sessions = sessions

        from .routes.workflows import init as _wf_init
        _wf_init(wf_store, wf_engine)

        from ..workflows.triggers.event import EventTriggerListener
        from ..workflows.triggers.event import set_engine_ref as _set_evt_ref
        from ..workflows.triggers.fs_watch import FsWatchTriggerDriver
        from ..workflows.triggers.fs_watch import set_engine_ref as _set_fsw_ref
        from ..workflows.triggers.rss import RssTriggerDriver
        from ..workflows.triggers.rss import set_engine_ref as _set_rss_ref
        from ..workflows.triggers.webhook import WebhookTriggerDriver

        webhook_driver = WebhookTriggerDriver(wf_store)
        event_listener = EventTriggerListener(wf_store)
        fsw_driver = FsWatchTriggerDriver(wf_store)
        rss_driver = RssTriggerDriver(wf_store)

        _set_evt_ref(wf_engine)
        _set_fsw_ref(wf_engine)
        _set_rss_ref(wf_engine)

        from ..workflows.triggers.event import set_engine_ref as _set_engine_evt
        _set_engine_evt(wf_engine)

        # Heartbeat-driver refs: schedule triggers dispatch through the
        # engine and the cleanup driver needs the run store. Without this
        # wiring both drivers silently no-op (state is JSON-persisted, so
        # the refs must be injected, not stored in driver state).
        from ..heartbeat_drivers.workflow_cleanup.driver import set_store_ref as _set_wclean_ref
        from ..heartbeat_drivers.workflow_schedule.driver import set_engine_ref as _set_wsched_ref
        _set_wsched_ref(wf_engine)
        _set_wclean_ref(wf_store)

        app.state.workflow_webhook_driver = webhook_driver
        app.state.workflow_event_listener = event_listener
        app.state.workflow_fsw_driver = fsw_driver
        app.state.workflow_rss_driver = rss_driver

        try:
            loop = asyncio.get_running_loop()
            loop.create_task(event_listener.start())
        except Exception:
            log.exception("workflow event listener start failed")

        # Re-register fs_watch/event/rss triggers for workflows that
        # already existed before this restart — otherwise those
        # stateful drivers stay silent until each workflow is re-saved.
        try:
            from .routes.workflows import reregister_workflow_triggers
            await reregister_workflow_triggers(app)
        except Exception:
            log.exception("workflow trigger re-registration failed")

        log.info("workflow engine initialised")
    except Exception:
        log.exception("workflow engine bootstrap failed")


async def _startup_mcp_manager(nexus_cfg: Any, agent: Any, app: FastAPI) -> Any:
    mcp_manager = None
    try:
        from ..mcp_lifecycle import build_mcp_manager, start_mcp
        mcp_mgr = build_mcp_manager(nexus_cfg)
        if mcp_mgr is not None:
            tool_reg = getattr(agent._loom, "_tools", None)
            if tool_reg is not None:
                await start_mcp(mcp_mgr, tool_reg, agent=agent)
                mcp_manager = mcp_mgr
                app.state.mcp_manager = mcp_manager
    except Exception:
        log.exception("MCP bootstrap failed")
    return mcp_manager


def _startup_mcp_server_mode(nexus_cfg: Any, agent: Any, store: Any, job_tracker: Any, main_loop: Any) -> None:
    try:

        from ..mcp_lifecycle import start_mcp_server
        tool_reg = getattr(agent._loom, "_tools", None)
        if tool_reg is not None:
            from ..home import sessions_db
            from ..server.project_store import ProjectStore

            start_mcp_server(
                nexus_cfg,
                tool_reg,
                chat_deps={
                    "agent": agent,
                    "store": store,
                    "tracker": job_tracker,
                    "project_store": ProjectStore(sessions_db()),
                    "main_loop": main_loop,
                },
            )
    except Exception:
        log.exception("MCP server mode failed")


def _startup_broker_poller(app: FastAPI, agent: Any) -> None:
    try:
        from ..broker.client import BrokerClient
        from ..broker.poller import BrokerPoller
        from ..broker.registry import get_registry
        broker_client = BrokerClient()
        if broker_client.available:
            get_registry()
            wf_engine = getattr(app.state, "workflow_engine", None)
            poller = BrokerPoller(
                broker_client,
                agent=agent,
                workflow_engine=wf_engine,
            )
            poller.start()
            app.state.broker_poller = poller
            log.info("broker poller started")
        else:
            log.info("broker poller skipped: no broker_api_key configured")
    except Exception:
        log.exception("broker poller start failed")


def _startup_telegram(
    app: FastAPI,
    agent: Any,
    sessions: Any,
    job_tracker: Any,
    publish_job_event: Any,
) -> None:
    try:
        from ..config_file import load_cached as load_config
        from ..telegram.poller import build_telegram_poller

        tg_cfg = load_config().telegram
        if not tg_cfg.enabled:
            return
        if not tg_cfg.allowed_user_ids:
            log.warning(
                "telegram: allowed_user_ids is empty — every message will be "
                "rejected. Add your Telegram user id (send /id to the bot, or "
                "check @userinfobot) under [telegram].allowed_user_ids "
                "(Settings → Features → Telegram)."
            )
        poller = build_telegram_poller(
            cfg=tg_cfg,
            agent=agent,
            store=sessions,
            tracker=job_tracker,
            publish_job_event=publish_job_event,
        )
        if poller is None:
            log.warning(
                "telegram: enabled but no bot token found under %r "
                "(env var or ~/.nexus/secrets.toml) — poller not started. "
                "Configure it in Settings → Features → Telegram.",
                tg_cfg.bot_token_env,
            )
            return
        poller.start()
        app.state.telegram_poller = poller
        log.info("telegram poller started")
    except Exception:
        log.exception("telegram poller start failed")


async def _shutdown_telegram(app: FastAPI) -> None:
    try:
        poller = getattr(app.state, "telegram_poller", None)
        if poller is not None:
            await poller.stop()
    except Exception:
        log.exception("telegram poller stop failed")


def _discovery_targets(nexus_cfg: Any) -> list[tuple[str, str]]:
    """Providers whose context windows can be discovered at runtime.

    Today that's LM Studio only (``catalog_id = "lmstudio"``): its native
    ``/api/v0/models`` reports the per-model window, and OpenAI-compat
    servers in general don't. A hand-written config without ``catalog_id``
    opts out silently — probing arbitrary local servers would 404-spam the
    log every cycle.
    """
    targets: list[tuple[str, str]] = []
    for name, pcfg in (getattr(nexus_cfg, "providers", None) or {}).items():
        if getattr(pcfg, "catalog_id", "") != "lmstudio":
            continue
        base_url = (getattr(pcfg, "base_url", "") or "").strip()
        if base_url:
            targets.append((str(name), base_url))
    return targets


def _startup_context_window_discovery(nexus_cfg: Any) -> asyncio.Task[None] | None:
    """Discover context windows for local LLM servers (LM Studio).

    Configured ``[[models]].context_window`` wins (checked first by
    ``effective_context_window``); this fills the gap for models the static
    registry can't classify — a 256K nemotron fell to the 32K fallback and
    thrashed on a ~10K usable budget (2026-11-21). The task fetches
    immediately, then re-fetches on the module TTL so a model reloaded with
    a different context lands without a daemon restart. Failures are soft:
    LM Studio being off must not break startup.
    """
    from ..agent.discovered_windows import TTL_SECONDS, refresh

    targets = _discovery_targets(nexus_cfg)
    if not targets:
        return None

    async def _refresh_loop() -> None:
        while True:
            for pname, base_url in targets:
                try:
                    await refresh(pname, base_url)
                except Exception:
                    log.exception("context-window refresh failed for %s", pname)
            await asyncio.sleep(TTL_SECONDS)

    log.info(
        "context-window discovery: %d provider target(s): %s",
        len(targets), [name for name, _ in targets],
    )
    return asyncio.create_task(_refresh_loop())


def _shutdown_context_window_discovery(task: asyncio.Task[None] | None) -> None:
    if task is not None:
        task.cancel()


def _shutdown_vault_cache(task: asyncio.Task[None]) -> None:
    task.cancel()


def _shutdown_heartbeat(app: Any) -> None:
    retry_task = getattr(app.state, "heartbeat_bootstrap_task", None)
    if retry_task is not None:
        retry_task.cancel()
        app.state.heartbeat_bootstrap_task = None
    scheduler = getattr(app.state, "heartbeat_scheduler", None)
    if scheduler is not None:
        try:
            scheduler.stop()
        except Exception:
            log.exception("heartbeat scheduler stop failed")


def _shutdown_local_llm() -> None:
    try:
        from ..local_llm import manager as _local_mgr
        _local_mgr.stop_all()
    except Exception:
        log.exception("local_llm stop_all failed")


def _shutdown_ocr() -> None:
    try:
        from ..ocr_server import stop as _ocr_stop
        _ocr_stop()
    except Exception:
        log.exception("[ocr_server] stop failed")


def _shutdown_memory_store() -> None:
    from ..agent.memory import close_memory_store
    close_memory_store()


def _shutdown_dream_store() -> None:
    try:
        from ..dream.engine import close_store as _close_dream_store
        _close_dream_store()
    except Exception:
        log.exception("dream store close failed")


async def _shutdown_workflows(app: FastAPI) -> None:
    try:
        wf_store = getattr(app.state, "workflow_store", None)
        if wf_store is not None:
            wf_store.close()
    except Exception:
        log.exception("workflow store close failed")
    try:
        fsw = getattr(app.state, "workflow_fsw_driver", None)
        if fsw is not None:
            fsw.stop_all()
    except Exception:
        log.exception("workflow fs_watch stop failed")
    try:
        evt = getattr(app.state, "workflow_event_listener", None)
        if evt is not None:
            await evt.stop()
    except Exception:
        log.exception("workflow event listener stop failed")
    try:
        rss = getattr(app.state, "workflow_rss_driver", None)
        if rss is not None:
            await rss.stop_all()
    except Exception:
        log.exception("workflow rss driver stop failed")


async def _shutdown_mcp(mcp_manager: Any) -> None:
    if mcp_manager is not None:
        try:
            from ..mcp_lifecycle import stop_mcp
            await stop_mcp(mcp_manager)
        except Exception:
            log.exception("MCP shutdown failed")


async def _shutdown_broker(app: FastAPI) -> None:
    try:
        broker_poller = getattr(app.state, "broker_poller", None)
        if broker_poller is not None:
            await broker_poller.stop()
    except Exception:
        log.exception("broker poller stop failed")


async def _shutdown_browser(app: FastAPI) -> None:
    """Stop managed-Chrome instances (idle reaper + open CDP sockets).

    Best-effort: a Chrome left running is harmless — the next app start
    probe-reuses it (crash-safe by design).
    """
    manager = getattr(app.state, "browser_manager", None)
    if manager is None:
        return
    try:
        await asyncio.wait_for(manager.stop_all(), timeout=10.0)
    except Exception:
        log.exception("browser manager shutdown failed")


def create_lifespan(state: dict[str, Any]):
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        graphrag_cfg = state["graphrag_cfg"]
        nexus_cfg = state["nexus_cfg"]
        mutable_state = state["mutable_state"]
        agent = state["agent"]
        sessions = state["sessions"]
        job_tracker = state["job_tracker"]
        publish_job_event = state["publish_job_event"]
        main_loop = asyncio.get_running_loop()

        log.info("Lifespan starting (graphrag_cfg=%s)", "present" if graphrag_cfg is not None else "None")

        _startup_local_migration(mutable_state, agent)
        _setup_nexus_logging()
        _startup_event_bus()
        _vault_cache_task = _start_vault_cache_listener()
        _startup_tunnel_cleanup()
        _startup_tmp_dir_sweep()
        _startup_vault_watcher(nexus_cfg)
        await _startup_local_llm(mutable_state, agent)
        await _startup_ocr()
        _startup_hitl_sweep(sessions)
        await _startup_graphrag(graphrag_cfg, nexus_cfg)
        _startup_heartbeat_calendar(
            app, agent, sessions, job_tracker, publish_job_event,
        )
        await _startup_workflows(app, agent, sessions)
        mcp_manager = await _startup_mcp_manager(nexus_cfg, agent, app)
        _startup_mcp_server_mode(nexus_cfg, agent, sessions, job_tracker, main_loop)
        _startup_broker_poller(app, agent)
        _startup_telegram(app, agent, sessions, job_tracker, publish_job_event)
        _discovery_task = _startup_context_window_discovery(nexus_cfg)

        try:
            yield
        finally:
            _shutdown_context_window_discovery(_discovery_task)
            _shutdown_vault_cache(_vault_cache_task)
            _shutdown_vault_watcher()
            _shutdown_heartbeat(app)
            _shutdown_local_llm()
            _shutdown_ocr()
            _shutdown_memory_store()
            _shutdown_dream_store()
            await _shutdown_workflows(app)
            await _shutdown_mcp(mcp_manager)
            await _shutdown_broker(app)
            await _shutdown_browser(app)
            await _shutdown_telegram(app)
            await agent.aclose()

    return lifespan
