from backend.risk_scorer import TransactionVelocityTracker


def test_velocity_tracker_single_event():
    tracker = TransactionVelocityTracker(window_seconds=60.0, burst_threshold=3)
    res = tracker.record_event("user_123", timestamp=100.0)
    assert res["entity_id"] == "user_123"
    assert res["window_count"] == 1
    assert res["velocity_multiplier"] == 1.0
    assert not res["burst_flagged"]


def test_velocity_tracker_burst_multiplier():
    tracker = TransactionVelocityTracker(
        window_seconds=60.0, burst_threshold=3, max_multiplier=1.6
    )
    # Record 3 events at t=10, 20, 30
    tracker.record_event("user_abc", timestamp=10.0)
    tracker.record_event("user_abc", timestamp=20.0)
    res3 = tracker.record_event("user_abc", timestamp=30.0)
    assert res3["window_count"] == 3
    assert res3["burst_flagged"]
    assert res3["velocity_multiplier"] == 1.0

    # 4th event exceeds threshold, increases multiplier
    res4 = tracker.record_event("user_abc", timestamp=40.0)
    assert res4["window_count"] == 4
    assert res4["velocity_multiplier"] > 1.0

    # 8th event hits max multiplier
    for i in range(5):
        res_high = tracker.record_event("user_abc", timestamp=41.0 + i)
    assert res_high["velocity_multiplier"] >= 1.6


def test_velocity_tracker_window_eviction():
    tracker = TransactionVelocityTracker(window_seconds=10.0, burst_threshold=2)
    tracker.record_event("user_xyz", timestamp=10.0)
    tracker.record_event("user_xyz", timestamp=15.0)

    # Next event at t=26 (outside 10s window of t=10 and t=15)
    res_later = tracker.record_event("user_xyz", timestamp=26.0)
    assert res_later["window_count"] == 1
    assert res_later["velocity_multiplier"] == 1.0


def test_compute_adjusted_risk():
    tracker = TransactionVelocityTracker(burst_threshold=2, max_multiplier=1.5)
    tracker.record_event("user_999", timestamp=10.0)
    tracker.record_event("user_999", timestamp=20.0)

    # 3rd event should increase multiplier
    adj = tracker.compute_adjusted_risk(0.60, "user_999", timestamp=30.0)
    assert adj["base_risk_score"] == 0.60
    assert adj["adjusted_risk_score"] > 0.60
    assert adj["velocity_multiplier"] > 1.0
    assert adj["burst_flagged"]


def test_out_of_order_late_event_excludes_future_events():
    tracker = TransactionVelocityTracker(window_seconds=300.0, burst_threshold=3)
    tracker.record_event("user_ooo", timestamp=1000.0)
    tracker.record_event("user_ooo", timestamp=1010.0)
    tracker.record_event("user_ooo", timestamp=1020.0)

    # Late event far before the burst must not count future events (1000..1020)
    late = tracker.record_event("user_ooo", timestamp=500.0)
    assert late["window_count"] == 1
    assert late["burst_flagged"] is False
    assert late["velocity_multiplier"] == 1.0

    # Newer events must remain preserved and pruned relative to latest timestamp
    assert tracker.history["user_ooo"] == [1000.0, 1010.0, 1020.0]

    follow_up = tracker.record_event("user_ooo", timestamp=1030.0)
    assert follow_up["window_count"] == 4
    assert follow_up["burst_flagged"] is True
    assert follow_up["velocity_multiplier"] > 1.0


def test_out_of_order_event_within_window_keeps_chronology():
    tracker = TransactionVelocityTracker(window_seconds=300.0, burst_threshold=3)
    tracker.record_event("user_mid", timestamp=1000.0)
    tracker.record_event("user_mid", timestamp=1010.0)
    tracker.record_event("user_mid", timestamp=1020.0)

    # Arrives within the latest 300s window, but before t=1000
    mid = tracker.record_event("user_mid", timestamp=990.0)
    assert mid["window_count"] == 1
    assert mid["burst_flagged"] is False
    assert tracker.history["user_mid"] == [990.0, 1000.0, 1010.0, 1020.0]

    follow_up = tracker.record_event("user_mid", timestamp=1030.0)
    assert follow_up["window_count"] == 5
    assert follow_up["burst_flagged"] is True
