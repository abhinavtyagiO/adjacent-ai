from logging.config import fileConfig

from sqlalchemy import create_engine, pool

from alembic import context
from app import models  # noqa: F401 — register all ORM tables
from app.ads import models as ads_models  # noqa: F401
from app.config import get_settings
from app.db import Base
from app.ugc import models as ugc_models  # noqa: F401

config = context.config
if config.config_file_name:
    fileConfig(config.config_file_name)
url = get_settings().database_url

if context.is_offline_mode():
    context.configure(
        url=url,
        target_metadata=Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()
