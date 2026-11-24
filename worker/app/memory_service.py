"""M08 问题时间线。后端与 Worker 独立部署，两端对相同确认稿使用相同的对齐规则。"""

import re
from collections import defaultdict
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import RehearsalIssueLedger, RehearsalReview


PRIORITY = {"low": 0, "medium": 1, "high": 2}
IMPROVEMENT = ("改善", "好转", "缓解", "基本稳定", "进步")
PRAISE = IMPROVEMENT + ("稳定", "整齐", "到位", "准确", "清晰", "流畅", "顺畅", "一致", "解决", "同步", "清楚")
NEGATIVE = re.compile(r"(?:尚未|未见|没有|未能|未|不够|不太|并不|不|待|欠|需要|仍需|有待)(?:明显|完全|得到|有所|基本)?$")


def _positive(value, terms):
    return any(not NEGATIVE.search(value[:m.start()]) for term in terms for m in re.finditer(term, value))


def _bigrams(value):
    return {word[i:i+2] for word in re.findall(r"[\w]+", value.lower()) for i in range(max(1, len(word)-1))}


def _similarity(a, b):
    left, right = _bigrams(a), _bigrams(b)
    return len(left & right) / max(1, len(left | right))


def _target(issue, roles):
    # 历史 M08 问题没有显式目标，使用观察原文中实际出现的角色名或幕次。
    explicit = issue.get("target_role_or_scene")
    if explicit:
        return explicit.strip()[:160]
    observation = issue["observation"]
    role = next((name for name in roles if name in observation), "")
    scene = re.search(r"第[一二三四五六七八九十百零〇两\d]+幕", observation)
    return " ".join(filter(None, (scene.group() if scene else "", role)))[:160]


def _match_score(issue, past):
    if issue["category"] != past["category"]:
        return 0
    a, b = issue["target"], past["target"]
    if a and b and a != b:
        return 0
    return _similarity(issue["summary"], past["summary"])


def _best_match(issue, candidates):
    scores = [(_match_score(issue, past), code) for code, past in candidates.items()]
    return next((code for score, code in sorted(scores, key=lambda pair: (-pair[0], pair[1]))
                 if score >= 0.35), None)


def _praise_for(issue, highlights):
    category_words = [w for w in re.split(r"[、/与和及\s]+", issue["category"]) if len(w) >= 2]
    category_words.extend(word for word in ("队形", "走位", "台词", "节奏", "拍点", "气息", "咬字", "协作")
                          if word in issue["category"])
    for phrase in highlights:
        # 同一句里可以既表扬台词、又指出队形不足。类别、目标和正向证据必须落在同一分句。
        for clause in re.split(r"[，,。；;！？]", phrase):
            if not _positive(clause, PRAISE):
                continue
            if issue["target"] and not any(w in clause for w in [issue["target"].split()[-1], "全体", "全组"]):
                continue
            if any(w in clause for w in category_words) or _similarity(clause, issue["summary"]) >= 0.35:
                return clause
    return None


def _order(review):
    return (review.event_date.isoformat(), review.created_at.isoformat(), str(review.id))


def sync_rehearsal_issue_ledger(db: Session, review, effective_content) -> None:
    """保留本轮之前的历史，以本次有效稿覆盖本轮，并重算之后的轮次。

    新报告通常只处理一轮。修改旧报告时，后续的“解决/复发”取决于修订后的历史，
    因此按排练日期、创建时间和编号回放后续有效稿，始终优先使用人工确认稿。
    """

    if db.get_bind().dialect.name == "postgresql":
        # 一把剧目级事务锁同时保护两端分配 ISS 编号及时间线，无需锁住其他剧目。
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                   {"key": f"rehearsal-ledger:{review.project_id}"})
    db.flush()
    records = {row.issue_code: row for row in db.scalars(select(RehearsalIssueLedger).where(
        RehearsalIssueLedger.project_id == review.project_id
    ).execution_options(populate_existing=True))}
    histories = defaultdict(list)
    previous = defaultdict(dict)
    start = _order(review)
    for code, row in records.items():
        for node in row.timeline:
            if node["kind"] == "issue":
                previous[node["review_id"]][code] = node
            if (node["event_date"], node["created_at"], node["review_id"]) < start and node["review_id"] != str(review.id):
                histories[code].append(node)

    following = db.execute(select(RehearsalReview.id, RehearsalReview.event_date, RehearsalReview.created_at,
                                  RehearsalReview.content, RehearsalReview.edited_content).where(
        RehearsalReview.project_id == review.project_id, RehearsalReview.event_date >= review.event_date,
        RehearsalReview.id != review.id,
    ).order_by(RehearsalReview.event_date, RehearsalReview.created_at, RehearsalReview.id))
    rounds = [(start, effective_content)]
    rounds.extend((_order(r), r.edited_content or r.content) for r in following if _order(r) > start)
    next_number = max((int(code.split("-")[1]) for code in records), default=0) + 1
    for (day, created, review_id), content in rounds:
        if not content:
            continue
        stamp = {"review_id": review_id, "event_date": day, "created_at": created}
        roles = sorted({r["role_name"] for r in content.get("role_suggestions", []) if r.get("role_name")},
                       key=lambda name: (-len(name), name))
        seen = set()
        for entry in content.get("issues", []):
            issue = {"category": entry["category"].strip()[:60], "target": _target(entry, roles),
                     "summary": entry["observation"].strip(), "priority": entry["priority"]}
            # 重存首轮时可复用本轮原编号；只拿当时或更早的证据匹配，避免借用未来轮次。
            code = _best_match(issue, {key: nodes[-1] for key, nodes in histories.items() if nodes})
            if code is None:
                code = _best_match(issue, {key: node for key, node in previous[review_id].items() if not histories.get(key)})
            if code is None:
                code = f"ISS-{next_number:02d}"
                next_number += 1
            if code in seen:
                continue  # 同一轮重复描述同一问题，只记一次显现。
            seen.add(code)
            past = histories[code][-1] if histories[code] else None
            status = "OPEN"
            if past and past["status"] == "RESOLVED":
                status = "REGRESSED"
            elif past and (_positive(issue["summary"], IMPROVEMENT)
                           or PRIORITY[issue["priority"]] < PRIORITY[past["priority"]]):
                status = "IMPROVING"
            histories[code].append({**stamp, **issue, "kind": "issue", "status": status})

        for code, nodes in histories.items():
            last = nodes[-1]
            if code in seen or last["status"] == "RESOLVED":
                continue
            praise = _praise_for(last, content.get("highlights", []))
            if praise:
                nodes.append({**last, **stamp, "kind": "highlight", "status": "RESOLVED", "highlight": praise})

    # 补录更早的轮次时，同一问题可能先分到临时新号。若后续证据与旧编号对应，
    # 保留已对外展示的编号；仅重排编号，时间线状态仍严格由过去向未来推导。
    for code, nodes in list(histories.items()):
        if code in records:
            continue
        aliases = [old_code for node in nodes if node["kind"] == "issue"
                   for old_code, old in previous[node["review_id"]].items()
                   if not histories.get(old_code) and _match_score(node, old) >= 0.35]
        if aliases:
            histories[aliases[0]] = histories.pop(code)

    for code in records.keys() | histories.keys():
        row = records.get(code)
        nodes = histories.get(code, [])
        if not nodes:
            db.delete(row)  # 唯一证据被本轮确认稿撤回，不再留下虚构的问题。
            continue
        if row is not None and row.timeline == nodes:
            continue
        if row is None:
            row = RehearsalIssueLedger(project_id=review.project_id, issue_code=code)
            db.add(row)
        last = nodes[-1]
        row.category, row.target_role_or_scene, row.summary = last["category"], last["target"], last["summary"]
        row.status = last["status"]
        row.occurrence_count = sum(n["kind"] == "issue" for n in nodes)
        row.first_review_id, row.latest_review_id = UUID(nodes[0]["review_id"]), UUID(last["review_id"])
        row.timeline = nodes
    db.flush()
