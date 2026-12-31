from pathlib import Path
from export.csv_export import build_csv_from_output

def test_simulation_csv_nonempty_and_empty():
    for rows in ([{"Mese":"Gennaio","Saving %":85}], []):
        content=build_csv_from_output({"monthly_table":rows},"monthly").decode("utf-8-sig")
        assert "Conformità: non_valutabile" in content
        assert "non certificazione" in content

def test_simulation_export_labels():
    root=Path(__file__).resolve().parents[1]
    pdf=(root/"report_pdf.py").read_text(encoding="utf-8")
    ppt=(root/"export/pptx_export.py").read_text(encoding="utf-8")
    xls=(root/"excel_export.py").read_text(encoding="utf-8")
    assert "SOGLIA RAGGIUNTA" in pdf and "Conformità non valutabile." in pdf
    assert "dichiara che i dati riportati nel presente Lotto" not in pdf
    assert "NON VALUTABILE" in ppt and "SOGLIA SIMULATA RAGGIUNTA" in ppt
    assert "rispetta pienamente la Direttiva" not in ppt
    assert "Un mese non conforme NON preclude" not in ppt
    assert "Soglia simulata GHG" in xls and "conformità non valutabile" in xls
