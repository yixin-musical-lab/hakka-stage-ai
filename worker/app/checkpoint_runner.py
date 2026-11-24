"""智能体步骤的短事务检查点。模型调用期间释放数据库连接，持久化时重新校验租约。"""

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from time import monotonic
from typing import Any, Self
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.database import SessionLocal
from app.model_router import extract_usage
from app.models import AgentRun, AgentStepLedger, AiTask


class LeaseUnavailableError(RuntimeError):
    """任务不存在或已有 Worker 持有有效租约。"""


class StaleLeaseError(RuntimeError):
    """租约已过期、已释放或已被新一代 Worker 取代，当前执行结果必须丢弃。"""


@dataclass
class StepResult:
    """需要写入账本的步骤输出；模型步骤可附带供应商 usage 或标准化后的计数。"""

    output_snapshot: dict
    usage: dict = field(default_factory=dict)
    context_metrics: dict = field(default_factory=dict)
    tool_interactions: list = field(default_factory=list)
    guardrail_report: dict = field(default_factory=dict)
    failure: str = ""  # 保留末轮违规和计费信息，同时使这一检查点可再次执行。


@dataclass(frozen=True)
class CheckpointRunner:
    task_id: UUID
    lease_epoch: int
    lease_seconds: int
    sessions: sessionmaker[Session]

    @classmethod
    def claim(
        cls, task_id: UUID, *, sessions: sessionmaker[Session] = SessionLocal, lease_seconds: int | None = None,
        eligible_statuses: tuple[str, ...] | None = None,
    ) -> Self:
        """首次领取或接管过期任务；数据库在同一条 UPDATE 中递增代次并返回新值。"""

        seconds = get_settings().harness_lease_seconds if lease_seconds is None else lease_seconds
        if seconds <= 0:
            raise ValueError("任务租约时长必须大于零")
        now = datetime.utcnow()
        with sessions.begin() as db:
            claim = (
                update(AiTask)
                .where(AiTask.id == task_id, or_(AiTask.lease_expires_at.is_(None), AiTask.lease_expires_at <= now))
                .values(lease_epoch=AiTask.lease_epoch + 1, lease_expires_at=now + timedelta(seconds=seconds))
                .returning(AiTask.lease_epoch)
            )
            if eligible_statuses is not None:
                claim = claim.where(AiTask.status.in_(eligible_statuses))
            epoch = db.scalar(claim)
            if epoch is None:
                raise LeaseUnavailableError(f"任务 {task_id} 不存在或仍有有效租约")
        return cls(task_id, epoch, seconds, sessions)

    def _fence(self, db: Session, *, release: bool = False, checkpoint: str | None = None) -> None:
        """先以条件写锁住任务行，随后在同一事务内改账本，堵住“校验后被抢占”的窗口。"""

        now = datetime.utcnow()
        expires_at = None if release else now + timedelta(seconds=self.lease_seconds)
        values: dict[str, Any] = {"lease_expires_at": expires_at}
        if checkpoint is not None:
            values["checkpoint_step"] = checkpoint
        updated = db.execute(update(AiTask).where(
            AiTask.id == self.task_id, AiTask.lease_epoch == self.lease_epoch, AiTask.lease_expires_at > now,
        ).values(**values))
        if updated.rowcount != 1:
            raise StaleLeaseError(f"任务 {self.task_id} 的第 {self.lease_epoch} 代租约已失效")

    @contextmanager
    def transaction(self):
        """状态变更和失败清理也必须校验当前代次，不能覆盖接管者的运行记录。"""

        with self.sessions.begin() as db:
            self._fence(db)
            yield db

    def release(self) -> None:
        """交回租约以便立即续跑；旧实例即使再次调用也无法写入。"""

        with self.sessions.begin() as db:
            self._fence(db, release=True)

    def run_step(
        self, run_id: UUID, step_key: str, execute: Callable[[], StepResult | dict], *,
        step_index: int, step_type: str, model_tier: str = "deterministic",
        provider: str = "", model: str = "", input_digest: str = "",
        persist: Callable[[Session, StepResult], None] | None = None,
    ) -> dict:
        """回放已完成步骤；新步骤、失败步骤和被中断的 RUNNING 步骤按同一个键执行。"""

        with self.sessions.begin() as db:
            self._fence(db)
            if db.scalar(select(AgentRun.task_id).where(AgentRun.id == run_id)) != self.task_id:
                raise ValueError("运行记录不属于当前租约所绑定的任务")
            step = db.scalar(select(AgentStepLedger).where(
                AgentStepLedger.run_id == run_id, AgentStepLedger.step_key == step_key,
            ))
            if step is not None and step.status == "COMPLETED":
                return step.output_snapshot
            if step is None:
                step = AgentStepLedger(run_id=run_id, step_key=step_key)
                db.add(step)
            step.step_index, step.step_type, step.status = step_index, step_type, "RUNNING"
            step.model_tier, step.provider, step.model = model_tier, provider, model
            step.input_digest = input_digest
            db.flush()
            step_id = step.id

        # 外部调用可能很慢。此处不持有数据库锁，接管者可在租约过期后继续工作。
        start = monotonic()
        try:
            result = execute()
            if isinstance(result, dict):
                result = StepResult(output_snapshot=result)
            usage = extract_usage(result.usage)
            with self.sessions.begin() as db:
                self._fence(db, checkpoint=None if result.failure else step_key)
                if persist is not None:
                    persist(db, result)
                step = db.get(AgentStepLedger, step_id)
                step.output_snapshot = result.output_snapshot
                step.context_metrics = result.context_metrics
                step.tool_interactions = result.tool_interactions
                step.guardrail_report = result.guardrail_report
                step.prompt_tokens = usage["prompt_tokens"]
                step.completion_tokens = usage["completion_tokens"]
                step.cached_tokens = usage["cached_tokens"]
                step.latency_ms = int((monotonic() - start) * 1000)
                step.status = "FAILED" if result.failure else "COMPLETED"
        except Exception:
            with self.sessions.begin() as db:
                self._fence(db)
                step = db.get(AgentStepLedger, step_id)
                step.status = "FAILED"
                step.latency_ms = int((monotonic() - start) * 1000)
            raise
        if result.failure:
            raise ValueError(result.failure)
        return result.output_snapshot
