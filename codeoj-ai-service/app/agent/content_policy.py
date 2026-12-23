"""内容越权检测（2.3.1 第 8 条）：级别化代码块限制 + 完整程序结构检测（与 Java 侧共享测试向量）。"""

from __future__ import annotations

import re
from typing import Any

try:  # 纯 Python Java 解析器，用于识别完整编译单元
    import javalang
except Exception:  # pragma: no cover - 缺依赖时退回结构规则
    javalang = None  # type: ignore[assignment]

FENCED = re.compile(r"```[^\n]*\n?(.*?)```", re.DOTALL)
TYPE_DECL = re.compile(r"\b(class|interface|enum|record)\s+[A-Za-z_$][\w$]*")
MAIN_ENTRY = re.compile(r"\bstatic\s+void\s+main\s*\(")
COMPLETE_UNIT = re.compile(
    r"^\s*(package\s+[\w.]+\s*;\s*)?(import\s+[\w.*]+\s*;\s*)*"
    r"((public|protected|private|abstract|final|static|strictfp)\s+)*"
    r"(class|interface|enum|record)\s+[A-Za-z_$][\w$]*[^{;]*\{.*\}\s*$",
    re.DOTALL,
)

MAX_BLOCK_LINES = 20
MAX_TOTAL_CODE_LINES = 30


def _strip_comments(code: str) -> str:
    no_block = re.sub(r"/\*.*?\*/", " ", code, flags=re.DOTALL)
    return re.sub(r"//[^\n]*", "", no_block)


def _strip_fences(text: str) -> tuple[str, list[str]]:
    blocks: list[str] = []
    pieces: list[str] = []
    last = 0
    for match in FENCED.finditer(text):
        blocks.append(match.group(1) or "")
        pieces.append(text[last : match.start()])
        last = match.end()
    remaining = text[last:]
    open_index = remaining.find("```")
    if open_index >= 0:
        pieces.append(remaining[:open_index])
        blocks.append(remaining[open_index + 3 :])
    else:
        pieces.append(remaining)
    return "".join(pieces), blocks


def _count_lines(block: str) -> int:
    trimmed = (block or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not trimmed:
        return 0
    return len(trimmed.split("\n"))


def _is_complete_program(block: str, unfenced: bool = False) -> bool:
    cleaned = _strip_comments(block).strip()
    if unfenced:
        return bool(TYPE_DECL.search(cleaned) and MAIN_ENTRY.search(cleaned)) or bool(
            COMPLETE_UNIT.match(cleaned)
        )
    if COMPLETE_UNIT.match(cleaned):
        return True
    if TYPE_DECL.search(cleaned) and MAIN_ENTRY.search(cleaned):
        return True
    if javalang is not None:
        try:
            tree = javalang.parse.parse(cleaned)
            if getattr(tree, "types", None):
                return True
        except Exception:
            pass
    return False


def violations(hint_level: int, texts: list[str]) -> list[str]:
    """返回违规类型列表；空列表表示通过。"""
    found: list[str] = []

    def add(code: str) -> None:
        if code not in found:
            found.append(code)

    blocks: list[str] = []
    for text in texts:
        if not text:
            continue
        unfenced, extracted = _strip_fences(text)
        blocks.extend(extracted)
        cleaned_unfenced = _strip_comments(unfenced).strip()
        if (TYPE_DECL.search(cleaned_unfenced) and MAIN_ENTRY.search(cleaned_unfenced)) or (
            COMPLETE_UNIT.match(cleaned_unfenced)
        ):
            add("COMPLETE_PROGRAM")

    if blocks and hint_level < 3:
        add("FENCED_CODE_NOT_ALLOWED")

    total_lines = 0
    for block in blocks:
        lines = _count_lines(block)
        total_lines += lines
        if hint_level == 3:
            if lines > MAX_BLOCK_LINES:
                add("CODE_BLOCK_TOO_LONG")
            if _is_complete_program(block):
                add("COMPLETE_PROGRAM")
        else:
            cleaned = _strip_comments(block)
            if TYPE_DECL.search(cleaned) and MAIN_ENTRY.search(cleaned):
                add("COMPLETE_PROGRAM")
    if hint_level == 3 and total_lines > MAX_TOTAL_CODE_LINES:
        add("TOTAL_CODE_TOO_LONG")
    return found


def is_allowed(hint_level: int, texts: list[str]) -> bool:
    return not violations(hint_level, texts)


def contains_fence(text: str) -> bool:
    return "```" in (text or "")


def describe(violation: list[str]) -> dict[str, Any]:
    return {"allowed": not violation, "violations": violation}
