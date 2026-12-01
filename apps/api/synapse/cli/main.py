"""The `synapse` operator command. Run `synapse --help` for the commands."""

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy.exc import DBAPIError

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
    openapi = groups.add_parser(
        "openapi", help="print the OpenAPI document (needs no settings or services)"
    )
    openapi.add_argument("--output", type=Path, help="write it to this file instead of stdout")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.group == "openapi":
        return _openapi(args.output)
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
