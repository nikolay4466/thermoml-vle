"""Интерфейс первого студента: список словарей для проверки студентом №2."""
import csv
import json
from pathlib import Path
from identifiers import make_mixture_id, make_component_identity
from identifiers import make_dataset_id, make_record_id, normalize_source_file
from reader import as_list, get_blocks
from composition import component_order, apply_composition
from vle_parser import extract_physical_points, empty_point, error_description
from extractor import get_constraints, get_definitions
from classification import classify_vle_point


def load_catalog(path, links_path=None):
    path = Path(path)
    if path.is_dir():
        links_path = links_path or path / 'dataset_components.csv'
        path = path / 'datasets.csv'
    elif links_path is None and (path.parent / 'dataset_components.csv').is_file():
        links_path = path.parent / 'dataset_components.csv'

    result = load_datasets(path)
    if links_path is not None:
        links = load_component_links(links_path)
        for (source, block), metadata in result.items():
            dataset_id = make_dataset_id(source, block)
            metadata['component_links'] = links.get(dataset_id, {})
    return result


def load_component_links(path):
    with open(path, encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream, delimiter=';', strict=True)
        columns = set(reader.fieldnames or ())
        position = next((name for name in ('original_position', 'source_position', 'local_position', 'component_position')
                         if name in columns), None)
        if position is None or not {'dataset_id', 'local_org_num', 'component_id'} <= columns:
            raise ValueError('dataset_components.csv требует dataset_id, local_org_num, component_id и исходную позицию')
        result = {}
        for row in reader:
            dataset_id, org, component_id = (row[key] for key in ('dataset_id', 'local_org_num', 'component_id'))
            dataset = result.setdefault(dataset_id, {})
            if not all((dataset_id, org, component_id)) or org in dataset:
                raise ValueError(f'Пустая или повторная связь компонента {org} в наборе {dataset_id}')
            dataset[org] = (component_id, int(row[position]))
        return result


def load_datasets(path):
    with open(path, encoding='utf-8-sig', newline='') as stream:
        header = stream.readline()
        stream.seek(0)
        reader = csv.DictReader(stream, delimiter=';' if header.count(';') > header.count(',') else ',')
        if not {'source_file', 'data_block'} <= set(reader.fieldnames or ()):
            raise ValueError('Каталог требует source_file и data_block')
        result = {}
        for row in reader:
            key = (normalize_source_file(row['source_file']), str(row['data_block']))
            metadata = {k: v for k, v in row.items() if v and (k in ('dataset_id', 'doi', 'mixture_id') or
                        k.startswith('component_') and k.endswith(('_id', '_orgnum', '_inchikey')))}
            if key in result and result[key] != metadata:
                raise ValueError(f'Противоречивые метаданные каталога: {key}')
            result[key] = metadata
        return result


def is_vle_candidate(block, orgs):
    """Подтвердить бинарный VLE-набор по типу измерений и фазам составов."""
    if len(orgs) not in (2, 3):
        return False
    variables, properties = get_definitions(block)
    if any(term in (prop.get('description') or '').lower()
           for prop in properties.values() for term in ('henry', 'ostwald', 'bunsen')):
        return False
    for prop in properties.values():
        name = (prop.get('description') or '').lower()
        if prop.get('group') == 'VaporPBoilingTAzeotropTandP':
            return True
        if any(term in name for term in ('boiling temperature', 'vapor pressure',
                                         'vapour pressure', 'vapor or sublimation pressure',
                                         'bubble point', 'dew point', 'azeotropic')):
            return True
    composition_phases = set()
    for item in list(variables.values()) + list(properties.values()):
        if (item.get('description') or '').strip().lower() == 'mole fraction':
            phase = (item.get('phase') or '').strip().lower()
            composition_phases.add('vapor' if phase in ('gas', 'vapour') else phase)
    return {'liquid', 'vapor'} <= composition_phases


def _parse_block(data, block, source_file, catalog, tolerant):
    number = block['nPureOrMixtureDataNumber']
    dataset_id = make_dataset_id(source_file, number)
    metadata = (catalog or {}).get((source_file, str(number)))
    if catalog is not None and metadata is None:
        raise ValueError(f'Нет точного совпадения source_file/data_block в каталоге: {source_file}:{number}')
    if metadata and metadata.get('dataset_id', dataset_id) != dataset_id:
        raise ValueError('dataset_id каталога не соответствует соглашению SHA256')
    orgs, ids = component_order(data, block, metadata)
    compounds = {str(item['RegNum']['nOrgNum']): item for item in as_list(data.get('Compound'))}
    component_ids = [ids[str(org)] for org in orgs]
    component_statuses = {
        str(org): make_component_identity(compounds.get(str(org), {}))[1] for org in orgs
    }
    mixture_id = make_mixture_id(component_ids) if len(component_ids) >= 2 else None
    if metadata and metadata.get('mixture_id') and metadata['mixture_id'] != mixture_id:
        raise ValueError('mixture_id каталога не соответствует составу блока')
    phases = [phase['ePhase'] for phase in as_list(block.get('PhaseID')) if phase.get('ePhase')]
    candidate = is_vle_candidate(block, orgs)
    kinds = {c.get('type') for c in get_constraints(block)}
    mode = 'unspecified'
    if 'eTemperature' in kinds and 'ePressure' not in kinds:
        mode = 'isothermal'
    elif 'ePressure' in kinds and 'eTemperature' not in kinds:
        mode = 'isobaric'
    points = extract_physical_points(block, tolerant=tolerant)
    for point in points:
        point.update(
            dataset_id=dataset_id, record_id=make_record_id(dataset_id, point['point_number']),
            source_file=source_file, data_block=number,
            doi=(data.get('Citation') or {}).get('sDOI'), mixture_id=mixture_id,
            component_ids=component_ids, phases=phases, catalog_matched=metadata is not None,
            experiment_mode=mode, vle_candidate=candidate,
        )
        try:
            apply_composition(point, orgs, ids)
            for index, org in enumerate(orgs, 1):
                point[f'component_{index}_status'] = (
                    'unresolved' if component_statuses[str(org)] == 'unresolved' else 'resolved'
                )
                names = as_list(compounds.get(str(org), {}).get('sCommonName'))
                point[f'component_{index}_name'] = names[0] if names else None
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            if not tolerant:
                raise
            point['parse_errors'].append(error_description(error))
        point['vle_type'] = classify_vle_point(point)
    return points


def _failed_block_points(data, block, source_file, error):
    """Сохранить номера исходных точек даже при ошибке описания всего блока."""
    number = block.get('nPureOrMixtureDataNumber')
    dataset_id = make_dataset_id(source_file, number)
    points = []
    for point_number, raw in enumerate(as_list(block.get('NumValues')), 1):
        point = empty_point(point_number)
        point.update(
            source_file=source_file, data_block=number, dataset_id=dataset_id,
            record_id=make_record_id(dataset_id, point_number),
            doi=(data.get('Citation') or {}).get('sDOI'), raw_numvalues=raw,
            raw_block_definition={key: value for key, value in block.items() if key != 'NumValues'},
            component_ids=[], experiment_mode='unspecified',
        )
        point['parse_errors'].append(error_description(error))
        points.append(point)
    return points


def parse_document(data, source_file, block_number=None, catalog=None, *, tolerant=False):
    """Разобрать документ; tolerant сохраняет ошибочные записи для журнала."""
    source_file = normalize_source_file(source_file)
    blocks = get_blocks(data)
    numbers = [str(block.get('nPureOrMixtureDataNumber')) for block in blocks]
    results = []
    selected = False
    for block in blocks:
        number = block.get('nPureOrMixtureDataNumber')
        if block_number is not None and str(number) != str(block_number):
            continue
        selected = True
        try:
            if number is None:
                raise ValueError('Не указан исходный nPureOrMixtureDataNumber')
            if numbers.count(str(number)) != 1:
                raise ValueError(f'Повторяется номер блока {number}')
            results.extend(_parse_block(data, block, source_file, catalog, tolerant))
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            if not tolerant:
                raise
            results.extend(_failed_block_points(data, block, source_file, error))
    if block_number is not None and not selected:
        raise ValueError(f'Не найден блок {block_number}')
    return results


def write_points_csv(path, points):
    fields = dict.fromkeys(('record_id', 'dataset_id', 'source_file', 'data_block',
                            'point_number', 'doi', 'mixture_id', 'component_ids', 'phases'))
    for point in points:
        fields.update(dict.fromkeys(point))
    with open(path, 'x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(fields), delimiter=';')
        writer.writeheader()
        for point in points:
            row = point.copy()
            for key, value in point.items():
                if key in ('component_ids', 'phases'):
                    row[key] = ';'.join(value)
                elif isinstance(value, (dict, list)):
                    row[key] = json.dumps(value, ensure_ascii=False)
            writer.writerow(row)
