"""Exercise the Streamlit interface against the real API and a temporary database."""

import json
import secrets
from pathlib import Path

import pytest

from scripts.verify_assessment_ingestion import running_api


ROOT = Path(__file__).resolve().parents[2]


def click(ui, label):
    next(button for button in ui.button if button.label == label).click().run()


def test_streamlit_assessment_workflow(tmp_path, monkeypatch):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    keys = {tenant: secrets.token_hex(24) for tenant in ("tenant_a", "tenant_b")}
    database = f"sqlite:///{(tmp_path / 'ui.sqlite').as_posix()}"
    with running_api(tmp_path, database, keys) as (api, _):
        monkeypatch.setenv("ATTENDANCE_UI_API_URL", str(api.base_url))
        ui = AppTest.from_file(str(ROOT / "scripts/attendance_ui.py"), default_timeout=30).run()
        assert not ui.get("file_uploader") and not ui.chat_input
        ui.sidebar.selectbox[0].set_value("tenant_a").run()
        ui.sidebar.text_input[0].set_value(keys["tenant_a"]).run()
        source = ROOT / "sample_data/csv/tenant_a_engineering_week.csv"
        ui.get("file_uploader")[0].upload(source.name, source.read_bytes(), "text/csv")
        click(ui, "Upload files")
        assert not ui.exception and not ui.error
        job = ui.session_state["upload_results"][0]
        assert job["record_count"] == 10
        ui.main.text_input[0].set_value(job["job_id"])
        click(ui, "Check status")
        assert json.loads(ui.json[-1].value)["job_id"] == job["job_id"]

        ui.chat_input[0].set_value("Who was present on 12 March 2025?").run()
        assert ui.session_state["query_result"][1]["outcome"] == "unavailable"
        ui.chat_input[0].set_value("Show check-in evidence for Arun Mehta on 12 March 2026.").run()
        assert not ui.exception and not ui.error
        _, answer = ui.session_state["query_result"]
        assert answer["outcome"] == "answered"
        assert answer["citations"] and ui.chat_message[-1].dataframe
        assert len(ui.chat_message) == 4

        ui.sidebar.radio[0].set_value("Feedback").run()
        ui.text_area[0].set_value("Show the verified evidence before the narrative.")
        ideal = json.loads(ui.text_area[1].value)
        ideal["claims"][0]["check_in"] = "09:08"
        ui.text_area[1].set_value(json.dumps(ideal))
        ui.button[0].click().run()
        assert not ui.exception and not ui.error, [error.value for error in ui.error]
        activation = json.loads(ui.json[0].value)
        assert activation["status"] == "active"
        ui.main.text_input[0].set_value(activation["example_id"])
        ui.button[1].click().run()
        assert not ui.exception and not ui.error
        assert json.loads(ui.json[-1].value)["decision"] == "deactivated"
        ui.main.radio[0].set_value("Rollback").run()
        ui.main.text_input[0].set_value(activation["example_id"])
        ui.button[1].click().run()
        assert not ui.exception and not ui.error
        assert json.loads(ui.json[-1].value)["decision"] == "rolled_back"
        ui.main.radio[0].set_value("Check status").run()
        ui.main.text_input[0].set_value(activation["example_id"])
        click(ui, "Check status")
        assert f"Example ID: {activation['example_id']}" in [item.value for item in ui.text]
        assert "Version: 1" in [item.value for item in ui.text]
        assert "Status: active" in [item.value for item in ui.text]
        lookup_path = f"/feedback/{activation['example_id']}"
        assert api.get(lookup_path).status_code == 401
        headers = {**activation["scope"], "X-API-Key": keys["tenant_a"], "entity_id": "ENT-FIN"}
        assert api.get(lookup_path, headers=headers).status_code == 404

        ui.sidebar.radio[0].set_value("Attendance chat").run()
        assert len(ui.chat_message) == 4
        ui.chat_input[0].set_value("How many employees were present on 12 March 2026?").run()
        _, count = ui.session_state["query_result"]
        assert count["answer"] == "Present on 2026-03-12: 1 employee."
        assert {citation["employee_id"] for citation in count["citations"]} == {"E001", "E002"}
        ui.chat_input[0].set_value("What time did Arun Mehta check in on 12 March 2026?").run()
        _, check_in = ui.session_state["query_result"]
        assert check_in["outcome"] == "answered" and "Check-in 09:08" in check_in["answer"]
        for group in ("employee", "department"):
            ui.chat_input[0].set_value(f"Which {group} had the highest attendance?").run()
            if group == "employee":
                assert any("Which date range should I use?" in item.value for item in ui.text)
                ui.chat_input[0].set_value("9–13 March 2026").run()
            else:
                _, clarification = ui.session_state["query_result"]
                assert clarification["outcome"] == "unavailable"
                assert "Please ask again with a date range" in clarification["answer"]
                ui.chat_input[0].set_value("Which department had the highest attendance for 9–13 March 2026?").run()
            _, ranking = ui.session_state["query_result"]
            assert ranking["outcome"] == "answered"
            assert ranking["retrieval_mode"] == "structured"
            assert "80.0%" in ranking["answer"]
            assert {citation["employee_id"] for citation in ranking["citations"]} == {"E001", "E002"}
            if group == "employee":
                assert "E001" in ranking["answer"] and "E002" in ranking["answer"]
            else:
                assert ranking["departments"] == ["Engineering"]
        ui.chat_input[0].set_value("Which employee had the highest attendance for 12 March 2026?").run()
        _, daily_ranking = ui.session_state["query_result"]
        assert daily_ranking["outcome"] == "answered"
        assert "E002" in daily_ranking["answer"] and "100.0%" in daily_ranking["answer"]
        assert {citation["employee_id"] for citation in daily_ranking["citations"]} == {"E002"}
        for label, extension, signature in (("JSON", "json", b"{"), ("Excel", "xlsx", b"PK"),
                                             ("PDF", "pdf", b"%PDF")):
            ui.main.selectbox[0].set_value(label)
            click(ui, "Prepare export")
            assert not ui.exception and not ui.error
            actual_extension, _, content = ui.session_state["export_result"]
            assert actual_extension == extension and content.startswith(signature)
            assert ui.get("download_button")

        ui.chat_input[0].set_value("Who worked remotely?").run()
        _, remote = ui.session_state["query_result"]
        assert {item["attendance_date"] for item in remote["citations"]} == {"2026-03-09", "2026-03-13"}
        ui.chat_input[0].set_value("9 March 2026").run()
        resolved, remote = ui.session_state["query_result"]
        assert "worked remotely" in resolved and {item["attendance_date"] for item in remote["citations"]} == {"2026-03-09"}
        ui.chat_input[0].set_value("for Arun Mehta").run()
        _, remote = ui.session_state["query_result"]
        assert remote["retrieval_mode"] == "document" and remote["outcome"] == "answered"
        assert {(item["employee_id"], item["attendance_date"]) for item in remote["citations"]} == {("E002", "2026-03-09")}

        ui.sidebar.selectbox[1].set_value("ENT-FIN").run()
        assert not ui.get("download_button")
        assert "query_result" not in ui.session_state
        assert not ui.chat_message
        ui.main.selectbox[0].set_value("JSON")
        click(ui, "Prepare export")
        assert json.loads(ui.session_state["export_result"][2])["record_count"] == 0

        ui.sidebar.selectbox[0].set_value("tenant_b").run()
        click(ui, "Prepare export")
        assert "403" in ui.error[0].value and not ui.get("download_button")
        assert ui.sidebar.radio[0].options == ["Attendance chat", "Feedback"]
        assert api.get("/health").json()["service"] == "up"


def test_chat_clarifies_dates_subjects_and_previous_evidence(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    keys = {tenant: secrets.token_hex(24) for tenant in ("tenant_a", "tenant_b")}
    database = f"sqlite:///{(tmp_path / 'conversation.sqlite').as_posix()}"
    with running_api(tmp_path, database, keys) as (api, _):
        monkeypatch.setenv("ATTENDANCE_UI_API_URL", str(api.base_url))
        ui = AppTest.from_file(str(ROOT / "scripts/attendance_ui.py"), default_timeout=30).run()
        ui.sidebar.selectbox[0].set_value("tenant_a").run()
        ui.sidebar.text_input[0].set_value(keys["tenant_a"]).run()
        source = ROOT / "sample_data/csv/tenant_a_engineering_week.csv"
        ui.get("file_uploader")[0].upload(source.name, source.read_bytes(), "text/csv")
        click(ui, "Upload files")

        def say(question):
            ui.chat_input[0].set_value(question).run()
            assert not ui.exception and not ui.error, [error.value for error in ui.error]

        say("What was the average attendance?")
        assert "Which attendance date" in ui.session_state["chat_history"][-1][1]["answer"]
        say("9-13 March 2026")
        _, average = ui.session_state["query_result"]
        assert (average["attended"], average["expected_days"]) == (8, 10)
        assert average["outcome"] == "answered"
        say("Show source evidence supporting this answer")
        _, evidence = ui.session_state["query_result"]
        assert evidence["citations"] == average["citations"]
        assert evidence["request_id"] != average["request_id"]
        say("What about 12 March 2026?")
        _, daily = ui.session_state["query_result"]
        assert (daily["attended"], daily["expected_days"]) == (1, 2)

        say("What was the average attendance last week?")
        say("9-13 March 2026")
        _, week = ui.session_state["query_result"]
        assert (week["attended"], week["expected_days"]) == (8, 10)

        say("Who was present on 30 February 2026?")
        assert ui.session_state["query_result"][1]["outcome"] == "unavailable"
        say("12 March 2026")
        _, present = ui.session_state["query_result"]
        assert present["present_employee_ids"] == ["E002"]

        say("Show check-in evidence for Unknown Person on 12 March 2026")
        assert ui.session_state["query_result"][1]["outcome"] == "unavailable"
        say("E002")
        _, clock = ui.session_state["query_result"]
        assert clock["outcome"] == "answered" and "09:08" in clock["answer"]
        assert clock["citations"][0]["employee_id"] == "E002"

        say("When did they arrive?")
        assert "Which employee" in ui.session_state["chat_history"][-1][1]["answer"]
        say("Arun Mehta")
        assert "Which attendance date" in ui.session_state["chat_history"][-1][1]["answer"]
        say("12 March 2026")
        _, clock = ui.session_state["query_result"]
        assert clock["outcome"] == "answered" and "09:08" in clock["answer"]

        say("Show check-in evidence for Arun Mehta on 9 March 2026")
        say("What about E001?")
        _, clock = ui.session_state["query_result"]
        assert clock["outcome"] == "answered" and "09:05" in clock["answer"]
        assert {row["employee_id"] for row in clock["citations"]} == {"E001"}

        say("Show me attendance in Engineering department")
        assert ui.session_state["chat_history"][-1][1]["outcome"] == "needs_clarification"
        say("average attendance")
        say("12 March 2026")
        _, average = ui.session_state["query_result"]
        assert (average["attended"], average["expected_days"]) == (1, 2)

        say("Which employee or department had the highest attendance on 12 March 2026?")
        assert "employees or departments" in ui.session_state["chat_history"][-1][1]["answer"]
        say("department")
        _, ranking = ui.session_state["query_result"]
        assert ranking["outcome"] == "answered" and ranking["departments"] == ["Engineering"]

        say("How many employees were present?")
        say("12 March 2026 for tenant_b")
        assert ui.session_state["chat_history"][-1][1]["outcome"] == "needs_clarification"
        say("12 March 2026")
        _, count = ui.session_state["query_result"]
        assert count["present_employee_ids"] == ["E002"]
        assert count["tenant_id"] == "tenant_a"

        import httpx
        original_request = httpx.Client.request
        def hint(client, method, url, **kwargs):
            if url == "/query/intent" and kwargs.get("json", {}).get("question") == "How are we doing?":
                return httpx.Response(200, json={"operation": "average_attendance"})
            return original_request(client, method, url, **kwargs)
        monkeypatch.setattr(httpx.Client, "request", hint)
        say("How are we doing?")
        assert "Do you mean" in ui.session_state["chat_history"][-1][1]["answer"]
        say("yes")
        say("12 March 2026")
        _, average = ui.session_state["query_result"]
        assert (average["attended"], average["expected_days"]) == (1, 2)

        say("What was the average attendance?")
        ui.sidebar.selectbox[1].set_value("ENT-FIN").run()
        assert not ui.chat_message
        assert "intent_clarification" not in ui.session_state
        say("12 March 2026")
        assert ui.session_state["chat_history"][-1][1]["outcome"] == "needs_clarification"
