# ThermoML VLE

## Запуск

Нужен Python 3.12. Команды выполняются из папки с `main.py`.

```powershell
py -m pip install -r requirements.txt
py -B main.py --file "data/acs.jced.5b00011.json" --root "data" --match-blocks --output-dir "demo_results"
py -B -m unittest discover -v
```

Контрольный пример создаёт 49 полных точек с происхождением из пар блоков 5/6, 7/8 и 9/10. Два JSON в `data` используются для примеров и тестов.

Для полного прогона укажите свои пути к плоскому архиву JSON и итоговому каталогу первой пары.

```powershell
py -B main.py --input-dir "..\ThermoML_data" --root "..\ThermoML_data" --catalog "..\catalog" --match-blocks --output-dir "results_final"
```

В каталоге нужны `datasets.csv` и `dataset_components.csv`. `components.csv` используется для названий на графиках. Корень архива и `source_file` должны совпадать с каталогом. Дополнительные параметры доступны через `py -B main.py --help`. Флаг `--no-plots` позволяет работать без установки matplotlib. Допуск суммы долей по умолчанию ±0,005, он задаётся через `--sum-tolerance`. Лимит контрольных графиков задаётся через `--max-plots` и по умолчанию равен 12.

Основные таблицы — `binary_vle.csv`, `binary_vle_incomplete.csv`, `ternary_vle.csv`. Отчёты и происхождение — `vle_quality_report.csv`, `vle_system_report.csv`, `vle_parse_issues.csv`, `vle_match_report.csv`, `vle_record_sources.csv`, `run_summary.json`. CSV используют UTF-8 с BOM и разделитель `;`, T в K и P в кПа. Списки ID и фаз разделены через `;`. Поля `value_origin`, `raw_measurements`, `raw_constraints` и `unit_conversions` сохраняют происхождение и преобразования в JSON.

Сопоставление требует одной публикации, одинаковых образцов и точного взаимно однозначного соответствия всей серии по составу жидкости и T и/или P. Объединённый `record_id` равен SHA256 от отсортированных ID исходных записей, соединённых через `;`. Основной `dataset_id` относится к измерению T/P, все вклады сохраняются в `vle_record_sources.csv`. Использованные исходные точки помечены `processing_status=source_of_merged` и `merged_into_record_id`, что позволяет избежать повторного учёта измерений.

В сводке `complete` считает исходные полные точки, `merged_complete` — объединённые, `binary_vle_rows` — все строки полной таблицы. Для режимов с сопоставлением и без него используются отдельные папки результатов. Дополнительные проверки 20 реальных блоков требуют доступных архива и каталога, пути можно задать через `THERMOML_ARCHIVE` и `THERMOML_CATALOG`. Сравнение с прежней версией включается переменной `THERMOML_BASELINE_PROJECT`.

## Что ещё предстоит

- Разобрать неоднозначные и неподдержанные случаи по первоисточникам и при необходимости расширить сопоставление.
- Подготовить литературный обзор и оформить итоговый отчёт для сдачи.
