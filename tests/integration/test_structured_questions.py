"""Structured questions use accepted rows and stay inside the caller's tenant."""

from pathlib import Path

from app.domain.models import AttendanceRecord, RequestContext
from app.ingestion.ingest import ingest_file
from app.orchestration.query import answer_question
from app.stores.metadata.store import MetadataStore

ROOT = Path(__file__).resolve().parents[2]


def context(**overrides: str) -> RequestContext:
    values = {
        "product_id": "attendance_intelligence",
        "tenant_id": "tenant_a",
        "entity_id": "ENT-ENG",
        "module": "attendance",
        "role": "hr_admin",
        "classification": "internal",
    }
    values.update(overrides)
    return RequestContext(**values)


def load_samples(store: MetadataStore) -> None:
    files = [
        ("sample_data/csv/tenant_a_engineering_week.csv", "tenant_a", "ENT-ENG"),
        ("sample_data/xlsx/tenant_a_finance_week.xlsx", "tenant_a", "ENT-FIN"),
        ("sample_data/docx/tenant_a_people_ops_week.docx", "tenant_a", "ENT-HR"),
        ("sample_data/pdf/tenant_a_facilities_week.pdf", "tenant_a", "ENT-FAC"),
        ("sample_data/csv/tenant_b_sales_week.csv", "tenant_b", "ENT-SALES"),
    ]
    for relative, tenant_id, entity_id in files:
        ingest_file(
            store,
            ROOT / relative,
            context(tenant_id=tenant_id, entity_id=entity_id),
            root=ROOT,
        )


def test_present_average_and_highest_department_stay_inside_the_tenant() -> None:
    store = MetadataStore()
    load_samples(store)
    store.save_document(
        context(entity_id="ENT-REC"),
        source_file="sample_data/images/unconfirmed.png",
        checksum="unconfirmed-reception-row",
        records=[
            AttendanceRecord(
                attendance_date="2026-03-12",
                employee_id="E007",
                employee_name="Sana Qureshi",
                department="Reception",
                entity_id="ENT-REC",
                status="present",
                check_in="08:55",
                check_out="17:30",
                total_hours=8.58,
                source_file="sample_data/images/unconfirmed.png",
                source_page_or_row="page 1, line 1",
                extraction_confidence=0.42,
                review_status="needs_review",
                product_id="attendance_intelligence",
                tenant_id="tenant_a",
                module="attendance",
                classification="internal",
            )
        ],
    )
    tenant_a = context()
    present = answer_question(store, tenant_a, "Who was present on 12 March 2026?")
    average = answer_question(store, tenant_a, "What was the average attendance for 9-13 March 2026?")
    highest = answer_question(
        store,
        tenant_a,
        "Which department had the highest attendance for 9–13 March 2026?",
    )
    missing = answer_question(store, tenant_a, "Who was present on 1 January 2026?")

    assert present.outcome == "answered"
    assert present.present_employee_ids == ["E002", "E003", "E005", "E006"]
    assert "E007" not in present.present_employee_ids
    assert "E101" not in present.present_employee_ids
    assert present.citations
    assert {item.employee_id for item in present.citations} == {"E002", "E003", "E005", "E006"}

    assert average.outcome == "answered"
    assert average.attended == 23
    assert average.expected_days == 29
    assert "79.31%" in average.answer
    assert all(item.employee_id.startswith("E0") for item in average.citations)

    assert highest.outcome == "answered"
    assert highest.departments == ["Engineering", "Finance", "People Ops"]
    assert "Sales" not in highest.departments

    assert missing.outcome == "unavailable"
    assert missing.citations == []
    assert missing.confidence == 0.0
    assert missing.present_employee_ids == []


def test_tenant_b_answers_do_not_include_tenant_a() -> None:
    store = MetadataStore()
    load_samples(store)
    tenant_b = context(tenant_id="tenant_b", entity_id="ENT-SALES")

    present = answer_question(store, tenant_b, "Who was present on 2026-03-12?")
    average = answer_question(store, tenant_b, "What was the average attendance for 2026-03-09 to 2026-03-13?")
    highest = answer_question(
        store,
        tenant_b,
        "Which department had the highest attendance for 2026-03-09 to 2026-03-13?",
    )
    lowest = answer_question(
        store,
        tenant_b,
        "Which department had the lowest attendance for 2026-03-09 to 2026-03-13?",
    )

    assert present.present_employee_ids == ["E101"]
    assert present.tenant_id == "tenant_b"
    assert average.attended == 8
    assert average.expected_days == 10
    assert highest.departments == ["Sales"]
    assert lowest.departments == ["Sales"]
    assert (lowest.attended, lowest.expected_days) == (8, 10)
    assert len(lowest.citations) == 10
    assert all(item.employee_id.startswith("E1") for item in lowest.citations)
    assert all(not item.employee_id.startswith("E0") for item in average.citations)


def test_calculator_only_materializes_rows_inside_sql_scope(monkeypatch) -> None:
    store = MetadataStore()
    load_samples(store)
    context_a = context()
    original = store._to_record
    materialized = []

    def check_row(row):
        assert row.product_id == context_a.product_id
        assert row.tenant_id == context_a.tenant_id
        assert row.module == context_a.module
        assert row.classification == context_a.classification
        assert row.entity_id == "ENT-ENG"
        assert row.attendance_date == "2026-03-12"
        assert row.review_status == "accepted"
        materialized.append(row.id)
        return original(row)

    monkeypatch.setattr(store, "_to_record", check_row)
    result = answer_question(
        store,
        context_a,
        "Which department had the lowest attendance for 9-13 March 2026?",
        on_date="2026-03-12",
        allowed_entities={"ENT-ENG"},
    )

    assert result.departments == ["Engineering"]
    assert result.outcome == "answered"
    assert len(materialized) == 2
    assert {entry.record_id for entry in result.scoped_evidence} == set(materialized)


def test_repeated_attendance_fact_is_counted_once_with_both_sources() -> None:
    store = MetadataStore()
    load_samples(store)
    caller = context()
    original = next(
        row for row in store.list_records(caller)
        if row.employee_id == "E002" and row.attendance_date == "2026-03-12"
    )
    question = "What was the average attendance for 12-13 March 2026?"
    expected = answer_question(store, caller, question)
    store.save_document(
        caller, source_file="second-source.csv", checksum="duplicate-facts",
        records=[original.model_copy(update={"source_file": "second-source.csv"})],
    )

    result = answer_question(store, caller, question)

    assert result.outcome == "answered"
    assert (result.attended, result.expected_days) == (expected.attended, expected.expected_days)
    assert len(result.citations) == len(expected.citations) + 1
    assert any(citation.source_file == "second-source.csv" for citation in result.citations)


def test_conflicting_statuses_only_block_calculations_they_change() -> None:
    store = MetadataStore()
    load_samples(store)
    caller = context()
    original = next(
        row for row in store.list_records(caller)
        if row.employee_id == "E002" and row.attendance_date == "2026-03-12"
    )
    store.save_document(
        caller, source_file="conflict.csv", checksum="conflicting-status",
        records=[original.model_copy(update={"source_file": "conflict.csv", "status": "work_from_home"})],
    )

    present = answer_question(store, caller, "Who was present on 12 March 2026?")
    average = answer_question(store, caller, "What was the average attendance for 12-13 March 2026?")

    assert present.outcome == "unavailable"
    assert present.reason == "conflicting_evidence"
    assert present.confidence == 0
    assert not present.citations
    assert average.outcome == "answered"
