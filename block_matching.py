"""Консервативное сопоставление полных серий одной публикации.

Объединяются только взаимно однозначные пары блоков с одинаковыми образцами,
измеренными свойствами VLE и точным совпадением x1 и T и/или P во всей серии.
Номера строк и округление значений в сопоставлении не используются.
"""
import copy
import hashlib
import re
from collections import Counter, defaultdict

from classification import classify_vle_point
from quality import make_issue, process_points
from reader import as_list

FIELDS = ("temperature_K", "pressure_kPa", "x1", "x2", "y1", "y2")
MATCH_RULE = "same_publication_samples_exact_full_series"


def make_merged_record_id(record_ids):
    ids = sorted(set(record_ids))
    if len(ids) < 2:
        raise ValueError("Для объединённой точки нужны разные исходные записи")
    return hashlib.sha256(";".join(ids).encode("utf-8")).hexdigest()


def _property_details(block):
    result = []
    for prop in as_list(block.get("Property")):
        groups = prop.get("Property-MethodID", {}).get("PropertyGroup", {})
        for group, info in groups.items():
            if group == "tml_elements" or not isinstance(info, dict):
                continue
            result.append({
                "group": group, "name": (info.get("ePropName") or "").lower(),
                "method": info.get("eMethodName") or "",
                "phase": (prop.get("PropPhaseID", {}).get("ePropPhase") or "").lower(),
                "presentation": (prop.get("ePresentation") or "").lower(),
            })
    return result


def _role(block):
    details = _property_details(block)
    if not details or any(not item["method"] or not item["presentation"].startswith("direct value")
                          or any(word in item["method"].lower() for word in ("predict", "calculat", "correlat"))
                          for item in details):
        return None
    if any(item["name"] == "mole fraction" and item["phase"] in ("gas", "vapor", "vapour")
           for item in details):
        return "vapor_composition"
    if any(item["group"] == "VaporPBoilingTAzeotropTandP" and
           any(word in item["name"] for word in ("pressure", "boiling temperature", "bubble point", "dew point"))
           for item in details):
        return "thermal_measurement"
    return None


def _samples(block, points):
    ids = {str(points[0][f"component_{i}_orgnum"]): points[0][f"component_{i}_id"] for i in (1, 2)}
    samples = []
    for item in as_list(block.get("Component")):
        org = str(item.get("RegNum", {}).get("nOrgNum"))
        sample = item.get("nSampleNm")
        if sample is None or org not in ids:
            return None
        samples.append((ids[org], str(sample)))
    return tuple(sorted(samples)) if len(samples) == 2 else None


def _series_pair(left, right):
    a, b = left["points"], right["points"]
    if len(a) != len(b):
        return None, "Число точек различается; полное соответствие серий не подтверждено"
    if len(a) < 3 or len({point.get("x1") for point in a}) < 3:
        return None, "Недостаточно различных составов для подтверждения серии"
    common = ["x1"]
    for field in ("temperature_K", "pressure_kPa"):
        if all(point.get(field) is not None for point in a + b):
            common.append(field)
    if len(common) < 2 or any(point.get("x1") is None for point in a + b):
        return None, "Нужны общий состав жидкости и общая T или P"
    indices = []
    for points in (a, b):
        index = {}
        for point in points:
            key = tuple(point[field] for field in common)
            if key in index:
                return None, "Неоднозначные повторные состояния внутри серии"
            index[key] = point
        indices.append(index)
    if indices[0].keys() != indices[1].keys():
        return None, "Полные серии не совпали по точным значениям " + ", ".join(common)
    pairs = []
    for key in sorted(indices[0]):
        one, two = indices[0][key], indices[1][key]
        for field in FIELDS:
            if one.get(field) is not None and two.get(field) is not None and one[field] != two[field]:
                return None, "Противоречат общие измерения " + field
            if one.get(field) is None and two.get(field) is None:
                return None, "После объединения отсутствует " + field
        modes = {point.get("experiment_mode") for point in (one, two)} - {None, "other", "unspecified"}
        if len(modes) > 1:
            return None, "Противоречат режимы эксперимента"
        pairs.append((one, two))
    return (common, pairs), ""


def _merge_point(vapor, thermal, match_fields, mode):
    # Основной набор — измерение T/P, его dataset_id и point_number сохраняются.
    result = copy.deepcopy(thermal)
    sources = (vapor, thermal)
    result["record_id"] = make_merged_record_id(point["record_id"] for point in sources)
    result.update(is_merged=True, match_rule=MATCH_RULE, match_fields=match_fields,
                  source_record_ids=sorted(point["record_id"] for point in sources),
                  source_dataset_ids=sorted(point["dataset_id"] for point in sources),
                  experiment_mode=mode, mode_origin="matched_series_conditions")
    result["origins"] = {}
    for field in FIELDS:
        available = [point for point in sources if point.get(field) is not None]
        result[field] = available[0][field]
        result["origins"][field] = [f"source:{point['record_id']}:{origin}"
                                   for point in available for origin in point.get("origins", {}).get(field, [])]
    result["raw_measurements"] = {"source_records": [
        {key: copy.deepcopy(point.get(key)) for key in (
            "record_id", "dataset_id", "source_file", "data_block", "point_number",
            "raw_measurements", "raw_constraints", "raw_numvalues",
        )} for point in sources
    ]}
    result["raw_constraints"] = []
    result["unit_conversions"] = [dict(conversion, source_record_id=point["record_id"])
                                  for point in sources for conversion in point.get("unit_conversions", [])]
    result["parse_errors"] = []
    result["unmapped"] = []
    result["vle_type"] = classify_vle_point(result)
    return result


def match_blocks(data, processed, sum_tolerance=0.005):
    """Вернуть дополнительные полные точки и связи, сохранив исходные записи."""
    output = {key: [] for key in ("records", "sources", "issues", "report")}
    citation = data.get("Citation") or {}
    text = re.sub(r"[^a-z]+", " ", ((citation.get("sTitle") or "") + " " + (citation.get("sAbstract") or "")).lower())
    if citation.get("eSourceType") != "Original" or not any(marker in text for marker in ("vapor liquid", "vapour liquid", " vle ")):
        return output
    blocks = {str(block.get("nPureOrMixtureDataNumber")): block for block in as_list(data.get("PureOrMixtureData"))}
    grouped = defaultdict(list)
    for point in processed["incomplete"]:
        if len(point.get("component_ids", [])) == 2 and point.get("vle_candidate"):
            grouped[point["dataset_id"]].append(point)
    candidates = defaultdict(list)
    for points in grouped.values():
        block = blocks[str(points[0]["data_block"])]
        role = _role(block)
        if role and len(points) == len(as_list(block.get("NumValues"))):
            candidates[(points[0]["source_file"], points[0].get("doi"), points[0]["mixture_id"])].append({
                "points": points, "block": block, "role": role, "samples": _samples(block, points),
            })
    proposals = []
    for series in candidates.values():
        vapors = [item for item in series if item["role"] == "vapor_composition"]
        thermals = [item for item in series if item["role"] == "thermal_measurement"]
        for vapor in vapors:
            for thermal in thermals:
                a, b = vapor["points"][0], thermal["points"][0]
                row = dict(source_file=a["source_file"], doi=a.get("doi"), mixture_id=a["mixture_id"],
                           dataset_id_a=a["dataset_id"], dataset_id_b=b["dataset_id"],
                           data_block_a=a["data_block"], data_block_b=b["data_block"],
                           input_points_a=len(vapor["points"]), input_points_b=len(thermal["points"]),
                           matched_points=0, match_status="unmatched", match_rule=MATCH_RULE)
                output["report"].append(row)
                if vapor["samples"] is None or vapor["samples"] != thermal["samples"]:
                    row["reason"] = "Не подтверждены одинаковые образцы компонентов"
                    continue
                matched, reason = _series_pair(vapor, thermal)
                if matched is None:
                    row["reason"] = reason
                    if reason.startswith("Неоднозначные"):
                        row["match_status"] = "ambiguous"
                        output["issues"].append(make_issue(a, "dataset", "ambiguous_match", None, reason,
                                                            severity="warning", action_taken="not_merged"))
                    continue
                common, pairs = matched
                row.update(match_fields=common, component_samples=vapor["samples"],
                           method_a=[item["method"] for item in _property_details(vapor["block"])],
                           method_b=[item["method"] for item in _property_details(thermal["block"])],
                           citation_title=citation.get("sTitle"))
                proposals.append((row, pairs))
    degrees = Counter(dataset for row, _ in proposals for dataset in (row["dataset_id_a"], row["dataset_id_b"]))
    for row, pairs in proposals:
        if degrees[row["dataset_id_a"]] != 1 or degrees[row["dataset_id_b"]] != 1:
            row.update(match_status="ambiguous", reason="Найдено несколько подходящих блоков; объединение отклонено")
            output["issues"].append(make_issue(pairs[0][0], "dataset", "ambiguous_match", None, row["reason"],
                                                severity="warning", action_taken="not_merged"))
            continue
        pressures = {point.get("pressure_kPa") for pair in pairs for point in pair if point.get("pressure_kPa") is not None}
        temperatures = {point.get("temperature_K") for pair in pairs for point in pair if point.get("temperature_K") is not None}
        mode = "isobaric" if len(pressures) == 1 and len(temperatures) > 1 else (
            "isothermal" if len(temperatures) == 1 and len(pressures) > 1 else "unspecified")
        merged = [_merge_point(vapor, thermal, row["match_fields"], mode) for vapor, thermal in pairs]
        checked = process_points(merged, sum_tolerance)
        if len(checked["complete"]) != len(merged):
            row.update(match_status="rejected_qc", reason="Объединённая серия не прошла контроль качества")
            output["issues"].extend(checked["issues"])
            continue
        output["records"].extend(checked["complete"])
        for result, pair in zip(checked["complete"], pairs):
            for point in pair:
                output["sources"].append(dict(record_id=result["record_id"], dataset_id=point["dataset_id"],
                    point_number=point["point_number"], source_file=point["source_file"],
                    source_record_id=point["record_id"], data_block=point["data_block"],
                    contributed_fields=[field for field in FIELDS if point.get(field) is not None]))
        row.update(match_status="matched", matched_points=len(merged), reason="Совпала полная серия и образцы; соответствие взаимно однозначно")
    return output
