"""Document IR：统一文档中间表示。

设计目标：文档解析是纯工程活，不让小模型干苦力；解析一次，按需喂块。
"""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..context.manager import count_tokens


@dataclass
class Block:
    id: str
    type: str  # text | table | image | heading
    content: str
    page: int = 0
    title: str = ""
    tokens: int = 0
    ref: str = ""

    def __post_init__(self):
        if not self.tokens:
            self.tokens = count_tokens(self.content)
        if not self.ref:
            self.ref = f"p{self.page}#{self.id}"


@dataclass
class OutlineNode:
    title: str
    block_ids: list[str] = field(default_factory=list)
    level: int = 1


@dataclass
class DocumentIR:
    source: str
    type: str
    meta: dict[str, Any] = field(default_factory=dict)
    blocks: list[Block] = field(default_factory=list)
    outline: list[OutlineNode] = field(default_factory=list)
    assets: list[dict] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return sum(b.tokens for b in self.blocks)

    def preflight(self, budget: int) -> dict[str, Any]:
        """能力边界预检。"""
        total = self.total_tokens
        over = total > budget
        steps = max(2, (total // budget) + 1) if over else 1
        return {
            "total_tokens": total,
            "budget": budget,
            "over_limit": over,
            "steps": steps,
            "block_count": len(self.blocks),
            "table_count": sum(1 for b in self.blocks if b.type == "table"),
            "image_count": sum(1 for b in self.blocks if b.type == "image"),
            "hint": (
                f"该文档约 {total} token，超过当前模型可用 {budget}，将分 {steps} 步处理"
                if over else f"文档约 {total} token，在预算内，可按需检索相关块"
            ),
        }

    def chunk_plan(self, budget: int) -> list[dict[str, Any]]:
        """分步处理计划：按 token 预算切块。"""
        chunks: list[dict[str, Any]] = []
        current: list[Block] = []
        current_tokens = 0
        for b in self.blocks:
            if current and current_tokens + b.tokens > budget:
                chunks.append({
                    "index": len(chunks) + 1,
                    "block_ids": [x.id for x in current],
                    "tokens": current_tokens,
                    "preview": current[0].title or current[0].content[:40],
                })
                current, current_tokens = [], 0
            current.append(b)
            current_tokens += b.tokens
        if current:
            chunks.append({
                "index": len(chunks) + 1,
                "block_ids": [x.id for x in current],
                "tokens": current_tokens,
                "preview": current[0].title or current[0].content[:40],
            })
        return chunks

    def get_blocks(self, ids: list[str]) -> list[Block]:
        id_set = set(ids)
        return [b for b in self.blocks if b.id in id_set]

    def search(self, keyword: str, top_k: int = 5, context_blocks: int = 1) -> list[Block]:
        """关键词检索（多关键词 + 相邻上下文）。

        - 关键词支持空格/逗号等分隔的多词查询：任一词命中即计分，全部命中额外加权；
        - 标题命中加权，heading 类型块额外加权；
        - 命中块前后各带 context_blocks 个相邻块，避免检索结果碎片化；
        - 返回按文档顺序排列的去重块列表。
        """
        import re as _re
        terms = [t for t in _re.split(r"[\s,，;；、]+", (keyword or "").strip()) if t]
        if not terms:
            return []
        scored: list[tuple[int, int]] = []  # (score, block_idx)
        for idx, b in enumerate(self.blocks):
            title_l = b.title.lower()
            content_l = b.content.lower()
            score = 0
            hit_terms = 0
            for t in terms:
                tl = t.lower()
                s = 0
                if tl in title_l:
                    s += 10
                if tl in content_l:
                    s += content_l.count(tl)
                    if b.type == "heading":
                        s += 3
                if s:
                    hit_terms += 1
                score += s
            if len(terms) > 1 and hit_terms == len(terms):
                score += 5  # 多关键词全命中加权
            if score:
                scored.append((score, idx))
        scored.sort(key=lambda x: (-x[0], x[1]))
        picked = {idx for _, idx in scored[:max(1, top_k)]}
        # 命中块带相邻上下文，按文档顺序去重输出
        out: list[int] = []
        for idx in sorted(picked):
            for j in range(max(0, idx - context_blocks),
                           min(len(self.blocks), idx + context_blocks + 1)):
                if j not in out:
                    out.append(j)
        return [self.blocks[j] for j in out]

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "type": self.type,
            "meta": self.meta,
            "blocks": [asdict(b) for b in self.blocks],
            "outline": [asdict(o) for o in self.outline],
            "assets": self.assets,
            "total_tokens": self.total_tokens,
        }

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> DocumentIR:
        data = json.loads(path.read_text(encoding="utf-8"))
        blocks = [Block(**b) for b in data.get("blocks", [])]
        outline = [OutlineNode(**o) for o in data.get("outline", [])]
        return cls(
            source=data["source"],
            type=data["type"],
            meta=data.get("meta", {}),
            blocks=blocks,
            outline=outline,
            assets=data.get("assets", []),
        )


def new_block_id() -> str:
    return "b" + uuid.uuid4().hex[:8]
