from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


@compiles(JSONB, "sqlite")
def _compile_legacy_jsonb(column_type, compiler, **kwargs) -> str:
    """允许旧业务表与 Harness 表一起在 SQLite 建表，JSON 的值仍由 SQLAlchemy 编解码。"""

    return "JSON"


class Base(DeclarativeBase):
    """SQLAlchemy ORM 基类。"""


settings = get_settings()

# pool_pre_ping 可以在 Docker 服务重启后自动丢弃失效连接，减少本地联调假死。
engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db() -> None:
    """开发期自动建表。

    第一版先保证异步链路能跑通；后续表结构稳定后再补 Alembic 正式迁移。
    """

    # 确保 SQLAlchemy metadata 中已经注册业务模型，否则 create_all 看不到表定义。
    from app import models as _models  # noqa: F401
    from app.core.schema_migrations import run_schema_migrations

    Base.metadata.create_all(bind=engine)
    # create_all 只负责新表，已有表新增字段必须显式迁移，否则 ORM 查询会在运行期报 UndefinedColumn。
    run_schema_migrations(engine)


def get_db() -> Generator[Session, None, None]:
    """FastAPI 依赖：为每个请求提供独立数据库会话。"""

    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
