"""Диаграммы проверенных VLE-точек при подтверждённых условиях эксперимента."""
import hashlib
import csv
import json
import math
import re
import textwrap
from pathlib import Path


def _pyplot():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    return plt


def _finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _pairs(points, composition, quantity):
    pairs = []
    for point in points:
        fraction, value = point.get(composition), point.get(quantity)
        if _finite_number(fraction) and 0 <= fraction <= 1 and _finite_number(value):
            pairs.append((fraction, value))
    return pairs


def _has_curve(pairs):
    return len({fraction for fraction, _ in pairs}) >= 2


def load_component_names(catalog_path):
    if catalog_path is None:
        return {}
    path = Path(catalog_path)
    path = (path if path.is_dir() else path.parent) / "components.csv"
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return {row["component_id"]: row["name"] for row in csv.DictReader(stream, delimiter=";")
                if row.get("component_id") and row.get("name")}


def _names(point, component_names=None):
    lookup = component_names or {}
    return [lookup.get(point.get(f"component_{i}_id")) or point.get(f"component_{i}_name")
            or point.get(f"component_{i}_id") or f"компонент {i}" for i in (1, 2)]


def _label(points, condition, component_names=None):
    first = points[0]
    names = _names(first, component_names)
    components = textwrap.fill(f"1 — {names[0]}  +  2 — {names[1]}", width=74,
                               break_long_words=False, break_on_hyphens=False)
    source = first.get("source_file") or first.get("doi") or "источник не указан"
    block = first.get("data_block")
    reference = f"Источник: {source}" + (f", блок {block}" if block is not None else "")
    return f"{components}\n{condition}\n{reference}"


def plot_xy(points, path, title=None):
    """Показать пары x/y одной серии с минимум двумя разными составами жидкости."""
    pairs = []
    for point in points:
        x, y = point.get("x1"), point.get("y1")
        if (_finite_number(x) and _finite_number(y)
                and 0 <= x <= 1 and 0 <= y <= 1):
            pairs.append((x, y))
    if not _has_curve(pairs):
        return False
    plt = _pyplot()
    figure, axes = plt.subplots(figsize=(8, 6))
    try:
        axes.plot([0, 1], [0, 1], "--", color="gray", label="y = x")
        axes.scatter([x for x, _ in pairs], [y for _, y in pairs], s=18, label="данные")
        axes.set_xlabel("x1 (жидкость)")
        axes.set_ylabel("y1 (пар)")
        axes.set_title("x–y\n" + (title or ""), fontsize=10)
        axes.set_xlim(0, 1)
        axes.set_ylim(0, 1)
        axes.grid(alpha=0.3)
        axes.legend()
        figure.tight_layout()
        figure.savefig(path, dpi=150)
    finally:
        plt.close(figure)
    return True


def _plot_phases(points, path, quantity, ylabel, title):
    liquid = _pairs(points, "x1", quantity)
    vapor = _pairs(points, "y1", quantity)
    liquid = liquid if _has_curve(liquid) else []
    vapor = vapor if _has_curve(vapor) else []
    if not liquid and not vapor:
        return False
    plt = _pyplot()
    figure, axes = plt.subplots(figsize=(8, 6))
    try:
        if liquid:
            axes.scatter([x for x, _ in liquid], [v for _, v in liquid], s=18,
                         color="C0", label="жидкость (x1)")
        if vapor:
            axes.scatter([y for y, _ in vapor], [v for _, v in vapor], s=18,
                         color="C1", label="пар (y1)")
        name = "T" if quantity == "temperature_K" else "P"
        phases = "x–y" if liquid and vapor else "x" if liquid else "y"
        axes.set_xlabel("x1, y1" if liquid and vapor else "x1" if liquid else "y1")
        axes.set_ylabel(ylabel)
        axes.set_title(f"{name}–{phases}\n" + (title or ""), fontsize=10)
        axes.set_xlim(0, 1)
        axes.grid(alpha=0.3)
        axes.legend()
        figure.tight_layout()
        figure.savefig(path, dpi=150)
    finally:
        plt.close(figure)
    return True


def plot_txy(points, path, title=None):
    """Температура против составов фаз для серии с фиксированным давлением."""
    return _plot_phases(points, path, "temperature_K", "T, K", title)


def plot_pxy(points, path, title=None):
    """Давление против составов фаз для серии с фиксированной температурой."""
    return _plot_phases(points, path, "pressure_kPa", "P, кПа", title)


def _group_series(points):
    """Разделять серии по набору, компонентам, режиму и точному значению условия.

    Режим задаётся проверенными условиями эксперимента во входных точках.
    Значения постоянного условия не округляются и не объединяются по допуску.
    """
    groups = {}
    for point in points:
        if point.get("completeness") in ("invalid", "excluded"):
            continue
        if point.get("data_type") in ("invalid", "excluded"):
            continue
        mode = point.get("experiment_mode")
        if mode == "isothermal":
            constant = point.get("temperature_K")
        elif mode == "isobaric":
            constant = point.get("pressure_kPa")
        else:
            continue
        if not _finite_number(constant) or constant <= 0:
            continue
        key = (point.get("dataset_id"), point.get("component_1_id"),
               point.get("component_2_id"), mode, constant)
        groups.setdefault(key, []).append(point)
    return groups


def plot_all_mixtures(points, output_dir, max_plots=None, component_names=None):
    """Построить диаграммы отдельных изотермических и изобарических серий."""
    output_dir = Path(output_dir) / "plots"
    output_dir.mkdir(parents=True, exist_ok=True)
    created = []
    groups = _group_series(points)
    for key in sorted(groups, key=lambda value: json.dumps(value, ensure_ascii=False)):
        if max_plots is not None and len(created) >= max_plots:
            break
        series = groups[key]
        mode, constant = key[-2:]
        if mode == "isothermal":
            builder, suffix = plot_pxy, "pxy"
            condition = f"T = {constant:g} K"
        else:
            builder, suffix = plot_txy, "txy"
            condition = f"P = {constant:g} кПа"
        title = _label(series, condition, component_names)
        digest = hashlib.sha256(json.dumps(key, ensure_ascii=False).encode("utf-8")).hexdigest()
        names = _names(series[0], component_names)
        slug = re.sub(r"[^A-Za-z0-9._-]+", "_", "__".join(names)).strip("_")[:72] or "mixture"
        constant_label = f"T{constant:g}K" if mode == "isothermal" else f"P{constant:g}kPa"
        prefix = output_dir / f"{slug}_{constant_label}_{digest[:12]}"
        for render, extension in ((builder, suffix), (plot_xy, "xy")):
            if max_plots is not None and len(created) >= max_plots:
                break
            path = prefix.with_name(prefix.name + f"_{extension}.png")
            if render(series, path, title):
                created.append(path)
    return created
