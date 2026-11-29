import pytest

from kilngrader.kiln_lots.service import stage
from kilngrader.training_ledger.domain import build_ledger, to_receipt, to_version
from kilngrader.training_ledger.service import (
    build,
    from_intake,
    labels_for_fit,
    ledger_card,
    measurement_versions,
    parse_receipt,
)
from kilngrader.kiln_lots.contracts import Observation, Outcome
from kilngrader.settings import FIELD_BOUNDS, GROUPS


def packet_observation(case_id, revision, day, group=GROUPS[0], **changes):
    row = {
        "case_id": case_id,
        "group": group,
        "day": day,
        "arrived": day,
        "revision": revision,
        "clock": 32,
        "measurements": {
            key: (0 if bounds == (0, 1) else sum(bounds) / 2)
            for key, bounds in FIELD_BOUNDS.items()
        },
    }
    row.update(changes)
    return row


def obs(case_id, revision, day=10, arrived=None, group="白釉墙砖", batch=None):
    return Observation(
        case_id,
        group,
        day,
        arrived if arrived is not None else day,
        revision,
        32,
        {"soak_temp": 1130.0},
    )


def receipt(case_id, available, value, revision=None, batch=None):
    from kilngrader.training_ledger.contracts import InspectionReceipt

    return InspectionReceipt(case_id, available, value, revision, batch)


def codes(ledger):
    return {issue.code: issue.occurrences for issue in ledger.exclusions}


def test_versioned_receipt_only_pairs_with_matching_revision():
    # 有版次的回执只和对应测量入训，指到不存在的版次直接隔离。
    versions = [to_version(obs("A", 1), None), to_version(obs("A", 2, day=14), None)]
    receipts = [
        receipt("A", 20, 1.5, revision=1),
        receipt("A", 21, 2.5, revision=2),
        receipt("A", 22, 9.9, revision=3),
    ]
    entries, exclusions = build_ledger(versions, receipts, freeze_day=30)
    assert len(entries) == 1
    assert entries[0].revision == 2
    assert any(item.code == "VERSION_MISSING" for item in exclusions)


def test_receipt_for_unknown_test_piece_is_not_visible():
    entries, exclusions = build_ledger(
        [to_version(obs("Z", 1), None)],
        [receipt("GHOST", 20, 1.0)],
        freeze_day=30,
    )
    assert not entries
    assert any(item.code == "CASE_NOT_VISIBLE" for item in exclusions)


def test_unversioned_receipt_ambiguous_after_kiln_temp_change_is_held_out():
    # 同一试片改过炉温（多版），无版次回执不能默认配最新版，暂不入训。
    versions = [to_version(obs("B", 1), None), to_version(obs("B", 2, day=16), None)]
    entries, exclusions = build_ledger(
        versions, [receipt("B", 25, 3.0)], freeze_day=30
    )
    assert not entries
    assert any(item.code == "REVISION_UNRESOLVED" for item in exclusions)


def test_unversioned_receipt_kept_when_only_one_version_exists():
    # 全丢会让小釉系缺样本：只有一版时无版次回执仍可挂该版入训。
    versions = [to_version(obs("C", 1, group="哑釉门砖"), None)]
    entries, exclusions = build_ledger(
        versions, [receipt("C", 18, 2.2)], freeze_day=30
    )
    assert len(entries) == 1
    assert entries[0].revision == 1 and entries[0].value == 2.2
    assert not exclusions


def test_late_receipt_after_freeze_never_backfills():
    # 迟到复检错过冻结，当次模型保持原样；早先已确认的窗口仍保留。
    versions = [to_version(obs("D", 1), None)]
    receipts = [
        receipt("D", 20, 1.0),
        receipt("D", 40, 4.0, revision=1),
    ]
    entries, exclusions = build_ledger(versions, receipts, freeze_day=30)
    assert len(entries) == 1
    assert entries[0].available == 20 and entries[0].value == 1.0
    assert any(item.code == "FROZEN_LATE" for item in exclusions)


def test_conflicting_same_day_same_version_receipts_hold_case_out():
    versions = [to_version(obs("E", 1), None)]
    receipts = [
        receipt("E", 20, 1.0),
        receipt("E", 20, 7.0),
    ]
    entries, exclusions = build_ledger(versions, receipts, freeze_day=30)
    assert not entries
    issue = next(item for item in exclusions if item.code == "SAME_DAY_CONFLICT")
    assert issue.occurrences == 2


def test_batch_rerun_is_counted_once_per_test_piece():
    versions = [to_version(obs("F", 1), None)]
    receipts = [
        receipt("F", 20, 1.5, batch="run-1"),
        receipt("F", 20, 1.5, batch="run-1"),
        receipt("F", 20, 1.5, batch="run-1"),
    ]
    entries, exclusions = build_ledger(versions, receipts, freeze_day=30)
    assert len(entries) == 1
    issue = next(item for item in exclusions if item.code == "BATCH_RERUN")
    assert issue.occurrences == 2


def test_ledger_records_actual_measurement_revision_for_audit():
    versions = [
        to_version(obs("G", 1, day=8), None),
        to_version(obs("G", 2, day=18), None),
    ]
    receipts = [
        receipt("G", 15, 0.8, revision=1),
        receipt("G", 25, 1.9, revision=2),
    ]
    entries, _ = build_ledger(versions, receipts, freeze_day=30)
    # 同试片多窗口合格时只保留最后确认的一版，且写明实际入训版次。
    assert len(entries) == 1
    assert entries[0].revision == 2 and entries[0].available == 25
    from kilngrader.training_ledger import TrainingLedger

    card = ledger_card(
        TrainingLedger(30, tuple(entries), (), {"versioned": 2}, {"G": 2})
    )
    assert card["entries"][0]["measurement_revision"] == 2


def test_intake_backward_compatible_unversioned_outcomes(observation):
    observation["case_id"] = "H"
    observation["day"] = 12
    observation["arrived"] = 12
    intake = stage(
        {
            "observations": [observation],
            "outcomes": [{"case_id": "H", "available": 18, "value": 2.0}],
        },
        50,
    )
    ledger = from_intake(intake, freeze_day=40)
    assert len(ledger.entries) == 1
    assert ledger.entries[0].revision == observation["revision"]


def test_engine_observation_revision_must_match_ledger_revision(observation):
    observation["case_id"] = "I"
    observation["case_id"] = "I"
    observation["day"] = 12
    observation["arrived"] = 12
    intake = stage(
        {
            "observations": [observation],
            "outcomes": [{"case_id": "I", "available": 20, "value": 1.1}],
        },
        50,
    )
    ledger = from_intake(intake, freeze_day=40)
    labels = labels_for_fit(ledger, intake.observations)
    assert labels["I"].value == 1.1
    # 若档案只留下不同版次（回执挂的旧版已不在），该标签不得入训。
    moved = tuple(
        Observation(
            row.case_id,
            row.group,
            row.day,
            row.arrived,
            row.revision + 5,
            row.clock,
            row.reported,
        )
        for row in intake.observations
    )
    assert not labels_for_fit(ledger, moved)


def test_parse_receipt_accepts_and_rejects_fields():
    parsed = parse_receipt(
        {
            "case_id": "J",
            "available": 20,
            "value": 1.0,
            "measurement_revision": 2,
            "batch_id": "kiln-9",
        }
    )
    assert parsed.measurement_revision == 2 and parsed.batch_id == "kiln-9"
    bare = parse_receipt({"case_id": "J", "available": 20, "value": 1.0})
    assert bare.measurement_revision is None
    with pytest.raises(ValueError):
        parse_receipt(
            {"case_id": "J", "available": 20, "value": 1.0, "measurement_revision": 0}
        )


def test_receipt_before_measurement_day_is_rejected():
    versions = [to_version(obs("K", 1, day=30), None)]
    entries, exclusions = build_ledger(
        versions, [receipt("K", 25, 1.0)], freeze_day=40
    )
    assert not entries
    assert any(item.code == "RECEIPT_BEFORE_MEASURE" for item in exclusions)


def test_build_from_packet_keeps_kiln_temp_change_history():
    # 原始流里同一试片两版测量都要进台账，不能只留最新版。
    packet = {
        "observations": [
            packet_observation("M", 1, 10),
            packet_observation("M", 2, 18),
        ],
        "outcomes": [
            {"case_id": "M", "available": 25, "value": 2.0, "measurement_revision": 2}
        ],
    }
    ledger = build(packet, freeze_day=80)
    assert ledger.version_counts["M"] == 2
    assert ledger.index()["M"].revision == 2


def test_build_conflicting_measurement_revision_is_quarantined():
    packet = {
        "observations": [
            packet_observation("N", 1, 10, clock=30),
            packet_observation("N", 1, 10, clock=31),
        ],
        "outcomes": [{"case_id": "N", "available": 20, "value": 1.0}],
    }
    ledger = build(packet, freeze_day=80)
    assert not ledger.entries
    assert any(item.code == "REVISION_CONFLICT" for item in ledger.exclusions)


def test_measurement_versions_honor_freeze_visibility():
    rows = [
        packet_observation("O", 1, 10),
        packet_observation("O", 2, 90),
    ]
    versions, issues = measurement_versions(rows, as_of=80)
    assert [item.revision for item in versions] == [1]
    assert any(item.code == "OUTSIDE_SNAPSHOT" for item in issues)


def test_build_invalid_packet_and_receipt_are_isolated():
    bad_packet = {"observations": "nope", "outcomes": []}
    with pytest.raises(ValueError):
        build(bad_packet, freeze_day=80)
    packet = {
        "observations": [packet_observation("Q", 1, 10)],
        "outcomes": [{"case_id": "Q", "available": 20, "value": 1.0}],
    }
    ledger = build(
        packet,
        freeze_day=80,
        receipt_rows=(
            {"case_id": "Q", "available": 21, "value": 1.2, "measurement_revision": 0},
        ),
    )
    assert any(item.code == "INVALID_RECEIPT" for item in ledger.exclusions)
    assert ledger.index()["Q"].value == 1.0


def test_full_packet_applies_all_five_rules_together():
    packet = {
        "observations": [
            packet_observation("R1", 1, 10),
            packet_observation("R1", 2, 18),
            packet_observation("R2", 1, 11),
            packet_observation("R3", 1, 12),
            packet_observation("R4", 1, 13),
        ],
        "outcomes": [
            {"case_id": "R1", "available": 15, "value": 1.0},
            {
                "case_id": "R1",
                "available": 25,
                "value": 2.0,
                "measurement_revision": 2,
            },
            {"case_id": "R2", "available": 17, "value": 3.0, "batch_id": "b-1"},
            {"case_id": "R2", "available": 17, "value": 3.0, "batch_id": "b-1"},
            {"case_id": "R3", "available": 20, "value": 1.1, "measurement_revision": 1},
            {"case_id": "R3", "available": 20, "value": 8.8, "measurement_revision": 1},
            {"case_id": "R4", "available": 95, "value": 4.0, "measurement_revision": 1},
        ],
    }
    ledger = build(packet, freeze_day=80)
    assert set(ledger.index()) == {"R1", "R2"}
    assert ledger.index()["R1"].revision == 2
    codes = {item.code for item in ledger.exclusions}
    assert {
        "REVISION_UNRESOLVED",
        "SAME_DAY_CONFLICT",
        "FROZEN_LATE",
        "BATCH_RERUN",
    } <= codes
