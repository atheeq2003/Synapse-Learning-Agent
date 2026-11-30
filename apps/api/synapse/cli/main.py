"""The `synapse` operator command. Run `synapse --help` for the commands."""

import argparse
import asyncio
import sys
from collections.abc import Sequence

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
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _parser().parse_args(argv)  # `roles bootstrap` is the only command so far.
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
