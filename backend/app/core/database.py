from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy import MetaData
from app.core.config import settings

# Create async engine with proper URL handling
database_url = settings.DATABASE_URL

# Convert to async URL
if database_url.startswith("postgresql://"):
    database_url = database_url.replace("postgresql://", "postgresql+asyncpg://")
elif database_url.startswith("sqlite"):
    database_url = database_url.replace("sqlite:///", "sqlite+aiosqlite:///")

postgres_options = {
    # Set the existing isolation mode before pool pre-ping runs on checkout.
    "isolation_level": "AUTOCOMMIT",
    # Per Gunicorn worker. Six pods plus two rollout pods can use up to
    # 40 of the 48 Supavisor sessions with one worker per pod.
    "pool_size": 4,
    "max_overflow": 1,
    "pool_timeout": 5,
    "pool_pre_ping": True,
    "pool_use_lifo": True,
    "connect_args": {
        "prepared_statement_cache_size": 0,
        "statement_cache_size": 0,
        "server_settings": {
            "jit": "off",
            "application_name": "tutor_system"
        }
    }
}

engine_options = (
    postgres_options if database_url.startswith("postgresql+asyncpg:")
    else {"execution_options": {"isolation_level": "AUTOCOMMIT"}}
)
engine = create_async_engine(database_url, **engine_options)

# Create session factory
AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False
)

# Create base class for models
Base = declarative_base()

# Metadata for migrations
metadata = MetaData()

async def get_db() -> AsyncSession:
    """Dependency to get database session"""
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()

async def create_tables():
    """Create all tables"""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
