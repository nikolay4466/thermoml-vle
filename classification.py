"""Структурная классификация извлечённых точек до контроля качества."""


def classify_vle_point(point):
    count = len(point.get("component_ids") or [])
    if count == 3:
        return "ternary_vle"
    if count != 2:
        return "skip"
    required = ("temperature_K", "pressure_kPa", "x1", "x2", "y1", "y2")
    if all(point.get(field) is not None for field in required):
        return "binary_complete"
    return "binary_incomplete"
