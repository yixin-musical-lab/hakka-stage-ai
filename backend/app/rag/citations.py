"""只以本轮召回的片段为依据检查引用；无需数据库，也不会扩大候选范围。"""

import re
from collections.abc import Mapping
from dataclasses import asdict, is_dataclass

from pydantic import BaseModel

from app.rag.embedding import normalized, tokens


# 优先整段处理方括号，保留旧版对 [HK-12] 等畸形编号的拒绝。ASCII 词界允许中文紧邻裸编号，
# 又不会把标识符 XHK-001 或 SF-0090 的一部分当成证据。两个分支互斥，每处引用只计一次。
REFERENCE = re.compile(r"\[((?:HK|SF|EX)-[^\]\r\n]*)\]|\b((?:HK|SF|EX)-[0-9]{3})\b", re.I | re.ASCII)
CODE = re.compile(r"(?:HK|SF|EX)-[0-9]{3}\Z")
EXCERPT_FIELDS = ("excerpt", "quote", "snippet", "source_excerpt")


def verify_citations(text_or_payload, allowed_chunks) -> dict:
    """支持方括号、中文圆括号和裸编号，以及带独立摘录的结构化引用。

    返回每处引用的核验结果及失败原因。没有引用时 checked_count 为零，
    Phase 4 可按步骤另行要求至少一条。分词覆盖率只衡量摘录的文本依据。
    """

    sources = {}
    # 既接受检索器的命中列表，也接受调用方按编号整理的 {编号: 原文}。
    if isinstance(allowed_chunks, Mapping):
        allowed_chunks = [
            {"chunk_code": code, "content": value if isinstance(value, str) else value["content"]}
            for code, value in allowed_chunks.items()
        ]
    for row in allowed_chunks:
        if isinstance(row, str):
            sources[row] = ""
        elif isinstance(row, Mapping):
            sources[row["chunk_code"]] = row.get("content", "")
        else:
            sources[row.chunk_code] = row.content

    checks = []

    def check(code: str, excerpt=None):
        code = code.strip().upper()
        reason = None
        overlap = None
        if not CODE.fullmatch(code):
            reason = "invalid_code"
        elif code not in sources:
            reason = "not_retrieved"
        elif excerpt is not None:
            # 摘录按自身词数归一，允许对较长原段落做剪裁。空摘录不能作为证据。
            if isinstance(excerpt, str) and (words := set(tokens(excerpt))):
                source_words = set(tokens(sources[code]))
                overlap = len(words & source_words) / len(words)
                if normalized(excerpt).strip() in normalized(sources[code]):
                    overlap = 1.0
            if overlap is None or overlap < 0.7:
                reason = "excerpt_mismatch"
        checks.append({"chunk_code": code, "valid": reason is None, "reason": reason,
                       "keyword_overlap": overlap})

    def walk(value, citation=False):
        # 编排端可直接传入已校验的输出模型；不能因为尚未序列化就漏检整个对象。
        if isinstance(value, BaseModel):
            value = value.model_dump()
        elif is_dataclass(value) and not isinstance(value, type):
            value = asdict(value)
        if isinstance(value, str):
            references = list(REFERENCE.finditer(value))
            for ref in references:
                check(ref.group(1) or ref.group(2))
            if citation and not references:
                check(value)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item, citation)
        elif isinstance(value, Mapping):
            keys = ("chunk_code", "code", "citation") if citation else ("chunk_code", "citation")
            key = next((k for k in keys if isinstance(value.get(k), str)), None)
            if key is not None:
                ref = value[key]
                # 单个引用对象中的摘录只与该对象的编号配对；包裹编号的标点不参与重合度计算。
                ref = ref.strip()
                if (ref.startswith("（") and ref.endswith("）")) or (ref.startswith("(") and ref.endswith(")")):
                    ref = ref[1:-1].strip()
                match = REFERENCE.fullmatch(ref)
                excerpt = next((value[k] for k in EXCERPT_FIELDS if k in value), None)
                check((match.group(1) or match.group(2)) if match else ref, excerpt)
            elif citation:
                check("")
            for name, child in value.items():
                if name != key:
                    walk(child, name == "citations")
        elif citation:
            check("")

    walk(text_or_payload)
    invalid_codes = sorted({item["chunk_code"] for item in checks if not item["valid"]})
    return {"valid": not invalid_codes, "checked_count": len(checks), "invalid_codes": invalid_codes,
            "checks": checks}
