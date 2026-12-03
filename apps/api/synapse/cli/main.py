"""The `synapse` operator command. Run `synapse --help` for the commands."""

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.exc import DBAPIError

from synapse.budget import service as budget_service
from synapse.budget.config import load_budget_config
from synapse.budget.errors import BudgetConfigError
from synapse.cli.smoke import main as smoke_main
from synapse.identity.core.emails import normalize
from synapse.platform.db import Database
from synapse.platform.llm.prompt_check import DEFAULT_BASE, PromptCheckError, check_prompts
from synapse.platform.maint import delete_user, migrate_url_from_env
from synapse.platform.roles import bootstrap_roles
from synapse.platform.settings import SettingsError, load_settings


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
    groups.add_parser(
        "smoke",
        help="sign up, sign in and read /v1/me on a running API "
        "(env API_BASE_URL, SMOKE_EMAIL, SMOKE_PASSWORD, optional WEB_BASE_URL)",
    )
    budget = groups.add_parser("budget", help="budget upkeep (connects as DATABASE_URL)")
    budget_actions = budget.add_subparsers(dest="action", required=True, metavar="ACTION")
    budget_actions.add_parser(
        "sweep", help="release reservations that expired; run it every minute"
    )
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
    openapi = groups.add_parser(
        "openapi", help="print the OpenAPI document (needs no settings or services)"
    )
    openapi.add_argument("--output", type=Path, help="write it to this file instead of stdout")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.group == "openapi":
        return _openapi(args.output)
    if args.group == "smoke":
        return smoke_main(os.environ)
    if args.group == "prompts":
        return _check_prompts(None if args.skip_history else args.base)
    if args.group == "budget":
        return _sweep_budget()
    if args.group == "maint":
        return _delete_user(args.email)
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


def _bootstrap_roles() -> int:
    try:
        asyncio.run(bootstrap_roles(load_settings()))
    except SettingsError as error:
        print(error, file=sys.stderr)
        return 1
    except (DBAPIError, OSError) as error:
        # Only the class name: database error text can quote statements holding passwords.
        cause = error.orig if isinstance(error, DBAPIError) and error.orig else error
        print(f"Roles bootstrap failed: {type(cause).__name__}.", file=sys.stderr)
        return 1
    print("Roles synapse_app and synapse_migrate are ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
