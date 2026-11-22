"""Focused regressions for deterministic claim rules and local voice intake."""

import asyncio
import base64
import io
import json
import os
import sys
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["FNOL_DISABLE_DATABASE"] = "true"

import policies as p
import agent
import groq_client
from agent import blank_claim, build_initial_workflow_state
from database import Base
from live_demo import server as s
from policy_directory import lookup_policy
from schemas import ClaimNarrative


def claim(**updates):
    result = blank_claim()
    result.update(
        policyholder_name="Maya Singh",
        policy_number="H0-44721",
        contact_method="maya@example.com",
        date_of_loss="2026-09-17",
        reported_date="2026-09-18",
        loss_location="Test room",
        loss_description="A pipe burst and damaged the floor.",
        raw_narrative_summary="Pipe burst.",
        estimated_loss_usd=2000,
    )
    result.update(updates)
    return result


def workflow(claim_data, kind="home_water_damage"):
    classification = {
        "claim_type": kind,
        "severity": "medium",
        "severity_rationale": "Test fixture",
        "likely_policy_line": "Test",
        "loss_drivers": [],
        "claimant_needs": [],
    }
    validation = p.validate_required_claim_fields(claim_data)
    coverage = p.apply_coverage_and_evidence_rules(claim_data, validation, classification)
    checklist = p.generate_document_checklist(claim_data, classification, coverage)
    fraud_gate = p.fraud_signal_and_safety_gate(claim_data, validation, classification, coverage)
    packet = p.build_claim_intake_packet(claim_data, validation, classification, coverage, checklist, fraud_gate)
    return {
        "normalized_claim": claim_data,
        "claim_classification": classification,
        "field_validation": validation,
        "coverage_evidence_decision": coverage,
        "document_checklist": checklist,
        "fraud_safety_gate": fraud_gate,
        "claim_intake_packet": packet,
        "final_markdown": packet["markdown"],
    }


def route(result):
    return result["fraud_safety_gate"]["final_routing_decision"]


class DatabaseSchemaTests(unittest.TestCase):
    def test_every_pydantic_schema_has_a_relational_table(self):
        expected = {
            "claim_narratives",
            "evidence_records",
            "safety_facts",
            "fact_sources",
            "field_validations",
            "claim_classifications",
            "evidence_rule_findings",
            "coverage_evidence_decisions",
            "document_checklists",
            "document_checklist_items",
            "fraud_safety_signals",
            "fraud_safety_gates",
            "claim_intake_packets",
        }
        self.assertTrue(expected.issubset(Base.metadata.tables))
        self.assertNotIn("workflow", Base.metadata.tables["claim_narratives"].columns)


class DomainTests(unittest.TestCase):
    def test_negated_documents_never_count_as_received(self):
        data = claim(
            loss_description="I have no photos, no receipts, and no repair estimate.",
            documents_mentioned=["no photos", "no receipts"],
        )
        result = workflow(data)
        self.assertEqual(route(result), "needs_docs")
        self.assertFalse(any(item["already_provided"] for item in result["document_checklist"]["items"]))

    def test_future_and_available_documents_stay_outstanding(self):
        for status in ["missing", "planned", "available", "unknown"]:
            with self.subTest(status=status):
                result = workflow(claim(evidence_records=[{"document_type": "damage_photo", "status": status}]))
                photo = result["document_checklist"]["items"][0]
                self.assertFalse(photo["already_provided"])
                self.assertEqual(photo["status"], status)

    def test_model_cannot_mint_received_evidence(self):
        data = p.prepare_claim(
            claim(evidence_records=[{
                "document_type": "damage_photo",
                "status": "received",
                "evidence_ids": ["invented"],
            }])
        )
        self.assertEqual(data["evidence_records"][0]["status"], "available")
        self.assertEqual(data["evidence_records"][0]["evidence_ids"], [])

    def test_manual_capture_satisfies_only_exact_document_type(self):
        data = p.prepare_claim(claim(), [{"id": "real1", "document_types": ["damage_photo"]}])
        items = workflow(data)["document_checklist"]["items"]
        self.assertEqual(
            [item["item"] for item in items if item["already_provided"]],
            ["Photos or video of damaged areas before cleanup"],
        )
        self.assertEqual(items[0]["evidence_ids"], ["real1"])

    def test_all_actual_documents_can_complete_packet(self):
        received = [
            {"id": f"capture-{kind}", "document_types": [kind]}
            for kind in ["damage_photo", "drying_invoice", "repair_estimate", "ownership_receipt"]
        ]
        self.assertEqual(route(workflow(p.prepare_claim(claim(), received))), "ready_for_adjuster")

    def test_safety_negations_do_not_escalate(self):
        for text in [
            "No one is hurt.",
            "There is no mold and no electrical hazard.",
            "No one was injured.",
            "No injuries or safety concerns.",
            "I am not in pain.",
        ]:
            with self.subTest(text=text):
                result = workflow(claim(loss_description=text, raw_narrative_summary=""))
                self.assertNotEqual(route(result), "emergency_escalation")

    def test_safety_escalates_across_claim_categories(self):
        for kind in ["home_water_damage", "auto_collision", "other", "travel_delay_cancellation"]:
            with self.subTest(kind=kind):
                result = workflow(
                    claim(safety_facts=[{"category": "injury", "status": "present", "description": "Claimant injured"}]),
                    kind,
                )
                self.assertEqual(route(result), "emergency_escalation")

    def test_safety_negation_does_not_hide_another_hazard(self):
        for text in [
            "No injuries, but there is exposed electrical wiring in water.",
            "We have no place to live.",
            "The house is not safe.",
        ]:
            with self.subTest(text=text):
                result = workflow(claim(loss_description=text, raw_narrative_summary=""))
                self.assertEqual(route(result), "emergency_escalation")

    def test_latest_safety_correction_overrides_legacy_text(self):
        data = claim(
            loss_description="Earlier an injury was reported.",
            safety_facts=[{
                "category": "injury",
                "status": "absent",
                "description": "Correction: nobody is injured",
            }],
        )
        self.assertNotEqual(route(workflow(data)), "emergency_escalation")

    def test_high_loss_negative_evidence_does_not_bypass_gate(self):
        result = workflow(claim(
            estimated_loss_usd=20000,
            documents_mentioned=["no receipts"],
            evidence_records=[{"document_type": "ownership_receipt", "status": "missing"}],
        ))
        self.assertIn("EVID-001", [item["signal_id"] for item in result["fraud_safety_gate"]["signals"]])

    def test_invalid_dates_block(self):
        for value in ["banana", "2026-02-30", "2099-01-01", "2026-09-17 until later"]:
            with self.subTest(value=value):
                result = p.validate_required_claim_fields(claim(date_of_loss=value))
                self.assertEqual(result["intake_status"], "missing_info")

    def test_invalid_loss_amounts_are_rejected(self):
        for value in [-5, float("nan"), float("inf")]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                ClaimNarrative.model_validate(claim(estimated_loss_usd=value))

    def test_policy_corrections_update_or_clear_record(self):
        session = s.IntakeSession("test", policy_record=lookup_policy("H0-44721"))
        for number in ["AUTO-11111", "NOT-FOUND", "not specified"]:
            s._state_from_workflow(session, workflow(claim(policy_number=number)))
            if number == "not specified":
                self.assertIsNone(session.policy_record)
            else:
                self.assertEqual(session.policy_record["policy_number"], number)

    def test_policy_review_routes(self):
        cases = [
            {"policy_number": "NOT-FOUND"},
            {"policy_number": "AUTO-11111", "policyholder_name": "Chris Park"},
            {"policy_number": "AUTO-90210", "policyholder_name": "Jordan Lee"},
            {"policyholder_name": "Someone Else"},
        ]
        for updates in cases:
            with self.subTest(updates=updates):
                self.assertEqual(route(workflow(claim(**updates))), "policy_review")

    def test_policy_period_uses_loss_not_current_date(self):
        data = claim(policy_number="AUTO-90210", policyholder_name="Jordan Lee", date_of_loss="2026-09-14")
        self.assertEqual(route(workflow(data)), "needs_docs")

    def test_turn_ids_preserve_dialogue_and_deduplicate_retries(self):
        session = s.IntakeSession("test")
        s.append_turn(session, "Agent", "Are you injured?", "q1")
        s.append_turn(session, "Claimant", "No.", "a1")
        s.append_turn(session, "Agent", "Do you have photos?", "q2")
        s.append_turn(session, "Claimant", "Yes.", "a2")
        self.assertIn("[q1] Agent: Are you injured?", s._claimant_text(session))
        self.assertIn("[a2] Claimant: Yes.", s._claimant_text(session))
        s.append_turn(session, "Claimant", "No.", "a1")
        self.assertEqual(len(session.transcript), 4)

    def test_empty_progress_and_missing_photos(self):
        state = s._state_from_workflow(s.IntakeSession("test"), build_initial_workflow_state())
        self.assertEqual(state["progress"], 0)
        self.assertEqual(state["fields"]["photos"]["status"], "missing")

    def test_progress_only_counts_applicable_fields_and_received_documents(self):
        state = s._state_from_workflow(s.IntakeSession("test"), workflow(claim()))
        self.assertEqual(state["progress"], 60)


class GroqErrorTests(unittest.TestCase):
    def test_client_uses_groq_api_key_and_endpoint(self):
        with patch.object(groq_client, "_client", None), patch.dict(
            os.environ, {"GROQ_API_KEY": "test-key"}, clear=True
        ), patch.object(groq_client, "AsyncOpenAI") as constructor:
            client = groq_client._get_client()
        constructor.assert_called_once_with(
            api_key="test-key",
            base_url="https://api.groq.com/openai/v1",
            timeout=90.0,
        )
        self.assertIs(client, constructor.return_value)

    def test_strict_schema_requires_nested_properties_and_disallows_extras(self):
        response_schema = groq_client._strict_schema(ClaimNarrative.model_json_schema())

        def verify(node):
            if isinstance(node, dict):
                self.assertNotIn("default", node)
                if node.get("type") == "object":
                    properties = node.get("properties", {})
                    self.assertEqual(node["required"], list(properties))
                    self.assertFalse(node["additionalProperties"])
                for child in node.values():
                    verify(child)
            elif isinstance(node, list):
                for child in node:
                    verify(child)

        verify(response_schema)

    def test_error_includes_provider_detail_without_exposing_api_key(self):
        error = SimpleNamespace(
            status_code=400,
            body={"error": {"message": "Invalid request using secret-key"}},
        )
        with patch.dict(os.environ, {"GROQ_API_KEY": "secret-key"}):
            message = groq_client._status_error_message(error)
        self.assertEqual(message, "Groq request failed with HTTP 400: Invalid request using [redacted]")

    def test_error_uses_fallback_when_provider_detail_is_missing(self):
        error = SimpleNamespace(
            status_code=400,
            body={"error": {}},
            response=SimpleNamespace(text='{"message":"Unsupported model"}'),
        )
        message = groq_client._status_error_message(error)
        self.assertIn('{"message":"Unsupported model"}', message)


class AsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_groq_conversation_uses_stateless_chat_completions(self):
        create = AsyncMock(
            return_value=SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="Thanks."))]
            )
        )
        fake = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )
        with patch.object(groq_client, "_get_client", return_value=fake):
            reply = await groq_client.conversation_response([{"role": "user", "content": "Hello"}])
        self.assertEqual(reply, "Thanks.")
        self.assertEqual(create.await_args.kwargs["messages"], [{"role": "user", "content": "Hello"}])

    async def test_groq_structured_output_uses_strict_schema_and_validates_result(self):
        parsed = agent.ClaimClassification(
            claim_type="other",
            severity="medium",
            severity_rationale="Test",
            likely_policy_line="unknown",
        )
        create = AsyncMock(
            return_value=SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=parsed.model_dump_json())
                    )
                ]
            )
        )
        client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )
        with patch.object(groq_client, "_get_client", return_value=client):
            result = await groq_client.structured_completion(
                agent.ClaimClassification,
                system_prompt="Classify.",
                user_prompt="Claim.",
            )
        self.assertEqual(result, parsed)
        response_format = create.await_args.kwargs["response_format"]
        self.assertEqual(response_format["type"], "json_schema")
        self.assertTrue(response_format["json_schema"]["strict"])
        self.assertEqual(
            response_format["json_schema"]["schema"]["required"],
            list(response_format["json_schema"]["schema"]["properties"]),
        )
        self.assertFalse(response_format["json_schema"]["schema"]["additionalProperties"])

    async def test_groq_workflow_uses_structured_schemas_then_deterministic_rules(self):
        narrative = ClaimNarrative.model_validate(claim())
        classification = agent.ClaimClassification(
            claim_type="home_water_damage",
            severity="medium",
            severity_rationale="Test",
            likely_policy_line="homeowners",
        )
        with patch.object(agent, "structured_completion", new_callable=AsyncMock) as call:
            call.side_effect = [narrative, classification]
            result = await agent.run_claim_workflow("Claimant: My pipe burst.")
        self.assertEqual(call.await_count, 2)
        self.assertEqual(result["normalized_claim"]["policyholder_name"], "Maya Singh")
        self.assertEqual(result["claim_intake_packet"]["claim_type"], "home_water_damage")

    async def test_workflow_reruns_if_claim_facts_change_during_request(self):
        session = s.IntakeSession("race")
        s.append_turn(session, "Claimant", "Original", "one")
        calls = []

        async def run(text, **kwargs):
            calls.append(text)
            if len(calls) == 1:
                s.append_turn(session, "Claimant", "Correction", "two")
            return workflow(claim(loss_description="Correction" if len(calls) == 2 else "Original"))

        with patch.object(s, "run_claim_workflow", side_effect=run):
            result = await s._run_workflow_cached(session)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["normalized_claim"]["loss_description"], "Correction")

    async def test_groq_failure_returns_current_state_and_keeps_user_turn(self):
        session = s.IntakeSession("failed")
        result = workflow(claim())
        with patch.object(s, "_run_workflow_cached", new=AsyncMock(return_value=result)), patch.object(
            s, "conversation_response", new=AsyncMock(side_effect=s.GroqAPIError("Groq unavailable"))
        ):
            response = await s._process_claimant_turn(session, "My name is Maya.")
        self.assertIsInstance(response, JSONResponse)
        payload = json.loads(response.body)
        self.assertIn("Maya", payload["state"]["transcript"][-1]["text"])
        self.assertEqual(response.status_code, 502)

    async def test_audio_endpoint_uses_local_transcription_before_groq(self):
        s.sessions.clear()
        client = TestClient(s.app, base_url="http://127.0.0.1:4188")
        headers = {"Origin": "http://127.0.0.1:4188", "Content-Type": "audio/webm"}
        try:
            created = client.post("/api/sessions", headers={"Origin": headers["Origin"]})
            session_id = created.json()["session_id"]
            with patch.object(s, "_transcribe_audio", return_value="My name is Maya."), patch.object(
                s, "run_claim_workflow", new=AsyncMock(return_value=workflow(claim()))
            ), patch.object(s, "conversation_response", new=AsyncMock(return_value="Thanks, Maya.")):
                response = client.post(
                    f"/api/sessions/{session_id}/voice",
                    headers=headers,
                    content=b"test audio",
                )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["transcription"], "My name is Maya.")
            self.assertEqual(response.json()["reply"], "Thanks, Maya.")
        finally:
            client.close()
            s.sessions.clear()


class AccessTests(unittest.TestCase):
    def setUp(self):
        s.sessions.clear()
        self.client = TestClient(s.app, base_url="http://127.0.0.1:4188")
        self.headers = {"Origin": "http://127.0.0.1:4188"}

    def tearDown(self):
        self.client.close()
        s.sessions.clear()

    def create(self):
        response = self.client.post("/api/sessions", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        return response.json()["session_id"]

    def test_create_persists_initial_claim_and_greeting(self):
        with patch.object(s, "save_claim", new_callable=AsyncMock) as persist:
            response = self.client.post("/api/sessions", headers=self.headers)
        session_id = response.json()["session_id"]
        persist.assert_awaited_once()
        self.assertEqual(persist.await_args.kwargs["session_id"], session_id)
        self.assertEqual(persist.await_args.kwargs["turns"][0]["speaker"], "Agent")
        self.assertIn("claim_intake_packet", persist.await_args.kwargs["workflow"])

    def test_session_requires_owner_cookie(self):
        session_id = self.create()
        self.assertEqual(self.client.get(f"/api/sessions/{session_id}").status_code, 200)
        with TestClient(s.app, base_url="http://127.0.0.1:4188") as other:
            self.assertEqual(other.get(f"/api/sessions/{session_id}").status_code, 404)

    def test_origin_host_and_missing_origin_are_rejected(self):
        for headers in [{}, {"Origin": "https://evil.example"}, {"Origin": "http://evil.example", "Host": "evil.example"}]:
            self.assertEqual(self.client.post("/api/sessions", headers=headers).status_code, 403)

    def test_reset_deletes_persisted_claim(self):
        old = self.create()
        with patch.object(s, "delete_claim", new_callable=AsyncMock) as remove:
            response = self.client.delete(f"/api/sessions/{old}", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        remove.assert_awaited_once_with(old)
        new = self.create()
        self.assertNotEqual(old, new)
        self.assertEqual(self.client.get(f"/api/sessions/{old}").status_code, 404)

    def test_packet_download_contains_manifest_and_photo(self):
        session_id = self.create()
        session = s.sessions[session_id]
        data_url = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xfffixture").decode()
        session.evidence_photos.append({
            "id": "photo1",
            "data_url": data_url,
            "caption": "Fixture",
            "confirmed": False,
            "evidence_type": "claimant camera capture",
            "captured_at": "2026-09-18",
            "document_types": [],
        })
        response = self.client.get(f"/api/sessions/{session_id}/packet")
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            self.assertEqual(archive.read("evidence/photo1.jpg"), b"\xff\xd8\xfffixture")
            manifest = json.loads(archive.read("evidence.json"))
            self.assertNotIn("data_url", manifest[0])

    def test_capture_is_manual_and_not_ai_verified(self):
        session_id = self.create()
        image_data_url = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xfffixture").decode()
        with patch.object(s, "run_claim_workflow", new=AsyncMock(return_value=workflow(claim()))):
            response = self.client.post(
                f"/api/sessions/{session_id}/evidence",
                headers=self.headers,
                json={
                    "image_data_url": image_data_url,
                    "caption": "Kitchen floor",
                    "document_types": ["damage_photo"],
                },
            )
        self.assertEqual(response.status_code, 200)
        photo = s.sessions[session_id].evidence_photos[0]
        self.assertEqual(photo["caption"], "Kitchen floor")
        self.assertFalse(photo["confirmed"])
        self.assertEqual(photo["document_types"], ["damage_photo"])
        self.assertIn("not analyzed", response.json()["state"]["packet_markdown"])

    def test_session_limit_and_private_source_file(self):
        for _ in range(4):
            self.create()
        self.assertEqual(self.client.post("/api/sessions", headers=self.headers).status_code, 429)
        self.assertEqual(self.client.get("/server.py").status_code, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
