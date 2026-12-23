"""11.4 上下文预算与裁剪：总输入 24000，分块预算，永不裁剪系统规则/代码/verdict/最新反馈。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.core.errors import PlatformError
from app.core.tokens import TokenCounter


@dataclass
class ContextBudgets:
    system: int = 1500
    question: int = 3500
    code: int = 12000
    recent: int = 3000
    summary: int = 1000
    retrieval: int = 3000
    code_limit_bytes: int = 32 * 1024
    recent_window: int = 6
    summary_max_chars: int = 4000


@dataclass
class ContextBundle:
    text: str
    limitations: list[str] = field(default_factory=list)
    question_trimmed: bool = False
    summary_trimmed: bool = False
    dropped_recent: int = 0
    included_chunks: int = 0


SAMPLE_RE = re.compile(r"(?m)^#{1,4}\s*.*样例.*$")


def _truncate_to_tokens(text: str, counter: TokenCounter, max_tokens: int) -> tuple[str, bool]:
    if counter.count(text) <= max_tokens:
        return text, False
    lines = text.splitlines()
    kept: list[str] = []
    for line in lines:
        candidate = "\n".join(kept + [line])
        if counter.count(candidate) > max_tokens:
            break
        kept.append(line)
    if not kept and text:
        # 单行超限：按字符二分截断
        low, high = 0, len(text)
        while low < high:
            mid = (low + high + 1) // 2
            if counter.count(text[:mid]) <= max_tokens:
                low = mid
            else:
                high = mid - 1
        kept = [text[:low]]
    return "\n".join(kept).rstrip() + "\n…（内容超出上下文预算，已截断）", True


def trim_question_content(content: str, counter: TokenCounter, budget: int) -> tuple[str, bool]:
    """保留描述+约束+前 2 个公开样例，舍弃其余样例；仍超限则截尾并标注。"""
    trimmed = False
    matches = list(SAMPLE_RE.finditer(content))
    if len(matches) > 2:
        # 保留前两个样例块的标题，丢弃之后内容
        cutoff = matches[2].start()
        content = content[:cutoff].rstrip() + "\n（其余公开样例已删节）"
        trimmed = True
    if counter.count(content) > budget:
        content, _ = _truncate_to_tokens(content, counter, budget)
        trimmed = True
    return content, trimmed


def _trim_history_summary(summary: str | None, counter: TokenCounter, budgets: ContextBudgets) -> tuple[str | None, bool]:
    if not summary:
        return None, False
    text = summary.strip()
    if len(text) > budgets.summary_max_chars:
        text = text[: budgets.summary_max_chars - 20] + "…（历史摘要已截尾）"
        changed = True
    else:
        changed = False
    if counter.count(text) > budgets.summary:
        text, cut = _truncate_to_tokens(text, counter, budgets.summary)
        changed = changed or cut
    return text, changed


def assemble_context(
    *,
    tutoring: dict[str, Any],
    session: dict[str, Any] | None,
    counter: TokenCounter,
    system_text: str,
    retrieval_chunks: list[dict[str, Any]],
    budgets: ContextBudgets | None = None,
    max_input_tokens: int = 24000,
) -> ContextBundle:
    budgets = budgets or ContextBudgets()
    limitations: list[str] = []
    question = tutoring.get("question") or {}
    submission = tutoring.get("submission") or {}
    judge = tutoring.get("judge") or {}
    task = tutoring.get("task") or {}

    code = str(submission.get("code") or "")
    code_bytes = len(code.encode("utf-8"))
    if code_bytes > budgets.code_limit_bytes:
        raise PlatformError("AI_CONTEXT_OVERFLOW", f"code bytes {code_bytes} exceed limit")
    code_tokens = counter.count(code)
    if code_tokens > budgets.code:
        raise PlatformError("AI_CONTEXT_OVERFLOW", f"code tokens {code_tokens} exceed budget")

    question_content, question_trimmed = trim_question_content(
        str(question.get("content") or ""), counter, budgets.question
    )
    if question_trimmed:
        limitations.append("题目样例有删节")

    recent_messages = list((session or {}).get("recentMessages") or [])[-budgets.recent_window :]
    recent_lines: list[str] = []
    used = 0
    dropped = 0
    for message in recent_messages:
        line = _format_recent(message)
        line_tokens = counter.count(line)
        if used + line_tokens > budgets.recent:
            dropped += 1
            continue
        recent_lines.append(line)
        used += line_tokens

    summary, summary_trimmed = _trim_history_summary((session or {}).get("historySummary"), counter, budgets)
    if summary_trimmed:
        limitations.append("历史摘要已截断")

    # 检索片段：≤4 且 ≤3000 Token，超限从低分丢弃（调用方已按 score 降序）
    selected_chunks: list[dict[str, Any]] = []
    used_chunk_tokens = 0
    for chunk in retrieval_chunks[:4]:
        content = str(chunk.get("content") or "")
        tokens = counter.count(content)
        if used_chunk_tokens + tokens > budgets.retrieval:
            continue
        selected_chunks.append(chunk)
        used_chunk_tokens += tokens
    if len(selected_chunks) < len(retrieval_chunks[:4]):
        limitations.append("部分检索片段因预算被舍弃")

    sections: list[str] = [system_text]
    sections.append(
        "【任务】intent={intent} allowedHintLevel=L{level} turnNo={turn} verdict={verdict}".format(
            intent=task.get("intent"),
            level=task.get("allowedHintLevel"),
            turn=task.get("turnNo"),
            verdict=judge.get("verdict"),
        )
    )
    sections.append(
        "【公开题目】\n标题：{title}\n{content}\n时间限制：{time}ms 内存限制：{memory}KB 标签：{tags}".format(
            title=question.get("title", ""),
            content=question_content,
            time=question.get("timeLimitMs", ""),
            memory=question.get("memoryLimitKb", ""),
            tags="、".join(str(t) for t in question.get("tags") or []),
        )
    )
    sections.append(
        "【判题结果】verdict={verdict} timeMs={time} memoryKb={memory} message={message}".format(
            verdict=judge.get("verdict", ""),
            time=judge.get("timeMs", ""),
            memory=judge.get("memoryKb", ""),
            message=judge.get("publicMessage", ""),
        )
    )
    sections.append("【用户代码】\n```java\n" + code + "\n```")
    if recent_lines:
        sections.append("【最近会话】\n" + "\n".join(recent_lines))
    if summary:
        sections.append("【历史摘要】\n" + summary)
    if selected_chunks:
        chunk_text = "\n\n".join(
            "[片段{i}] documentId={doc} documentVersion={ver} chunkId={cid} title={title}\n{content}".format(
                i=i + 1,
                doc=c.get("documentId"),
                ver=c.get("documentVersion"),
                cid=c.get("chunkId"),
                title=c.get("title"),
                content=c.get("content"),
            )
            for i, c in enumerate(selected_chunks)
        )
        sections.append("【知识检索片段】\n" + chunk_text)
    else:
        sections.append("【知识检索片段】\n（无可靠检索结果，citations 必须为空数组，retrievalDegraded=true，limitations 说明未检索到可靠知识依据）")
    if session and session.get("currentUserMessage"):
        sections.append("【用户当前消息】\n" + str(session.get("currentUserMessage")))
    if limitations:
        sections.append("【裁剪说明】\n" + "；".join(limitations))

    text = "\n\n".join(sections)
    if counter.count(text) > max_input_tokens:
        raise PlatformError("AI_CONTEXT_OVERFLOW", "assembled context exceeds max input tokens")
    return ContextBundle(
        text=text,
        limitations=limitations,
        question_trimmed=question_trimmed,
        summary_trimmed=summary_trimmed,
        dropped_recent=dropped,
        included_chunks=len(selected_chunks),
    )


def _format_recent(message: dict[str, Any]) -> str:
    role = message.get("role")
    if role == "USER":
        return f"USER: {str(message.get('content') or '')[:2000]}"
    result = message.get("result") or {}
    return (
        "ASSISTANT: "
        f"diagnosis={result.get('diagnosis', '')} | hintLevel={result.get('hintLevel', '')} | "
        f"hint={result.get('hint', '')}"
    )
