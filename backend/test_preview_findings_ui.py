"""Regression checks for the targeted Preview/admin/history findings."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_admin_filter_normalizes_case_and_accents_without_changing_labels():
    source = _read("frontend/admin.html")
    assert 'normalize("NFD").replace(/[\\u0300-\\u036f]/g, "").toLocaleLowerCase("es")' in source
    assert "card.dataset.search = normalizarBusqueda" in source
    if shutil.which("node"):
        expression = re.search(r"const normalizarBusqueda = (.*);", source).group(1)
        script = "const normalizarBusqueda = {}; console.log(['córners','corners','CORNERS','CÓRNERS','Corners'].map(normalizarBusqueda).join('|'));".format(expression)
        output = subprocess.check_output(["node", "-e", script], text=True).strip()
        assert output == "corners|corners|corners|corners|corners"


def test_admin_filter_counts_visible_over_total_and_shows_no_match_state():
    source = _read("frontend/admin.html")
    assert '(${visibles} de ${grupo.total} mercados)' in source
    assert '(${grupo.total} mercados)' in source
    assert 'No se encontraron coincidencias. Intenta buscar otra liga o mercado.' in source
    assert "sinCoincidencias.hidden = !consulta || coincidenciasTotales > 0" in source


def test_preview_admin_labels_automation_and_storage_as_synthetic():
    source = _read("frontend/admin.html")
    assert "automatizaciones reales bloqueadas" in source
    assert "ninguna evaluación automática ejecutada" in source
    assert "dataset sintético congelado (sin consulta a Blob)" in source
    assert "DEMO · SIN EJECUCIÓN" in _read("backend/preview_dataset.json")


def test_preview_reload_message_is_only_shown_after_preview_fetch_result():
    source = _read("frontend/index.html")
    assert "Datos de demostración recargados. No se consultaron fuentes en vivo." in source
    assert 'if (previewInfo) {' in source
    assert "avisoRecargaPreview.textContent = recargado" in source
    assert "return true" in source and "return false" in source


def test_manual_and_list_corner_lines_are_intentionally_distinct_and_visible():
    manual = _read("frontend/index.html")
    methodology = _read("docs/metodologia_lineas_y_cuotas_manual.md")
    assert 'opcion: "Más de 9.5 córners"' in manual
    assert '"corners_over_8_5": 1.83' in _read("backend/valor.py")
    assert '"linea": 8.5' in _read("backend/valor.py")
    assert "Over 9.5" in methodology and "Over 8.5" in methodology
    assert "Se mantienen separadas" in methodology
    assert "${analisis.opcion}" in manual


def test_manual_outputs_explain_raw_odds_and_are_not_prospective_evidence():
    source = _read("frontend/index.html")
    note = "La probabilidad implícita usa una sola cuota (1/cuota), sin quitar el margen completo del mercado. El veredicto usa el valor calculado por este módulo; el Edge bruto en pp no es ese umbral. Este análisis no se registra como evidencia prospectiva."
    assert source.count(note) == 2
    assert "Valor calculado por el módulo" in source
    assert 'PREVIEW · Simulación manual con datos ingresados.' in source
    assert "solicitudCompletaActual" in source and "solicitudIndividualActual" in source
    assert "firmaActual !== firmaEntrada" in source
    assert "Los parámetros cambiaron durante el análisis" in source


def test_manual_analyzers_use_approved_signal_labels_without_changing_contracts():
    source = _read("frontend/index.html")
    methodology = _read("docs/metodologia_lineas_y_cuotas_manual.md")
    assert source.count("✅ SEÑAL FAVORABLE") == 2
    assert source.count("⛔ SEÑAL NO FAVORABLE") == 2
    assert "✅ APOSTAR" not in source and "⛔ NO APOSTAR" not in source
    assert 'analisis.recomendacion !== "NO HAY VALOR"' in source
    assert 'recomendacion === "NO HAY VALOR"' in source
    assert "Ningún mercado presenta una señal favorable." in source
    assert "4 mercados presentan una señal favorable." in source
    assert "no son instrucciones de apuesta" in methodology
    assert "No equivalen a la comparación de mercado con cuotas pareadas" in methodology


if __name__ == "__main__":
    tests = [
        test_admin_filter_normalizes_case_and_accents_without_changing_labels,
        test_admin_filter_counts_visible_over_total_and_shows_no_match_state,
        test_preview_admin_labels_automation_and_storage_as_synthetic,
        test_preview_reload_message_is_only_shown_after_preview_fetch_result,
        test_manual_and_list_corner_lines_are_intentionally_distinct_and_visible,
        test_manual_outputs_explain_raw_odds_and_are_not_prospective_evidence,
        test_manual_analyzers_use_approved_signal_labels_without_changing_contracts,
    ]
    for test in tests:
        test()
        print("✅ PASÓ - {}".format(test.__name__))
    print("Hallazgos UI Preview: {}/{} pruebas pasaron".format(len(tests), len(tests)))
