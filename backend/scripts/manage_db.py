"""Explicit T02 administration commands; reads credentials without printing them."""

import argparse
import getpass
import json
import sys
import warnings

from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from alembic import command
from app.agents.errors import AgentError
from app.core.config import PROJECT_ROOT, get_settings
from app.db.engine import create_database_engine
from app.db.fixtures import clear_fixture, initialize_fixture
from app.db.seeds import ensure_admin_account, seed_database


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "migrate",
            "check",
            "seed",
            "create-admin",
            "fixture-init",
            "fixture-clear",
            "inspect",
        ),
    )
    parser.add_argument("--scope")
    parser.add_argument("--username", default="demo_admin")
    args = parser.parse_args()
    if args.action.startswith("fixture-") and not args.scope:
        parser.error("Fixture commands require an explicit --scope test:...")
    settings = get_settings()
    if args.action in ("migrate", "check"):
        config = Config(str(PROJECT_ROOT / "backend" / "alembic.ini"))
        if args.action == "migrate":
            command.upgrade(config, "head")
        else:
            command.check(config)
        return
    if args.action == "create-admin":
        if not sys.stdin.isatty():
            parser.error("create-admin requires an interactive terminal for hidden password entry")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                password = getpass.getpass("Administrator password: ")
                confirmation = getpass.getpass("Confirm administrator password: ")
        except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
            parser.error("Administrator password entry interrupted or unavailable")
        if password != confirmation:
            parser.error("Administrator passwords do not match")
        if password == settings.demo_seed_password.get_secret_value():
            parser.error("Choose a password distinct from DEMO_SEED_PASSWORD")
    engine = create_database_engine(settings)
    try:
        if args.action == "seed":
            result = seed_database(engine, settings.demo_seed_password.get_secret_value())
        elif args.action == "create-admin":
            try:
                result = ensure_admin_account(engine, password, username=args.username)
            except (ValueError, AgentError) as error:
                parser.error(str(error))
            except SQLAlchemyError:
                parser.error(
                    "Could not save administrator. Check the database, schema and permissions."
                )
        elif args.action.startswith("fixture-"):
            with Session(engine) as session, session.begin():
                result = (
                    initialize_fixture(session, args.scope)
                    if args.action == "fixture-init"
                    else clear_fixture(session, args.scope)
                )
        else:
            result = {"tables": inspect(engine).get_table_names()}
        print(json.dumps({"action": args.action, "result": result}, ensure_ascii=False, indent=2))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
