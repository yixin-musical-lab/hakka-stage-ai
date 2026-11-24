"""有限 JSON 路径语法；解析器只访问字典键与非负数组下标。"""

import hashlib
import json
import re
from copy import deepcopy


class PatchPathError(ValueError):
    """路径不存在、操作与节点类型不符或补丁值不是 JSON。"""


def compute_version_hash(content: dict) -> str:
    raw = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def path_parts(json_path: str) -> tuple[str | int, ...]:
    key = r"[A-Za-z][A-Za-z0-9_]*"
    segment = key + r"(?:\[(?:0|[1-9][0-9]*)\])*"
    if (
        not isinstance(json_path, str)
        or len(json_path) > 200
        or not re.fullmatch(segment + r"(?:\." + segment + ")*", json_path)
    ):
        raise PatchPathError("路径须由字段名、点号和非负数组下标组成")
    return tuple(
        int(token[1:-1]) if token.startswith("[") else token
        for token in re.findall(key + r"|\[[0-9]+\]", json_path)
    )


def _resolve(node, parts):
    for part in parts:
        if isinstance(part, int) and isinstance(node, list) and part < len(node):
            node = node[part]
        elif isinstance(part, str) and isinstance(node, dict) and part in node:
            node = node[part]
        else:
            raise PatchPathError(f"不存在的字段或下标：{part}")
    return node


def resolve_json_path(doc: dict, json_path: str):
    return _resolve(doc, path_parts(json_path))


def apply_json_patch(doc: dict, json_path: str, operation: str, after_value) -> dict:
    """返回独立副本，拒绝隐式类型转换（例如把布尔值当成整数）。"""

    parts = path_parts(json_path)
    try:
        if json.loads(json.dumps(after_value, allow_nan=False)) != after_value:
            raise PatchPathError("补丁值只能包含 JSON 类型和字符串键")
    except (TypeError, ValueError) as exc:
        raise PatchPathError("补丁值必须为有效 JSON") from exc
    result = deepcopy(doc)
    old = _resolve(result, parts)
    if operation == "append" and isinstance(old, list):
        if old and type(after_value) not in {type(item) for item in old}:
            raise PatchPathError("追加值与数组元素类型不符")
        old.append(deepcopy(after_value))
    elif operation == "replace" and type(after_value) is type(old):
        _resolve(result, parts[:-1])[parts[-1]] = deepcopy(after_value)
    else:
        raise PatchPathError("仅支持同类型替换或向数组追加")
    return result


def validate_patch_schema(schema, patched, path, operation):
    """复检完整模型，并防止新写入的子树借 Pydantic 忽略额外字段而夹带未声明的键。"""

    validated = schema.model_validate(patched, strict=True)
    source = resolve_json_path(patched, path)
    declared = resolve_json_path(validated.model_dump(), path)
    if operation == "append":
        source, declared = source[-1], declared[-1]

    def check_keys(value, known):
        if isinstance(value, dict):
            if not isinstance(known, dict) or value.keys() - known.keys():
                raise PatchPathError("补丁新增了业务 Schema 未声明的字段")
            for key, child in value.items():
                check_keys(child, known[key])
        elif isinstance(value, list):
            for child, other in zip(value, known, strict=True):
                check_keys(child, other)

    check_keys(source, declared)
    return validated
