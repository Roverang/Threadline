"""Prepare the demonstration's database. Runs in the production build on Vercel.

Database addresses are write-only secrets there, so migrations cannot run from anywhere else.
A failure stops the deployment, and the previous one stays online. Safe to run again.
"""

import os
from pathlib import Path


def main() -> None:
    if os.environ.get("VERCEL_ENV") != "production":
        print("Not a production build: database left alone")
        return
    # Migrations need a direct connection, not a transaction pooler.
    if direct := os.environ.get("DATABASE_URL_UNPOOLED"):
        os.environ["DATABASE_URL"] = direct

    from alembic import command
    from alembic.config import Config

    from app import demo
    from app.config import get_settings

    if not get_settings().demo_mode:
        raise SystemExit("Only the demonstration (DEMO_MODE=true) is released this way.")
    root = Path(__file__).resolve().parents[1]
    config = Config(root / "alembic.ini")
    config.set_main_option("script_location", str(root / "migrations"))
    command.upgrade(config, "head")
    print("Database migrated")
    demo.main()


if __name__ == "__main__":
    main()
