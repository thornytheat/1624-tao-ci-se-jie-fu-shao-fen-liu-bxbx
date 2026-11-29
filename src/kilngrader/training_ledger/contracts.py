from dataclasses import dataclass


@dataclass(frozen=True)
class InspectionReceipt:
    """复检回执。measurement_revision 为 None 表示回执没写测量版次。"""

    case_id: str
    available: int
    value: float
    measurement_revision: int | None
    batch_id: str | None


@dataclass(frozen=True)
class MeasurementVersion:
    """试片的一次测量版次（炉温改动后重测即产生新版）。"""

    case_id: str
    group: str
    revision: int
    day: int
    arrived: int
    batch_id: str | None
    reported: dict[str, float | None]


@dataclass(frozen=True)
class TrainingEntry:
    """实际进入训练台账的一条样本，写明用的是哪一测量版次、哪张回执。"""

    case_id: str
    group: str
    revision: int
    available: int
    value: float
    batch_id: str | None


@dataclass(frozen=True)
class Exclusion:
    code: str
    case_id: str
    detail: str
    occurrences: int = 1


@dataclass(frozen=True)
class TrainingLedger:
    """冻结时刻的入训台账。迟到、矛盾、无版可挂的回执都不会出现在 entries 里。"""

    freeze_day: int
    entries: tuple[TrainingEntry, ...]
    exclusions: tuple[Exclusion, ...]
    receipt_counts: dict[str, int]
    version_counts: dict[str, int]

    def index(self) -> dict[str, TrainingEntry]:
        return {entry.case_id: entry for entry in self.entries}
