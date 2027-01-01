"""Turn a report_runs.template_snapshot into a ClickHouse query.

Only catalog fields reach the SQL. Every value is a bound parameter. The one
name taken from the template is the ``lead.<name>`` JSON path, which
``resolve_field`` limits to letters, digits and underscores.

``audit.<id>`` means the ``answer`` of that parameter in the call's latest analysis.
"""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app.reporting.field_catalog import FieldDefinition, FieldSource, FieldType, resolve_field

PRESET_DAYS = {"last_day": 1, "last_7_days": 7, "last_30_days": 30}


@dataclass(frozen=True)
class ReportQuery:
    sql: str
    parameters: dict
    headers: list[str]  # display labels, in column order


def report_window(
    date_range: dict, timezone_name: str, as_of: datetime
) -> tuple[datetime, datetime]:
    """[start, end) in UTC for whole calendar days in the template's timezone.

    Presets are the N full days before ``as_of``'s local date.
    """
    tz = ZoneInfo(timezone_name)
    if preset := date_range.get("preset"):
        after_last = as_of.astimezone(tz).date()
        first = after_last - timedelta(days=PRESET_DAYS[preset])
    else:
        first = date.fromisoformat(date_range["from"])
        after_last = date.fromisoformat(date_range["to"]) + timedelta(days=1)

    def midnight(day: date) -> datetime:
        return datetime.combine(day, time.min, tzinfo=tz).astimezone(timezone.utc)

    return midnight(first), midnight(after_last)


def _millis(moment: datetime) -> int:
    return (moment - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)


def _condition_values(field: FieldDefinition, values: list) -> tuple[str, list]:
    """(ClickHouse array type, values) for an ``in`` condition."""
    try:
        if field.type is FieldType.INTEGER:
            if any(isinstance(v, bool) or int(v) != float(v) for v in values):
                raise ValueError
            return "Array(Int64)", [int(v) for v in values]
        if field.type is FieldType.DATETIME:
            moments = [datetime.fromisoformat(v) for v in values]
            if any(m.tzinfo is None for m in moments):
                raise ValueError
            return "Array(Int64)", [_millis(m) for m in moments]
    except (TypeError, ValueError):
        raise ValueError(f"invalid value for {field.ref}: {values!r}") from None
    # JSON booleans are stored as true/false, not Python's True/False.
    return "Array(String)", [str(v).lower() if isinstance(v, bool) else str(v) for v in values]


def build_report_query(snapshot: dict, org_id: int, as_of: datetime) -> ReportQuery:
    """``as_of`` anchors relative date presets; pass the run's creation or fire time."""
    filters = snapshot.get("filters") or {}
    parameters: dict = {"client_id": org_id}
    scope = ["client_id = {client_id:UInt64}"]
    window = []

    if date_range := filters.get("date_range"):
        start, end = report_window(date_range, snapshot["timezone"], as_of)
        parameters.update(
            start_ms=_millis(start),
            end_ms=_millis(end),
            first_date=start.date().isoformat(),
            last_date=(end - timedelta(milliseconds=1)).date().isoformat(),
        )
        # call_date (UTC) prunes partitions and uses the sort key; the instants are exact.
        scope.append("call_date BETWEEN {first_date:Date} AND {last_date:Date}")
        window = [
            "call_started_at >= fromUnixTimestamp64Milli({start_ms:Int64}, 'UTC')",
            "call_started_at < fromUnixTimestamp64Milli({end_ms:Int64}, 'UTC')",
        ]

    audit_columns: dict[str, str] = {}  # parameter id -> column name in the audit subquery

    def expression(field: FieldDefinition) -> str:
        if field.source is FieldSource.LEAD:
            return f"toString(c.lead_attributes.`{field.name}`)"
        if field.source is FieldSource.AUDIT:
            return "a." + audit_columns.setdefault(field.name, f"a{len(audit_columns)}")
        return f"c.{field.name}"

    columns = snapshot["fields"]
    select = [
        f"{expression(resolve_field(column['source_field']))} AS col{i}"
        for i, column in enumerate(columns)
    ]

    where = []
    for i, condition in enumerate(filters.get("conditions", [])):
        field = resolve_field(condition["field"])
        array_type, values = _condition_values(field, condition["values"])
        parameters[f"v{i}"] = values
        target = expression(field)
        if field.type is FieldType.DATETIME:
            target = f"toUnixTimestamp64Milli({target})"
        where.append(f"{target} IN {{v{i}:{array_type}}}")

    scope_sql = " AND ".join(scope)
    sql = [
        "SELECT " + ", ".join(select),
        "FROM (SELECT * FROM call_core FINAL WHERE " + " AND ".join(scope + window) + ") AS c",
    ]

    if audit_columns:
        pivots = []
        for i, (parameter_id, name) in enumerate(audit_columns.items()):
            parameters[f"audit{i}"] = parameter_id
            pivots.append(
                f"anyIf(toNullable(answer), audit_parameter_id = {{audit{i}:String}}) AS {name}"
            )
        # The latest version is taken over all of a call's parameters before pivoting,
        # so a parameter dropped by a newer analysis doesn't come back.
        sql.append(
            "LEFT JOIN (SELECT call_date, call_id, " + ", ".join(pivots) + " FROM ("
            "SELECT call_date, call_id, audit_parameter_id, answer, analysis_version, "
            "max(analysis_version) OVER (PARTITION BY call_date, call_id) AS latest "
            f"FROM call_audit_parameters FINAL WHERE {scope_sql}"
            ") WHERE analysis_version = latest GROUP BY call_date, call_id) AS a "
            "ON a.call_date = c.call_date AND a.call_id = c.call_id"
        )

    if where:
        sql.append("WHERE " + " AND ".join(where))
    sql.append("ORDER BY c.call_date, c.call_id")

    return ReportQuery("\n".join(sql), parameters, [column["display_label"] for column in columns])
