"""教师确认稿的确定性字段差异，以及供编导查询的长期记忆。"""

import re
from collections import Counter, defaultdict
from statistics import mean

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import TeacherPreferenceMemory
from app.services.rehearsal_ledger import sync_rehearsal_issue_ledger


__all__ = ["extract_teacher_preferences", "get_active_preferences", "sync_rehearsal_issue_ledger"]
SCOPES = {
    "lesson_plan": "lesson_plan", "musical_script": "musical", "song_adaptation": "musical",
    "musical_fusion": "musical", "role_training": "musical", "rehearsal_review": "rehearsal",
}
DIALOGUE = {"line", "narrator_text", "teacher_script", "command_phrases", "teacher_commands", "teacher_cues"}
CHECKPOINTS = {"director_notes", "director_review_notes", "rehearsal_notes", "teacher_checkpoints"}
RISK = re.compile(r"空中托举|托举|连续后手翻|后手翻|硬地跪跳|闭灯奔跑交叉|连续翻滚|强迫下腰|下腰")
FORBID = re.compile(r"(?:禁止|避免|不得|不可|不能|取消|不做|不安排|严禁)[^，。；！？]{0,8}$")
SAFETY = re.compile(r"间距|地标|防滑|湿滑|出口|通道|碰撞|安全|照明|看清|软垫|热身|休息|补水|禁止|避免")


def _text_fields(tree):
    """按叶节点的所属字段收集正文，列表保留多句边界，角色名不会混入台词长度。"""

    fields = defaultdict(list)

    def visit(value, key):
        if isinstance(value, dict):
            for name, child in value.items():
                visit(child, name)
        elif isinstance(value, list):
            for child in value:
                visit(child, key)
        elif isinstance(value, str) and value.strip():
            fields[key].append(value.strip())

    visit(tree, "")
    return fields


def _pacing(draft, edited):
    """热身/放松占比变动至少五个百分点，或同名幕次时长变动至少两成。"""

    def minutes(content, field):
        return sum(row.get("duration_minutes", 0) for row in content.get(field, []))

    changes = []
    totals = [sum(minutes(doc, key) for key in ("warmup", "main_teaching", "cooldown")) for doc in (draft, edited)]
    if all(totals):
        for field, label in (("warmup", "热身"), ("cooldown", "放松")):
            before, after = (minutes(doc, field) / total for doc, total in zip((draft, edited), totals))
            if abs(after - before) >= 0.05 - 1e-9:
                direction = "增加" if after > before else "压缩"
                changes.append((f"{direction}{label}占比", f"{label} {before:.0%} → {after:.0%}"))
    old_acts = {act["name"]: act["duration_minutes"] for act in draft.get("acts", [])}
    for act in edited.get("acts", []):
        before, after = old_acts.get(act["name"]), act["duration_minutes"]
        if before and abs(after - before) / before >= 0.2:
            direction = "延展" if after > before else "压缩"
            changes.append((f"{direction}幕次时长", f"{act['name']} {before} → {after} 分钟"))
    if changes:
        return "、".join(dict.fromkeys(rule for rule, _ in changes)), "；".join(note for _, note in changes)[:320]


def _observations(draft, edited):
    old, new = _text_fields(draft), _text_fields(edited)
    findings = {}
    pacing = _pacing(draft, edited)
    if pacing:
        findings["duration_pacing_preference"] = pacing

    def line_length(fields):
        lines = [line for key in DIALOGUE for line in fields[key]]
        # T01 的教师口令也可能嵌在活动说明中，只计“口令：”之后的实际话语。
        for key in ("description", "teaching_tips", "teacher_notes", "daily_tasks"):
            for entry in fields[key]:
                lines.extend(re.findall(r"口令\s*[:：]\s*[“「]?([^”」\n]+)", entry))
        lengths = [len(words) for line in lines for sentence in re.split(r"[。！？!?；;\n]+", line)
                   if (words := re.findall(r"\w", sentence))]
        return mean(lengths) if lengths else 0

    before, after = line_length(old), line_length(new)
    if before and 0 < after <= before * 0.75:
        findings["dialogue_conciseness_preference"] = ("台词、旁白与教师口令采用短句",
                                                      f"平均每句 {before:.1f} → {after:.1f} 字")

    def risk_actions(fields):
        # 删除一句“禁止托举”不能被当作删除危险动作；只统计肯定表述中的动作。
        return Counter(m.group() for lines in fields.values() for s in lines for m in RISK.finditer(s)
                       if not FORBID.search(s[:m.start()]))

    removed = sorted((risk_actions(old) - risk_actions(new)).keys())
    def safety_notes(fields):
        return {s for k in ("safety_note", "common_mistakes") for s in fields[k] if SAFETY.search(s)}

    old_notes = safety_notes(old)
    # 删短既有安全说明不算强化；新加入的安全事项或补充细节才构成证据。
    added = sorted(s for s in safety_notes(new) - old_notes if not any(s in previous for previous in old_notes))
    if removed or added:
        detail = ([f"删减动作：{'、'.join(removed)}"] if removed else []) + added
        findings["safety_conservativeness_preference"] = ("优先低风险动作并写清场地安全提示", "；".join(detail)[:320])
    new_checks = sorted({s for k in CHECKPOINTS for s in new[k]} - {s for k in CHECKPOINTS for s in old[k]})
    if new_checks:
        topics = [name for name in ("队形", "站位", "节拍", "节奏", "气口", "走位", "台词", "安全")
                  if any(name in note for note in new_checks)]
        focus = "核对" + "、".join(topics) if topics else "核对“" + new_checks[0][:50] + "”"
        findings["director_checkpoint_focus"] = (focus, "；".join(new_checks)[:320])
    return findings


def extract_teacher_preferences(db: Session, user_identifier: str, artifact_type: str, draft_content,
                                edited_content, *, artifact_id=None) -> None:
    """在保存事务内替换这份产物的证据。业务 ID 由调用方传入，也可从结构化输入读取。"""

    if not draft_content or not edited_content:
        return
    artifact_id = artifact_id or draft_content.get("artifact_id") or edited_content.get("artifact_id")
    if not artifact_id:
        raise ValueError("提炼偏好需要产物编号 artifact_id")
    scope = SCOPES[artifact_type]
    findings = _observations(draft_content, edited_content)
    if db.get_bind().dialect.name == "postgresql":
        # 跨产物的首次插入也须串行，避免同一教师同时保存两份作品时丢失一份证据。
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                   {"key": f"teacher-pref:{user_identifier}:{scope}"})
    rows = db.scalars(select(TeacherPreferenceMemory).where(
        TeacherPreferenceMemory.user_identifier == user_identifier, TeacherPreferenceMemory.scope == scope,
    ).execution_options(populate_existing=True))
    existing = {row.preference_key: row for row in rows}
    for key in sorted(existing.keys() | findings.keys()):
        row = existing.get(key)
        original = row.sample_diffs if row else []
        samples = [s for s in original if s["artifact_id"] != str(artifact_id) or s["artifact_type"] != artifact_type]
        if key in findings:
            rule, detail = findings[key]
            samples.append({"artifact_id": str(artifact_id), "artifact_type": artifact_type, "rule": rule, "diff": detail})
        samples.sort(key=lambda s: (s["artifact_type"], s["artifact_id"]))
        if samples == original:
            continue
        if not samples:
            db.delete(row)
            continue
        if row is None:
            row = TeacherPreferenceMemory(user_identifier=user_identifier, scope=scope, preference_key=key)
            db.add(row)
        row.sample_diffs = samples
        row.evidence_count = len(samples)
        row.confidence = min(0.95, round(1 - 0.65 ** len(samples), 4))
        rules = Counter(s["rule"] for s in samples)
        # 多个同票方向都保留，避免把“这一幕压缩、另一幕延展”误写成单向偏好。
        row.rule_text = "；".join(sorted(rule for rule, n in rules.items() if n == max(rules.values())))
    db.flush()


def get_active_preferences(db, user_identifier, scope, min_confidence=0.55, limit=3):
    """只激活当前教师、当前范围中达到阈值的规则，排序稳定以复用上下文锚点。"""

    return list(db.scalars(select(TeacherPreferenceMemory).where(
        TeacherPreferenceMemory.user_identifier == user_identifier, TeacherPreferenceMemory.scope == scope,
        TeacherPreferenceMemory.confidence >= min_confidence,
    ).order_by(TeacherPreferenceMemory.confidence.desc(), TeacherPreferenceMemory.preference_key).limit(limit)))
