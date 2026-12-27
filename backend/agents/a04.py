"""Standalone A04. No persistence, human decisions or downstream calls."""
from backend.contracts.a04 import A04Result, A04Task, DocumentCoverage
from .a04_grounding import prepare_documents, verify_grounding
from .a04_model import Limits, Simulation, _observer
from .a04_openai import OpenAIPilot
from .a04_evaluation import Evaluation


def investigate_documents(task: A04Task, *, simulation: Simulation | OpenAIPilot | Evaluation | None = None) -> A04Result:
    if simulation is not None and type(simulation) not in (Simulation, OpenAIPilot, Evaluation):
        raise TypeError("Unsupported interpretation adapter")
    limits = simulation.limits if simulation else Limits()
    prepared = prepare_documents(task, max_chars=limits.context_chars)
    if observer := _observer.get():
        observer.prepared = prepared
    task = prepared.task
    coverage = tuple(DocumentCoverage(
        document_id=d.reference.source_id,
        pages=tuple(p.page_number for p in d.pages),
        page_count=d.pages[-1].page_number if d.pages else None,
    ) for d in prepared.documents)
    items = []
    gaps = [*task.gaps, *prepared.limitations]
    findings = []

    def finish(outcome, grounding="not_checked", error=None):
        conflicts = tuple(c for item in items for c in item.conflicts)
        citations = tuple(p.page for item in items for d in item.decisions for p in d.passages)
        return A04Result(
            task=task, investigation_id=task.investigation_id, task_id=task.task_id,
            invocation_id=task.invocation_id, parent_invocation_id=task.parent_invocation_id,
            status="failed" if error else "succeeded", error_code=error, outcome=outcome,
            summary="Controlled execution failure" if error else "Unverified. Original-page review required.",
            evidence_status="conflicting" if conflicts else "incomplete",
            evidence=task.documents + citations, coverage=coverage, interpretations=tuple(items),
            gaps=tuple(gaps), conflicts=conflicts, grounding=grounding,
            grounding_findings=tuple(findings),
            suggested_next_step="controlled_error" if error else "human_verification")

    def fail(code):
        return finish("technical_failure", error=code)

    if any(d.status == "technical_error" for d in prepared.documents):
        return fail("preparation_failure")
    if prepared.limitations:
        return finish("incomplete_extraction")
    if simulation is None:
        return fail("simulation_required")
    requests = [simulation.request(task.invocation_id, d) for d in prepared.context()]
    if any(len(r.payload) > limits.request_bytes for r in requests):
        return fail("request_limit")
    if len(simulation.attempts) + len(requests) > limits.calls:
        return fail("call_limit")
    for request in requests:
        item, error = simulation.dispatch(request)
        if error:
            return fail(error)
        items.append(item)
        gaps.extend(item.gaps + item.uncertainties)
        for decision in item.decisions:
            gaps.extend(decision.uncertainties)
            if decision.intent == "cancellation" and decision.effective_start_date is None:
                gaps.append(f"{item.document_id}:{decision.decision_id}:unknown_cancellation_effect")

    report = verify_grounding(prepared, tuple(items))
    unsupported = any(i.outcome == "unsupported" for i in items)
    for gap in report.gaps:
        # WP07B flags even no_findings for review. Keep that warning in findings.
        findings.append(gap)
        if gap.endswith(":unsupported_conditions") or gap.endswith(":unsupported_limitations"):
            unsupported = True
    for check in report.checks:
        page = check.passage.page
        unsupported |= bool(check.error or check.unsupported_fields)
        detail = check.error or f"literal span {check.span}"
        if check.unsupported_fields:
            detail += f" unsupported={','.join(check.unsupported_fields)}"
        findings.append(f"{page.source_id}:{page.page_number}:{check.decision_id}:{detail}")
    if unsupported:
        return finish("unsupported_interpretation", "unsupported")
    grounding = "supported" if report.checks else "not_checked"
    if gaps or any(i.conflicts or i.outcome == "uncertain" or
                   any(d.intent == "ambiguous" for d in i.decisions) for i in items):
        return finish("unresolved", grounding)
    return finish("candidate" if report.checks else "no_findings", grounding)
