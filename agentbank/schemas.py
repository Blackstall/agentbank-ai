"""Structured objects passed between agents and returned by the API."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class Disposition(StrEnum):
    ESCALATE = "ESCALATE"
    REQUEST_INFORMATION = "REQUEST_INFORMATION"
    CLOSE_NO_CONCERN = "CLOSE_NO_CONCERN"


class Action(StrEnum):
    """The only next steps an agent may propose (handbook HB-10). None of them is executed by the system."""

    ESCALATE_TO_INVESTIGATIONS = "ESCALATE_TO_INVESTIGATIONS"
    ESCALATE_TO_CARD_DISPUTES = "ESCALATE_TO_CARD_DISPUTES"
    CONTACT_CUSTOMER_REGISTERED_CHANNEL = "CONTACT_CUSTOMER_REGISTERED_CHANNEL"
    REQUEST_SUPPORTING_DOCUMENTS = "REQUEST_SUPPORTING_DOCUMENTS"
    MONITOR_30_DAYS = "MONITOR_30_DAYS"
    CLOSE_NO_FURTHER_ACTION = "CLOSE_NO_FURTHER_ACTION"


ALLOWED_ACTIONS: dict[Disposition, set[Action]] = {
    Disposition.ESCALATE: {
        Action.ESCALATE_TO_INVESTIGATIONS,
        Action.ESCALATE_TO_CARD_DISPUTES,
        Action.CONTACT_CUSTOMER_REGISTERED_CHANNEL,
        Action.REQUEST_SUPPORTING_DOCUMENTS,
        Action.MONITOR_30_DAYS,
    },
    Disposition.REQUEST_INFORMATION: {Action.CONTACT_CUSTOMER_REGISTERED_CHANNEL, Action.REQUEST_SUPPORTING_DOCUMENTS, Action.MONITOR_30_DAYS},
    Disposition.CLOSE_NO_CONCERN: {Action.CLOSE_NO_FURTHER_ACTION, Action.MONITOR_30_DAYS},
}
REQUIRED_ACTIONS: dict[Disposition, set[Action]] = {  # at least one of these must be present
    Disposition.ESCALATE: {Action.ESCALATE_TO_INVESTIGATIONS, Action.ESCALATE_TO_CARD_DISPUTES},
    Disposition.REQUEST_INFORMATION: {Action.CONTACT_CUSTOMER_REGISTERED_CHANNEL, Action.REQUEST_SUPPORTING_DOCUMENTS},
    Disposition.CLOSE_NO_CONCERN: {Action.CLOSE_NO_FURTHER_ACTION},
}


class IndicatorHit(BaseModel):
    id: str
    name: str
    kind: Literal["aggravating", "mitigating"]
    weight: int
    detail: str
    evidence_ids: list[str]


class RiskAssessment(BaseModel):
    score: int
    disposition: Disposition
    indicators: list[IndicatorHit]
    policy_notes: list[str] = Field(default_factory=list)
    not_evaluated: list[str] = Field(default_factory=list)  # indicators skipped because evidence was missing


class Finding(BaseModel):
    statement: str = Field(description="One factual sentence. Amounts as 'RM 1,234.56' exactly as in the evidence.")
    evidence_ids: list[str] = Field(description="Evidence ids such as E3 that support the statement")
    indicator_id: str | None = Field(default=None, description="Indicator id this finding supports, if any")


class SummaryDraft(BaseModel):
    """The part of the case summary written by the Case Summary agent (LLM or template)."""

    headline: str = Field(description="One line, at most 20 words")
    overview: str = Field(description="2-4 sentences: the alert, the customer and what was found")
    key_findings: list[Finding]
    mitigating_factors: list[Finding] = Field(default_factory=list)
    recommended_actions: list[Action]
    open_questions: list[str] = Field(default_factory=list)


class CaseSummary(SummaryDraft):
    case_id: str
    writer: str  # "template" or "llm:<model>"
    risk: RiskAssessment
    handbook_references: list[str]
    data_gaps: list[str]
    reviewer_comments: list[str] = Field(default_factory=list)


class ReviewIssue(BaseModel):
    check: str
    detail: str


class ReviewResult(BaseModel):
    passed: bool
    checks_run: list[str]
    issues: list[ReviewIssue]
    warnings: list[str] = Field(default_factory=list)


class HumanDecision(BaseModel):
    decision: Literal["approve", "request_changes", "reject"]
    reviewer: str = Field(min_length=1, max_length=60)
    comment: str = Field(default="", max_length=1000)
