import signal
import time
from datetime import datetime
import json
import re
from uuid import UUID

import redis

from app.config import get_settings
from app.database import SessionLocal, init_db
from app.director_agent import DirectorAgentRunner
from app.llm_client import LLMClient
from app.media_generation_processor import MediaGenerationProcessor
from app.memory_service import sync_rehearsal_issue_ledger
from app.models import (
    AiTask,
    ClassInteraction,
    LessonPlan,
    MusicalFusionPlan,
    MusicalScript,
    RehearsalReview,
    RoleTrainingPlan,
    SongAdaptation,
)
from app.trace import bind_trace_id

running = True
LESSON_PLAN_QUEUE = "ai:lesson_plan"
MUSICAL_SCRIPT_QUEUE = "ai:musical_script"
SONG_ADAPTATION_QUEUE = "ai:song_adaptation"
MUSICAL_FUSION_QUEUE = "ai:musical_fusion"
ROLE_TRAINING_QUEUE = "ai:role_training"
REHEARSAL_REVIEW_QUEUE = "ai:rehearsal_review"
CLASS_INTERACTION_QUEUE = "ai:class_interaction"
MEDIA_GENERATION_QUEUE = "ai:media_generation"
DIRECTOR_AGENT_QUEUE = "ai:director_agent"
AI_QUEUES = [
    DIRECTOR_AGENT_QUEUE,
    LESSON_PLAN_QUEUE,
    MUSICAL_SCRIPT_QUEUE,
    SONG_ADAPTATION_QUEUE,
    MUSICAL_FUSION_QUEUE,
    ROLE_TRAINING_QUEUE,
    REHEARSAL_REVIEW_QUEUE,
    CLASS_INTERACTION_QUEUE,
    MEDIA_GENERATION_QUEUE,
]


def _handle_shutdown(signum: int, _frame: object) -> None:
    """接收 Docker 停止信号，保证 worker 能平滑退出。"""

    global running
    print(f"收到停止信号 {signum}，worker 准备退出。", flush=True)
    running = False


def main() -> None:
    """Python Worker 服务入口，消费 Redis 中的教案生成任务。"""

    signal.signal(signal.SIGTERM, _handle_shutdown)
    signal.signal(signal.SIGINT, _handle_shutdown)

    settings = get_settings()
    init_db()
    redis_client = redis.Redis.from_url(settings.redis_url, decode_responses=True)
    llm_client = LLMClient(settings)
    media_processor = MediaGenerationProcessor(settings)
    print(
        f"{settings.project_name} worker 已启动，正在监听队列 {', '.join(AI_QUEUES)}。"
        f"默认 LLM={settings.llm_default_provider}:{settings.llm_default_model}/{settings.llm_default_reasoning_level}",
        flush=True,
    )

    while running:
        try:
            item = redis_client.blpop(AI_QUEUES, timeout=2)
        except redis.RedisError as exc:
            print(f"Redis 读取失败，5 秒后重试：{exc}", flush=True)
            time.sleep(5)
            continue

        if item is None:
            media_processor.poll_due()
            continue

        _, raw_payload = item
        try:
            payload = json.loads(raw_payload)
            _dispatch_task(payload, llm_client, media_processor)
            media_processor.poll_due()
        except Exception as exc:  # noqa: BLE001 - Worker 顶层兜底，避免单个任务拖垮进程。
            print(f"任务处理失败：{type(exc).__name__}: {_safe_error_message(exc)}", flush=True)

    print("worker 已退出。", flush=True)


def _dispatch_task(
    payload: dict,
    llm_client: LLMClient,
    media_processor: MediaGenerationProcessor | None = None,
) -> None:
    """绑定整次消费的链路号，旧版队列消息也能继续执行。"""

    with bind_trace_id(payload.get("trace_id")) as trace_id:
        print(f"消费任务 trace_id={trace_id} task={payload.get('task_id')} type={payload.get('task_type')}", flush=True)
        _process_task(payload, llm_client, media_processor)


def _process_task(payload: dict, llm_client: LLMClient, media_processor: MediaGenerationProcessor | None) -> None:
    """根据 task_type 分发不同业务任务。"""

    task_type = payload.get("task_type")
    if task_type == "director_agent.run":
        DirectorAgentRunner(llm_client, SessionLocal).run(UUID(payload["task_id"]), UUID(payload["run_id"]))
        return
    if task_type == "media_generation.run":
        if media_processor is None:
            raise RuntimeError("媒体任务处理器尚未初始化")
        media_processor.submit(UUID(payload["generation_id"]), UUID(payload["task_id"]))
        return
    if task_type == "media_generation.poll":
        if media_processor is None:
            raise RuntimeError("媒体任务处理器尚未初始化")
        media_processor.poll(UUID(payload["generation_id"]))
        return
    if task_type == "media_generation.cancel":
        if media_processor is None:
            raise RuntimeError("媒体任务处理器尚未初始化")
        media_processor.cancel(UUID(payload["generation_id"]))
        return
    if task_type == "lesson_plan.generate":
        _process_lesson_plan_task(payload, llm_client)
        return
    if task_type == "lesson_plan.variant.generate":
        _process_lesson_plan_variant_task(payload, llm_client)
        return
    if task_type == "musical_script.generate":
        _process_musical_script_task(payload, llm_client)
        return
    if task_type == "song_adaptation.generate":
        _process_song_adaptation_task(payload, llm_client)
        return
    if task_type == "musical_fusion.generate":
        _process_musical_fusion_task(payload, llm_client)
        return
    if task_type == "role_training.generate":
        _process_role_training_task(payload, llm_client)
        return
    if task_type == "rehearsal_review.generate":
        _process_rehearsal_review_task(payload, llm_client)
        return
    if task_type == "class_interaction.generate":
        _process_class_interaction_task(payload, llm_client)
        return
    raise RuntimeError(f"未知任务类型：{task_type}")


def _process_lesson_plan_task(payload: dict, llm_client: LLMClient) -> None:
    """处理单个教案生成任务。"""

    task_id = UUID(payload["task_id"])
    lesson_plan_id = UUID(payload["lesson_plan_id"])

    with SessionLocal() as db:
        task = db.get(AiTask, task_id)
        lesson_plan = db.get(LessonPlan, lesson_plan_id)
        if task is None or lesson_plan is None:
            raise RuntimeError("任务或教案记录不存在，无法继续处理。")

        task.status = "RUNNING"
        task.progress = 20
        task.started_at = datetime.utcnow()
        lesson_plan.status = "generating"
        db.commit()

        try:
            content, model_info = llm_client.generate_lesson_plan(task.input_snapshot)
            lesson_plan.content = content
            lesson_plan.title = content["title"]
            lesson_plan.raw_model_info = model_info
            lesson_plan.status = "generated"
            lesson_plan.updated_at = datetime.utcnow()
            task.status = "SUCCESS"
            task.progress = 100
            task.result_id = lesson_plan.id
            task.finished_at = datetime.utcnow()
            db.commit()
            print(f"教案任务完成：task={task_id} lesson_plan={lesson_plan_id}", flush=True)
        except Exception as exc:
            db.rollback()
            task = db.get(AiTask, task_id)
            lesson_plan = db.get(LessonPlan, lesson_plan_id)
            if task is not None:
                task.status = "FAILED"
                task.progress = 100
                task.error_code = type(exc).__name__
                task.error_message = _safe_error_message(exc)
                task.finished_at = datetime.utcnow()
            if lesson_plan is not None:
                lesson_plan.status = "failed"
                lesson_plan.updated_at = datetime.utcnow()
            db.commit()
            raise


def _process_lesson_plan_variant_task(payload: dict, llm_client: LLMClient) -> None:
    """处理 T02 教案变体任务，始终使用 AiTask 中冻结的原教案快照。"""

    task_id = UUID(payload["task_id"])
    lesson_plan_id = UUID(payload["lesson_plan_id"])

    with SessionLocal() as db:
        task = db.get(AiTask, task_id)
        lesson_plan = db.get(LessonPlan, lesson_plan_id)
        if task is None or lesson_plan is None:
            raise RuntimeError("任务或教案变体记录不存在，无法继续处理。")

        task.status = "RUNNING"
        task.progress = 20
        task.started_at = datetime.utcnow()
        lesson_plan.status = "generating"
        db.commit()

        try:
            content, model_info = llm_client.generate_lesson_plan_variant(task.input_snapshot)
            lesson_plan.content = content
            lesson_plan.title = content["title"]
            lesson_plan.raw_model_info = model_info
            lesson_plan.status = "generated"
            lesson_plan.updated_at = datetime.utcnow()
            task.status = "SUCCESS"
            task.progress = 100
            task.result_id = lesson_plan.id
            task.finished_at = datetime.utcnow()
            db.commit()
            print(f"教案变体任务完成：task={task_id} lesson_plan={lesson_plan_id}", flush=True)
        except Exception as exc:
            db.rollback()
            task = db.get(AiTask, task_id)
            lesson_plan = db.get(LessonPlan, lesson_plan_id)
            if task is not None:
                task.status = "FAILED"
                task.progress = 100
                task.error_code = type(exc).__name__
                task.error_message = _safe_error_message(exc)
                task.finished_at = datetime.utcnow()
            if lesson_plan is not None:
                lesson_plan.status = "failed"
                lesson_plan.updated_at = datetime.utcnow()
            db.commit()
            raise


def _process_musical_script_task(payload: dict, llm_client: LLMClient) -> None:
    """处理单个剧本生成任务。"""

    task_id = UUID(payload["task_id"])
    musical_script_id = UUID(payload["musical_script_id"])

    with SessionLocal() as db:
        task = db.get(AiTask, task_id)
        musical_script = db.get(MusicalScript, musical_script_id)
        if task is None or musical_script is None:
            raise RuntimeError("任务或剧本记录不存在，无法继续处理。")

        task.status = "RUNNING"
        task.progress = 20
        task.started_at = datetime.utcnow()
        musical_script.status = "generating"
        db.commit()

        try:
            content, model_info = llm_client.generate_musical_script(task.input_snapshot)
            musical_script.content = content
            musical_script.title = content["title"]
            musical_script.raw_model_info = model_info
            musical_script.status = "generated"
            musical_script.updated_at = datetime.utcnow()
            task.status = "SUCCESS"
            task.progress = 100
            task.result_id = musical_script.id
            task.finished_at = datetime.utcnow()
            db.commit()
            print(f"剧本任务完成：task={task_id} musical_script={musical_script_id}", flush=True)
        except Exception as exc:
            db.rollback()
            task = db.get(AiTask, task_id)
            musical_script = db.get(MusicalScript, musical_script_id)
            if task is not None:
                task.status = "FAILED"
                task.progress = 100
                task.error_code = type(exc).__name__
                task.error_message = _safe_error_message(exc)
                task.finished_at = datetime.utcnow()
            if musical_script is not None:
                musical_script.status = "failed"
                musical_script.updated_at = datetime.utcnow()
            db.commit()
            raise


def _process_song_adaptation_task(payload: dict, llm_client: LLMClient) -> None:
    """处理单个唱段适配生成任务。"""

    task_id = UUID(payload["task_id"])
    song_adaptation_id = UUID(payload["song_adaptation_id"])

    with SessionLocal() as db:
        task = db.get(AiTask, task_id)
        song_adaptation = db.get(SongAdaptation, song_adaptation_id)
        if task is None or song_adaptation is None:
            raise RuntimeError("任务或唱段适配记录不存在，无法继续处理。")

        task.status = "RUNNING"
        task.progress = 20
        task.started_at = datetime.utcnow()
        song_adaptation.status = "generating"
        db.commit()

        try:
            content, model_info = llm_client.generate_song_adaptation(task.input_snapshot)
            song_adaptation.content = content
            song_adaptation.title = content["title"]
            song_adaptation.raw_model_info = model_info
            song_adaptation.status = "generated"
            song_adaptation.updated_at = datetime.utcnow()
            task.status = "SUCCESS"
            task.progress = 100
            task.result_id = song_adaptation.id
            task.finished_at = datetime.utcnow()
            db.commit()
            print(f"唱段适配任务完成：task={task_id} song_adaptation={song_adaptation_id}", flush=True)
        except Exception as exc:
            db.rollback()
            task = db.get(AiTask, task_id)
            song_adaptation = db.get(SongAdaptation, song_adaptation_id)
            if task is not None:
                task.status = "FAILED"
                task.progress = 100
                task.error_code = type(exc).__name__
                task.error_message = _safe_error_message(exc)
                task.finished_at = datetime.utcnow()
            if song_adaptation is not None:
                song_adaptation.status = "failed"
                song_adaptation.updated_at = datetime.utcnow()
            db.commit()
            raise


def _process_musical_fusion_task(payload: dict, llm_client: LLMClient) -> None:
    """处理单个 M04 歌舞融合结构生成任务。"""

    task_id = UUID(payload["task_id"])
    musical_fusion_plan_id = UUID(payload["musical_fusion_plan_id"])

    with SessionLocal() as db:
        task = db.get(AiTask, task_id)
        musical_fusion_plan = db.get(MusicalFusionPlan, musical_fusion_plan_id)
        if task is None or musical_fusion_plan is None:
            raise RuntimeError("任务或歌舞融合方案记录不存在，无法继续处理。")

        task.status = "RUNNING"
        task.progress = 20
        task.started_at = datetime.utcnow()
        musical_fusion_plan.status = "generating"
        db.commit()

        try:
            content, model_info = llm_client.generate_musical_fusion(task.input_snapshot)
            musical_fusion_plan.content = content
            musical_fusion_plan.title = content["title"]
            musical_fusion_plan.raw_model_info = model_info
            musical_fusion_plan.status = "generated"
            musical_fusion_plan.updated_at = datetime.utcnow()
            task.status = "SUCCESS"
            task.progress = 100
            task.result_id = musical_fusion_plan.id
            task.finished_at = datetime.utcnow()
            db.commit()
            print(f"歌舞融合任务完成：task={task_id} musical_fusion_plan={musical_fusion_plan_id}", flush=True)
        except Exception as exc:
            db.rollback()
            task = db.get(AiTask, task_id)
            musical_fusion_plan = db.get(MusicalFusionPlan, musical_fusion_plan_id)
            if task is not None:
                task.status = "FAILED"
                task.progress = 100
                task.error_code = type(exc).__name__
                task.error_message = _safe_error_message(exc)
                task.finished_at = datetime.utcnow()
            if musical_fusion_plan is not None:
                musical_fusion_plan.status = "failed"
                musical_fusion_plan.updated_at = datetime.utcnow()
            db.commit()
            raise


def _process_role_training_task(payload: dict, llm_client: LLMClient) -> None:
    """处理单个分角色训练计划生成任务。"""

    task_id = UUID(payload["task_id"])
    role_training_plan_id = UUID(payload["role_training_plan_id"])

    with SessionLocal() as db:
        task = db.get(AiTask, task_id)
        role_training_plan = db.get(RoleTrainingPlan, role_training_plan_id)
        if task is None or role_training_plan is None:
            raise RuntimeError("任务或分角色训练计划记录不存在，无法继续处理。")

        task.status = "RUNNING"
        task.progress = 20
        task.started_at = datetime.utcnow()
        role_training_plan.status = "generating"
        db.commit()

        try:
            content, model_info = llm_client.generate_role_training(task.input_snapshot)
            role_training_plan.content = content
            role_training_plan.title = content["title"]
            role_training_plan.raw_model_info = model_info
            role_training_plan.status = "generated"
            role_training_plan.updated_at = datetime.utcnow()
            task.status = "SUCCESS"
            task.progress = 100
            task.result_id = role_training_plan.id
            task.finished_at = datetime.utcnow()
            db.commit()
            print(f"分角色训练任务完成：task={task_id} role_training_plan={role_training_plan_id}", flush=True)
        except Exception as exc:
            db.rollback()
            task = db.get(AiTask, task_id)
            role_training_plan = db.get(RoleTrainingPlan, role_training_plan_id)
            if task is not None:
                task.status = "FAILED"
                task.progress = 100
                task.error_code = type(exc).__name__
                task.error_message = _safe_error_message(exc)
                task.finished_at = datetime.utcnow()
            if role_training_plan is not None:
                role_training_plan.status = "failed"
                role_training_plan.updated_at = datetime.utcnow()
            db.commit()
            raise


def _process_rehearsal_review_task(payload: dict, llm_client: LLMClient) -> None:
    """处理单个 M08 排练 / 演出复盘报告生成任务。"""

    task_id = UUID(payload["task_id"])
    rehearsal_review_id = UUID(payload["rehearsal_review_id"])

    with SessionLocal() as db:
        task = db.get(AiTask, task_id)
        review = db.get(RehearsalReview, rehearsal_review_id, with_for_update=True)
        if task is None or review is None:
            raise RuntimeError("任务或排练复盘记录不存在，无法继续处理。")

        task.status = "RUNNING"
        task.progress = 20
        task.started_at = datetime.utcnow()
        if not review.edited_content:
            review.status = "generating"
        db.commit()

        try:
            content, model_info = llm_client.generate_rehearsal_review(task.input_snapshot)
            # 模型调用期间老师可能已保存确认稿。加行锁重新读取，与 PUT 采用相同的锁顺序。
            review = db.get(RehearsalReview, rehearsal_review_id, with_for_update=True, populate_existing=True)
            effective = review.edited_content or content
            review.content = content
            review.title = effective["title"]
            review.raw_model_info = model_info
            review.status = "reviewed" if review.edited_content else "generated"
            sync_rehearsal_issue_ledger(db, review, effective)
            review.updated_at = datetime.utcnow()
            task.status = "SUCCESS"
            task.progress = 100
            task.result_id = review.id
            task.finished_at = datetime.utcnow()
            db.commit()
            print(f"排练复盘任务完成：task={task_id} rehearsal_review={rehearsal_review_id}", flush=True)
        except Exception as exc:
            db.rollback()
            task = db.get(AiTask, task_id)
            review = db.get(RehearsalReview, rehearsal_review_id, with_for_update=True)
            if task is not None:
                task.status = "FAILED"
                task.progress = 100
                task.error_code = type(exc).__name__
                task.error_message = _safe_error_message(exc)
                task.finished_at = datetime.utcnow()
            if review is not None and not review.edited_content:
                review.status = "failed"
                review.updated_at = datetime.utcnow()
            db.commit()
            raise


def _process_class_interaction_task(payload: dict, llm_client: LLMClient) -> None:
    """处理单个课堂互动方案生成任务。"""

    task_id = UUID(payload["task_id"])
    class_interaction_id = UUID(payload["class_interaction_id"])

    with SessionLocal() as db:
        task = db.get(AiTask, task_id)
        class_interaction = db.get(ClassInteraction, class_interaction_id)
        if task is None or class_interaction is None:
            raise RuntimeError("任务或课堂互动方案记录不存在，无法继续处理。")

        task.status = "RUNNING"
        task.progress = 20
        task.started_at = datetime.utcnow()
        class_interaction.status = "generating"
        db.commit()

        try:
            content, model_info = llm_client.generate_class_interaction(task.input_snapshot)
            class_interaction.content = content
            class_interaction.title = content["title"]
            class_interaction.raw_model_info = model_info
            class_interaction.status = "generated"
            class_interaction.updated_at = datetime.utcnow()
            task.status = "SUCCESS"
            task.progress = 100
            task.result_id = class_interaction.id
            task.finished_at = datetime.utcnow()
            db.commit()
            print(f"课堂互动任务完成：task={task_id} class_interaction={class_interaction_id}", flush=True)
        except Exception as exc:
            db.rollback()
            task = db.get(AiTask, task_id)
            class_interaction = db.get(ClassInteraction, class_interaction_id)
            if task is not None:
                task.status = "FAILED"
                task.progress = 100
                task.error_code = type(exc).__name__
                task.error_message = _safe_error_message(exc)
                task.finished_at = datetime.utcnow()
            if class_interaction is not None:
                class_interaction.status = "failed"
                class_interaction.updated_at = datetime.utcnow()
            db.commit()
            raise


def _safe_error_message(exc: Exception) -> str:
    """生成不包含密钥的错误摘要。"""

    message = str(exc).replace("\n", " ").strip()
    if "api key" in message.lower() or "authorization" in message.lower():
        return "大模型鉴权失败，请检查对应供应商 API Key 是否正确，或临时启用 LLM_MOCK_MODE=true 做演示。"
    message = re.sub(r"sk-[A-Za-z0-9_.-]+", "sk-***", message)
    if len(message) > 500:
        message = message[:497] + "..."
    return message or type(exc).__name__


if __name__ == "__main__":
    main()
