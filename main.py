"""Извлечение и проверка бинарных VLE-данных из файла или папки архива."""
import sys

sys.dont_write_bytecode = True

import argparse
import json
import math
from pathlib import Path

from pipeline import load_catalog, parse_document, write_points_csv
from quality import process_points, ResultWriter
from reader import get_blocks, load_json


def main(argv=None):
    project = Path(__file__).resolve().parent
    default_file = project / "data" / "j.fluid.2004.02.021.json"
    parser = argparse.ArgumentParser(description="Извлечение и проверка ThermoML VLE")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--file", type=Path, help="Один ThermoML JSON")
    inputs.add_argument("--input-dir", type=Path, help="Папка архива, включая подпапки")
    parser.add_argument("--block", type=int, help="Исходный номер блока")
    parser.add_argument("--root", type=Path, help="Корень архива для source_file")
    parser.add_argument("--catalog", type=Path, help="Папка каталога или datasets.csv")
    parser.add_argument("--dataset-components", type=Path, help="Таблица связей компонентов")
    parser.add_argument("--output", type=Path, help="Новый CSV исходных извлечённых точек")
    parser.add_argument("--output-dir", type=Path,
                        help="Папка итоговых CSV, графиков и сводки")
    parser.add_argument("--no-plots", action="store_true", help="Пропустить графики")
    parser.add_argument("--max-plots", type=int, default=12, help="Максимум контрольных графиков за запуск")
    parser.add_argument("--sum-tolerance", type=float, default=0.005, help="Допуск суммы молярных долей")
    parser.add_argument("--match-blocks", action="store_true", help="Однозначное сопоставление разных блоков одной публикации")
    args = parser.parse_args(argv)
    if args.output_dir is None:
        args.output_dir = project / ("results_matched" if args.match_blocks else "results")
    if args.match_blocks and args.block is not None:
        parser.error("Для сопоставления нужны все блоки файла, уберите --block")
    existing_summary = args.output_dir / "run_summary.json"
    if existing_summary.is_file():
        previous = json.loads(existing_summary.read_text(encoding="utf-8-sig"))
        if bool(previous.get("block_matching")) != args.match_blocks:
            parser.error("Для другого режима выберите отдельную папку --output-dir")
    if args.max_plots < 0 or not math.isfinite(args.sum_tolerance) or args.sum_tolerance < 0:
        parser.error("Число графиков и конечный допуск должны быть неотрицательными")
    if args.input_dir and args.output:
        parser.error("--output используется для одного файла, итоговые CSV архива сохраняются через --output-dir")
    if args.dataset_components and not args.catalog:
        parser.error("--dataset-components требует --catalog")
    if args.input_dir and args.block is not None:
        parser.error("Для --input-dir обрабатываются все блоки, уберите --block")
    if args.output and args.output.exists():
        parser.error("Файл --output уже существует, укажите новое имя")

    if args.input_dir:
        input_dir = args.input_dir.resolve()
        if not input_dir.is_dir():
            parser.error("Не найдена папка --input-dir")
        root = (args.root or input_dir).resolve()
        output_dir = args.output_dir.resolve()
        files = sorted(path for path in input_dir.rglob("*.json")
                       if output_dir not in path.resolve().parents)
        if not files:
            parser.error("В папке --input-dir нет исходных JSON")
    else:
        source = (args.file or default_file).resolve()
        if args.root is None and source != default_file.resolve():
            parser.error("Для своего файла укажите корень архива через --root")
        root = (args.root or project).resolve()
        files = [source]
    if any(not path.resolve().is_relative_to(root) for path in files):
        parser.error("Исходные файлы должны находиться внутри --root")

    try:
        catalog = load_catalog(args.catalog, args.dataset_components) if args.catalog else None
    except (OSError, ValueError, KeyError) as error:
        parser.error(f"Не удалось прочитать каталог: {error}")

    blocks_seen, files_failed, files_skipped = 0, 0, 0
    charts = []
    plot_status = ""
    from plots import load_component_names
    component_names = load_component_names(args.catalog)
    catalog_sources = {key[0] for key in catalog} if catalog is not None else None
    with ResultWriter(args.output_dir, matching=args.match_blocks) as writer:
        for index, path in enumerate(files, 1):
            source_file = path.relative_to(root).as_posix()
            if catalog_sources is not None and source_file not in catalog_sources:
                files_skipped += 1
                writer.add_issues([{
                    "source_file": source_file, "issue_code": "file_not_in_catalog",
                    "issue_description": "Файл отсутствует в согласованном каталоге",
                    "action_taken": "excluded", "severity": "info",
                }])
                continue
            try:
                data = load_json(path)
                if not isinstance(data, dict):
                    raise ValueError("Корень ThermoML JSON должен быть объектом")
                blocks_seen += len(get_blocks(data))
                points = parse_document(data, source_file, args.block, catalog, tolerant=True)
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                files_failed += 1
                writer.add_issues([{
                    "source_file": source_file, "issue_code": "file_parse_error",
                    "issue_description": str(error), "action_taken": "file_rejected", "severity": "error",
                }])
                continue
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                write_points_csv(args.output, points)
            processed = process_points(points, args.sum_tolerance)
            matched = None
            if args.match_blocks:
                from block_matching import match_blocks
                matched = match_blocks(data, processed, args.sum_tolerance)
                processed["issues"].extend(matched["issues"])
                used_sources = {row["source_record_id"]: row["record_id"] for row in matched["sources"]}
                for record in processed["incomplete"]:
                    if record["record_id"] in used_sources:
                        record["merged_into_record_id"] = used_sources[record["record_id"]]
                        record["processing_status"] = "source_of_merged"
                        record["reason"] += "; Использовано в объединённой точке " + record["merged_into_record_id"]
                chart_points = [record for record in processed["complete"] + processed["incomplete"]
                                if record["record_id"] not in used_sources] + matched["records"]
            else:
                chart_points = processed["complete"] + processed["incomplete"]
            if not args.no_plots and len(charts) < args.max_plots and not plot_status:
                try:
                    from plots import plot_all_mixtures
                    charts.extend(plot_all_mixtures(chart_points,
                                                   args.output_dir, max_plots=args.max_plots - len(charts),
                                                   component_names=component_names))
                except ModuleNotFoundError as error:
                    if error.name != "matplotlib" and not (error.name or "").startswith("matplotlib."):
                        raise
                    plot_status = "Для графиков установите зависимости: py -m pip install -r requirements.txt"
            writer.append(processed)
            if matched is not None:
                writer.append_matches(matched)
            if args.input_dir and index % 100 == 0:
                print(f"Обработано файлов {index}/{len(files)}, записей {writer.stats['total']}", flush=True)
        stats = {key: writer.stats[key] for key in ("total", "complete", "incomplete", "ternary", "invalid", "excluded", "issues")}
        if args.match_blocks:
            stats.update({key: writer.stats[key] for key in ("merged_complete", "matched_source_points", "matched_block_pairs", "ambiguous_block_pairs")})
    written = writer.paths
    if args.no_plots or args.max_plots == 0:
        plot_status = "Построение графиков пропущено по параметрам запуска."
    elif not plot_status:
        plot_status = (f"Построено контрольных графиков: {len(charts)} (лимит {args.max_plots})." if charts else
                       "Для графиков недостаточно точек с подтверждёнными постоянными T или P и доступными составами.")
    summary = {
        "files_seen": len(files), "files_failed": files_failed, "files_not_in_catalog": files_skipped,
        "blocks_seen": blocks_seen, **stats,
        "plot_status": plot_status,
        "plots": [str(path.relative_to(args.output_dir)) for path in charts],
        "sum_tolerance": args.sum_tolerance,
        "block_matching": args.match_blocks,
        "binary_vle_rows": stats["complete"] + stats.get("merged_complete", 0),
    }
    summary_path = args.output_dir / "run_summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Файлов просмотрено:", len(files))
    print("Экспериментальных блоков просмотрено:", blocks_seen)
    print("Исходных записей обработано:", stats["total"])
    print("Полных VLE-точек:", summary["binary_vle_rows"])
    if args.match_blocks:
        print("Из них после сопоставления блоков:", stats["merged_complete"])
    print("Неполных точек:", stats["incomplete"])
    print("Тройных точек:", stats["ternary"])
    print("Некорректных точек:", stats["invalid"])
    print("Исключённых записей:", stats["excluded"])
    print("Замечаний в журнале:", stats["issues"])
    print(plot_status)
    for path in written.values():
        print(path)
    print(summary_path)
    return 1 if files_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
