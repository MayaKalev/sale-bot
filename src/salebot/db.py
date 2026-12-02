from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from .brands import SEED_BRANDS
from .domains import make_email_tag
from .models import Base, Brand

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


class OutdatedDatabase(RuntimeError):
    pass


def _check_schema(sync_conn) -> None:
    """create_all() adds missing tables but never adds columns to existing ones, so refuse to run on a database
    whose tables lack columns this version needs."""
    insp = inspect(sync_conn)
    missing = []
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        have = {c["name"] for c in insp.get_columns(table.name)}
        missing += [f"{table.name}.{c.name}" for c in table.columns if c.name not in have]
    if missing:
        raise OutdatedDatabase(
            f"The database was created by an older version of the bot (missing: {', '.join(missing)}). "
            "Back it up and delete it so a new one is created, e.g.: mv salebot.db salebot.old.db"
        )


async def init_db(url: str) -> None:
    global _engine, _sessionmaker
    _engine = create_async_engine(url)
    _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False)
    async with _engine.begin() as conn:
        await conn.run_sync(_check_schema)
        await conn.run_sync(Base.metadata.create_all)
    await seed_brands()


def session() -> AsyncSession:
    if _sessionmaker is None:
        raise RuntimeError("init_db() was not called")
    return _sessionmaker()


async def dispose() -> None:
    if _engine is not None:
        await _engine.dispose()


async def seed_brands() -> None:
    """Add any missing seed brands (matched by website domain). Existing brands keep their status,
    trusted senders and user-added aliases; seed aliases are merged in."""
    async with session() as s:
        brands = (await s.scalars(select(Brand))).all()
        by_domain = {b.website_domain: b for b in brands}
        taken_tags = {b.email_tag for b in brands}
        for seed in SEED_BRANDS:
            b = by_domain.get(seed.website_domain)
            if b is None:
                tag = make_email_tag(seed.website_domain, taken_tags)
                taken_tags.add(tag)
                s.add(Brand(name=seed.name, name_he=seed.name_he, aliases=list(seed.aliases),
                            website_domain=seed.website_domain, email_tag=tag))
            else:
                b.aliases = b.aliases + [a for a in seed.aliases if a not in b.aliases]
        await s.commit()
