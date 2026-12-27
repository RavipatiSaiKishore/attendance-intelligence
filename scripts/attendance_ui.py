"""Run against the Attendance Intelligence API with Streamlit."""

import hashlib
import json
import os
import re
from pathlib import Path
from uuid import UUID

import httpx
import streamlit as st

from app.orchestration.chat_intent import (
    INTENT_WORDING, clarification_for_reason, clarification_prompt, combine_clarification, confirm_intent, resolve_chat_question,
    resolve_clarification_reply, resolve_date_follow_up, resolve_evidence_follow_up, resolve_status_follow_up,
)
from app.orchestration.intent import classify_route

ENTITIES = {
    "tenant_a": ("ENT-ENG", "ENT-FIN", "ENT-HR", "ENT-FAC", "ENT-REC"),
    "tenant_b": ("ENT-SALES",),
}
FORMATS = {
    "JSON": ("json", "application/json"),
    "Excel": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "PDF": ("pdf", "application/pdf"),
}
UPLOAD_TYPES = ["csv", "xlsx", "docx", "pdf", "png", "jpg", "jpeg"]


class AttendanceAPI:
    def __init__(self, key, scope):
        self.key = key.strip()
        self.scope = scope

    def request(self, method, path, *, scoped_headers=False, idempotent=False, **kwargs):
        if not self.key:
            st.error("Enter your API key in the sidebar.")
            return None
        headers = {"X-API-Key": self.key}
        if scoped_headers:
            headers.update(self.scope)
        if idempotent:
            body = json.dumps(kwargs["json"], sort_keys=True, separators=(",", ":"))
            headers["Idempotency-Key"] = hashlib.sha256(f"{path}\n{body}".encode()).hexdigest()
        try:
            with httpx.Client(
                base_url=os.getenv("ATTENDANCE_UI_API_URL", "http://127.0.0.1:8000"),
                timeout=httpx.Timeout(120, connect=5),
                trust_env=False,
            ) as client:
                response = client.request(method, path, headers=headers, **kwargs)
        except httpx.TimeoutException:
            st.error("The API timed out. The operation may still have completed. Check its status before retrying.")
            return None
        except (httpx.RequestError, httpx.InvalidURL):
            st.error("Could not reach the attendance API. Check that it is running and that its URL is correct.")
            return None
        if not response.is_success:
            try:
                error = response.json()
            except ValueError:
                error = {}
            if not isinstance(error, dict):
                error = {}
            detail = error.get("detail")
            if not isinstance(detail, str):
                detail = "Check the submitted fields and your access scope."
            st.error(f"API returned HTTP {response.status_code}. {detail}")
            if request_id := error.get("request_id") or response.headers.get("x-request-id"):
                st.text(f"Request ID: {request_id}")
            if job_id := error.get("job_id"):
                st.text(f"Job ID: {job_id}")
            return None
        return response


def json_result(response):
    if response is not None:
        try:
            result = response.json()
        except ValueError:
            result = None
        if isinstance(result, dict):
            return result
        st.error("The attendance API returned an unexpected response.")
    return None


def filters(entity, date_label):
    selected = st.date_input(date_label, value=None)
    result = {"entity_id": entity}
    if selected:
        result["date"] = selected.isoformat()
    return result


def upload_documents(api, revision):
    st.subheader("Upload documents")
    st.caption("Choose files that belong to the selected entity.")
    with st.form("upload"):
        files = st.file_uploader("Attendance files", type=UPLOAD_TYPES, accept_multiple_files=True,
                                 key=f"files-{revision}")
        submitted = st.form_submit_button("Upload files", type="primary")
    if submitted:
        if not files:
            st.warning("Choose at least one file.")
        else:
            jobs = []
            with st.spinner("Processing attendance files…"):
                for file in files:
                    st.text(file.name)
                    result = json_result(api.request(
                        "POST", "/ingest", data=api.scope,
                        files={"file": (Path(file.name).name, file.getvalue(), "application/octet-stream")},
                    ))
                    if result is not None:
                        jobs.append({"file": file.name, **result})
            st.session_state["upload_results"] = jobs
    for job in st.session_state.get("upload_results", []):
        st.text(f"{job['file']} · {job.get('status', 'unknown')} · {job.get('record_count', 0)} records")
        with st.expander(f"Job {job.get('job_id', '')}"):
            st.json(job, expanded=False)
    with st.expander("Look up a previous upload"):
        check_job(api, revision)


def check_job(api, revision):
    with st.form("job"):
        job_id = st.text_input("Job ID", key=f"job-{revision}")
        lookup = st.form_submit_button("Check status")
    if lookup:
        try:
            job_id = str(UUID(job_id.strip()))
        except ValueError:
            st.warning("Enter the job ID returned after upload.")
        else:
            result = json_result(api.request("GET", f"/ingest/{job_id}", scoped_headers=True))
            if result is not None:
                st.json(result)


def attendance_chat(api, revision):
    st.subheader("Ask about attendance")
    history = st.session_state.setdefault("chat_history", [])
    for question, answer in history:
        with st.chat_message("user"):
            st.text(question)
        with st.chat_message("assistant"):
            show_answer(answer)
    with st.container():
        question = st.chat_input("Who was present on 12 March 2026?", key=f"question-{revision}")
    if question and question.strip():
        question = question.strip()
        with st.chat_message("user"):
            st.text(question)
        with st.chat_message("assistant"), st.spinner("Looking up attendance…"):
            suggested_operation = None

            def classify(text, date_follow_up):
                nonlocal suggested_operation
                result = json_result(api.request("POST", "/query/intent", json={
                    **api.scope, "question": text, "filters": {"entity_id": api.scope["entity_id"]},
                }, params={"date_follow_up": date_follow_up}))
                operation = result.get("operation", "other") if result else "other"
                if not date_follow_up and operation in INTENT_WORDING:
                    suggested_operation = operation
                return operation

            pending = st.session_state.pop("intent_clarification", None)
            if pending and len(pending) == 2:
                pending = (*pending, "intent")
            original, attempts, reason = pending or (question, 0, "intent")
            previous = st.session_state.get("query_result")
            clarification = None
            interpreted = question
            threshold_context = st.session_state.get("threshold_context")
            if question.casefold().strip(" ?.!") in {"cancel", "start over", "new question", "reset"}:
                threshold_context = None
                clarification = "What attendance result would you like to look up?"
            elif pending and reason.startswith("intent:") and question.casefold().strip(" ?.!") in {"yes", "correct", "yes please", "that one"}:
                interpreted = confirm_intent(original, reason.removeprefix("intent:"))
                reason = "intent"
            elif pending and reason.startswith("intent:") and question.casefold().strip(" ?.!") in {"no", "no thanks"}:
                interpreted = original
                reason = "intent"
                clarification = clarification_prompt(original, attempts + 1)
            elif pending and not reason.startswith("intent") and classify_route(question) == "none":
                interpreted = resolve_clarification_reply(original, question, reason)
                if interpreted is None:
                    interpreted = original
                    clarification = clarification_for_reason(reason)
            elif pending and reason.startswith("intent"):
                interpreted = combine_clarification(original, question)
                reason = "intent"
            elif not pending and (not previous or previous[1].get("outcome") != "answered") and resolve_evidence_follow_up("", question) is not None:
                clarification = "Which attendance result, employee, or date should I look up for source evidence?"
            elif not pending and previous and previous[1].get("outcome") == "answered":
                change_date = bool(re.match(r"^(?:what|how) about|^(?:change|update|set) ", question, re.I))
                interpreted = (
                    resolve_evidence_follow_up(previous[0], question)
                    or resolve_status_follow_up(previous[0], question)
                    or resolve_date_follow_up(previous[0], question, replace_existing=change_date)
                    or (resolve_clarification_reply(previous[0], question, "unresolved_employee")
                        if re.match(r"^(?:what|how) about |^for ", question, re.I) else None)
                    or question
                )

            if clarification is None:
                resolved, threshold_context, clarification = resolve_chat_question(
                    interpreted, threshold_context if not pending or reason == "intent" else None, classify,
                )
                if not clarification and classify_route(resolved) == "none":
                    clarification = clarification_prompt(interpreted, attempts + 1)
            else:
                resolved = interpreted

            if clarification:
                if attempts >= 4:
                    clarification = "Please start a fresh attendance question with the result and any date or employee you mean."
                    threshold_context = None
                elif threshold_context is None and question.casefold().strip(" ?.!") not in {"cancel", "start over", "new question", "reset"}:
                    pending_reason = f"intent:{suggested_operation}" if suggested_operation else reason if pending else "intent"
                    st.session_state["intent_clarification"] = (interpreted, attempts + 1, pending_reason)
                st.session_state["threshold_context"] = threshold_context
                answer = {"answer": clarification, "outcome": "needs_clarification"}
                st.session_state.pop("query_result", None)
            else:
                response = api.request("POST", "/query", json={
                    **api.scope, "question": resolved, "filters": {"entity_id": api.scope["entity_id"]},
                })
                answer = json_result(response)
                if answer is None:
                    st.session_state.pop("query_result", None)
                    st.session_state.pop("threshold_context", None)
                else:
                    st.session_state["threshold_context"] = threshold_context if answer.get("outcome") == "answered" else None
                    st.session_state["query_result"] = (resolved, answer)
                    if answer.get("outcome") == "unavailable":
                        reason = response.headers.get("X-Attendance-Clarification", "")
                        if prompt := clarification_for_reason(reason):
                            st.session_state["intent_clarification"] = (resolved, attempts + 1, reason)
                            answer = {**answer, "answer": f"{answer['answer']}\n{prompt}"}
            if answer is not None:
                history.append((question, answer))
                show_answer(answer)


def show_answer(answer):
    st.text(answer.get("answer", ""))
    if answer.get("outcome") == "needs_clarification":
        return
    if citations := answer.get("citations"):
        st.markdown("**Source evidence**")
        st.dataframe(citations, hide_index=True)
    else:
        st.caption("No source evidence was returned for this answer.")
    confidence = answer.get("confidence")
    confidence_label = f"{confidence:.0%}" if isinstance(confidence, (float, int)) else "Unavailable"
    with st.expander("Answer details"):
        st.text(f"Confidence: {confidence_label}")
        st.text(f"Outcome: {answer.get('outcome', '')}")
        st.text(f"Retrieval mode: {answer.get('retrieval_mode', '')}")
        st.text(f"Request ID: {answer.get('request_id', '')}")


def export_records(api):
    st.subheader("Export attendance")
    with st.form("export"):
        format_label = st.selectbox("File format", list(FORMATS))
        export_filters = filters(api.scope["entity_id"], "Limit to an attendance date (optional)")
        submitted = st.form_submit_button("Prepare export", type="primary")
    if submitted:
        st.session_state.pop("export_result", None)
        extension, mime = FORMATS[format_label]
        with st.spinner("Preparing export…"):
            response = api.request("POST", "/export", json={
                **api.scope, "format": extension, "filters": export_filters,
            })
        if response is not None:
            if mime in response.headers.get("content-type", "").lower():
                st.session_state["export_result"] = (extension, mime, response.content)
            else:
                st.error("The API returned an unexpected file format.")
    if saved := st.session_state.get("export_result"):
        extension, mime, data = saved
        st.download_button(f"Download {extension.upper()}", data, f"attendance.{extension}", mime)


def feedback_page(api, revision):
    st.header("Review feedback")
    st.caption("Requires an API key configured for a feedback reviewer.")
    submission, lifecycle = st.tabs(["Submit correction", "Manage an example"])
    with submission:
        saved = st.session_state.get("query_result")
        if not saved or not saved[1].get("citations") or saved[1].get("outcome") != "answered":
            st.info("Ask a question with a cited answer in this scope first.")
        else:
            question, answer = saved
            initial = {
                "layout": "evidence_first",
                "claims": [
                    {"citation_indexes": [index], "employee_id": citation["employee_id"],
                     "attendance_date": citation["attendance_date"]}
                    for index, citation in enumerate(answer["citations"])
                ],
                "attended": answer.get("attended"),
                "expected_days": answer.get("expected_days"),
            }
            st.text(f"Query: {question}")
            st.text(f"Request ID: {answer['request_id']}")
            st.dataframe(answer["citations"], hide_index=False)
            with st.form(f"feedback-{answer['request_id']}"):
                feedback = st.text_area("What should improve?", max_chars=4096)
                ideal = st.text_area(
                    "Ideal output (JSON)", json.dumps(initial, indent=2), height=230,
                    help="Add the facts shown in the original answer to each matching citation. "
                    "For example, include check_in for an arrival-time answer.",
                )
                version = st.number_input("Expected active version", 0, 2147483646, 0)
                submitted = st.form_submit_button("Submit approved correction", type="primary")
            if submitted:
                try:
                    ideal_output = json.loads(ideal)
                    json.dumps(ideal_output, allow_nan=False)
                except ValueError:
                    ideal_output = None
                if not feedback.strip() or not isinstance(ideal_output, dict):
                    st.warning("Enter feedback and a valid ideal-output JSON object.")
                else:
                    result = json_result(api.request("POST", "/feedback", idempotent=True, json={
                        **api.scope, "query_request_id": answer["request_id"], "original_question": question,
                        "original_response": answer, "feedback": feedback.strip(),
                        "ideal_final_output": ideal_output, "expected_version": version,
                    }))
                    if result is not None:
                        st.json(result)
    with lifecycle:
        action = st.radio("Action", ["Deactivate", "Rollback", "Check status"], horizontal=True)
        with st.form(f"lifecycle-{action}-{revision}"):
            example = st.text_input("Example ID", max_chars=64)
            minimum = 1 if action == "Deactivate" else 0
            body = dict(api.scope)
            if action != "Check status":
                body["expected_version"] = st.number_input("Expected active version", minimum, 2147483647, minimum)
            if action == "Rollback":
                body["target_version"] = st.number_input("Version to restore", 1, 2147483647, 1)
            submitted = st.form_submit_button(action)
        if submitted:
            example = example.strip()
            if len(example) != 64 or any(char not in "0123456789abcdef" for char in example):
                st.warning("Enter the example ID from a feedback response.")
            elif action == "Check status":
                result = json_result(api.request("GET", f"/feedback/{example}", scoped_headers=True))
                if result is not None:
                    st.text(f"Example ID: {result['example_id']}")
                    st.text(f"Version: {result['version']}")
                    st.text(f"Status: {result['status']}")
            else:
                result = json_result(api.request(
                    "POST", f"/feedback/{example}/{action.lower()}", idempotent=True, json=body,
                ))
                if result is not None:
                    st.json(result)


def main():
    st.set_page_config(page_title="Attendance Intelligence")
    st.title("Attendance Intelligence")
    with st.sidebar:
        tenant = st.selectbox("Choose your tenant", list(ENTITIES), index=None,
                              format_func={"tenant_a": "Tenant A", "tenant_b": "Tenant B"}.get)
        if tenant is None:
            st.session_state.pop("identity", None)
            st.info("Select Tenant A or Tenant B to continue.")
            return
        entity = st.selectbox("Entity", ENTITIES[tenant], key=f"entity-{tenant}")
        key = st.text_input("API key", type="password")
        page = st.radio("Workspace", ["Attendance chat", "Feedback"])
    scope = {
        "product_id": "attendance_intelligence", "tenant_id": tenant, "entity_id": entity,
        "module": "attendance", "role": "hr_admin", "classification": "internal",
    }
    identity = (tenant, entity, hashlib.sha256(key.strip().encode()).digest())
    if st.session_state.get("identity") != identity:
        st.session_state["identity"] = identity
        st.session_state["revision"] = st.session_state.get("revision", 0) + 1
        for field in ("upload_results", "chat_history", "query_result", "export_result", "threshold_context",
                      "intent_clarification"):
            st.session_state.pop(field, None)
    revision = st.session_state["revision"]
    api = AttendanceAPI(key, scope)
    if page == "Attendance chat":
        upload_documents(api, revision)
        st.divider()
        attendance_chat(api, revision)
        st.divider()
        export_records(api)
    else:
        feedback_page(api, revision)


if __name__ == "__main__":
    main()
