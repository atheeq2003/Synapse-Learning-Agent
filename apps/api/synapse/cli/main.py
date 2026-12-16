"""The `synapse` operator command. Run `synapse --help` for the commands."""

import argparse
import asyncio
import json
import math
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from synapse.audit import service as audit
from synapse.audit.core.events import Actor, EventType, Result
from synapse.budget import cost_report
from synapse.budget import service as budget_service
from synapse.budget.config import load_budget_config
from synapse.budget.core.reconcile import Reconciliation
from synapse.budget.errors import BudgetConfigError
from synapse.cli import accounts, release
from synapse.cli.demo import seed_demo
from synapse.cli.smoke import main as smoke_main
from synapse.errors import NotFoundError
from synapse.graph import service as graph
from synapse.identity.core.emails import normalize
from synapse.learning import config as mastery_config
from synapse.learning import rescore, retraction
from synapse.learning.config import MasteryConfigError
from synapse.learning.core.mastery import Rules
from synapse.platform.db import (
    ContentDatabase,
    Database,
    MaintDatabase,
    SchedDatabase,
    UnitOfWork,
    UserScope,
)
from synapse.platform.embedder import FastEmbedder
from synapse.platform.llm.langfuse import CostReadError, build_cost_reader
from synapse.platform.llm.prompt_check import DEFAULT_BASE, PromptCheckError, check_prompts
from synapse.platform.maint import delete_user, maint_url_from_env, migrate_url_from_env
from synapse.platform.roles import bootstrap_roles
from synapse.platform.settings import SettingsError, load_settings
from synapse.platform.telemetry.logs import set_user_ref_secret, user_ref


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="synapse", description="Synapse operator commands.")
    groups = parser.add_subparsers(dest="group", required=True, metavar="COMMAND")
    roles = groups.add_parser("roles", help="manage database roles")
    actions = roles.add_subparsers(dest="action", required=True, metavar="ACTION")
    actions.add_parser(
        "bootstrap",
        help="create or update the app and migrate roles (connects with ADMIN_DATABASE_URL)",
    )
    maint = groups.add_parser("maint", help="maintenance actions (connect as MIGRATE_DATABASE_URL)")
    maint_actions = maint.add_subparsers(dest="action", required=True, metavar="ACTION")
    delete = maint_actions.add_parser(
        "delete-user", help="delete one user and everything cascading from it, by email"
    )
    delete.add_argument("--email", required=True, help="the user's email address")
    reapply = maint_actions.add_parser(
        "reapply-deletions",
        help="after a restore, delete again the accounts on the tombstone list "
        "(and the ones the restored database records); needs USER_REF_SECRET, "
        "MIGRATE_DATABASE_URL and MAINT_DATABASE_URL",
    )
    reapply.add_argument(
        "--tombstones",
        required=True,
        metavar="FILE",
        help="the tombstone list, one user reference per line ('-' reads standard input)",
    )
    users = groups.add_parser("users", help="operator actions on accounts")
    user_actions = users.add_subparsers(dest="action", required=True, metavar="ACTION")
    reset = user_actions.add_parser(
        "reset-password",
        help="set a new password for an account whose owner cannot sign in (for example "
        "email is off); signs every session out and is audited (connects as "
        "MIGRATE_DATABASE_URL). The password is read from a terminal, or from standard input",
    )
    reset.add_argument("--email", required=True, help="the account's email address")
    config = groups.add_parser("config", help="check the settings")
    config_actions = config.add_subparsers(dest="action", required=True, metavar="ACTION")
    config_actions.add_parser(
        "check",
        help="every setting loads: names each missing or invalid one and exits 1 otherwise",
    )
    groups.add_parser(
        "smoke",
        help="sign up, sign in and read /v1/me on a running API "
        "(env API_BASE_URL, SMOKE_EMAIL, SMOKE_PASSWORD, optional WEB_BASE_URL)",
    )
    cost = groups.add_parser(
        "cost-report",
        help="compare each settled user's spend for a month with Langfuse's cost (connects as "
        "SCHED_DATABASE_URL; needs the Langfuse keys and USER_REF_SECRET)",
    )
    cost.add_argument("--month", required=True, help="the month to check, as YYYY-MM (UTC)")
    budget = groups.add_parser("budget", help="budget upkeep (connects as DATABASE_URL)")
    budget_actions = budget.add_subparsers(dest="action", required=True, metavar="ACTION")
    budget_actions.add_parser(
        "sweep", help="release reservations that expired; run it every minute"
    )
    breaker = groups.add_parser(
        "breaker",
        help="the daily spend breaker (connects as MIGRATE_DATABASE_URL)",
    )
    breaker_actions = breaker.add_subparsers(dest="action", required=True, metavar="ACTION")
    set_limit = breaker_actions.add_parser(
        "set-limit", help="set the instance's daily spend limit and record it in the audit log"
    )
    set_limit.add_argument("--usd", required=True, type=float, help="dollars a UTC day, above 0")
    prompts = groups.add_parser("prompts", help="check the versioned prompt files")
    prompt_actions = prompts.add_subparsers(dest="action", required=True, metavar="ACTION")
    check = prompt_actions.add_parser(
        "check",
        help="prompt files parse and none was edited since the base (a change is a new version)",
    )
    check.add_argument(
        "--base", default=DEFAULT_BASE, help=f"compare with this ref ({DEFAULT_BASE})"
    )
    check.add_argument(
        "--skip-history", action="store_true", help="only check the files, not what changed"
    )
    rescore = groups.add_parser(
        "rescore",
        help="replay learners under config/mastery.yaml after a weight change "
        "(connects as MAINT_DATABASE_URL)",
    )
    rescore.add_argument(
        "--concept",
        action="append",
        type=UUID,
        metavar="ID",
        help="only learners with evidence on this concept or on one that depends on it "
        "(repeat for more); without it, every learner",
    )
    basemap = groups.add_parser("basemap", help="cached base maps (connects as MAINT_DATABASE_URL)")
    basemap_actions = basemap.add_subparsers(dest="action", required=True, metavar="ACTION")
    rebuild_cmd = basemap_actions.add_parser(
        "rebuild",
        help="drop a topic's cached base map so the next request builds it again; a concept "
        "that has evidence, a thread or another reference is kept",
    )
    rebuild_cmd.add_argument(
        "--topic", required=True, type=UUID, metavar="ID", help="the canonical topic's concept id"
    )
    concepts_cmd = groups.add_parser(
        "concepts", help="the shared concept graph (connects as MAINT_DATABASE_URL)"
    )
    concept_actions = concepts_cmd.add_subparsers(dest="action", required=True, metavar="ACTION")
    merge_cmd = concept_actions.add_parser(
        "merge",
        help="merge a concept into another: writes an alias, moves its edges (re-checking for "
        "loops) and rescores the learners it touches",
    )
    merge_cmd.add_argument("old", type=UUID, metavar="OLD_ID", help="the concept that goes away")
    merge_cmd.add_argument("new", type=UUID, metavar="NEW_ID", help="the concept it merges into")
    embeddings_cmd = groups.add_parser(
        "embeddings", help="the concept vectors (connects as MAINT_DATABASE_URL)"
    )
    embedding_actions = embeddings_cmd.add_subparsers(
        dest="action", required=True, metavar="ACTION"
    )
    embedding_actions.add_parser(
        "reembed",
        help="embed every concept again with the configured embedding model "
        "(needs EMBEDDING_CACHE_DIR when the model is baked into the image)",
    )
    questions = groups.add_parser("questions", help="the shared question bank")
    question_actions = questions.add_subparsers(dest="action", required=True, metavar="ACTION")
    retract_cmd = question_actions.add_parser(
        "retract",
        help="a checked question was found wrong after use: reject it and replay the learners "
        "who answered it (connects as CONTENT_DATABASE_URL, MAINT_DATABASE_URL and the migrate "
        "role; audited as an operator action)",
    )
    retract_cmd.add_argument("question_id", type=UUID, metavar="ID", help="the question's id")
    groups.add_parser(
        "seed-demo",
        help="make the demo account if it is missing and rebuild its history (connects as"
        " MIGRATE_DATABASE_URL and MAINT_DATABASE_URL)",
    )
    openapi = groups.add_parser(
        "openapi", help="print the OpenAPI document (needs no settings or services)"
    )
    openapi.add_argument("--output", type=Path, help="write it to this file instead of stdout")
    release = groups.add_parser(
        "release", help="release assets (needs no settings or services; run in a git checkout)"
    )
    release_actions = release.add_subparsers(dest="action", required=True, metavar="ACTION")
    changelog_cmd = release_actions.add_parser(
        "changelog", help="write the changelog from the Conventional Commits up to a tag"
    )
    changelog_cmd.add_argument("--tag", required=True, help="the release tag, vMAJOR.MINOR.PATCH")
    changelog_cmd.add_argument("--out", required=True, type=Path, help="the file to write")
    check_cmd = release_actions.add_parser(
        "check", help="fail unless every release asset is present and well formed"
    )
    check_cmd.add_argument("--dir", required=True, type=Path, help="the folder with the assets")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.group == "openapi":
        return _openapi(args.output)
    if args.group == "release":
        if args.action == "changelog":
            return release.run_changelog(args.tag, args.out)
        return release.run_check(args.dir)
    if args.group == "seed-demo":
        return seed_demo()
    if args.group == "smoke":
        return smoke_main(os.environ)
    if args.group == "prompts":
        return _check_prompts(None if args.skip_history else args.base)
    if args.group == "config":
        return _check_settings()
    if args.group == "breaker":
        return _set_breaker_limit(args.usd)
    if args.group == "budget":
        return _sweep_budget()
    if args.group == "cost-report":
        return _cost_report(args.month)
    if args.group == "maint":
        if args.action == "reapply-deletions":
            return _reapply_deletions(args.tombstones)
        return _delete_user(args.email)
    if args.group == "users":
        return accounts.reset_password(args.email, password=accounts.read_new_password(sys.stdin))
    if args.group == "rescore":
        return _rescore(args.concept)
    if args.group == "basemap":
        return _rebuild_basemap(args.topic)
    if args.group == "concepts":
        return _merge_concepts(args.old, args.new)
    if args.group == "embeddings":
        return _reembed()
    if args.group == "questions":
        return _retract_question(args.question_id)
    return _bootstrap_roles()


def openapi_document() -> str:
    """The OpenAPI document as stable text: sorted keys, two-space indent, final newline."""
    from synapse.http.app import build_app  # the web stack is loaded only for this command

    return json.dumps(build_app().openapi(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _openapi(output: Path | None) -> int:
    document = openapi_document()
    if output is None:
        sys.stdout.write(document)
    else:
        output.write_text(document, encoding="utf-8", newline="\n")
    return 0


def _check_prompts(base: str | None) -> int:
    try:
        problems = check_prompts(base=base)
    except PromptCheckError as error:
        print(error, file=sys.stderr)
        return 2
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        print("Prompt files are fine.")
    return 1 if problems else 0


def _retract_question(question_id: UUID) -> int:
    try:
        settings = load_settings()
        content_url = settings.require("content_database_url")
        maint_url = settings.require("maint_database_url")
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 1
    try:
        replayed = asyncio.run(_run_retraction(content_url, maint_url, question_id))
    except NotFoundError:
        print("No shared question has that id.", file=sys.stderr)
        return 1
    except (DBAPIError, OSError) as error:
        # Only the class name: database error text can quote statements.
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Retraction failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    print(f"Question {question_id} is rejected; {replayed} learner(s) replayed.")
    return 0


async def _run_retraction(content_url: str, maint_url: str, question_id: UUID) -> int:
    content = ContentDatabase(content_url)
    maint = MaintDatabase(maint_url)
    try:
        now = datetime.now(UTC)
        replayed = await retraction.retract(content, maint, question_id, now=now)
        async with maint.system_tx() as uow:
            # No user acts here: the operator does, and the audit row says so.
            await audit.record(
                uow, EventType.QUESTION_RETRACTED, Actor.operator(), Result.SUCCESS, None, now=now
            )
        return replayed
    finally:
        await content.dispose()
        await maint.dispose()


def _rescore(concepts: list[UUID] | None) -> int:
    try:
        url = load_settings().require("maint_database_url")
        rules = mastery_config.current()
    except (SettingsError, MasteryConfigError) as error:
        print(error, file=sys.stderr)
        return 1
    outcome = asyncio.run(_run_rescore(url, rules, concepts))
    if outcome.status == "failed":
        print(f"Rescore failed: {outcome.error_code}.", file=sys.stderr)
        return 1
    if outcome.status == "skipped":
        print("Rescore skipped: this config_version and scope were already rescored.")
    else:
        print(f"Rescore done: {outcome.users_done} learner(s) replayed.")
    print(
        f"{outcome.known_not_learned} concept(s) that were known before mastery scores are not "
        "Learned now and are back on the path."
    )
    return 0


async def _run_rescore(url: str, rules: Rules, concepts: list[UUID] | None) -> rescore.Outcome:
    maint = MaintDatabase(url)
    try:
        now = datetime.now(UTC)
        outcome = await rescore.request_and_run(
            maint,
            rules=rules,
            concept_ids=None if not concepts else frozenset(concepts),
            now=now,
        )
        await _audit_operator(maint, EventType.RESCORE_RUN, failed=outcome.status == "failed")
        return outcome
    finally:
        await maint.dispose()


async def _audit_operator(maint: MaintDatabase, event: EventType, *, failed: bool = False) -> None:
    """The operator's own entry, in its own maintenance transaction."""
    async with maint.system_tx() as uow:
        await audit.record(
            uow,
            event,
            Actor.operator(),
            Result.FAILURE if failed else Result.SUCCESS,
            None,
            now=datetime.now(UTC),
        )


def _rebuild_basemap(topic_id: UUID) -> int:
    try:
        url = load_settings().require("maint_database_url")
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 1
    try:
        result = asyncio.run(_run_basemap_rebuild(url, topic_id))
    except NotFoundError:
        print("No concept has that id.", file=sys.stderr)
        return 1
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    except (DBAPIError, OSError) as error:
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Base map rebuild failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    if result.maps_removed == 0:
        print(f"No cached base map for {topic_id}; nothing to drop.")
        return 0
    print(
        f"Dropped the cached base map of {topic_id}: {result.concepts_removed} concept(s) "
        f"removed, {result.concepts_kept} kept because something still refers to them. "
        "The next request for this topic builds it again."
    )
    return 0


async def _run_basemap_rebuild(url: str, topic_id: UUID) -> graph.RebuildResult:
    maint = MaintDatabase(url)
    try:
        async with maint.system_tx() as uow:
            result = await graph.rebuild_base_map(uow, topic_id=topic_id)
            await audit.record(
                uow,
                EventType.BASEMAP_REBUILT,
                Actor.operator(),
                Result.SUCCESS,
                None,
                now=datetime.now(UTC),
            )
        return result
    finally:
        await maint.dispose()


def _merge_concepts(old: UUID, new: UUID) -> int:
    if old == new:
        print("A concept cannot be merged into itself.", file=sys.stderr)
        return 1
    try:
        url = load_settings().require("maint_database_url")
        rules = mastery_config.current()
    except (SettingsError, MasteryConfigError) as error:
        print(error, file=sys.stderr)
        return 1
    try:
        result, outcome = asyncio.run(_run_merge(url, rules, old, new))
    except NotFoundError:
        print("No concept has one of those ids.", file=sys.stderr)
        return 1
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    except (DBAPIError, OSError) as error:
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Merge failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    print(
        f"Merged {old} into {result.survivor}: {result.edges_moved} edge(s) moved, "
        f"{result.edges_dropped} dropped to keep the graph acyclic."
    )
    if outcome.status == "failed":
        print(
            f"The rescore failed: {outcome.error_code}. Run `synapse rescore` again.",
            file=sys.stderr,
        )
        return 1
    return 0


async def _run_merge(
    url: str, rules: Rules, old: UUID, new: UUID
) -> tuple[graph.MergeResult, rescore.Outcome]:
    maint = MaintDatabase(url)
    try:
        now = datetime.now(UTC)
        async with maint.system_tx() as uow:
            result = await graph.merge_concepts(uow, old_id=old, target_id=new, now=now)
            await audit.record(
                uow, EventType.CONCEPTS_MERGED, Actor.operator(), Result.SUCCESS, None, now=now
            )
        outcome = await rescore.request_and_run(
            maint, rules=rules, concept_ids=frozenset({old, new}), now=datetime.now(UTC)
        )
        await _audit_operator(maint, EventType.RESCORE_RUN, failed=outcome.status == "failed")
        return result, outcome
    finally:
        await maint.dispose()


def _reembed() -> int:
    try:
        settings = load_settings()
        url = settings.require("maint_database_url")
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 1
    embedder = FastEmbedder(settings.embedding_cache_dir)
    try:
        count = asyncio.run(_run_reembed(url, embedder))
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    except (DBAPIError, OSError) as error:
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Re-embedding failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    print(f"Re-embedded {count} concept{'' if count == 1 else 's'} with {embedder.model}.")
    return 0


async def _run_reembed(url: str, embedder: FastEmbedder) -> int:
    maint = MaintDatabase(url)
    try:
        now = datetime.now(UTC)
        async with maint.system_tx() as uow:
            count = await graph.reembed_concepts(uow, embedder=embedder, now=now)
            await audit.record(
                uow,
                EventType.EMBEDDINGS_REEMBEDDED,
                Actor.operator(),
                Result.SUCCESS,
                None,
                now=now,
            )
        return count
    finally:
        await maint.dispose()


def _delete_user(email: str) -> int:
    try:
        deleted = asyncio.run(delete_user(migrate_url_from_env(), normalize(email)))
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 1
    except (DBAPIError, OSError) as error:
        # Only the class name, as in bootstrap: database error text can quote statements.
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Delete failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    print(f"Deleted {deleted} user{'' if deleted == 1 else 's'}.")
    return 0


def _reapply_deletions(path: str) -> int:
    try:
        listed = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        print(f"Cannot read the tombstone list: {type(error).__name__}.", file=sys.stderr)
        return 1
    return accounts.reapply_deletions(listed)


def _sweep_budget() -> int:
    async def run() -> int:
        settings = load_settings()
        config = load_budget_config(settings.budgets_file)
        database = Database(settings.database_url.get_secret_value())
        try:
            return await budget_service.sweep(database, now=datetime.now(UTC), config=config)
        finally:
            await database.dispose()

    try:
        released = asyncio.run(run())
    except (SettingsError, BudgetConfigError) as error:
        print(error, file=sys.stderr)
        return 1
    except (DBAPIError, OSError) as error:
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Budget sweep failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    print(f"Released {released} expired reservation{'' if released == 1 else 's'}.")
    return 0


def _cost_report(month: str) -> int:
    try:
        first, next_month = cost_report.month_bounds(month)
    except ValueError:
        print("The month must be YYYY-MM.", file=sys.stderr)
        return 1
    try:
        settings = load_settings()
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 1
    reader = build_cost_reader(settings)
    if reader is None or settings.sched_database_url is None:
        print("The cost report needs the Langfuse keys and SCHED_DATABASE_URL.", file=sys.stderr)
        return 1
    set_user_ref_secret(settings)
    sched_url = settings.sched_database_url.get_secret_value()

    async def run() -> Reconciliation:
        sched = SchedDatabase(sched_url)
        try:
            settled = await cost_report.settled_by_user(sched, first, next_month)
            return await cost_report.compare(
                settled, reader, ref_of=user_ref, first=first, next_month=next_month
            )
        finally:
            await sched.dispose()

    try:
        result = asyncio.run(run())
    except CostReadError as error:
        print(f"Langfuse could not be read: {error}.", file=sys.stderr)
        return 1
    except (DBAPIError, OSError) as error:
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Cost report failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    print(f"Users with settled spend in {month}: {result.users}.")
    print(f"Outside the 2% tolerance: {len(result.mismatched)}.")
    print(f"Largest difference among users with spend: {result.worst_ratio:.2%}.")
    print("Users that Langfuse knows and that settled nothing this month are not listed.")
    return 0 if result.ok else 1


def _set_breaker_limit(usd: float) -> int:
    if not math.isfinite(usd):
        print("The limit must be a number of dollars.", file=sys.stderr)
        return 1
    micro_usd = round(usd * 1_000_000)
    if micro_usd <= 0:
        print("The limit must be above 0 dollars.", file=sys.stderr)
        return 1

    async def run() -> None:
        # No user acts here: the operator does, and the audit row says so (set_limit writes it).
        maint = MaintDatabase(maint_url)
        try:
            async with maint.system_tx() as uow:
                await budget_service.set_limit(uow, micro_usd=micro_usd, now=datetime.now(UTC))
        finally:
            await maint.dispose()

    try:
        maint_url = maint_url_from_env()
        asyncio.run(run())
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 1
    except (DBAPIError, OSError) as error:
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Setting the limit failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    print(f"The daily limit is now ${micro_usd / 1_000_000:g}.")
    return 0


def _check_settings() -> int:
    try:
        load_settings()
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 1
    print("Settings are complete.")
    return 0


def _bootstrap_roles() -> int:
    try:
        settings = load_settings()
        asyncio.run(bootstrap_roles(settings))
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 1
    except (DBAPIError, OSError) as error:
        # Only the class name: database error text can quote statements holding passwords.
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Roles bootstrap failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    try:
        asyncio.run(_record_bootstrap(settings.require("admin_database_url")))
    except (DBAPIError, OSError) as error:
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(
            f"Roles are ready, but the audit entry failed: {type(cause).__name__}.", file=sys.stderr
        )
        return 1
    print("Roles synapse_app, synapse_migrate and synapse_content are ready.")
    return 0


async def _record_bootstrap(url: str) -> None:
    """The audit entry for the roles. The maintenance role does not exist until the roles are
    made, so the entry is written with the admin URL that made them. Before the first migration
    there is no audit table yet, and nothing is written."""
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session, session.begin():
            if await session.scalar(text("SELECT to_regclass('audit_events')")) is None:
                return
            uow = UnitOfWork(session=session, scope=UserScope(user_id=UUID(int=0)))
            await audit.record(
                uow,
                EventType.ROLES_BOOTSTRAPPED,
                Actor.operator(),
                Result.SUCCESS,
                None,
                now=datetime.now(UTC),
            )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
