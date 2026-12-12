"""Проверка точек VLE, классификация полноты и итоговые CSV."""
import csv
import json
import math
import os
import tempfile
from collections import Counter
from pathlib import Path
from classification import classify_vle_point

SUM_TOL = 0.005
COMPLETE = "complete"
INCOMPLETE = "incomplete"
INVALID = "invalid"
EXCLUDED = "excluded"
TERNARY = "ternary"

BINARY_COLUMNS = (
    "record_id", "dataset_id", "mixture_id", "component_1_id", "component_2_id",
    "temperature_K", "pressure_kPa", "x1", "x2", "y1", "y2",
    "experiment_mode", "data_type", "doi", "source_file", "data_block", "point_number",
    "value_origin", "vle_type", "component_1_orgnum", "component_2_orgnum", "component_ids",
    "phases", "catalog_matched", "raw_measurements", "raw_constraints", "unit_conversions",
)
INCOMPLETE_COLUMNS = BINARY_COLUMNS + ("missing_fields", "processing_status", "reason")
TERNARY_COLUMNS = INCOMPLETE_COLUMNS + ("component_3_id", "component_3_orgnum", "x3", "y3")
MERGE_COLUMNS = ("is_merged", "source_record_ids", "source_dataset_ids", "match_fields", "match_rule", "mode_origin")
SOURCE_COLUMNS = ("record_id", "dataset_id", "point_number", "source_file", "source_record_id", "data_block", "contributed_fields")
MATCH_REPORT_COLUMNS = (
    "source_file", "doi", "mixture_id", "dataset_id_a", "dataset_id_b", "data_block_a", "data_block_b",
    "input_points_a", "input_points_b", "matched_points", "match_status", "match_rule", "match_fields",
    "component_samples", "method_a", "method_b", "citation_title", "reason",
)
ISSUE_COLUMNS = (
    "source_file", "dataset_id", "point_number", "record_id", "data_block",
    "issue_code", "issue_description", "action_taken", "field", "value", "severity",
)
REPORT_COLUMNS = (
    "dataset_id", "mixture_id", "source_file", "data_block", "doi",
    "component_1_id", "component_2_id", "component_3_id", "experiment_mode", "total_points",
    "complete_points", "partial_points", "ternary_points", "ternary_complete_points",
    "ternary_partial_points", "invalid_points", "excluded_points",
    "issue_count", "temperature_min_K", "temperature_max_K",
    "pressure_min_kPa", "pressure_max_kPa", "x1_min", "x1_max", "quality_status",
)


def _num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def component_count(point):
    return len(point.get("component_ids") or [])


def missing_fields(point):
    composition = ("x1", "x2", "x3", "y1", "y2", "y3") if component_count(point) == 3 else ("x1", "y1")
    missing = [field for field in ("temperature_K", "pressure_kPa") + composition
               if point.get(field) is None]
    if component_count(point) == 2:
        for phase in ("x", "y"):
            if point.get(f"{phase}1") is not None and point.get(f"{phase}2") is None:
                missing.append(f"{phase}2")
    return missing


def _measurement_descriptions(point):
    raw = point.get("raw_measurements") or {}
    return [(item.get("description") or "").strip().lower()
            for item in raw.get("properties", []) + raw.get("variables", [])]


def classify_point(point):
    """Определить полноту по известным величинам и подтверждённому типу опыта."""
    if component_count(point) not in (2, 3) or point.get("vle_candidate") is False:
        return INVALID
    if component_count(point) == 3:
        return "ternary_vle"
    missing = missing_fields(point)
    if not missing:
        return "complete_vle"
    if missing == ["y1"]:
        descriptions = _measurement_descriptions(point)
        mode = point.get("experiment_mode")
        if mode == "isobaric" and any("boiling temperature" in value for value in descriptions):
            return "bubble_t"
        pressure_measurement = any(
            "vapor or sublimation pressure" in value or "vapor pressure" in value
            or "vapour pressure" in value or "boiling pressure" in value
            or "bubble pressure" in value for value in descriptions
        )
        if mode == "isothermal" and pressure_measurement:
            return "bubble_p"
    return "partial"


def make_issue(point, field, issue_code, value, description, severity="error", action_taken="rejected"):
    return {
        "source_file": point.get("source_file"), "dataset_id": point.get("dataset_id"),
        "point_number": point.get("point_number"), "record_id": point.get("record_id"),
        "data_block": point.get("data_block"), "field": field, "issue_code": issue_code,
        "value": value, "issue_description": description, "severity": severity,
        "action_taken": action_taken,
    }


def _scan_unmapped(point):
    issues = []
    for entry in point.get("unmapped") or []:
        item = entry.get("item") or {}
        description = (item.get("description") or "").strip()
        reason = entry.get("reason") or "Неизвестная величина"
        label = description.lower()
        if "mass" in label and "fraction" in label:
            issues.append(make_issue(point, "composition", "unsupported_mass_fraction", description,
                                     "Массовая доля не пересчитана: нет подтверждённых молярных масс и состава"))
        elif "mole fraction" in label:
            issues.append(make_issue(point, "composition", "ambiguous_phase", description,
                                     "Молярная доля не сопоставлена с компонентом и фазой: " + reason))
        elif item.get("type") in ("eTemperature", "ePressure") or any(
            word in label for word in ("temperature", "pressure")
        ):
            issues.append(make_issue(point, "measurement", "unsupported_unit", description,
                                     "Величина не преобразована в требуемые единицы: " + reason))
        else:
            issues.append(make_issue(point, "measurement", "unmapped", description or reason,
                                     "Сохранена неиспользованная величина: " + reason,
                                     severity="info", action_taken="retained_for_review"))
    return issues


def validate_point(point, sum_tolerance=SUM_TOL):
    """Проверить числовой тип, конечность, положительность и составы без подгонки."""
    issues = []
    ids = point.get("component_ids") or []
    if len(ids) in (2, 3) and len(set(ids)) != len(ids):
        issues.append(make_issue(point, "component_ids", "invalid_components", ids,
                                 "Компоненты смеси должны обозначать различные вещества"))
    count = 3 if component_count(point) == 3 else 2
    fractions = tuple(f"{phase}{i}" for phase in ("x", "y") for i in range(1, count + 1))
    for field in ("temperature_K", "pressure_kPa") + fractions:
        value = point.get(field)
        if value is None:
            continue
        if not _num(value):
            issues.append(make_issue(point, field, "invalid_number", value,
                                     "Ожидается конечное числовое значение"))
        elif field in ("temperature_K", "pressure_kPa") and value <= 0:
            issues.append(make_issue(point, field, "nonpositive_value", value,
                                     "Температура и давление должны быть положительными"))
        elif field in fractions and not 0 <= value <= 1:
            issues.append(make_issue(point, field, "invalid_composition", value,
                                     "Молярная доля должна находиться в диапазоне [0, 1]"))
    for phase in ("x", "y"):
        fields = [f"{phase}{i}" for i in range(1, count + 1)]
        values = [point.get(field) for field in fields]
        if all(_num(value) for value in values) and abs(sum(values) - 1) > sum_tolerance + 1e-12:
            issues.append(make_issue(point, "+".join(fields), "invalid_composition", sum(values),
                                     f"Сумма долей выходит за пределы 1 ± {sum_tolerance:g}"))
    for error in point.get("parse_errors") or []:
        issues.append(make_issue(point, error.get("field", "measurement"),
                                 error.get("issue_code", "parse_error"), error.get("value"),
                                 error.get("issue_description", "Не удалось однозначно собрать точку")))
    issues.extend(_scan_unmapped(point))
    if (any(str(value).startswith("UNRESOLVED_") for value in point.get("component_ids") or [])
            or any(point.get(f"component_{index}_status") == "unresolved"
                   for index in range(1, component_count(point) + 1))):
        issues.append(make_issue(point, "component_ids", "unresolved_component", point.get("component_ids"),
                                 "Химическая идентификация компонента требует проверки"))
    return issues


def process_points(points, sum_tolerance=SUM_TOL):
    """Разделить записи на пригодные, неполные, некорректные и исключённые."""
    if not _num(sum_tolerance) or sum_tolerance < 0:
        raise ValueError("Допуск суммы долей должен быть конечным неотрицательным числом")
    points = list(points)
    duplicates = Counter(point.get("record_id") for point in points if point.get("record_id"))
    result = {key: [] for key in ("records", "complete", "incomplete", "ternary", "invalid", "excluded", "issues")}
    for point in points:
        record = dict(point)
        ids = point.get("component_ids") or []
        for index, component_id in enumerate(ids[:3], 1):
            record.setdefault(f"component_{index}_id", component_id)
        record["value_origin"] = dict(point.get("origins") or point.get("value_origin") or {})
        if point.get("unit_conversions"):
            record["value_origin"]["unit_conversions"] = point["unit_conversions"]
        record["missing_fields"] = missing_fields(point)
        record["vle_type"] = classify_vle_point(point)
        category = classify_point(point)
        excluded_reason = None
        if component_count(point) not in (2, 3):
            excluded_reason = ("excluded_nonbinary", "Набор не является бинарной или тройной смесью")
        elif point.get("vle_candidate") is False:
            excluded_reason = ("excluded_non_vle", "Тип измерений не подтверждает принадлежность к VLE")
        if excluded_reason and (not point.get("parse_errors") or point.get("vle_candidate") is False):
            code, reason = excluded_reason
            record.update(completeness=EXCLUDED, data_type=INVALID, processing_status="excluded", reason=reason)
            result["excluded"].append(record)
            result["issues"].append(make_issue(record, "dataset", code, None, reason,
                                               severity="info", action_taken="excluded"))
        else:
            found = validate_point(record, sum_tolerance)
            if not point.get("record_id") or not point.get("dataset_id"):
                found.append(make_issue(record, "record_id", "missing_identifier", point.get("record_id"),
                                        "Отсутствует record_id или dataset_id"))
            if duplicates[point.get("record_id")] > 1:
                found.append(make_issue(record, "record_id", "duplicate_record", point.get("record_id"),
                                        "Повторный record_id: все повторы отклонены для устранения неоднозначности"))
            if any(issue["severity"] == "error" for issue in found):
                reason = "; ".join(dict.fromkeys(issue["issue_description"] for issue in found
                                                 if issue["severity"] == "error"))
                record.update(completeness=INVALID, data_type=INVALID, processing_status="rejected", reason=reason)
                result["invalid"].append(record)
            elif category == "complete_vle":
                record.update(completeness=COMPLETE, data_type=category, processing_status="usable", reason="")
                result["complete"].append(record)
            elif category == "ternary_vle":
                reason = "Отсутствуют величины: " + ", ".join(record["missing_fields"]) if record["missing_fields"] else ""
                record.update(completeness=TERNARY, data_type=category,
                              processing_status="requires_review" if reason else "usable", reason=reason)
                result["ternary"].append(record)
                if reason:
                    found.append(make_issue(record, "measurement", "missing_field", record["missing_fields"], reason,
                                            severity="warning", action_taken="retained_for_review"))
            else:
                reason = "Отсутствуют величины: " + ", ".join(record["missing_fields"])
                status = "usable_separately" if category in ("bubble_t", "bubble_p") else "requires_review"
                record.update(completeness=INCOMPLETE, data_type=category, processing_status=status, reason=reason)
                result["incomplete"].append(record)
                found.append(make_issue(record, "measurement", "missing_field", record["missing_fields"], reason,
                                        severity="warning", action_taken="retained_for_review"))
            result["issues"].extend(found)
        record["incompleteness_category"] = record["data_type"]
        result["records"].append(record)
    return result


def summarize(processed):
    return {
        "total": len(processed["records"]), "complete": len(processed["complete"]),
        "incomplete": len(processed["incomplete"]), "invalid": len(processed["invalid"]),
        "excluded": len(processed.get("excluded", [])), "issues": len(processed["issues"]),
        "ternary": len(processed.get("ternary", [])),
    }


def _ranges(records, field):
    values = [record[field] for record in records if _num(record.get(field))]
    return (min(values), max(values)) if values else (None, None)


def build_quality_report(processed):
    """Подсчитать все исходные записи, отдельно учитывая исключённые наборы."""
    groups = {}
    for record in processed["records"]:
        groups.setdefault(record.get("dataset_id"), []).append(record)
    issues = Counter(issue.get("dataset_id") for issue in processed["issues"])
    rows = []
    count_fields = ("total_points", "complete_points", "partial_points", "ternary_points",
                    "ternary_complete_points", "ternary_partial_points", "invalid_points", "excluded_points", "issue_count")
    totals = dict.fromkeys(count_fields, 0)
    for dataset_id, records in groups.items():
        first = records[0]
        counts = Counter(record["completeness"] for record in records)
        accepted = [record for record in records if record["completeness"] in (COMPLETE, INCOMPLETE, TERNARY)]
        t_min, t_max = _ranges(accepted, "temperature_K")
        p_min, p_max = _ranges(accepted, "pressure_kPa")
        x_min, x_max = _ranges(accepted, "x1")
        quality_status = "complete"
        if counts[INVALID]:
            quality_status = "requires_review"
        elif counts[EXCLUDED] == len(records):
            quality_status = "excluded"
        elif counts[INCOMPLETE] or any(record["missing_fields"] for record in records if record["completeness"] == TERNARY):
            quality_status = "incomplete"
        row = {key: first.get(key) for key in (
            "dataset_id", "mixture_id", "source_file", "data_block", "doi",
            "component_1_id", "component_2_id", "component_3_id", "experiment_mode",
        )}
        row.update(total_points=len(records), complete_points=counts[COMPLETE],
                   partial_points=counts[INCOMPLETE], ternary_points=counts[TERNARY],
                   ternary_complete_points=sum(record["completeness"] == TERNARY and not record["missing_fields"] for record in records),
                   ternary_partial_points=sum(record["completeness"] == TERNARY and bool(record["missing_fields"]) for record in records),
                   invalid_points=counts[INVALID],
                   excluded_points=counts[EXCLUDED], issue_count=issues[dataset_id],
                   temperature_min_K=t_min, temperature_max_K=t_max,
                   pressure_min_kPa=p_min, pressure_max_kPa=p_max,
                   x1_min=x_min, x1_max=x_max, quality_status=quality_status)
        rows.append(row)
        for field in count_fields:
            totals[field] += row[field]
    rows.append(dict(dataset_id="TOTAL", quality_status="summary", **totals))
    return rows


def _format(value):
    if value is None:
        return ""
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        if any(isinstance(item, (dict, list, tuple)) for item in value):
            return json.dumps(value, ensure_ascii=False)
        return ";".join(str(item) for item in value)
    return value


def _write_csv(path, columns, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="", dir=path.parent,
                                         prefix=path.name + ".", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            writer = csv.DictWriter(stream, fieldnames=list(columns), delimiter=";", extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({column: _format(row.get(column)) for column in columns})
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def write_binary_vle(path, records):
    _write_csv(path, BINARY_COLUMNS, records)


def write_incomplete_vle(path, records):
    _write_csv(path, INCOMPLETE_COLUMNS, records)


def write_quality_report(path, rows):
    _write_csv(path, REPORT_COLUMNS, rows)


def write_issues(path, issues):
    _write_csv(path, ISSUE_COLUMNS, issues)


def write_outputs(output_dir, processed):
    output_dir = Path(output_dir)
    written = {
        "binary_vle": output_dir / "binary_vle.csv",
        "binary_vle_incomplete": output_dir / "binary_vle_incomplete.csv",
        "ternary_vle": output_dir / "ternary_vle.csv",
        "vle_quality_report": output_dir / "vle_quality_report.csv",
        "vle_parse_issues": output_dir / "vle_parse_issues.csv",
    }
    write_binary_vle(written["binary_vle"], processed["complete"])
    write_incomplete_vle(written["binary_vle_incomplete"], processed["incomplete"])
    _write_csv(written["ternary_vle"], TERNARY_COLUMNS, processed.get("ternary", []))
    write_quality_report(written["vle_quality_report"], build_quality_report(processed))
    write_issues(written["vle_parse_issues"], processed["issues"])
    return written


class ResultWriter:
    """Запись по одному исходному файлу, без накопления всего архива в памяти."""

    schemas = {
        "binary_vle": BINARY_COLUMNS,
        "binary_vle_incomplete": INCOMPLETE_COLUMNS,
        "ternary_vle": TERNARY_COLUMNS,
        "vle_quality_report": REPORT_COLUMNS,
        "vle_parse_issues": ISSUE_COLUMNS,
    }

    def __init__(self, output_dir, matching=False):
        self.schemas = dict(self.schemas)
        if matching:
            self.schemas["binary_vle"] += MERGE_COLUMNS
            self.schemas["binary_vle_incomplete"] += ("merged_into_record_id",)
            self.schemas["vle_record_sources"] = SOURCE_COLUMNS
            self.schemas["vle_match_report"] = MATCH_REPORT_COLUMNS
        self.matching = matching
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.output_dir / ".processing.lock"
        self.lock = None
        self.directory = None
        self.streams = {}
        self.writers = {}
        self.report_totals = Counter()
        self.stats = Counter()
        self.systems = {}
        self.paths = {key: self.output_dir / f"{key}.csv" for key in self.schemas}
        self.paths["vle_system_report"] = self.output_dir / "vle_system_report.csv"

    def __enter__(self):
        self.lock = self.lock_path.open("x", encoding="utf-8")
        try:
            self.lock.write(str(os.getpid()))
            self.lock.flush()
            self.directory = tempfile.TemporaryDirectory(prefix=".run-", dir=self.output_dir)
            for key, columns in self.schemas.items():
                stream = (Path(self.directory.name) / f"{key}.csv").open("w", encoding="utf-8-sig", newline="")
                self.streams[key] = stream
                writer = csv.DictWriter(stream, fieldnames=columns, delimiter=";", extrasaction="ignore")
                writer.writeheader()
                self.writers[key] = writer
            return self
        except Exception:
            import sys
            self.__exit__(*sys.exc_info())
            raise

    def write_rows(self, key, rows):
        columns = self.schemas[key]
        for row in rows:
            self.writers[key].writerow({column: _format(row.get(column)) for column in columns})

    def append(self, processed):
        self.write_rows("binary_vle", processed["complete"])
        self.write_rows("binary_vle_incomplete", processed["incomplete"])
        self.write_rows("ternary_vle", processed["ternary"])
        self.write_rows("vle_parse_issues", processed["issues"])
        for row in build_quality_report(processed)[:-1]:
            self.write_rows("vle_quality_report", [row])
            for field, value in row.items():
                if field.endswith("_points") and isinstance(value, int):
                    self.report_totals[field] += value
            mixture_id = row.get("mixture_id")
            if mixture_id:
                system = self.systems.setdefault(mixture_id, {
                    "mixture_id": mixture_id, "component_1_id": row.get("component_1_id"),
                    "component_2_id": row.get("component_2_id"), "component_3_id": row.get("component_3_id"),
                    "datasets": set(), "sources": set(), "counts": Counter(),
                })
                system["datasets"].add(row["dataset_id"])
                system["sources"].add(row["source_file"])
                for field, value in row.items():
                    if field.endswith("_points") and isinstance(value, int):
                        system["counts"][field] += value
        self.report_totals["issue_count"] += len(processed["issues"])
        self.stats.update(summarize(processed))

    def add_issues(self, issues):
        self.write_rows("vle_parse_issues", issues)
        self.stats["issues"] += len(issues)
        self.report_totals["issue_count"] += len(issues)

    def append_matches(self, matches):
        if not self.matching:
            raise ValueError("Сопоставление не включено для выходных таблиц")
        self.write_rows("binary_vle", matches["records"])
        self.write_rows("vle_record_sources", matches["sources"])
        self.write_rows("vle_match_report", matches["report"])
        self.stats["merged_complete"] += len(matches["records"])
        self.stats["matched_source_points"] += len({row["source_record_id"] for row in matches["sources"]})
        self.stats["matched_block_pairs"] += sum(row["match_status"] == "matched" for row in matches["report"])
        self.stats["ambiguous_block_pairs"] += sum(row["match_status"] == "ambiguous" for row in matches["report"])
        for record in matches["records"]:
            system = self.systems.get(record["mixture_id"])
            if system:
                system["counts"]["merged_complete_points"] += 1

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            if exc_type is None:
                self.write_rows("vle_quality_report", [dict(dataset_id="TOTAL", quality_status="summary", **self.report_totals)])
            for stream in self.streams.values():
                stream.close()
            if exc_type is None:
                for key in self.schemas:
                    path = self.paths[key]
                    os.replace(Path(self.directory.name) / f"{key}.csv", path)
                columns = ("mixture_id", "component_1_id", "component_2_id", "component_3_id", "dataset_count", "source_count",
                           "total_points", "complete_points", "partial_points", "ternary_points", "ternary_complete_points",
                           "ternary_partial_points", "invalid_points", "excluded_points")
                if self.matching:
                    columns += ("merged_complete_points",)
                rows = []
                for system in sorted(self.systems.values(), key=lambda row: row["mixture_id"]):
                    rows.append(dict(system, dataset_count=len(system["datasets"]),
                                     source_count=len(system["sources"]), **system["counts"]))
                _write_csv(self.paths["vle_system_report"], columns, rows)
        finally:
            for stream in self.streams.values():
                stream.close()
            if self.directory is not None:
                self.directory.cleanup()
            if self.lock is not None:
                self.lock.close()
                self.lock_path.unlink(missing_ok=True)
