"""Сборка физических величин, преобразование единиц и их происхождение."""

import math

from extractor import extract_point, get_constraints, get_definitions
from reader import as_list


class QuantityError(ValueError):
    """Ошибка интерпретации измерения с кодом для журнала."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


TEMPERATURE_NAMES = {
    "temperature", "boiling temperature", "dew point temperature",
    "bubble point temperature", "azeotropic temperature", "boiling temperature at pressure p",
}
PRESSURE_NAMES = {
    "pressure", "total pressure", "vapor pressure", "vapour pressure",
    "vapor or sublimation pressure", "bubble point pressure", "dew point pressure",
    "azeotropic pressure",
}
# Выходные единицы K и kPa. Исходная неопределённость остаётся с исходным измерением.
TEMPERATURE_UNITS = {
    "k": (1.0, 0.0), "kelvin": (1.0, 0.0),
    "c": (1.0, 273.15), "°c": (1.0, 273.15),
    "degc": (1.0, 273.15), "deg c": (1.0, 273.15), "celsius": (1.0, 273.15),
    "degrees celsius": (1.0, 273.15),
}
PRESSURE_UNITS = {
    "kpa": (1.0, 0.0), "pa": (0.001, 0.0), "mpa": (1000.0, 0.0),
    "bar": (100.0, 0.0), "mbar": (0.1, 0.0), "atm": (101.325, 0.0),
}


def empty_point(point_number):
    return {
        "point_number": point_number,
        "temperature_K": None, "pressure_kPa": None,
        "x_by_orgnum": {}, "y_by_orgnum": {},
        "origins": {}, "unmapped": [], "unit_conversions": [], "parse_errors": [],
    }


def error_description(error):
    return {
        "issue_code": getattr(error, "code", "parse_error"),
        "issue_description": str(error),
    }


def put_value(point, field, value, source, org_num=None):
    """Добавить конечное число, сохраняя ссылки на все согласованные измерения."""
    if value is None:
        point["unmapped"].append({"source": source, "reason": "Нет числа"})
        return
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise QuantityError("invalid_number", f"{source}: значение {value!r} не является конечным числом")
    if field in ("x_by_orgnum", "y_by_orgnum"):
        target, value_key = point[field], org_num
        key = f"{field}[{org_num}]"
    else:
        target, value_key, key = point, field, field
    old = target.get(value_key)
    if old is not None and abs(old - value) > 1e-8:
        raise QuantityError("conflicting_measurements", f"Противоречие для {key}: {old} и {value} ({source})")
    target[value_key] = value
    point["origins"].setdefault(key, []).append(source)


def add_converted(point, item, source, field, units, output_unit):
    description = item.get("description") or ""
    unit = description.rsplit(",", 1)[-1].strip().lower() if "," in description else ""
    if unit not in units:
        raise QuantityError("unsupported_unit", f"{source}: неподдерживаемые единицы в {description!r}")
    value = item.get("value")
    if value is None:
        put_value(point, field, value, source)
        return
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise QuantityError("invalid_number", f"{source}: некорректное число {value!r}")
    factor, offset = units[unit]
    result = value * factor + offset
    put_value(point, field, result, source)
    if factor != 1.0 or offset != 0.0:
        point["unit_conversions"].append({
            "field": field, "source": source, "source_description": description,
            "source_value": value, "target_value": result, "target_unit": output_unit,
            "factor": factor, "offset": offset,
        })


def add_quantity(point, item, source):
    """Распознать T/P/молярную долю и сохранить остальные измерения."""
    kind = item.get("type")
    description = (item.get("description") or "").strip().lower()
    name = description.split(",", 1)[0].strip()
    phase = (item.get("phase") or "").strip().lower()
    org_num = item.get("nOrgNum")
    if kind == "eTemperature" or name in TEMPERATURE_NAMES:
        add_converted(point, item, source, "temperature_K", TEMPERATURE_UNITS, "K")
    elif kind == "ePressure" or name in PRESSURE_NAMES:
        add_converted(point, item, source, "pressure_kPa", PRESSURE_UNITS, "kPa")
    elif "mass" in description and "fraction" in description:
        raise QuantityError("unsupported_mass_fraction", f"{source}: массовая доля требует подтверждённых молярных масс и состава")
    elif name == "mole fraction":
        if org_num is None or phase not in ("liquid", "gas", "vapor", "vapour"):
            raise QuantityError("ambiguous_composition", f"{source}: для молярной доли не определены компонент или фаза")
        field = "x_by_orgnum" if phase == "liquid" else "y_by_orgnum"
        put_value(point, field, item.get("value"), source, org_num)
    else:
        point["unmapped"].append({"source": source, "item": item, "reason": "Неизвестный тип величины"})


def extract_physical_points(block, *, tolerant=False):
    """Собрать каждую исходную точку; tolerant сохраняет ошибки для журнала."""
    variables, properties = get_definitions(block)
    constraints = get_constraints(block)
    results = []
    for number, raw_point in enumerate(as_list(block.get("NumValues")), 1):
        point = empty_point(number)
        point["raw_numvalues"] = raw_point
        point["raw_constraints"] = constraints
        try:
            raw = extract_point(raw_point, number, variables, properties)
            point["raw_measurements"] = raw
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            if not tolerant:
                raise
            point["parse_errors"].append(error_description(error))
            results.append(point)
            continue
        quantities = [(item, f"Constraint {i}") for i, item in enumerate(constraints, 1)]
        quantities.extend((item, f"VariableValue {item['number']}") for item in raw["variables"])
        quantities.extend((item, f"PropertyValue {item['number']}") for item in raw["properties"])
        for item, source in quantities:
            try:
                add_quantity(point, item, source)
            except (ValueError, TypeError, AttributeError) as error:
                if not tolerant:
                    raise
                point["parse_errors"].append(error_description(error))
        results.append(point)
    return results
