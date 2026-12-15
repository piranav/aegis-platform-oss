"""Issue, list, and revoke organization signup codes from the command line.

    python -m scripts.signup_codes create --email founder@company.com
    python -m scripts.signup_codes create --email founder@company.com --send
    python -m scripts.signup_codes create --uses 25 --days 30 --label "Launch forum"
    python -m scripts.signup_codes list
    python -m scripts.signup_codes revoke AEG-7K2M

Uses DATABASE_URL, or the local launcher's database when it isn't set. The full code is shown
only when it's created; afterwards it's identified by its first characters. With --send, the
code is emailed to --email through the configured provider and not printed.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from datetime import UTC, datetime

from sqlalchemy import func, select

from aegis.api.signup_codes import create_code
from aegis.db.models import SignupCode, SignupCodeRedemption
from aegis.db.session import create_async_engine_from_url, create_session_factory


def database_url() -> str:
    if os.getenv("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    from scripts.local_deploy import settings

    return settings()["DATABASE_URL"]


async def send_code(row, code: str, link: str) -> None:
    from aegis.api.email import EmailService
    from aegis.api.settings import ApiSettings

    await EmailService(ApiSettings.from_env()).send_signup_code(
        to=row.email, code=code, link=link, expires_at=row.expires_at
    )


async def run(args) -> None:
    if args.command == "create" and args.send and not args.email:
        raise SystemExit("--send needs --email")
    engine = create_async_engine_from_url(database_url())
    try:
        async with create_session_factory(engine)() as session:
            async with session.begin():
                if args.command == "create":
                    row, code = await create_code(
                        session,
                        email=args.email,
                        label=args.label,
                        max_uses=args.uses,
                        expires_in_days=args.days or None,
                        created_by="cli",
                    )
                    dashboard = os.getenv("AEGIS_DASHBOARD_URL", "http://localhost:3000")
                    link = f"{dashboard.rstrip('/')}/signup?code={code}"
                    if args.send:
                        await send_code(row, code, link)
                        print(f"Emailed: {row.email} (code starts {row.hint})")
                    else:
                        print(f"Code:  {code}")
                        print(f"Link:  {link}")
                    who = f"only {row.email}" if row.email else "anyone with the code"
                    until = f"until {row.expires_at:%Y-%m-%d}" if row.expires_at else "no expiry"
                    print(f"Valid: {row.max_uses} signup(s), {who}, {until}")
                elif args.command == "list":
                    uses = dict(
                        (
                            await session.execute(
                                select(SignupCodeRedemption.code_id, func.count()).group_by(
                                    SignupCodeRedemption.code_id
                                )
                            )
                        ).all()
                    )
                    rows = await session.scalars(
                        select(SignupCode).order_by(SignupCode.created_at.desc())
                    )
                    now = datetime.now(UTC)
                    for row in rows:
                        state = (
                            "revoked"
                            if row.revoked_at
                            else "expired"
                            if row.expires_at and row.expires_at <= now
                            else "active"
                        )
                        print(
                            f"{row.hint:<12} {state:<8} {uses.get(row.id, 0)}/{row.max_uses} "
                            f"{row.email or 'any email':<30} {row.label or ''}"
                        )
                else:
                    prefix = args.hint.upper().rstrip("…")
                    matches = list(
                        await session.scalars(
                            select(SignupCode).where(SignupCode.hint.startswith(prefix))
                        )
                    )
                    if len(matches) != 1:
                        raise SystemExit(
                            f"{len(matches)} codes match {prefix!r}; be more specific"
                        )
                    matches[0].revoked_at = datetime.now(UTC)
                    print(f"Revoked {matches[0].hint}")
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create", help="Issue a new code")
    create.add_argument("--email", help="Only this email can use the code")
    create.add_argument("--uses", type=int, default=1, help="How many signups it allows")
    create.add_argument("--days", type=int, default=14, help="Days until it expires (0: never)")
    create.add_argument("--label", help="A note for yourself, e.g. who it's for")
    create.add_argument(
        "--send", action="store_true", help="Email the code to --email instead of printing it"
    )
    sub.add_parser("list", help="Show codes and how often they've been used")
    revoke = sub.add_parser("revoke", help="Stop a code working")
    revoke.add_argument("hint", help="The code's first characters, e.g. AEG-7K2M")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
