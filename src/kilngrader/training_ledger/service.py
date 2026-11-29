from collections import Counter

from ..kiln_lots.book import MAX_RECORDS, identity, number, observation
from ..kiln_lots.contracts import Intake, Observation, Outcome
from .contracts import (
    Exclusion,
    InspectionReceipt,
    MeasurementVersion,
    TrainingEntry,
    TrainingLedger,
)
from .domain import build_ledger, to_receipt, to_version


def _optional_int(raw: object, label: str) -> int | None:
    if raw is None:
        return None
    if type(raw) is not int or not 1 <= raw <= 10_000:
        raise ValueError(f"{label} 应是 1 至 10000 的整数或留空")
    return raw


def _optional_batch(raw: object) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not 1 <= len(raw) <= 44:
        raise ValueError("批次标识应为 1 至 44 字的字符串")
    return raw


def parse_receipt(row: dict) -> InspectionReceipt:
    """解析带测量版次信息的原始回执行；不写 measurement_revision 即无版次回执。"""
    case_id = identity(row)
    if type(row.get("available")) is not int or not 1 <= row["available"] <= 36_500:
        raise ValueError("结果确认日应是 1 至 36500 的整数")
    value = number(row.get("value"), "结果值")
    if not 0 <= value <= 1_000_000:
        raise ValueError("结果不在可接受的观测范围")
    revision = _optional_int(row.get("measurement_revision"), "测量版次")
    batch_id = _optional_batch(row.get("batch_id"))
    return to_receipt(Outcome(case_id, row["available"], value, True), revision, batch_id)


def measurement_versions(
    observation_rows: list[dict], as_of: int
) -> tuple[list[MeasurementVersion], tuple[Exclusion, ...]]:
    """从原始观测流重建每个试片的全部测量版次（含改炉温后的重测版）。

    时点不可见的版次不进台账；同一修订号写入不同测量值时该版隔离，
    避免把互相矛盾的工况教给模型。
    """
    issues: Counter[tuple[str, str, str]] = Counter()
    parsed: dict[tuple[str, int], list[Observation]] = {}
    for row in observation_rows:
        try:
            item = observation(row)
        except (ValueError, KeyError, TypeError):
            label = row.get("case_id", "—") if isinstance(row, dict) else "—"
            issues["INVALID_OBSERVATION", str(label)[:44], "测量单据字段不合法"] += 1
            continue
        if item.day > as_of or item.arrived > as_of:
            issues["OUTSIDE_SNAPSHOT", item.case_id, "该测量版次在冻结时点不可见"] += 1
            continue
        parsed.setdefault((item.case_id, item.revision), []).append(item)

    versions: list[MeasurementVersion] = []
    for (case_id, revision), rows in sorted(parsed.items()):
        head = rows[0]
        if any(
            item.reported != head.reported
            or item.group != head.group
            or item.day != head.day
            or item.arrived != head.arrived
            or item.clock != head.clock
            for item in rows[1:]
        ):
            issues[
                "REVISION_CONFLICT",
                case_id,
                f"第 {revision} 版测量存在异值记录，该版隔离",
            ] += len(rows)
            continue
        versions.append(to_version(head, None))
        if len(rows) > 1:
            issues["EXACT_REPLAY", case_id, "相同测量单据重送", len(rows) - 1]
    exclusions = tuple(
        Exclusion(*key, occurrences=count)
        for key, count in sorted(issues.items())
    )
    return versions, exclusions


def build(
    packet: dict,
    *,
    freeze_day: int,
    receipt_rows: tuple[dict, ...] = (),
) -> TrainingLedger:
    """从原始批次包构建训练台账，不依赖 stage 的折叠结果。

    packet 与 /api/plan 入参同构：observations + outcomes。
    receipt_rows 可额外携带 measurement_revision / batch_id；
    packet.outcomes 中不带版次的历史回执按无版次回执处理。
    """
    if type(freeze_day) is not int or not 1 <= freeze_day <= 36_500:
        raise ValueError("训练冻结日超出接受范围")
    if not isinstance(packet, dict) or not {
        "observations",
        "outcomes",
    } <= set(packet):
        raise ValueError("批次应包含 observations 和 outcomes 两份记录")
    observation_rows = packet["observations"]
    outcome_rows = packet["outcomes"]
    if not isinstance(observation_rows, list) or not isinstance(outcome_rows, list):
        raise ValueError("两份记录须为列表")
    if len(observation_rows) > MAX_RECORDS or len(outcome_rows) > MAX_RECORDS:
        raise ValueError(f"每份记录最多 {MAX_RECORDS} 条")

    versions, version_issues = measurement_versions(observation_rows, freeze_day)

    parse_errors: Counter[tuple[str, str]] = Counter()
    receipts: list[InspectionReceipt] = []
    for row in [*outcome_rows, *receipt_rows]:
        try:
            receipts.append(parse_receipt(row))
        except (ValueError, KeyError, TypeError) as exc:
            label = row.get("case_id", "—") if isinstance(row, dict) else "—"
            parse_errors["INVALID_RECEIPT", str(label)[:44]] += 1
            if not str(exc):
                raise

    entries, pairing_issues = build_ledger(versions, receipts, freeze_day)
    issues = list(version_issues) + list(pairing_issues)
    for (code, case_id), count in sorted(parse_errors.items()):
        issues.append(Exclusion(code, case_id, "回执字段不合法已隔离", count))
    receipt_counts = Counter(
        "versioned" if item.measurement_revision is not None else "unversioned"
        for item in receipts
    )
    version_counts = Counter(row.case_id for row in versions)
    return TrainingLedger(
        freeze_day=freeze_day,
        entries=entries,
        exclusions=tuple(issues),
        receipt_counts=dict(receipt_counts),
        version_counts=dict(version_counts),
    )


def from_intake(
    intake: Intake,
    *,
    freeze_day: int,
    receipt_rows: tuple[dict, ...] = (),
) -> TrainingLedger:
    """兼容入口：只有折叠后档案时按单版次试片处理（旧数据回放口径）。"""
    versions = [to_version(row, None) for row in intake.observations]
    receipts = [to_receipt(row, None, None) for row in intake.outcomes]
    parse_errors: Counter[tuple[str, str]] = Counter()
    for row in receipt_rows:
        try:
            receipts.append(parse_receipt(row))
        except (ValueError, KeyError, TypeError):
            label = row.get("case_id", "—") if isinstance(row, dict) else "—"
            parse_errors["INVALID_RECEIPT", str(label)[:44]] += 1
    entries, exclusions = build_ledger(versions, receipts, freeze_day)
    issues = list(exclusions)
    for (code, case_id), count in sorted(parse_errors.items()):
        issues.append(Exclusion(code, case_id, "回执字段不合法已隔离", count))
    receipt_counts = Counter(
        "versioned" if item.measurement_revision is not None else "unversioned"
        for item in receipts
    )
    version_counts = Counter(row.case_id for row in versions)
    return TrainingLedger(
        freeze_day=freeze_day,
        entries=entries,
        exclusions=tuple(issues),
        receipt_counts=dict(receipt_counts),
        version_counts=dict(version_counts),
    )


def ledger_card(ledger: TrainingLedger) -> dict:
    """试算结果里可回读的入训版次证据。"""
    return {
        "freeze_day": ledger.freeze_day,
        "training_support": len(ledger.entries),
        "receipt_seen": dict(ledger.receipt_counts),
        "measurement_versions_seen": dict(ledger.version_counts),
        "excluded": [
            {
                "code": item.code,
                "case_id": item.case_id,
                "detail": item.detail,
                "occurrences": item.occurrences,
            }
            for item in ledger.exclusions
        ],
        "entries": [
            {
                "case_id": item.case_id,
                "group": item.group,
                "measurement_revision": item.revision,
                "receipt_day": item.available,
                "value": item.value,
                "batch_id": item.batch_id,
            }
            for item in ledger.entries
        ],
    }


def labels_for_fit(
    ledger: TrainingLedger,
    observations: tuple[Observation, ...],
) -> dict[str, Outcome]:
    """把台账映射成训练接口需要的 case_id -> 当版 Outcome。

    只有台账收录、且档案当前可见测量版次与入训版次一致的试片才产生标签，
    保证训练用的色差与入训测量版次一致，旧色差不会借新工况复活。
    """
    revision_by_case = {row.case_id: row.revision for row in observations}
    labels: dict[str, Outcome] = {}
    for entry in ledger.entries:
        if revision_by_case.get(entry.case_id) == entry.revision:
            labels[entry.case_id] = Outcome(
                entry.case_id, entry.available, entry.value, True
            )
    return labels
