"""Стабильные идентификаторы; source_file задаётся относительно корня архива."""
import hashlib
import logging
from pathlib import PurePosixPath


def normalize_source_file(source_file):
    value = str(source_file).replace("\\", "/")
    path = PurePosixPath(value)
    if not value or path.is_absolute() or ":" in value or ".." in path.parts or str(path) == ".":
        raise ValueError("source_file должен быть относительным путём внутри архива")
    return path.as_posix()


def make_dataset_id(source_file, data_block):
    key = f"{normalize_source_file(source_file)}:{data_block}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def make_record_id(dataset_id, point_number):
    return hashlib.sha256(f"{dataset_id}:{point_number}".encode("utf-8")).hexdigest()

def make_component_identity(compound):
    """Вернуть component_id и статус по правилам первой пары."""
    key = (compound.get("sStandardInChIKey") or "").strip().upper()
    if key and len(key) == 27:
        return key, "verified"
    inchi = (compound.get("sStandardInChI") or "").strip()
    if inchi:
        status = "unresolved" if key else "verified"
        return hashlib.sha256(inchi.encode("utf-8")).hexdigest(), status
    names = compound.get("sCommonName")
    name = (names[0] if names else None) if isinstance(names, list) else names
    name = (name or "").strip()
    formula = (compound.get("sFormulaMolec") or "").strip()
    value = f"{name}_{formula}"
    return "UNRESOLVED_" + hashlib.sha256(value.encode("utf-8")).hexdigest(), "unresolved"


def make_component_id(compound):
    """Сохранить строковый интерфейс для существующих модулей парсера."""
    component_id, status = make_component_identity(compound)
    if status == "unresolved" and not component_id.startswith("UNRESOLVED_"):
        logging.getLogger(__name__).warning(
            "Повреждён InChIKey: component_id=%s получен из InChI, identity_status=unresolved",
            component_id,
        )
    return component_id


def make_mixture_id(component_ids):
    return hashlib.sha256(";".join(sorted(component_ids)).encode("utf-8")).hexdigest()
