from dataclasses import dataclass

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError


@dataclass(frozen=True)
class SchemaMigration:
    """一条可重复执行的轻量数据库迁移。

    项目当前尚未引入 Alembic，因此先用明确版本号和幂等 PostgreSQL 语句处理开发期增量结构。
    后续引入正式迁移工具时，可以直接把这里的版本作为基线记录。
    """

    version: str
    description: str
    statements: tuple[str, ...]
    requires_vector: bool = False


SCHEMA_MIGRATIONS = (
    SchemaMigration(
        version="20260720_01_media_generation_workbench_slug",
        description="为已有媒体任务补充工作台来源字段和查询索引",
        statements=(
            """
            ALTER TABLE media_generations
            ADD COLUMN IF NOT EXISTS workbench_slug VARCHAR(80) NOT NULL DEFAULT ''
            """,
            """
            CREATE INDEX IF NOT EXISTS ix_media_generations_workbench_slug
            ON media_generations (workbench_slug)
            """,
        ),
    ),
    SchemaMigration(
        version="20261124_01_ai_task_harness",
        description="为异步任务补充链路号、抢占租约和最近完成步骤",
        statements=(
            "ALTER TABLE ai_tasks ADD COLUMN IF NOT EXISTS trace_id VARCHAR(64) NOT NULL DEFAULT ''",
            "CREATE INDEX IF NOT EXISTS ix_ai_tasks_trace_id ON ai_tasks (trace_id)",
            "ALTER TABLE ai_tasks ADD COLUMN IF NOT EXISTS lease_epoch INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE ai_tasks ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMP NULL",
            "ALTER TABLE ai_tasks ADD COLUMN IF NOT EXISTS checkpoint_step VARCHAR(80) NOT NULL DEFAULT ''",
        ),
    ),
    SchemaMigration(
        version="20261124_02_knowledge_sparse",
        description="为分词后的知识片段建立全文 GIN 索引",
        statements=(
            "ALTER TABLE knowledge_chunks ADD COLUMN IF NOT EXISTS search_tsv tsvector",
            "CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_tsv ON knowledge_chunks USING gin (search_tsv)",
        ),
    ),
    SchemaMigration(
        version="20261124_03_knowledge_vector",
        description="回填普通原生向量列并建立余弦 HNSW 索引",
        requires_vector=True,
        statements=(
            "ALTER TABLE knowledge_chunks ADD COLUMN IF NOT EXISTS embedding vector(1024)",
            """UPDATE knowledge_chunks SET embedding = embedding_json::text::vector(1024)
               WHERE embedding IS NULL AND jsonb_array_length(embedding_json) = 1024""",
            """CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_embedding
               ON knowledge_chunks USING hnsw (embedding vector_cosine_ops)""",
        ),
    ),
    # 已登记旧版本的库也要转为可写列。DROP EXPRESSION 保留历史数据和 HNSW 索引。
    SchemaMigration(
        version="20261124_04_writable_knowledge_vector",
        description="将已部署的生成列平滑转换为普通向量列",
        requires_vector=True,
        statements=("ALTER TABLE knowledge_chunks ALTER COLUMN embedding DROP EXPRESSION IF EXISTS",),
    ),
)


def _enable_vector(connection: Connection) -> bool:
    """探测本实例的可选扩展；托管库尚未安装或授权时仍可使用全文索引与 JSON 向量。"""

    if not connection.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector')")):
        return False
    try:
        # PostgreSQL 的 DDL 失败后事务会进入失败状态，用保存点只回滚安装尝试。
        with connection.begin_nested():
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) in {"42501", "58P01", "0A000"}:
            return False
        raise
    return True


def run_schema_migrations(engine: Engine) -> None:
    """在 ``create_all`` 后执行尚未登记的开发期迁移。

    PostgreSQL 的 ``ADD COLUMN IF NOT EXISTS`` 和 ``CREATE INDEX IF NOT EXISTS`` 让迁移即使在
    容器异常重启后再次运行也不会破坏已有数据。迁移记录与结构修改处于同一个事务中。
    """

    # SQLite 单测直接使用 ORM 表；这里的增量 DDL 全部面向 PostgreSQL。
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS app_schema_migrations (
                    version VARCHAR(120) PRIMARY KEY,
                    description VARCHAR(500) NOT NULL,
                    applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        )
        applied = set(connection.execute(text("SELECT version FROM app_schema_migrations")).scalars())
        for migration in SCHEMA_MIGRATIONS:
            if migration.version in applied:
                continue
            # 旧 PostgreSQL 镜像可能没有 vector.control。暂缓本版本登记，
            # 更换镜像后的下次启动会自动补建索引，并为已有 JSON 向量生成原生列。
            if migration.requires_vector and not _enable_vector(connection):
                continue
            for statement in migration.statements:
                connection.execute(text(statement))
            connection.execute(
                text(
                    """
                    INSERT INTO app_schema_migrations (version, description)
                    VALUES (:version, :description)
                    ON CONFLICT (version) DO NOTHING
                    """
                ),
                {"version": migration.version, "description": migration.description},
            )
