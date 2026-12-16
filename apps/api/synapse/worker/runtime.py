"""One event loop and one set of connections per worker process.

Celery runs a task as a plain function, so each task calls `runtime.run(...)`, which drives the
process's single loop. Engines and Redis are created inside that loop on first use, so they are
bound to it for the life of the process.
"""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import structlog
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import OperationalError

from synapse.agents import job as agent_job
from synapse.agents import supervisor as agent_supervisor
from synapse.agents.config import load_agents_config
from synapse.agents.core.events import request_key, stream_key
from synapse.agents.specialists.map import MapSettings, live_ports, map_specialist
from synapse.agents.specialists.planner import planner_specialist
from synapse.agents.specialists.tutor import tutor_specialist
from synapse.audit import service as audit
from synapse.budget import service as budget_service
from synapse.budget.config import load_budget_config
from synapse.budget.service import Budgeter
from synapse.byo_keys.cipher import cipher_from_settings
from synapse.byo_keys.port import learner_keys_for
from synapse.demo_seed import seed as demo_history
from synapse.graph.extendbuild import ExtensionBuilder
from synapse.graph.mapbuild import MapBuilder, sweep_expired
from synapse.graph.service import ConceptWriter
from synapse.learning import reminders
from synapse.learning.grading import sweep_pending
from synapse.learning.questionfill import QuestionFiller, after_map_commit, sweep_expired_fills
from synapse.memory import export as exports
from synapse.memory import extraction as extraction
from synapse.memory import reset as resets
from synapse.memory import service as memory
from synapse.memory.storage import ObjectStore, build_store
from synapse.platform.db import ContentDatabase, Database, MaintDatabase, SchedDatabase
from synapse.platform.email import Mailer, ResendMailer
from synapse.platform.embedder import FastEmbedder
from synapse.platform.jobs import (
    DEFAULT_QUEUE,
    DELETION_TASK,
    EXPORT_TASK,
    EXTRACTION_TASK,
    QUESTION_FILL_TASK,
    RESET_TASK,
    build_celery,
    send_async,
)
from synapse.platform.llm.gateway import build_gateway
from synapse.platform.llm.langfuse import build_eraser, build_trace_store
from synapse.platform.llm.trace_purge import PurgeReport, purge_enabled, run_purge
from synapse.platform.settings import Settings, load_settings
from synapse.platform.telemetry import configure_telemetry, instrument_engine
from synapse.tutor.relate import planner as relate_planner
from synapse.tutor.service import sweep_stale
from synapse.worker.sweeps import every_minute_isolated

# Infrastructure that may be back in a moment. Anything else is a bug and goes to Sentry.
TRANSIENT: tuple[type[Exception], ...] = (
    OSError,
    OperationalError,
    RedisConnectionError,
    RedisTimeoutError,
)


log = structlog.get_logger("synapse.worker")
EXTRACTION_RESEND_SECONDS = 120
EXPORT_RESEND_SECONDS = 120
RESET_RESEND_SECONDS = 120


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(slots=True)
class Resources:
    builder: MapBuilder
    extender: ExtensionBuilder
    filler: QuestionFiller
    sweep: Callable[[datetime], Awaitable[int]]
    delete: Callable[[UUID, datetime], Awaitable[memory.Outcome]]
    extract: Callable[[UUID, datetime], Awaitable[extraction.Outcome]]
    relate: Callable[[UUID, datetime], Awaitable[relate_planner.Outcome]]
    export: Callable[[UUID, datetime], Awaitable[exports.Attempt]]
    reset: Callable[[UUID, datetime], Awaitable[resets.Attempt]]
    purge: Callable[[datetime], Awaitable[PurgeReport]]
    purge_audit: Callable[[datetime], Awaitable[int]]
    remind: Callable[[datetime], Awaitable[int]]
    seed_demo: Callable[[datetime], Awaitable[demo_history.SeedReport | None]]
    run_agent: Callable[[UUID, UUID], Awaitable[str]]
    sweep_agents: Callable[[datetime], Awaitable[int]]
    close: Callable[[], Coroutine[Any, Any, None]]


class Runtime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._runner = asyncio.Runner()
        self._resources: Resources | None = None

    def run[T](self, work: Coroutine[Any, Any, T]) -> T:
        return self._runner.run(work)

    async def resources(self) -> Resources:
        if self._resources is None:
            self._resources = self._build()
        return self._resources

    def _build(self) -> Resources:
        settings = self.settings
        database = Database(settings.database_url.get_secret_value())
        content_db = ContentDatabase(settings.require("content_database_url"))
        sched_db = SchedDatabase(settings.require("sched_database_url"))
        maint_db = MaintDatabase(settings.require("maint_database_url"))
        eraser = build_eraser(settings)
        for engine in (database.engine, content_db.engine, sched_db.engine, maint_db.engine):
            instrument_engine(engine.sync_engine)
        redis = Redis.from_url(settings.redis_url.get_secret_value())
        budget_config = (
            load_budget_config(settings.budgets_file) if settings.flags().budgets else None
        )
        budget = Budgeter(database, budget_config, _now) if budget_config is not None else None
        byo_cipher = cipher_from_settings(settings)
        gateway = build_gateway(
            settings,
            budget=budget,
            keys=learner_keys_for(settings, database, byo_cipher, _now),
        )
        concepts = ConceptWriter(
            content_db, FastEmbedder(settings.embedding_cache_dir), gateway, _now
        )
        builder = MapBuilder(
            content_db=content_db,
            redis=redis,
            gateway=gateway,
            concepts=concepts,
            clock=_now,
            max_depth=settings.map_max_depth,
            max_nodes=settings.map_max_nodes,
            deadline_seconds=settings.map_build_timeout_seconds,
            transient=TRANSIENT,
        )

        extender = ExtensionBuilder(
            database=database,
            content_db=content_db,
            redis=redis,
            gateway=gateway,
            concepts=concepts,
            clock=_now,
            max_nodes=settings.map_extend_max_nodes,
            deadline_seconds=settings.map_build_timeout_seconds,
            transient=TRANSIENT,
        )

        filler = QuestionFiller(
            content_db=content_db, gateway=gateway, clock=_now, transient=TRANSIENT
        )
        publisher = build_celery(settings)

        async def dispatch(fill_id: UUID, traceparent: str | None, request_id: str | None) -> None:
            await send_async(
                publisher,
                QUESTION_FILL_TASK,
                fill_id,
                queue=DEFAULT_QUEUE,
                traceparent=traceparent,
                request_id=request_id,
            )

        map_hook = after_map_commit(content_db, _now, dispatch)
        builder.on_commit(map_hook)

        async def forget_runs(run_ids: Sequence[UUID]) -> None:
            # A run's event stream and its waiting request text are not in the database.
            keys = [key for run_id in run_ids for key in (stream_key(run_id), request_key(run_id))]
            if keys:
                await redis.delete(*keys)

        async def delete(user_id: UUID, now: datetime) -> memory.Outcome:
            return await memory.run_deletion(
                maint_db, eraser, export_store(), user_id, now=now, forget_runs=forget_runs
            )

        async def claim_resend(user_id: UUID) -> bool:
            # One resend per user per quarter hour, whatever the number of sweeping workers.
            key = f"syn:deletion:resend:{user_id}"
            return bool(
                await redis.set(key, "1", nx=True, ex=int(memory.RESEND_AFTER.total_seconds()))
            )

        async def send_deletion(user_id: UUID) -> None:
            await send_async(
                publisher,
                DELETION_TASK,
                user_id,
                queue=DEFAULT_QUEUE,
                traceparent=None,
                request_id=None,
            )

        async def claim_extraction(extraction_id: UUID) -> bool:
            # One message per row per two minutes, whatever the number of sweeping workers.
            key = f"syn:extraction:send:{extraction_id}"
            return bool(await redis.set(key, "1", nx=True, ex=EXTRACTION_RESEND_SECONDS))

        async def send_extraction(
            extraction_id: UUID, traceparent: str | None, request_id: str | None
        ) -> None:
            await send_async(
                publisher,
                EXTRACTION_TASK,
                extraction_id,
                queue=DEFAULT_QUEUE,
                traceparent=traceparent,
                request_id=request_id,
            )

        async def sweep_extractions(now: datetime) -> int:
            return await extraction.sweep(
                sched_db=sched_db,
                database=database,
                claim=claim_extraction,
                dispatch=send_extraction,
                now=now,
            )

        async def relate(plan_id: UUID, now: datetime) -> relate_planner.Outcome:
            return await relate_planner.run(
                sched_db=sched_db,
                database=database,
                gateway=gateway,
                plan_id=plan_id,
                now=now,
            )

        async def extract(extraction_id: UUID, now: datetime) -> extraction.Outcome:
            return await extraction.run(
                sched_db=sched_db,
                database=database,
                gateway=gateway,
                extraction_id=extraction_id,
                now=now,
                clock=_now,
            )

        sweep_memory = every_minute_isolated(
            sweep_extractions, failed_event="extraction_sweep_failed"
        )

        # Made on the first export job or sweep, so a worker that runs no export needs no link
        # settings.
        stores: list[ObjectStore] = []

        def export_store() -> ObjectStore:
            if not stores:
                stores.append(build_store(settings))
            return stores[0]

        async def claim_export_send(export_id: UUID) -> bool:
            # One resend per archive per two minutes, whatever the number of sweeping workers.
            key = f"syn:export:send:{export_id}"
            return bool(await redis.set(key, "1", nx=True, ex=EXPORT_RESEND_SECONDS))

        async def send_export(
            export_id: UUID, traceparent: str | None, request_id: str | None
        ) -> None:
            await send_async(
                publisher,
                EXPORT_TASK,
                export_id,
                queue=DEFAULT_QUEUE,
                traceparent=traceparent,
                request_id=request_id,
            )

        async def run_export(export_id: UUID, now: datetime) -> exports.Attempt:
            return await exports.run(
                sched_db=sched_db,
                database=database,
                store=export_store(),
                export_id=export_id,
                now=now,
            )

        async def sweep_exports(now: datetime) -> int:
            # A failure here (a store that is not configured, say) must not stop the other sweeps.
            try:
                return await exports.sweep(
                    sched_db=sched_db,
                    database=database,
                    store=export_store(),
                    claim=claim_export_send,
                    dispatch=send_export,
                    now=now,
                )
            except Exception as error:
                log.error("export_sweep_failed", error_type=type(error).__name__)
                return 0

        async def claim_reset_send(reset_id: UUID) -> bool:
            key = f"syn:reset:send:{reset_id}"
            return bool(await redis.set(key, "1", nx=True, ex=RESET_RESEND_SECONDS))

        async def send_reset(
            reset_id: UUID, traceparent: str | None, request_id: str | None
        ) -> None:
            await send_async(
                publisher,
                RESET_TASK,
                reset_id,
                queue=DEFAULT_QUEUE,
                traceparent=traceparent,
                request_id=request_id,
            )

        async def run_reset(reset_id: UUID, now: datetime) -> resets.Attempt:
            return await resets.run(
                sched_db=sched_db,
                maint=maint_db,
                store=export_store(),
                reset_id=reset_id,
                now=now,
            )

        async def sweep_resets(now: datetime) -> int:
            try:
                return await resets.sweep(
                    sched_db=sched_db, claim=claim_reset_send, dispatch=send_reset, now=now
                )
            except Exception as error:
                log.error("memory_reset_sweep_failed", error_type=type(error).__name__)
                return 0

        release_expired: Callable[[datetime], Awaitable[int]] | None = None
        if budget_config is not None:
            config = budget_config

            async def release_expired(now: datetime) -> int:
                return await budget_service.sweep(database, now=now, config=config)

        sweep_budget = every_minute_isolated(release_expired)

        async def sweep(now: datetime) -> int:
            released = await sweep_budget(now)
            maps = await sweep_expired(
                sched_db=sched_db, content_db=content_db, redis=redis, now=now
            )
            fills = await sweep_expired_fills(sched_db=sched_db, content_db=content_db, now=now)
            grades = await sweep_pending(
                sched_db=sched_db, database=database, gateway=gateway, now=now
            )
            replies = await sweep_stale(sched_db=sched_db, database=database, now=now)
            resent = await memory.sweep_deletions(
                sched_db=sched_db, claim=claim_resend, dispatch=send_deletion, now=now
            )
            queued = await sweep_memory(now)
            exported = await sweep_exports(now)
            reset = await sweep_resets(now)
            runs = await sweep_agents(now)
            return (
                released
                + maps
                + fills
                + grades
                + replies
                + resent
                + queued
                + exported
                + reset
                + runs
            )

        # The nightly LLM debug-text purge (ADR 0009). Off unless purge_enabled: no store is made.
        trace_store = build_trace_store(settings) if purge_enabled(settings) else None

        async def purge_audit(now: datetime) -> int:
            return await audit.purge_expired(maint_db, now=now)

        async def purge_traces(now: datetime) -> PurgeReport:
            if trace_store is None:
                return PurgeReport(mode="purge", listed=0, requested=0)
            return await run_purge(
                trace_store,
                now=now,
                keeps_30_days=settings.langfuse_retains_30_days,
                calls_per_minute=settings.langfuse_purge_calls_per_minute,
            )

        # Reminder emails (hourly): the mailer and the links exist only when reminders are on.
        remind_mailer: Mailer | None = None
        if settings.flags().reminders and settings.resend_api_key is not None:
            remind_mailer = ResendMailer(
                settings.resend_api_key.get_secret_value(), settings.email_from or ""
            )
        reminder_secret = settings.reminder_link_secret

        async def remind(now: datetime) -> int:
            if remind_mailer is None or reminder_secret is None or settings.web_base_url is None:
                return 0
            return await reminders.sweep(
                sched_db=sched_db,
                database=database,
                mailer=remind_mailer,
                web_base_url=settings.web_base_url,
                secret=reminder_secret.get_secret_value().encode(),
                now=now,
            )

        # An agent run's steps and its tools go through their own gateway without the budget port:
        # the run holds its worst case once, at the start (the budget service), and each step is
        # charged to that hold, so a step does not reserve a second time.
        run_gateway = build_gateway(
            settings, budget=None, keys=learner_keys_for(settings, database, byo_cipher, _now)
        )
        agent_limits = load_agents_config()
        # The map specialist's model calls are shared content: they go through the worker's gateway,
        # which has the budget port, so the instance account pays for them.
        map_ports = live_ports(
            content_db=content_db,
            concepts=concepts,
            gateway=gateway,
            clock=_now,
            after_commit=(map_hook,),
        )
        run_deps = agent_job.RunDeps(
            database=database,
            redis=redis,
            gateway=run_gateway,
            limits=agent_limits,
            budget_config=budget_config,
            # The supervisor picks the route; its one model call is charged to the learner.
            route=agent_supervisor.route_with(run_gateway),
            specialists={
                "map": map_specialist(
                    map_ports,
                    MapSettings(
                        max_nodes=settings.map_max_nodes,
                        max_depth=settings.map_max_depth,
                        budget_config=budget_config,
                    ),
                ),
                # The tutor's model calls are the learner's, so they use the run's gateway.
                "tutor": tutor_specialist(),
                # The planner reads the learner's map and dues, and its calls are the learner's too.
                "planner": planner_specialist(),
            },
            clock=_now,
            shared_gateway=gateway,
        )

        # The demo history (daily, from Beat): the same embedder as the concept writer.
        demo_embedder = FastEmbedder(settings.embedding_cache_dir)

        async def seed_demo(now: datetime) -> demo_history.SeedReport | None:
            return await demo_history.run(
                maint_db,
                demo_embedder,
                fixture=demo_history.load(),
                seed_time=now,
            )

        async def run_agent(run_id: UUID, user_id: UUID) -> str:
            return await agent_job.run_agent(run_deps, run_id, user_id)

        async def sweep_agents(now: datetime) -> int:
            # A failure here must not stop the other sweeps; the next pass tries again.
            try:
                return await agent_job.sweep_expired(
                    sched_db=sched_db,
                    database=database,
                    redis=redis,
                    budget_config=budget_config,
                    now=now,
                )
            except Exception as error:
                log.error("agent_sweep_failed", error_type=type(error).__name__)
                return 0

        async def close() -> None:
            await run_gateway.flush()
            await gateway.flush()
            await redis.aclose()
            publisher.close()
            if remind_mailer is not None:
                await remind_mailer.aclose()
            for db in (database, content_db, sched_db, maint_db):
                await db.dispose()

        return Resources(
            builder,
            extender,
            filler,
            sweep,
            delete,
            extract,
            relate,
            run_export,
            run_reset,
            purge_traces,
            purge_audit,
            remind,
            seed_demo,
            run_agent,
            sweep_agents,
            close,
        )

    def shutdown(self) -> None:
        if self._resources is not None:
            self._runner.run(self._resources.close())
            self._resources = None
        self._runner.close()


_runtime: Runtime | None = None


def shutdown_runtime() -> None:
    """End the process's runtime, if one was made: send pending LLM traces, close connections."""
    global _runtime
    runtime, _runtime = _runtime, None
    if runtime is not None:
        runtime.shutdown()


def get_runtime() -> Runtime:
    """The process's runtime, made on first use (telemetry is set up once, here)."""
    global _runtime  # one per worker process, like the loggers and tracer provider
    if _runtime is None:
        settings = load_settings()
        configure_telemetry(settings)
        _runtime = Runtime(settings)
    return _runtime
