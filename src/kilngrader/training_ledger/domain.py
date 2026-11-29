from collections import Counter, defaultdict

from ..kiln_lots.contracts import Observation, Outcome
from .contracts import Exclusion, InspectionReceipt, MeasurementVersion, TrainingEntry


def to_receipt(row: Outcome, measurement_revision, batch_id) -> InspectionReceipt:
    return InspectionReceipt(
        row.case_id, row.available, row.value, measurement_revision, batch_id
    )


def to_version(row: Observation, batch_id) -> MeasurementVersion:
    return MeasurementVersion(
        row.case_id,
        row.group,
        row.revision,
        row.day,
        row.arrived,
        batch_id,
        dict(row.reported),
    )


def build_ledger(
    versions: list[MeasurementVersion],
    receipts: list[InspectionReceipt],
    freeze_day: int,
) -> tuple[tuple[TrainingEntry, ...], tuple[Exclusion, ...]]:
    """按入训规则把复检回执挂到对应测量版次，冻结时刻一次性裁决。

    规则：
    - 有测量版次的回执只与同号版次配对，版次不存在不入训；
    - 没写版次的回执：试片只有一版时挂该版，改过炉温有多版时不入训，
      不允许默认配最新版把旧色差教给新工况；
    - 冻结日之后到达的回执不回填，当次模型保持原样；
    - 同一版回执同日互相矛盾（异值）时该试片该窗口暂不入训；
    - 同批重跑不重复计入试片。
    """
    exclusions: Counter[tuple[str, str, str]] = Counter()

    def exclude(code: str, case_id: str, detail: str, count: int = 1) -> None:
        exclusions[code, case_id, detail] += count

    by_case: dict[str, list[MeasurementVersion]] = defaultdict(list)
    for version in versions:
        by_case[version.case_id].append(version)
    case_versions = {
        case_id: sorted(items, key=lambda item: item.revision)
        for case_id, items in by_case.items()
    }
    version_index = {
        (case_id, version.revision): version
        for case_id, rows in case_versions.items()
        for version in rows
    }
    known_cases = set(case_versions)

    # 同批重跑先去重：同 case、同批次、同版次、同确认日、同色差值只留一张。
    unique: list[InspectionReceipt] = []
    seen: set[InspectionReceipt] = set()
    for receipt in receipts:
        key = (
            receipt.case_id,
            receipt.batch_id,
            receipt.measurement_revision,
            receipt.available,
            round(receipt.value, 6),
        )
        if key in seen:
            exclude("BATCH_RERUN", receipt.case_id, "同批重跑回执只计一笔")
            continue
        seen.add(key)
        unique.append(receipt)

    # 按 (case, 版次, 确认日) 归组，逐窗口裁决，结果与输入顺序无关。
    windows: dict[tuple[str, int | None, int], list[InspectionReceipt]] = defaultdict(
        list
    )
    for receipt in unique:
        windows[
            receipt.case_id, receipt.measurement_revision, receipt.available
        ].append(receipt)

    picked: dict[str, TrainingEntry] = {}
    for (case_id, revision, available), same_window in sorted(
        windows.items(),
        key=lambda item: (item[0][0], item[0][2], item[0][1] is None, item[0][1] or 0),
    ):
        if case_id not in known_cases:
            exclude(
                "CASE_NOT_VISIBLE",
                case_id,
                "回执到达时试片测量版次尚不可见（未入账或已隔离）",
                len(same_window),
            )
            continue
        rows = case_versions[case_id]
        if available > freeze_day:
            exclude(
                "FROZEN_LATE",
                case_id,
                f"确认日 {available} 晚于训练冻结日 {freeze_day}",
                len(same_window),
            )
            continue
        if revision is None:
            if len(rows) > 1:
                exclude(
                    "REVISION_UNRESOLVED",
                    case_id,
                    "回执未写测量版次且试片改过炉温存在多版，暂不入训",
                    len(same_window),
                )
                continue
            target = rows[0]
        else:
            target = version_index.get((case_id, revision))
            if target is None:
                exclude(
                    "VERSION_MISSING",
                    case_id,
                    f"回执指定的第 {revision} 版测量不存在",
                    len(same_window),
                )
                continue
        values = {round(item.value, 6) for item in same_window}
        if len(values) > 1:
            exclude(
                "SAME_DAY_CONFLICT",
                case_id,
                f"第 {target.revision} 版在确认日 {available} 收到相互矛盾的色差",
                len(same_window),
            )
            continue
        representative = sorted(same_window, key=lambda item: (item.value, item.batch_id or ""))[0]
        if available <= target.day:
            exclude(
                "RECEIPT_BEFORE_MEASURE",
                case_id,
                "回执确认日不晚于测量发生日，时序不成立",
                len(same_window),
            )
            continue
        entry = TrainingEntry(
            case_id,
            target.group,
            target.revision,
            available,
            representative.value,
            representative.batch_id,
        )
        prior = picked.get(case_id)
        if prior is not None:
            # 同一试片多窗口都合格时，保留冻结前最后确认的一版，旧窗口不重复计入。
            if (available, target.revision) > (prior.available, prior.revision):
                picked[case_id] = entry
        else:
            picked[case_id] = entry

    entries = tuple(
        sorted(
            picked.values(),
            key=lambda item: (item.available, item.case_id, item.revision),
        )
    )
    issues = tuple(
        Exclusion(*key, occurrences=count)
        for key, count in sorted(exclusions.items())
    )
    return entries, issues
