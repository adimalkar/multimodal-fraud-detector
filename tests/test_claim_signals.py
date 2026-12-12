import pytest
from starlette.testclient import TestClient

from backend import app as app_module
from backend.app import app


@pytest.fixture
def client():
    return TestClient(app)


BASE_TS = 1_790_000_000.0


def test_every_engine_runs_on_a_single_request(client):
    response = client.post("/api/claims/signals", json={
        "events": [
            {"claimant_id": "c-1", "timestamp": BASE_TS, "lat": 53.35, "lon": -6.26,
             "device_fingerprint": "dev-a"},
            {"claimant_id": "c-1", "timestamp": BASE_TS + 60, "lat": 1.35, "lon": 103.82,
             "device_fingerprint": "dev-b"},
            {"claimant_id": "c-1", "timestamp": BASE_TS + 120, "lat": 1.35, "lon": 103.82},
        ],
        "entities": [
            {"entity_id": "c-1", "base_risk": 0.8, "attributes": {"bank": "IE-1"}},
            {"entity_id": "c-2", "base_risk": 0.1, "attributes": {"bank": "IE-1"}},
        ],
        "modality_scores": {"visual": 0.95, "text": 0.05, "metadata": 0.1},
        "prior_findings": [{"entity_id": "c-1", "risk_score": 0.9, "timestamp": BASE_TS - 14 * 86400}],
        "as_of": BASE_TS,
    })
    assert response.status_code == 200
    data = response.json()

    assert data["persisted"] is False
    assert "not a fraud decision" in data["notice"]
    claimant = data["velocity"][0]
    assert claimant["claimant_id"] == "c-1"
    assert claimant["peak_window_count"] == 3
    assert claimant["burst_flagged"] is True
    travel = data["travel"][0]
    assert travel["impossible_travel_detected"] is True
    assert any("IMPOSSIBLE" in flag for flag in travel["anomaly_flags"])
    assert data["network"]["rings"], "shared bank account should form a ring"
    linked = next(e for e in data["network"]["entities"] if e["entity_id"] == "c-2")
    assert linked["propagated_risk"] > linked["base_risk"]
    assert data["conflict"]["conflict_tier"] == "CRITICAL_MODAL_MASKING"
    assert data["history"][0]["decayed_risk_score"] < 0.9


def test_sections_without_input_are_null_rather_than_clean(client):
    """A skipped check must not look like a passed check."""
    response = client.post("/api/claims/signals", json={
        "modality_scores": {"visual": 0.2, "text": 0.25},
    })
    assert response.status_code == 200
    data = response.json()
    assert data["velocity"] is None
    assert data["travel"] is None
    assert data["network"] is None
    assert data["history"] is None
    assert data["identities"] is None
    assert data["timeline"] is None
    assert data["hashes"] is None
    assert data["decision"] is None
    assert data["drift"] is None
    assert data["conflict"]["conflict_tier"] == "CONGRUENT"


def test_empty_request_is_rejected(client):
    response = client.post("/api/claims/signals", json={})
    assert response.status_code == 400


def test_events_are_evaluated_in_time_order(client):
    """Out-of-order input must not hide a travel anomaly."""
    response = client.post("/api/claims/signals", json={"events": [
        {"claimant_id": "c-1", "timestamp": BASE_TS + 60, "lat": 1.35, "lon": 103.82},
        {"claimant_id": "c-1", "timestamp": BASE_TS, "lat": 53.35, "lon": -6.26},
    ]})
    assert response.status_code == 200
    assert response.json()["travel"][0]["impossible_travel_detected"] is True


def test_claimants_do_not_share_velocity_or_travel_state(client):
    response = client.post("/api/claims/signals", json={"events": [
        {"claimant_id": "c-1", "timestamp": BASE_TS, "lat": 53.35, "lon": -6.26},
        {"claimant_id": "c-2", "timestamp": BASE_TS + 1, "lat": 1.35, "lon": 103.82},
    ]})
    data = response.json()
    assert all(item["peak_window_count"] == 1 for item in data["velocity"])
    assert all(not item["impossible_travel_detected"] for item in data["travel"])


def test_requests_do_not_leak_state_between_calls(client):
    payload = {"events": [{"claimant_id": "c-1", "timestamp": BASE_TS, "lat": 53.35, "lon": -6.26}]}
    client.post("/api/claims/signals", json=payload)
    second = client.post("/api/claims/signals", json=payload).json()
    assert second["velocity"][0]["peak_window_count"] == 1


@pytest.mark.parametrize("payload", [
    {"events": [{"claimant_id": "c", "timestamp": BASE_TS, "lat": 91, "lon": 0}]},
    {"events": [{"claimant_id": "c", "timestamp": BASE_TS, "lat": 0, "lon": 181}]},
    {"entities": [{"entity_id": "c", "base_risk": 1.5}]},
    {"modality_scores": {"visual": 2}},
    {"events": [{"claimant_id": "c", "timestamp": BASE_TS, "lat": 0, "lon": 0}] * 501},
    {"entities": [{"entity_id": f"c{i}"} for i in range(501)]},
])
def test_out_of_range_input_is_rejected(client, payload):
    assert client.post("/api/claims/signals", json=payload).status_code == 422


def test_durable_mode_requires_a_tenant(client, monkeypatch):
    monkeypatch.setattr(app_module, "DURABLE_JOBS_ENABLED", True)
    monkeypatch.setenv("ANALYSIS_TOKENS_JSON", '{"tenant-a": "' + "t" * 32 + '"}')
    payload = {"modality_scores": {"visual": 0.2, "text": 0.25}}
    assert client.post("/api/claims/signals", json=payload).status_code == 401
    authorized = client.post("/api/claims/signals", json=payload,
                             headers={"Authorization": "Bearer " + "t" * 32})
    assert authorized.status_code == 200


def test_identity_timeline_and_hash_signals_run_statelessly(client):
    response = client.post("/api/claims/signals", json={
        "identities": [
            {"entity_id": "c-clean", "name": "Alice Walker", "email": "alice.walker@gmail.com",
             "phone_carrier": "MOBILE", "account_age_days": 365},
            {"entity_id": "c-synth", "name": "Alice Walker", "email": "z9q7k4x2@mailinator.com",
             "phone_carrier": "VOIP", "account_age_days": 0},
        ],
        "timeline": {
            "incident_time": BASE_TS,
            "filing_time": BASE_TS + 3600,
            "evidence_events": [
                {"event_id": "img-old", "event_type": "PHOTO", "timestamp": BASE_TS - 72 * 3600,
                 "lat": 40.7128, "lon": -74.0060},
                {"event_id": "img-far", "event_type": "PHOTO", "timestamp": BASE_TS + 600,
                 "lat": 25.7617, "lon": -80.1918},
                {"event_id": "inv-early", "event_type": "INVOICE", "timestamp": BASE_TS - 12 * 3600},
            ],
        },
        "hashes": [
            {"entity_id": "c-2", "image_id": "doc-b", "phash": "0x0f0f0f0f0f0f0f0e", "timestamp": BASE_TS + 120},
            {"entity_id": "c-1", "image_id": "doc-a", "phash": "0f0f0f0f0f0f0f0f", "timestamp": BASE_TS},
        ],
    })
    assert response.status_code == 200
    data = response.json()

    assert data["velocity"] is None
    assert len(data["identities"]) == 2
    assert data["identities"][0]["entity_id"] == "c-synth"
    assert data["identities"][0]["risk_tier"] == "CRITICAL_SYNTHETIC_FRAUD"
    assert data["identities"][1]["entity_id"] == "c-clean"
    assert data["identities"][1]["risk_tier"] == "LOW_RISK"

    assert data["timeline"]["severity_tier"] == "CRITICAL_FRAUD"
    assert any("CAUSALITY_INVERSION" in f for f in data["timeline"]["flags"])
    assert any("PRE_EXISTING_DAMAGE_PHOTO_RECYCLING" in f for f in data["timeline"]["flags"])

    # Evaluated chronologically: doc-a baseline (unique), doc-b collides cross-entity (highest risk first)
    assert data["hashes"][0]["image_id"] == "doc-b"
    assert data["hashes"][0]["duplicate_detected"] is True
    assert data["hashes"][0]["nearest_collision_distance"] == 1
    assert data["hashes"][1]["image_id"] == "doc-a"
    assert data["hashes"][1]["duplicate_detected"] is False


@pytest.mark.parametrize("payload", [
    {"identities": [{"name": "Test User", "email": "not-an-email"}]},
    {"timeline": {"incident_time": BASE_TS, "evidence_events": [
        {"event_id": "ev-1", "event_type": "PHOTO", "timestamp": BASE_TS, "lat": 40.7}
    ]}},
    {"hashes": [{"entity_id": "e-1", "image_id": "img-1", "phash": "not-hex-zzzz"}]},
    {"hashes": [{"entity_id": "e-1", "image_id": "img-1", "phash": "0" * 19}]},
    {"decision": {"fraud_probability": 0.4, "transaction_amount": -10}},
    {"decision": {"fraud_probability": 0.4, "transaction_amount": 100, "policy_mode": "INVALID_MODE"}},
    {"drift": {"reference_scores": [0.1], "current_scores": [0.2, 0.3]}},
    {"drift": {"reference_scores": [0.1, 0.2], "current_scores": [0.2, 0.3], "num_bins": 1}},
])
def test_invalid_forensic_signal_inputs_return_422(client, payload):
    assert client.post("/api/claims/signals", json=payload).status_code == 422


def test_decision_and_population_drift_signals(client):
    response = client.post("/api/claims/signals", json={
        "decision": {
            "fraud_probability": 0.85,
            "transaction_amount": 2500.0,
            "policy_mode": "STRICT_FRAUD_CONTROL",
        },
        "drift": {
            "reference_scores": [0.05, 0.10, 0.12, 0.15, 0.08] * 5,
            "current_scores": [0.75, 0.82, 0.88, 0.91, 0.95] * 5,
            "num_bins": 5,
        },
    })
    assert response.status_code == 200
    data = response.json()

    assert data["velocity"] is None
    assert data["decision"]["optimal_action"] == "BLOCK_TRANSACTION"
    assert data["decision"]["policy_mode"] == "STRICT_FRAUD_CONTROL"
    assert data["decision"]["minimized_expected_loss"] >= 0.0

    assert data["drift"]["drift_level"] == "SIGNIFICANT_DRIFT"
    assert data["drift"]["requires_retraining"] is True
    assert data["drift"]["psi"] >= 0.25


def test_decision_policy_modes_produce_distinct_expected_losses(client):
    payload_base = {
        "fraud_probability": 0.40,
        "transaction_amount": 120.0,
        "review_operational_cost": 25.0,
    }
    strict = client.post("/api/claims/signals", json={
        "decision": {**payload_base, "policy_mode": "STRICT_FRAUD_CONTROL"},
    }).json()["decision"]
    balanced = client.post("/api/claims/signals", json={
        "decision": {**payload_base, "policy_mode": "BALANCED"},
    }).json()["decision"]
    growth = client.post("/api/claims/signals", json={
        "decision": {**payload_base, "policy_mode": "AGGRESSIVE_GROWTH"},
    }).json()["decision"]

    assert strict["policy_mode"] == "STRICT_FRAUD_CONTROL"
    assert balanced["policy_mode"] == "BALANCED"
    assert growth["policy_mode"] == "AGGRESSIVE_GROWTH"

    assert strict["expected_losses"]["BLOCK_TRANSACTION"] < balanced["expected_losses"]["BLOCK_TRANSACTION"]
    assert balanced["expected_losses"]["BLOCK_TRANSACTION"] < growth["expected_losses"]["BLOCK_TRANSACTION"]
    assert strict["expected_losses"]["STEP_UP_CHALLENGE"] < balanced["expected_losses"]["STEP_UP_CHALLENGE"]
    assert "95%" in strict["decision_rationale"]
    assert "92%" in balanced["decision_rationale"]
    assert "88%" in growth["decision_rationale"]


def test_timeline_handles_concurrent_and_antipodal_gps_events(client):
    response = client.post("/api/claims/signals", json={
        "timeline": {
            "incident_time": BASE_TS,
            "evidence_events": [
                {"event_id": "p1", "event_type": "PHOTO", "timestamp": BASE_TS, "lat": 0.08, "lon": 0.0},
                {"event_id": "p2", "event_type": "PHOTO", "timestamp": BASE_TS, "lat": -0.08, "lon": 180.0},
            ],
        },
    })
    assert response.status_code == 200
    timeline = response.json()["timeline"]
    assert timeline["total_anomalies"] == 1
    assert timeline["severity_tier"] == "CRITICAL_FRAUD"
    assert any("IMPOSSIBLE_TRANSIT_VELOCITY" in flag for flag in timeline["flags"])
    assert timeline["anomalies"][0]["speed_kmh"] is None
