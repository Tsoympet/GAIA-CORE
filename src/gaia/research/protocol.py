"""Reproduce every finding from the frozen baseline and included primary sources."""

import json
from hashlib import sha256

from gaia.research.models import (
    CampaignKey,
    Citation,
    Finding,
    Outcome,
    Plan,
    Record,
    Report,
    Snapshot,
    SourceText,
)


class ResearchError(ValueError):
    """A rejected operator action."""


class NotFound(ResearchError):
    """Unknown scoped resource."""


class Conflict(ResearchError):
    """An immutable input, request identity or lifecycle precondition would change."""


class IntegrityError(ResearchError):
    """The stored or exported package cannot reproduce its evidence."""


def digest(record: Record) -> str:
    encoded = json.dumps(record.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return sha256(encoded.encode("ascii")).hexdigest()


def reproduce(
    key: CampaignKey, revision: int, plan: Plan, evidence: dict[str, SourceText]
) -> Snapshot:
    specs = {s.id: s for s in plan.sources}
    for source, document in evidence.items():
        if source not in specs or document.digest() != specs[source].sha256:
            raise IntegrityError(f"unlisted source or digest mismatch: {source}")
    attached = [source for source in specs if source in evidence]
    missing = [source for source in specs if source not in evidence]
    findings = []
    for hypothesis in plan.hypotheses:
        citations = []
        missing_field = []
        for source in attached:
            found = False
            for number, line in enumerate(evidence[source].text.splitlines(), start=1):
                name, separator, raw = line.partition(":")
                value = raw.strip()
                if name == hypothesis.field and separator and value:
                    found = True
                    citations.append(Citation(source=source, line=number, quote=line, value=value))
            if not found:
                missing_field.append(source)
        values = {citation.value for citation in citations}
        outcome: Outcome
        if len(values) > 1:
            outcome = "conflicting"
        elif missing or missing_field:
            outcome = "incomplete"
        elif hypothesis.predicted in values:
            outcome = "matches_prediction"
        else:
            outcome = "differs_from_prediction"
        finding = Finding(
            field=hypothesis.field,
            predicted=hypothesis.predicted,
            result=outcome,
            citations=citations,
            missing_sources=missing,
            missing_field=missing_field,
        )
        findings.append(finding)
    return Snapshot(
        key=key,
        revision=revision,
        baseline_sha256=digest(plan),
        attached=attached,
        findings=findings,
    )


def verify(report: Report) -> None:
    """Verify bytes, coverage, line locators, findings and frozen snapshot, not authorship."""
    snapshot = report.snapshot
    expected = reproduce(snapshot.key, snapshot.revision, report.baseline, report.evidence)
    if expected != snapshot or digest(expected) != report.snapshot_sha256:
        raise IntegrityError("report does not reproduce from the frozen baseline and evidence")
    if report.review:
        if report.review.reviewer == snapshot.key.owner:
            raise IntegrityError("reviewer cannot be the campaign owner")
        if report.review.reviewed_snapshot_sha256 != report.snapshot_sha256:
            raise IntegrityError("review does not identify this snapshot")


def render(report: Report) -> str:
    """Portable human-readable report. All user/source strings are plain text, not markup."""
    verify(report)
    snap = report.snapshot
    key = snap.key
    lines = [
        f"Research report: {key.owner}/{key.project}/{key.campaign}, revision {snap.revision}",
        f"Question: {report.baseline.question}",
        f"Submitted: {report.submitted_at}",
        f"Protocol: {snap.protocol}; literal observations, not independent proof.",
        f"Baseline SHA-256: {snap.baseline_sha256}",
        f"Snapshot SHA-256: {report.snapshot_sha256}",
    ]
    review = report.review
    if review:
        lines += [
            f"Review: {review.decision} by {review.reviewer} at {review.recorded_at}",
            f"Review note: {review.note}",
        ]
    else:
        lines.append("Review: pending")
    for f in snap.findings:
        lines += ["", f"{f.field}: predicted {f.predicted!r}; result: {f.result}"]
        lines.extend(f"  [{c.source}:L{c.line}] {c.quote}" for c in f.citations)
        if f.missing_sources:
            lines.append("  Sources not provided: " + ", ".join(f.missing_sources))
        if f.missing_field:
            lines.append("  No nonempty matching field in: " + ", ".join(f.missing_field))
    lines += ["", "Frozen source manifest (origins supplied by the operator):"]
    for s in report.baseline.sources:
        status = "attached" if s.id in report.evidence else "not provided"
        lines.append(f"  [{s.id}] {s.origin} | SHA-256 {s.sha256} | {status}")
    return "\n".join(lines) + "\n"
