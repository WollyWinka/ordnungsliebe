"""Idee I: Umlaute iCloud-sicher (iPhone/Mac: zerlegt, Windows: zusammengesetzt)."""
import unicodedata as u
from pathlib import Path

from app.ai import tasks
from app.core import naming
from app.store.search import _query

NFD = lambda s: u.normalize("NFD", s)


def test_ascii_umlauts():
    assert naming.ascii_umlauts("Steuererklärung Größe Café") == "Steuererklaerung Groesse Cafe"
    assert naming.ascii_umlauts(NFD("Führerschein Übersicht")) == "Fuehrerschein Uebersicht"
    assert naming.clean_filename("Kündigung Mietvertrag 2026-03", ".pdf") == "Kuendigung Mietvertrag 2026-03.pdf"
    assert naming.clean_folder("Einkäufe & Garantien/Küche") == "Einkaeufe & Garantien/Kueche"
    assert naming.fold(NFD("Steuererklärung")) == naming.fold("STEUERERKLAERUNG")


def test_vorhandener_ordner_wird_weiterbenutzt(tmp_path: Path):
    iphone = NFD("Steuererklärung")
    (tmp_path / iphone / NFD("Belege")).mkdir(parents=True)
    # egal wie die KI oder der Nutzer es schreibt: kein zweiter Ordner
    for wish in ("Steuererklärung/Belege", NFD("Steuererklärung") + "/Belege", "steuererklaerung/belege"):
        assert naming.folder_to_path(tmp_path, wish) == tmp_path / iphone / NFD("Belege")
    # neue Ebene darunter: ohne Umlaute
    assert naming.resolve_folder(tmp_path, "Steuererklärung/Bescheide 2026 für Anna") == iphone + "/Bescheide 2026 fuer Anna"
    # ganz neuer Ordner
    assert naming.resolve_folder(tmp_path, "Gebühren") == "Gebuehren"


def test_bei_doppel_paar_das_original_vom_iphone(tmp_path: Path):
    (tmp_path / u.normalize("NFC", "Hüttentour")).mkdir()
    (tmp_path / NFD("Hüttentour")).mkdir()
    if len(list(tmp_path.iterdir())) < 2:
        return  # Dateisystem normalisiert selbst
    assert naming.resolve_folder(tmp_path, "Hüttentour") == NFD("Hüttentour")


def test_ki_antwort_in_anderer_schreibweise():
    folders = [NFD("Steuererklärung"), "Versicherungen"]
    raw = {"folder": "Steuererklärung", "confidence": "sicher", "filename": "x"}
    out = tasks._postprocess(raw, original=Path("a.pdf"), kind="pdf", folders=folders, excluded=[],
                             allow_new=True, examples=[])
    assert out["folder"] == folders[0] and not out["is_new_folder"]
    raw = {"folder": "__NEU__", "new_folder": "Steuererklaerung", "confidence": "sicher", "filename": "x"}
    out = tasks._postprocess(raw, original=Path("a.pdf"), kind="pdf", folders=folders, excluded=[],
                             allow_new=True, examples=[])
    assert out["folder"] == folders[0] and not out["is_new_folder"]


def test_struktur_ohne_doppel():
    s = tasks.clean_structure([{"path": "Wohnen/Küche"}, {"path": "Wohnen/Kueche"}])
    assert [f["path"] for f in s] == ["Wohnen", "Wohnen/Kueche"]


def test_person_mit_umlaut():
    folder, name = naming.apply_person("Arzt", "Rechnung 2026.pdf", "Jürgen", ["Jürgen"], "dateiname")
    assert name == "Rechnung 2026 – Juergen.pdf"
    assert naming.strip_person(folder, name, ["Jürgen"]) == ("Arzt", "Rechnung 2026.pdf")


def test_suche_findet_beide_schreibweisen():
    q = _query("Kündigung")
    assert '"Kündigung"*' in q and '"Kuendigung"*' in q
    assert '"Kündigung"*' in _query("Kuendigung")
    assert '"Steuer"*' in _query("Steuer")
