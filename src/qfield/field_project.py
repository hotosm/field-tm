"""/field endpoint: xlsform + DB I/O (existing flow)."""

import base64
import json
import logging
import os
import shutil
import tempfile
import traceback
from pathlib import Path, PurePosixPath
from typing import Optional, Dict, Any

import psycopg
import requests

from geometry import validate_geometry_file, analyse_and_fix_geometries
from styling import (
    apply_styles_from_dir,
    set_layer_not_identifiable,
    unpack_plugin_zip,
)
from sanitize import sanitize_generated_qgis_metadata
from utils import (
    parse_and_validate_extent,
    register_plugin_data_dirs,
    set_project_file_permissions,
)


def xlsform_to_project(
    final_output_dir: Path,
    features_gpkg_path: Optional[str],
    extent_bbox: list[float],
    title: str,
    language: str,
    open_in_edit_mode: bool,
    log: logging.Logger,
) -> str:
    """Using a defined XLSForm create a project via xlsformconverter.

    Args:
        final_output_dir: Directory for the generated project output.
        features_gpkg_path: Path to the features GeoPackage, or None if
            there are no features (collect-new-data workflow).
        extent_bbox: Project extent as [xmin, ymin, xmax, ymax].
        title: Project title (used for the .qgz filename).
        language: Preferred form language.
        open_in_edit_mode: Whether the form should open in edit mode.
        log: Logger instance.

    Returns:
        str: Path to the final .qgz project file.
    """
    from qgis.core import (
        QgsCoordinateReferenceSystem,
        QgsReferencedRectangle,
        QgsRectangle,
        QgsVectorLayer,
    )

    project_path = final_output_dir.parent

    # Check XLSForm file
    xlsform_path = project_path / "xlsform.xlsx"
    if not xlsform_path.exists():
        raise FileNotFoundError(f"XLSForm file not found: {xlsform_path}")

    # Generate project
    final_output_dir = project_path / "final"
    final_output_dir.mkdir(mode=0o777, exist_ok=True)
    crs = QgsCoordinateReferenceSystem("EPSG:4326")
    extent_rect = QgsReferencedRectangle(QgsRectangle(*extent_bbox), crs)

    from xlsform2qgis.converter import XLSFormConverter

    converter = XLSFormConverter(str(xlsform_path))

    if not converter.is_valid():
        raise RuntimeError("The provided XLSForm is invalid, aborting.")
    converter.info.connect(lambda message: log.info(message))
    converter.warning.connect(lambda message: log.warning(message))
    converter.error.connect(lambda message: log.error(message))

    converter.set_custom_title(title)
    converter.set_preferred_language(language)
    converter.set_groups_as_tabs(True)
    converter.set_crs(crs)
    converter.set_extent(extent_rect)
    _configure_converter_edit_mode(converter, open_in_edit_mode, log)

    if features_gpkg_path:
        features_layer = QgsVectorLayer(features_gpkg_path, "features_valid", "ogr")
        if features_layer.isValid():
            converter.set_geometries(features_layer)
        else:
            log.warning(
                "Could not load features layer from %s, proceeding without features",
                features_gpkg_path,
            )

    return converter.convert(str(final_output_dir))


def _configure_converter_edit_mode(
    converter: Any,
    open_in_edit_mode: bool,
    log: logging.Logger,
) -> None:
    """Best-effort toggle for the xlsform2qgis edit-mode default."""
    setter_names = (
        "set_open_in_edit_mode",
        "set_start_in_edit_mode",
        "set_edit_mode",
    )
    for setter_name in setter_names:
        setter = getattr(converter, setter_name, None)
        if callable(setter):
            setter(open_in_edit_mode)
            log.info(
                "Configured converter %s(%s)",
                setter_name,
                open_in_edit_mode,
            )
            return

    attribute_names = (
        "open_in_edit_mode",
        "start_in_edit_mode",
        "edit_mode",
    )
    for attribute_name in attribute_names:
        if hasattr(converter, attribute_name):
            setattr(converter, attribute_name, open_in_edit_mode)
            log.info(
                "Configured converter %s=%s",
                attribute_name,
                open_in_edit_mode,
            )
            return

    log.warning(
        "Could not configure initial edit mode; xlsform2qgis API exposes no known hook"
    )


def _prepare_features_layer(
    project_path: Path,
    log: logging.Logger,
) -> Optional[str]:
    """Convert seed feature GeoJSON to a cleaned GeoPackage when available."""
    log.info("Processing feature geometries")
    features_geojson_path = project_path / "features.geojson"
    if not (
        features_geojson_path.exists()
        and validate_geometry_file(features_geojson_path, log)
    ):
        log.warning(
            "No valid feature geometries found, creating project without features layer"
        )
        return None

    return analyse_and_fix_geometries(
        str(features_geojson_path), log, populate_uuid=True
    )


def _prepare_tasks_layer(
    project_path: Path,
    final_output_dir: Path,
    log: logging.Logger,
) -> Optional[str]:
    """Convert task GeoJSON to a packaged GeoPackage when available.

    Ensures the columns the field-tm QField plugin reads (see
    ``_add_plugin_task_fields``).
    """
    log.info("Processing task geometries")
    set_project_file_permissions(project_path)
    tasks_geojson_path = project_path / "tasks.geojson"
    if not (
        tasks_geojson_path.exists() and validate_geometry_file(tasks_geojson_path, log)
    ):
        log.warning(
            "No valid task geometries found, project will not have a tasks layer"
        )
        return None

    tasks_gpkg_path_input = analyse_and_fix_geometries(str(tasks_geojson_path), log)
    tasks_gpkg_path_final = final_output_dir / "tasks.gpkg"
    log.debug("Moving %s --> %s", tasks_gpkg_path_input, tasks_gpkg_path_final)
    shutil.move(tasks_gpkg_path_input, tasks_gpkg_path_final)
    set_project_file_permissions(project_path)

    _add_plugin_task_fields(str(tasks_gpkg_path_final), log)
    return str(tasks_gpkg_path_final)


# String columns the field-tm QField plugin reads on the tasks layer.
# Task progress is written to the tasks_events layer instead.
PLUGIN_TASK_STRING_FIELDS = ("group",)


def _is_blank(value) -> bool:
    """True for None, QVariant NULL or empty string."""
    return value is None or str(value) in ("", "NULL")


def _fill_blank_task_fields(layer, feature) -> None:
    """Default blank task fields so plugin comparisons work."""
    fields = layer.fields()
    if _is_blank(feature["task_id"]):
        layer.changeAttributeValue(
            feature.id(), fields.indexOf("task_id"), feature.id()
        )
    for name in PLUGIN_TASK_STRING_FIELDS:
        if _is_blank(feature[name]):
            layer.changeAttributeValue(feature.id(), fields.indexOf(name), "")


def _add_plugin_task_fields(tasks_gpkg_path: str, log: logging.Logger) -> None:
    """Ensure task plan columns exist on the tasks layer.

    Existing values from the input GeoJSON are kept; NULLs become ``""``
    so plugin comparisons work.
    """
    from qgis.core import QgsField, QgsVectorLayer
    from qgis.PyQt.QtCore import QMetaType

    layer = QgsVectorLayer(tasks_gpkg_path, "tasks", "ogr")
    if not layer.isValid():
        log.warning(
            "Could not open tasks GPKG to add plugin fields: %s", tasks_gpkg_path
        )
        return

    if not layer.startEditing():
        log.warning("Could not start editing tasks layer to add plugin fields")
        return
    if layer.fields().indexOf("task_id") == -1:
        layer.addAttribute(QgsField("task_id", QMetaType.Type.Int))
    for name in PLUGIN_TASK_STRING_FIELDS:
        if layer.fields().indexOf(name) == -1:
            layer.addAttribute(QgsField(name, QMetaType.Type.QString))

    for feature in layer.getFeatures():
        _fill_blank_task_fields(layer, feature)

    if not layer.commitChanges():
        log.warning("Failed to commit plugin fields to tasks layer")
        return
    log.info("Ensured task plan fields on tasks layer")


def _create_events_gpkg(path: Path, id_field: str, id_type) -> None:
    """Create an empty, geometry-less events GeoPackage."""
    from qgis.core import (
        Qgis,
        QgsCoordinateReferenceSystem,
        QgsCoordinateTransformContext,
        QgsField,
        QgsFields,
        QgsVectorFileWriter,
    )
    from qgis.PyQt.QtCore import QMetaType

    options = QgsVectorFileWriter.SaveVectorOptions()
    options.fileEncoding = "utf-8"

    fields = QgsFields()
    fields.append(QgsField(id_field, id_type))
    fields.append(QgsField("event_type", QMetaType.Type.QString))
    fields.append(QgsField("event_value", QMetaType.Type.QString))
    fields.append(QgsField("user", QMetaType.Type.QString))
    sink = QgsVectorFileWriter.create(
        str(path),
        fields,
        Qgis.WkbType.NoGeometry,
        QgsCoordinateReferenceSystem(),
        QgsCoordinateTransformContext(),
        options,
    )
    sink.flushBuffer()
    del sink


def _latest_status_query(events_layer: str, id_field: str) -> str:
    """Virtual layer SQL: the most recent status event per id."""
    return f"""select
 {id_field},
 (select ev.event_value from {events_layer} as ev where ev.{id_field} = {events_layer}.{id_field} and event_type = 'status' order by ROWID desc limit 1) as value
from
 {events_layer}
where
 event_type = 'status' group by {id_field}"""


def _add_layer_to_tree_end(project, layer) -> None:
    """Register a layer and append it to the layer tree (headless-safe)."""
    if not layer.isValid() or not project.addMapLayer(layer, addToLegend=False):
        raise RuntimeError(f"Could not add {layer.name()} layer to project")
    root = project.layerTreeRoot()
    root.insertLayer(len(root.children()), layer)


def _add_plugin_event_layers(project, final_output_dir: Path, log: logging.Logger):
    """Add append-only status events and join their latest value for symbology.

    Mappers only ever add rows to ``tasks_events`` / ``survey_events``, so
    concurrent offline edits never conflict and Field-TM can re-upload
    ``tasks.gpkg`` without wiping field progress. The virtual
    ``tasks_status`` / ``survey_status`` layers expose the latest status,
    joined as ``tasks_status_value`` / ``survey_status_value``.
    """
    from qgis.core import QgsMapLayer, QgsVectorLayer, QgsVectorLayerJoinInfo
    from qgis.PyQt.QtCore import QMetaType, QUrl, QUrlQuery

    # (events layer, id field, id type, status layer, target layer, target field)
    specs = [
        (
            "tasks_events",
            "task_id",
            QMetaType.Type.LongLong,
            "tasks_status",
            "tasks",
            "task_id",
        ),
        (
            "survey_events",
            "survey_uuid",
            QMetaType.Type.QString,
            "survey_status",
            "survey",
            "uuid",
        ),
    ]
    for events_name, id_field, id_type, status_name, target_name, target_field in specs:
        targets = project.mapLayersByName(target_name)
        if not targets:
            log.warning("No %s layer; skipping %s", target_name, events_name)
            continue

        events_path = final_output_dir / f"{events_name}.gpkg"
        _create_events_gpkg(events_path, id_field, id_type)
        events_layer = QgsVectorLayer(str(events_path), events_name, "ogr")
        events_layer.setFlags(QgsMapLayer.LayerFlag.Private)
        _add_layer_to_tree_end(project, events_layer)

        # The virtual layer resolves events_name from the project, so the
        # events layer must be added first and keep that exact name.
        query = QUrlQuery()
        query.addQueryItem("query", _latest_status_query(events_name, id_field))
        status_layer = QgsVectorLayer(
            f"?{query.toString(QUrl.ComponentFormattingOption.FullyEncoded)}"
            "&nogeometry",
            status_name,
            "virtual",
        )
        status_layer.setFlags(QgsMapLayer.LayerFlag.Private)
        _add_layer_to_tree_end(project, status_layer)

        join_info = QgsVectorLayerJoinInfo()
        join_info.setUsingMemoryCache(False)
        join_info.setJoinLayer(status_layer)
        join_info.setJoinFieldName(id_field)
        join_info.setTargetFieldName(target_field)
        join_info.setJoinFieldNamesSubset(["value"])
        targets[0].addJoin(join_info)
        log.info("Added %s and %s join on %s", events_name, status_name, target_name)


def _load_generated_project(project_file: str):
    """Load the generated QGIS project from disk."""
    from qgis.core import QgsProject

    project = QgsProject.instance()
    project.clear()
    if not project.read(project_file):
        raise RuntimeError(f"Failed to read generated QGIS project: {project_file}")
    return project


def _add_task_layer_to_project(
    project,
    tasks_gpkg_path_final: Optional[str],
    log: logging.Logger,
) -> None:
    """Attach the task layer to the generated project."""
    if not tasks_gpkg_path_final:
        return

    from qgis.core import QgsVectorLayer

    task_layer = QgsVectorLayer(tasks_gpkg_path_final, "tasks", "ogr")
    if not task_layer.isValid():
        log.warning("Tasks GeoPackage is not a valid QGIS layer")
        return

    task_layer.setReadOnly(True)
    # addToLegend=False then insertLayer is required in headless QGIS: the
    # addToLegend=True path silently fails to write a <layer-tree-layer> node
    # when the project was loaded from a QGZ without a live QgsMapCanvas.
    registered = project.addMapLayer(task_layer, addToLegend=False)
    if not registered:
        log.warning("Failed to register tasks layer in project")
        return

    layer_root = project.layerTreeRoot()
    layer_root.insertLayer(1, task_layer)

    log.info("Tasks layer added to project")


def _add_project_area_layer(
    project,
    tasks_gpkg_path: str,
    final_output_dir: Path,
    log: logging.Logger,
) -> None:
    """Add a dissolved tasks layer as ``project-area`` (non-identifiable)."""
    from qgis import processing
    from qgis.core import QgsVectorLayer

    project_area_gpkg = final_output_dir / "project-area.gpkg"
    try:
        processing.run(
            "native:dissolve",
            {
                "INPUT": tasks_gpkg_path,
                "FIELD": [],
                "OUTPUT": str(project_area_gpkg),
            },
        )
    except Exception as exc:
        log.warning("Failed to dissolve tasks into project-area: %s", exc)
        return

    layer = QgsVectorLayer(str(project_area_gpkg), "project area", "ogr")
    if not layer.isValid():
        log.warning("Generated project-area GPKG is not a valid QGIS layer")
        return

    layer.setReadOnly(True)
    registered = project.addMapLayer(layer, addToLegend=False)
    if not registered:
        log.warning("Failed to register project-area layer in project")
        return

    project.layerTreeRoot().insertLayer(2, layer)
    set_layer_not_identifiable(layer, log)
    log.info("Project-area layer added to project")


def _layer_order_priority(layer) -> int:
    """Return canonical ordering priority for known layer names."""
    layer_name = (layer.name() or "").strip().lower()
    if layer_name == "survey":
        return 0
    if layer_name in {"tasks", "dtm-tasks"}:
        return 1
    if layer_name == "project-area":
        return 50
    if layer_name == "basemap":
        return 90
    if layer_name == "openstreetmap":
        return 100
    return 10


def _normalize_root_layer_order(project, log: logging.Logger) -> None:
    """Normalize known layer positions in the root layer tree."""
    root = project.layerTreeRoot()

    ordered_layers = []
    for index, node in enumerate(root.children()):
        layer = getattr(node, "layer", lambda: None)()
        if layer is None:
            continue
        ordered_layers.append((index, layer))

    if not ordered_layers:
        return

    desired_layers = [
        layer
        for _, layer in sorted(
            ordered_layers,
            key=lambda item: (_layer_order_priority(item[1]), item[0]),
        )
    ]

    changed = False
    for target_index, layer in enumerate(desired_layers):
        node = root.findLayer(layer.id())
        if node is None:
            continue
        current_children = list(root.children())
        if node not in current_children:
            continue
        current_index = current_children.index(node)
        if current_index == target_index:
            continue
        root.insertLayer(target_index, layer)
        root.removeChildNode(node)
        changed = True

    if changed:
        log.info("Normalized field project layer order in root tree")


def _apply_plugin_and_styles(
    project,
    plugin_zip: Optional[bytes],
    final_output_dir: Path,
    project_file: str,
    log: logging.Logger,
) -> None:
    """Unpack the caller-supplied plugin zip and apply bundled QML styles.

    The plugin's ``main.qml`` lands next to the ``.qgz`` with the same
    basename so QField auto-discovers it, and any
    ``styles/{layer_name}.qml`` is applied to the matching project layer
    via ``loadNamedStyle``.
    """
    if not plugin_zip:
        log.info("No plugin_zip supplied; skipping plugin/style application")
        return

    project_basename = Path(project_file).stem
    styles_dir = unpack_plugin_zip(plugin_zip, final_output_dir, project_basename, log)
    register_plugin_data_dirs(project, final_output_dir, log)
    if styles_dir is None:
        log.info("Plugin zip has no styles/ directory; nothing to apply")
        return

    apply_styles_from_dir(project, styles_dir, log)
    _load_bundled_basemaps(project, styles_dir, log)


def _load_bundled_basemaps(project, styles_dir: Path, log: logging.Logger) -> None:
    """Load the bundled ``basemaps.qlr`` (mutually-exclusive Sat/OSM group).

    Appending to the root tree puts the ``Background`` group at the bottom of
    the rendering stack, beneath any OpenAerialMap orthophoto attached later.
    """
    from qgis.core import QgsLayerDefinition

    qlr_path = styles_dir / "basemaps.qlr"
    if not qlr_path.is_file():
        log.debug(
            "No basemaps.qlr in plugin styles dir; skipping bundled basemap group"
        )
        return

    ok, message = QgsLayerDefinition.loadLayerDefinition(
        str(qlr_path), project, project.layerTreeRoot()
    )
    if not ok:
        log.warning("Failed to load basemaps.qlr: %s", message)
        return
    log.info("Loaded bundled basemaps.qlr into project root tree")
    _set_basemap_map_themes(project, log)


def _set_basemap_map_themes(project, log: logging.Logger) -> None:
    """Define ``OpenStreetMap`` and ``Satellite`` map themes for basemap cycling.

    Each theme records the currently-visible non-basemap layers plus exactly
    one of the two ``Background`` group children. The next-theme QField plugin
    cycles the project through these to swap the backdrop.

    Idempotent: existing themes with the same names are overwritten so we can
    call this again after attaching the OpenAerialMap MBTiles, ensuring the
    orthophoto stays visible across both themes.
    """
    from qgis.core import QgsMapThemeCollection

    layers_by_name = {layer.name(): layer for layer in project.mapLayers().values()}
    google_sat = layers_by_name.get("Google Satellite")
    osm = layers_by_name.get("OpenStreetMap")
    if google_sat is None or osm is None:
        log.warning(
            "Cannot create basemap map themes; Background group layers not found "
            "(Google Satellite=%s, OpenStreetMap=%s)",
            google_sat is not None,
            osm is not None,
        )
        return

    excluded_ids = {google_sat.id(), osm.id()}
    base_records = []
    for tree_layer in project.layerTreeRoot().findLayers():
        layer = tree_layer.layer()
        if layer is None or layer.id() in excluded_ids:
            continue
        if not tree_layer.isVisible():
            continue
        layer_record = QgsMapThemeCollection.MapThemeLayerRecord(layer)
        layer_record.isVisible = True
        base_records.append(layer_record)

    themes = project.mapThemeCollection()
    for theme_name, active_basemap_layer in (
        ("OpenStreetMap", osm),
        ("Satellite", google_sat),
    ):
        record = QgsMapThemeCollection.MapThemeRecord()
        for r in base_records:
            record.addLayerRecord(r)
        active_record = QgsMapThemeCollection.MapThemeLayerRecord(active_basemap_layer)
        active_record.isVisible = True
        record.addLayerRecord(active_record)
        if themes.hasMapTheme(theme_name):
            themes.update(theme_name, record)
        else:
            themes.insert(theme_name, record)
    log.info("Defined OpenStreetMap and Satellite map themes")


def _read_job_inputs(
    db_url: str, job_id: str, project_path: Path, log: logging.Logger
) -> None:
    """Read input files from the qgis_jobs table and write to local temp dir."""
    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT xlsform, features, tasks FROM qgis_jobs WHERE job_id = %s",
            (job_id,),
        )
        row = cur.fetchone()
    if not row:
        raise RuntimeError(f"Job {job_id} not found in database")

    xlsform_bytes, features, tasks = row
    (project_path / "xlsform.xlsx").write_bytes(xlsform_bytes)
    with open(project_path / "features.geojson", "w") as f:
        json.dump(features, f)
    with open(project_path / "tasks.geojson", "w") as f:
        json.dump(tasks, f)
    log.debug("Read job inputs from DB and wrote to %s", project_path)


def _read_basemap_job_inputs(db_url: str, job_id: str) -> tuple[str, str]:
    """Read basemap attach metadata from qgis_jobs."""
    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT project_id, basemap_url FROM qgis_jobs WHERE job_id = %s",
            (job_id,),
        )
        row = cur.fetchone()

    if not row:
        raise RuntimeError(f"Job {job_id} not found in database")

    project_id, basemap_url = row
    if not project_id:
        raise RuntimeError("Missing project_id for basemap attach job")
    if not basemap_url or not str(basemap_url).strip():
        raise RuntimeError("Missing basemap_url for basemap attach job")

    return str(project_id), str(basemap_url).strip()


def _write_job_outputs(
    db_url: str,
    job_id: str,
    final_dir: Path,
    log: logging.Logger,
    excluded_suffixes: tuple[str, ...] = (),
) -> int:
    """Read output files from final/ dir and write as base64 dict to DB.

    Recurses into subdirectories so the bundled QField plugin tree
    (``plugins/livefield/main.qml`` etc.) and styles dir survive the
    DB roundtrip. Dict keys are POSIX relative paths from ``final_dir``.
    """
    excluded = {suffix.lower() for suffix in excluded_suffixes}
    output_files = {}
    for file_path in sorted(final_dir.rglob("*")):
        if not file_path.is_file():
            continue

        if file_path.suffix.lower() in excluded:
            log.info(
                "Skipping output file %s from DB transport (suffix excluded)",
                file_path.name,
            )
            continue

        relative_key = file_path.relative_to(final_dir).as_posix()
        output_files[relative_key] = base64.b64encode(file_path.read_bytes()).decode(
            "ascii"
        )
        log.debug(
            "Collected output file: %s (%d bytes)",
            relative_key,
            file_path.stat().st_size,
        )

    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE qgis_jobs SET output_files = %s WHERE job_id = %s",
            (json.dumps(output_files), job_id),
        )
        conn.commit()

    log.info("Wrote %d output files to DB for job %s", len(output_files), job_id)
    return len(output_files)


def generate_qgis_project(
    db_url: str,
    job_id: str,
    title: str,
    language: str,
    extent: str,
    open_in_edit_mode: bool,
    log: logging.Logger,
    plugin_zip: Optional[bytes] = None,
    description: Optional[str] = "",
    author: Optional[str] = "",
) -> Dict[str, Any]:
    """Generate QGIS project using input files from the database.

    Reads inputs from the ``qgis_jobs`` table, processes them locally,
    and writes the output files back to the same row.

    Returns:
        Result dictionary with status and message.
    """
    tmp_dir = tempfile.mkdtemp(prefix="qgis_job_")
    project_path = Path(tmp_dir)
    try:
        _read_job_inputs(db_url, job_id, project_path, log)

        extent_bbox = parse_and_validate_extent(extent)
        features_gpkg_path = _prepare_features_layer(project_path, log)

        # XLSForm --> QGIS project
        log.info("Converting XLSForm --> project")
        final_output_dir = project_path / "final"
        project_file = xlsform_to_project(
            final_output_dir,
            features_gpkg_path,
            extent_bbox,
            title,
            language,
            open_in_edit_mode,
            log,
        )
        tasks_gpkg_path_final = _prepare_tasks_layer(
            project_path, final_output_dir, log
        )

        log.info("Opening generated QGIS project to add task layer")
        project = _load_generated_project(project_file)
        _add_task_layer_to_project(project, tasks_gpkg_path_final, log)
        if tasks_gpkg_path_final:
            _add_project_area_layer(
                project, tasks_gpkg_path_final, final_output_dir, log
            )
        _add_plugin_event_layers(project, final_output_dir, log)
        _normalize_root_layer_order(project, log)

        _apply_plugin_and_styles(
            project, plugin_zip, final_output_dir, project_file, log
        )

        # Add metadata details
        project_metadata = project.metadata()
        project_metadata.setTitle(title)
        project_metadata.setAbstract(description)
        project_metadata.setAuthor(author)
        project.setMetadata(project_metadata)

        # Finalise the project
        project.write()
        # Drop layer references so SQLite WAL is checkpointed back into the
        # main .gpkg and the -wal/-shm sidecars can be released.
        project.clear()
        sanitize_generated_qgis_metadata(project_file, log, extent_bbox=extent_bbox)

        num_files = _write_job_outputs(
            db_url,
            job_id,
            final_output_dir,
            log,
            excluded_suffixes=(".gpkg-wal", ".gpkg-shm"),
        )
        log.info("Project generation complete, wrote %d output files to DB", num_files)
        return {
            "status": "success",
            "message": "QGIS project generated successfully",
        }

    except Exception as e:
        log.error(f"Project generation failed: {e}")
        return {
            "status": "error",
            "message": str(e),
            "traceback": traceback.format_exc(),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _qfc_api_root(qfield_cloud_url: Optional[str] = None) -> str:
    """Resolve QFieldCloud API URL from payload or environment."""
    base = (
        (qfield_cloud_url or os.environ.get("QFIELDCLOUD_URL") or "")
        .strip()
        .rstrip("/")
    )
    if not base:
        raise RuntimeError("QFIELDCLOUD_URL is required for basemap attachment")
    if base.endswith("/api/v1"):
        return base
    return f"{base}/api/v1"


def _qfc_token(
    qfield_cloud_url: Optional[str] = None,
    qfield_cloud_user: Optional[str] = None,
    qfield_cloud_password: Optional[str] = None,
) -> str:
    """Authenticate against QFieldCloud and return API token."""
    user = (qfield_cloud_user or os.environ.get("QFIELDCLOUD_USER") or "").strip()
    password = (
        qfield_cloud_password or os.environ.get("QFIELDCLOUD_PASSWORD") or ""
    ).strip()
    if not user or not password:
        raise RuntimeError(
            "QFIELDCLOUD_USER and QFIELDCLOUD_PASSWORD are required for basemap attachment"
        )

    api_root = _qfc_api_root(qfield_cloud_url)
    response = requests.post(
        f"{api_root}/auth/login/",
        data={"username": user, "password": password},
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    token = payload.get("token")
    if not token:
        raise RuntimeError("QFieldCloud login returned no token")
    return str(token)


def _safe_remote_project_path(remote_name: str) -> Path:
    """Validate and normalize remote QFieldCloud file paths for local write."""
    normalized = str(PurePosixPath(remote_name or ""))
    if not normalized or normalized in {".", "/"}:
        raise RuntimeError("Remote project file has an empty path")
    if normalized.startswith("/"):
        raise RuntimeError(f"Remote project file path must be relative: {remote_name}")

    parts = PurePosixPath(normalized).parts
    if any(part in {"..", ""} for part in parts):
        raise RuntimeError(f"Unsafe remote project file path: {remote_name}")

    return Path(*parts)


def _download_qfc_project_files(
    project_id: str,
    destination: Path,
    log: logging.Logger,
    qfield_cloud_url: Optional[str] = None,
    qfield_cloud_user: Optional[str] = None,
    qfield_cloud_password: Optional[str] = None,
) -> None:
    """Download all project files from QFieldCloud into destination directory."""
    api_root = _qfc_api_root(qfield_cloud_url)
    token = _qfc_token(
        qfield_cloud_url=qfield_cloud_url,
        qfield_cloud_user=qfield_cloud_user,
        qfield_cloud_password=qfield_cloud_password,
    )
    headers = {"Authorization": f"token {token}"}

    files_response = requests.get(
        f"{api_root}/files/{project_id}",
        params={"skip_metadata": "1"},
        headers=headers,
        timeout=30,
    )
    files_response.raise_for_status()
    files = files_response.json() or []

    for remote in files:
        remote_name = remote.get("name")
        if not remote_name:
            continue

        safe_relative_path = _safe_remote_project_path(str(remote_name))
        local_path = destination / safe_relative_path
        local_path.parent.mkdir(parents=True, exist_ok=True)
        file_response = requests.get(
            f"{api_root}/files/{project_id}/{remote_name}",
            headers=headers,
            timeout=120,
        )
        file_response.raise_for_status()
        local_path.write_bytes(file_response.content)
        log.debug("Downloaded remote file %s", remote_name)


def _download_mbtiles_file(
    basemap_url: str,
    destination: Path,
    log: logging.Logger,
) -> None:
    """Download MBTiles to destination with non-empty validation."""
    total = 0
    with requests.get(basemap_url, stream=True, timeout=300) as response:
        response.raise_for_status()
        with destination.open("wb") as output:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                output.write(chunk)

    if total == 0 or not destination.exists() or destination.stat().st_size == 0:
        raise RuntimeError("Downloaded basemap MBTiles is empty")

    log.info("Downloaded basemap MBTiles (%d bytes)", total)


def _attach_mbtiles_layer_to_project(
    project_file: Path,
    mbtiles_path: Path,
    log: logging.Logger,
) -> None:
    """Attach MBTiles raster layer and normalize project layer ordering."""
    from qgis.core import QgsProject, QgsRasterLayer

    project = QgsProject.instance()
    project.clear()
    if not project.read(str(project_file)):
        raise RuntimeError(f"Failed to open QGIS project: {project_file}")

    existing = project.mapLayersByName("basemap")
    for layer in existing:
        project.removeMapLayer(layer.id())

    basemap_layer = QgsRasterLayer(str(mbtiles_path), "basemap", "gdal")
    if not basemap_layer.isValid():
        raise RuntimeError("Generated MBTiles is not a valid QGIS raster layer")

    project.addMapLayer(basemap_layer, addToLegend=False)
    root = project.layerTreeRoot()
    root.addLayer(basemap_layer)
    _normalize_root_layer_order(project, log)
    # Refresh the basemap-cycling themes so the newly-attached MBTiles is
    # visible under both ``OpenStreetMap`` and ``Satellite``.
    _set_basemap_map_themes(project, log)

    if not project.write(str(project_file)):
        raise RuntimeError("Failed to save QGIS project after basemap attach")
    # Drop layer references so SQLite WAL is checkpointed back into each .gpkg
    # before the working dir is copied to final/ for re-upload.
    project.clear()


def attach_basemap_to_qgis_project(
    db_url: str,
    job_id: str,
    log: logging.Logger,
    qfield_cloud_url: Optional[str] = None,
    qfield_cloud_user: Optional[str] = None,
    qfield_cloud_password: Optional[str] = None,
) -> Dict[str, Any]:
    """Attach MBTiles basemap to an existing QField project and write outputs."""
    tmp_dir = tempfile.mkdtemp(prefix="qgis_basemap_job_")
    working_dir = Path(tmp_dir) / "project"
    final_dir = Path(tmp_dir) / "final"
    working_dir.mkdir(parents=True, exist_ok=True)
    final_dir.mkdir(parents=True, exist_ok=True)

    try:
        project_id, basemap_url = _read_basemap_job_inputs(db_url, job_id)
        _download_qfc_project_files(
            project_id,
            working_dir,
            log,
            qfield_cloud_url=qfield_cloud_url,
            qfield_cloud_user=qfield_cloud_user,
            qfield_cloud_password=qfield_cloud_password,
        )

        qgz_files = sorted(working_dir.glob("**/*.qgz"))
        if not qgz_files:
            raise RuntimeError("No .qgz file found in downloaded QField project")
        if len(qgz_files) > 1:
            raise RuntimeError(
                "Multiple .qgz files found in downloaded QField project; "
                "cannot determine target project file deterministically"
            )

        qgz_file = qgz_files[0]
        qgz_dir = qgz_file.parent
        mbtiles_dest = qgz_dir / "basemap.mbtiles"
        _download_mbtiles_file(basemap_url, mbtiles_dest, log)

        _attach_mbtiles_layer_to_project(qgz_file, mbtiles_dest, log)
        sanitize_generated_qgis_metadata(str(qgz_file), log)

        for source in working_dir.rglob("*"):
            if source.is_dir():
                continue
            relative_path = source.relative_to(working_dir)
            target = final_dir / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)

        num_files = _write_job_outputs(
            db_url,
            job_id,
            final_dir,
            log,
            excluded_suffixes=(".mbtiles", ".gpkg-wal", ".gpkg-shm"),
        )
        return {
            "status": "success",
            "message": (
                "Basemap attached successfully "
                f"({num_files} DB-transferred files; MBTiles kept for direct upload)."
            ),
        }
    except Exception as exc:
        log.error("Basemap attach failed: %s", exc)
        return {
            "status": "error",
            "message": str(exc),
            "traceback": traceback.format_exc(),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
