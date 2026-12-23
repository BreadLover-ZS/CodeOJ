"""11.1 显式状态 TutoringState。"""

from __future__ import annotations

from typing import Any, TypedDict


class RetrievedRef(TypedDict, total=False):
    documentId: str
    documentVersion: int
    chunkId: str
    title: str
    score: float
    content: str


class TutoringState(TypedDict, total=False):
    taskId: str
    runId: str
    runGeneration: int
    sessionId: str
    sessionVersion: int
    turnNo: int
    intent: str
    currentUserMessage: str | None
    allowedHintLevel: int
    currentHintLevel: int
    tokenBudget: int

    node: str
    iterations: int
    toolCalls: int
    modelCalls: int
    deadlineAt: float
    startedAt: float

    tutoringContext: dict[str, Any]
    sessionContext: dict[str, Any]
    contextText: str
    limitationsNotes: list[str]
    questionDegraded: bool

    historySummary: str | None
    historySummaryUpdated: bool
    recentMessages: list[dict[str, Any]]

    queries: list[str]
    retrievalCount: int
    retrievalRefs: list[RetrievedRef]
    retrievalDegraded: bool
    retrievalDone: bool
    retrievalChunks: list[dict[str, Any]]

    modelRaw: str
    validationViolations: list[str]
    repairUsed: bool
    repairAttempts: int
    citationInvalidCount: int
    templateDegraded: bool
    fallbackReason: str | None
    result: dict[str, Any] | None
    parsedCandidate: dict[str, Any] | None
    finalDigest: str | None
    planCalls: int
    completeResponse: dict[str, Any] | None
    failResponse: dict[str, Any] | None
    finalErrorCode: str | None

    errorCode: str | None
    budgetOverrun: bool
    fatal: bool
    completed: bool
    persisted: bool

    promptVersion: str
    model: str
    indexVersion: str
    embeddingModel: str
    traceId: str
