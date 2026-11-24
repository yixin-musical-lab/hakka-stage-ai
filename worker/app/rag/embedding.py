"""中文切词、确定性特征哈希及百炼 OpenAI 兼容向量接口。"""

import hashlib
import json
import math
import re
import unicodedata
from collections import Counter
from http.client import HTTPException
from urllib.error import URLError
from urllib.request import Request, urlopen


DIM = 1024
HASH_SPACE = "mock_hash:v1:1024"
# ASCII 词不拆散，保留 SF-001、6m 等专名；中文按连续汉字分别生成字符片段。
WORDS = re.compile(r"[\u3400-\u9fff]+|[a-z0-9]+(?:-[a-z0-9]+)*")


def normalized(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).lower()
    return re.sub(r"(\d+)\s*(?:米|m)?\s*[×x*]\s*(\d+)(?:\s*(?:米|m))?", r"\1x\2", value)


def tokens(value: str, *, dense: bool = False) -> list[str]:
    """稀疏通道保留中文双字词与三字专名，向量通道另计单字。"""

    result = []
    for word in WORDS.findall(normalized(value)):
        if word.isascii() or len(word) == 1:
            result.append(word)
            continue
        if dense:
            result.extend(word)
        for size in (2, 3):
            result.extend(word[i:i + size] for i in range(len(word) - size + 1))
    return result


def hash_vector(value: str) -> list[float]:
    """用稳定摘要取桶号和符号，避免 Python hash 在不同进程中使用不同盐。"""

    vector = [0.0] * DIM
    for token, count in Counter(tokens(value, dense=True)).items():
        digest = hashlib.blake2b(token.encode(), digest_size=4).digest()
        bucket = int.from_bytes(digest[:2], "big") % DIM
        weight = 1 + math.log(count)
        vector[bucket] += weight if digest[2] & 1 else -weight
    length = math.hypot(*vector)
    return [v / length for v in vector] if length else vector


class EmbeddingError(RuntimeError):
    """显式选择百炼时，把不可用状态传给调用方，错误信息不包含密钥。"""


class EmbeddingEncoder:
    def __init__(self, settings):
        self.settings = settings
        use_qwen = settings.rag_embedding_provider == "qwen" or (
            settings.rag_embedding_provider == "auto" and settings.qwen_api_key
        )
        self.space = f"qwen:{settings.rag_embedding_model}:{DIM}" if use_qwen else HASH_SPACE

    def encode(self, texts: list[str]) -> tuple[str, list[list[float]]]:
        """返回实际模型空间；任一批次回退时整组统一重算，避免混用坐标系。"""

        if self.space != HASH_SPACE:
            try:
                if not self.settings.qwen_api_key:
                    raise EmbeddingError("百炼向量服务缺少 QWEN_API_KEY")
                vectors = []
                for start in range(0, len(texts), 10):
                    vectors.extend(self._request(texts[start:start + 10]))
                return self.space, vectors
            except (EmbeddingError, URLError, OSError, HTTPException, ValueError, TypeError, KeyError) as exc:
                if self.settings.rag_embedding_provider == "qwen":
                    raise EmbeddingError("百炼向量服务未返回完整的 1024 维向量，请检查配置或稍后重试") from exc
        return HASH_SPACE, [hash_vector(t) for t in texts]

    def _request(self, batch: list[str]) -> list[list[float]]:
        payload = {"model": self.settings.rag_embedding_model, "input": batch, "dimensions": self.settings.rag_embedding_dim,
                   "encoding_format": "float"}
        req = Request(self.settings.qwen_base_url.rstrip("/") + "/embeddings", method="POST",
                      data=json.dumps(payload, ensure_ascii=False).encode(), headers={
                          "Content-Type": "application/json", "Authorization": "Bearer " + self.settings.qwen_api_key,
                      })
        with urlopen(req, timeout=self.settings.rag_embedding_timeout_seconds) as response:
            rows = sorted(json.load(response)["data"], key=lambda item: item["index"])
        if [r["index"] for r in rows] != list(range(len(batch))):
            raise EmbeddingError("向量响应缺少输入项或包含重复索引")
        vectors = []
        for row in rows:
            vector = row["embedding"]
            if len(vector) != DIM or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in vector):
                raise EmbeddingError("向量维数或数值无效")
            norm = math.hypot(*vector)
            if not norm or not math.isfinite(norm):
                raise EmbeddingError("向量无法归一化")
            vectors.append([x / norm for x in vector])
        return vectors
