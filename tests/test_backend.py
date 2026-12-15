"""Ende-zu-Ende-Tests des Programmkerns mit der Test-KI (ohne Fenster)."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pymupdf

from conftest import eml, scan_pdf, text_pdf, wait_for


def make_api(env):
    from app.api import Api
    api = Api()
    r = api.finish_setup(str(env["inbox"]), str(env["lib"]), "direct")
    assert r["ok"], r
    api.start_background()
    return api


def test_inbox_flow_scan_is_ocred_classified_and_made_searchable(env):
    api = make_api(env)
    scan_pdf(env["inbox"] / "Scan_0047.pdf", [[
        "Nordstern Versicherung AG", "Ihre Hausratversicherung HR-4471",
        "Beitragsrechnung 2027 vom 03.11.2026", "Der Beitrag für Ihre Hausrat-Police"]])
    assert wait_for(lambda: api.pipeline.overview()["working"] == 0 and api.pipeline.overview()["total"] == 1)
    batch = api.batch("inbox")["data"]
    single = api.next_single("inbox")["data"]
    item = (batch[0] if batch else single)
    s = item["suggestion"]
    assert s["folder"] == "Versicherungen/Hausrat"
    assert s["filename"].startswith("2026-11") and s["filename"].endswith(".pdf")

    res = api.confirm(item["id"])["data"]
    dst = Path(res["dst"])
    assert dst.exists() and dst.parent == env["lib"] / "Versicherungen" / "Hausrat"
    assert not (env["inbox"] / "Scan_0047.pdf").exists()
    # durchsuchbar: Text ist jetzt direkt im PDF
    assert "Nordstern" in pymupdf.open(str(dst))[0].get_text()

    hist = api.history_view()["data"]
    entry = hist["days"][0]["entries"][0]
    assert entry["undoable"]
    assert api.memory.count() == 1

    # Rückgängig: Original kommt zurück in den Scan-Ordner
    r = api.undo(entry["id"])
    assert r["ok"], r
    assert (env["inbox"] / "Scan_0047.pdf").exists()
    assert not dst.exists()
    assert api.memory.count() == 0
    api.shutdown()


def test_reject_excludes_folder_and_manual_override(env):
    api = make_api(env)
    text_pdf(env["inbox"] / "brief.pdf", ["Stadtwerke Bamberg", "Ihre Stromabrechnung vom 02.10.2026",
                                          "Abschlag Strom und Gas"])
    assert wait_for(lambda: api.pipeline.overview()["total"] == 1 and api.pipeline.overview()["working"] == 0)
    items = api.batch("inbox")["data"] or [api.next_single("inbox")["data"]]
    item = items[0]
    first = item["suggestion"]["folder"]
    api.reject(item["id"])
    assert wait_for(lambda: api.pipeline.overview()["working"] == 0)
    again = api.next_single("inbox")["data"]
    assert again["id"] == item["id"]
    assert again["suggestion"]["folder"] != first
    assert first in again["excluded"]
    # manuell überschreiben
    res = api.confirm(again["id"], "Wohnen/Strom & Gas", "2026-10 Stromabrechnung")["data"]
    assert Path(res["dst"]) == env["lib"] / "Wohnen" / "Strom & Gas" / "2026-10 Stromabrechnung.pdf"
    api.shutdown()


def test_duplicate_detected_and_trashed(env):
    api = make_api(env)
    src = env["lib"] / "Finanzen" / "Bank" / "2026-09 Kontoauszug.pdf"
    # Bestand indizieren wie bei der Neuordnung
    from app.docs import reader
    from app.store import textsim
    api.dup.add_file(src, reader.file_hash(src), textsim.fingerprint(reader.read_document(src).text))
    shutil.copy(src, env["inbox"] / "nochmal.pdf")
    assert wait_for(lambda: api.pipeline.overview()["total"] == 1 and api.pipeline.overview()["working"] == 0)
    item = api.next_single("inbox")["data"]
    assert item["stage"] == "duplicate"
    assert item["dup"]["folder"] == "Finanzen/Bank"
    assert api.dup_trash(item["id"])["ok"]
    assert not (env["inbox"] / "nochmal.pdf").exists()
    api.shutdown()


def test_stack_split(env):
    api = make_api(env)
    scan_pdf(env["inbox"] / "Stapel.pdf", [
        ["Praxis Dr. Muster GmbH", "Arztrechnung vom 01.10.2026", "Behandlung"],
        ["Seite 2 der Arztrechnung", "Summe 80,00 EUR"],
        ["Sparkasse Bamberg AG", "Kontoauszug Nr. 10 vom 31.10.2026", "Girokonto"],
    ])
    assert wait_for(lambda: api.pipeline.overview()["total"] >= 1 and api.pipeline.overview()["working"] == 0)
    item = api.next_single("inbox")["data"]
    assert item["stage"] == "stack", item
    assert item["starts"] == [1, 3]
    assert len(api.thumbs(item["id"])["data"]) == 3
    n = api.split(item["id"], [1, 3])["data"]
    assert n == 2
    assert wait_for(lambda: api.pipeline.overview()["total"] == 2 and api.pipeline.overview()["working"] == 0)
    stages = {i["stage"] for i in api.pipeline.items.values()}
    assert stages == {"doc"}
    api.shutdown()


def test_email_and_office(env):
    api = make_api(env)
    eml(env["inbox"] / "Rechnung.eml")
    import docx
    d = docx.Document()
    d.add_paragraph("Mietvertrag für die Wohnung Musterstraße 1, Vermieter Herr Beispiel, Miete 800 Euro")
    d.save(str(env["inbox"] / "Mietvertrag.docx"))
    assert wait_for(lambda: api.pipeline.overview()["total"] == 2 and api.pipeline.overview()["working"] == 0,
                    timeout=180)
    items = list(api.pipeline.items.values())
    by_kind = {i["kind"]: i for i in items}
    # Der Anhang der Mail ist kaputt → die Mail selbst wird als PDF abgelegt
    mail_pdf = by_kind["pdf"]
    assert mail_pdf["mail_from"] == "Ihre Stromabrechnung 2026" and "Stromabrechnung" in mail_pdf["name"]
    assert by_kind["office"]["suggestion"]["filename"].endswith(".docx")
    prev = api.preview(mail_pdf["id"])["data"]
    assert prev["type"] != "email"
    from app.docs import office
    view = office.parse_email(next(Path(e["dst"]) for e in api.history.entries if e["action"] == "mail"))
    assert view["subject"] == "Ihre Stromabrechnung 2026" and view["attachments"] == ["Abrechnung.pdf"]
    api.shutdown()


def test_reorg_full_cycle_and_undo(env):
    api = make_api(env)
    lib = env["lib"]
    old = lib / "Altes Zeug"
    old.mkdir()
    text_pdf(old / "scan1.pdf", ["Sparkasse", "Kontoauszug Girokonto vom 31.08.2026", "Kontostand"])
    text_pdf(old / "brief.pdf", ["Stadtwerke", "Stromabrechnung vom 01.07.2026", "Abschlag Strom"])
    before = sorted(str(p.relative_to(lib)) for p in lib.rglob("*.pdf"))

    assert api.reorg_start("neu")["ok"]
    assert wait_for(lambda: api.reorganizer.state.get("phase") in ("structure_review", "error"), timeout=120)
    assert api.reorganizer.state["phase"] == "structure_review", api.reorganizer.state
    struct = api.reorg_structure()["data"]
    assert struct["backup"] and Path(struct["backup"]["path"]).exists()
    folders = struct["folders"]
    assert any(f["path"] == "Finanzen/Bank" for f in folders)

    assert api.reorg_apply(folders)["ok"]
    assert wait_for(lambda: api.pipeline.overview("reorg")["working"] == 0, timeout=120)
    for it in api.batch("reorg")["data"]:
        api.confirm(it["id"])
    while True:
        it = api.next_single("reorg")["data"]
        if not it:
            break
        api.confirm(it["id"])
    fin = api.reorg_finish()["data"]
    assert fin["phase"] == "done"
    assert not old.exists()  # leerer Ordner aufgeräumt
    assert (lib / "Finanzen" / "Bank").exists()

    groups = api.history_view()["data"]["reorgs"]
    assert groups and groups[0]["count"] >= 2
    res = api.undo_reorg(groups[0]["id"])["data"]
    assert res["failed"] == 0
    after = sorted(str(p.relative_to(lib)) for p in lib.rglob("*.pdf"))
    assert after == before
    api.shutdown()


def test_setup_helpers(env):
    from app.api import Api
    api = Api()
    hw = api.hardware()["data"]
    assert hw["recommended"] == "gruendlich" and hw["gpu"]
    info = api.inbox_info(str(env["inbox"]))["data"]
    assert info["ok"] and info["count"] == 0
    li = api.library_info(str(env["lib"]))["data"]
    assert li["count"] == 1
    assert api.app_state()["ok"]


def test_concurrent_moves_never_overwrite(tmp_path):
    import threading
    from app.core import library
    target = tmp_path / "ziel" / "gleich.pdf"
    srcs = []
    for i in range(20):
        p = tmp_path / f"q{i}.pdf"
        p.write_bytes(f"inhalt {i}".encode())
        srcs.append(p)
    threads = [threading.Thread(target=library.move_file, args=(p, target)) for p in srcs]
    [t.start() for t in threads]
    [t.join() for t in threads]
    files = list((tmp_path / "ziel").iterdir())
    assert len(files) == 20
    assert sorted(f.read_bytes() for f in files) == sorted(f"inhalt {i}".encode() for i in range(20))


def test_undo_refuses_when_file_was_replaced(env):
    api = make_api(env)
    text_pdf(env["inbox"] / "a.pdf", ["Sparkasse", "Kontoauszug Girokonto vom 01.11.2026", "Kontoauszug"])
    assert wait_for(lambda: api.pipeline.overview()["total"] == 1 and api.pipeline.overview()["working"] == 0)
    item = (api.batch("inbox")["data"] or [api.next_single("inbox")["data"]])[0]
    dst = Path(api.confirm(item["id"])["data"]["dst"])
    entry = api.history_view()["data"]["days"][0]["entries"][0]
    dst.write_bytes(b"ganz anderes Dokument")  # Nutzer hat die Datei ersetzt
    r = api.undo(entry["id"])
    assert not r["ok"] and "verändert" in r["error"]
    assert dst.read_bytes() == b"ganz anderes Dokument"
    api.shutdown()


def test_nested_folders_rejected(env):
    from app.api import Api
    api = Api()
    r = api.finish_setup(str(env["lib"] / "Scans"), str(env["lib"]), "direct")
    assert not r["ok"] and "getrennte" in r["error"]


def test_duplicate_goes_to_own_trash_and_can_be_restored(env):
    api = make_api(env)
    src = env["lib"] / "Finanzen" / "Bank" / "2026-09 Kontoauszug.pdf"
    assert wait_for(lambda: api.dup.known_sha(src) is not None, timeout=20)
    shutil.copy(src, env["inbox"] / "doppelt.pdf")
    assert wait_for(lambda: api.pipeline.overview()["total"] == 1 and api.pipeline.overview()["working"] == 0)
    item = api.next_single("inbox")["data"]
    assert item["stage"] == "duplicate"
    assert api.dup_trash(item["id"])["ok"]
    assert not (env["inbox"] / "doppelt.pdf").exists()
    entry = api.history_view()["data"]["days"][0]["entries"][0]
    assert entry["undoable"]
    api.pipeline.stop()  # Poller anhalten, damit die Datei nicht sofort neu erkannt wird
    assert api.undo(entry["id"])["ok"]
    assert (env["inbox"] / "doppelt.pdf").exists()


def test_image_keeps_real_extension_if_conversion_fails(env, monkeypatch):
    api = make_api(env)
    from PIL import Image
    Image.new("RGB", (400, 300), "white").save(env["inbox"] / "foto.jpg")
    assert wait_for(lambda: api.pipeline.overview()["total"] == 1 and api.pipeline.overview()["working"] == 0)
    item = (api.batch("inbox")["data"] or [api.next_single("inbox")["data"]])[0]
    monkeypatch.setattr("app.docs.ocr.make_searchable_pdf", lambda s, d: (_ for _ in ()).throw(RuntimeError("x")))
    dst = Path(api.confirm(item["id"])["data"]["dst"])
    assert dst.suffix == ".jpg"
    assert dst.read_bytes()[:2] == b"\xff\xd8"
    api.shutdown()


def test_double_confirm_is_rejected(env):
    api = make_api(env)
    text_pdf(env["inbox"] / "b.pdf", ["Sparkasse", "Kontoauszug Girokonto vom 02.11.2026", "Kontoauszug"])
    assert wait_for(lambda: api.pipeline.overview()["total"] == 1 and api.pipeline.overview()["working"] == 0)
    item = (api.batch("inbox")["data"] or [api.next_single("inbox")["data"]])[0]
    assert api.confirm(item["id"])["ok"]
    assert not api.confirm(item["id"])["ok"]
    assert len(list((env["lib"] / "Finanzen" / "Bank").glob("*.pdf"))) == 2
    api.shutdown()


def test_reorg_skips_photos_and_unbackupable_files(env, monkeypatch):
    from PIL import Image
    api = make_api(env)
    lib = env["lib"]
    # Kamerafoto (mit Brennweite im EXIF) – darf nicht angefasst werden
    photo = lib / "Urlaub.jpg"
    img = Image.new("RGB", (1200, 900), "skyblue")
    exif = Image.Exif()
    exif.get_ifd(0x8769)[37386] = 50.0
    img.save(photo, exif=exif.tobytes())
    # Datei, die sich nicht sichern lässt (wie eine iCloud-Datei, die gerade nicht lädt)
    stuck = lib / "Wohnen" / "Strom & Gas" / "haengt.pdf"
    text_pdf(stuck, ["Stadtwerke", "Stromabrechnung vom 01.05.2026"])
    import shutil as _sh
    real_copy = _sh.copy2

    def flaky(src, dst, *a, **k):
        if str(src).endswith("haengt.pdf"):
            raise OSError(5, "Zugriff verweigert")
        return real_copy(src, dst, *a, **k)
    monkeypatch.setattr("app.core.reorg.shutil.copy2", flaky)
    monkeypatch.setattr("app.core.reorg.time.sleep", lambda s: None)

    assert api.library_info(str(lib))["data"]["count"] == 2  # Foto zählt nicht
    assert api.reorg_start("neu")["ok"]
    assert wait_for(lambda: api.reorganizer.state.get("phase") in ("structure_review", "error"), timeout=120)
    assert api.reorganizer.state["phase"] == "structure_review", api.reorganizer.state
    st = api.reorg_structure()["data"]
    assert st["skipped_count"] == 1 and st["skipped"][0]["rel"].endswith("haengt.pdf")
    docs = [d["path"] for d in api.reorganizer.state["docs"]]
    assert str(photo) not in docs and str(stuck) not in docs
    api.reorg_apply(st["folders"])
    assert wait_for(lambda: api.pipeline.overview("reorg")["working"] == 0, timeout=60)
    srcs = {i["src"] for i in api.pipeline.items.values()}
    assert str(stuck) not in srcs and str(photo) not in srcs
    api.shutdown()


def test_backup_error_message_is_shown(env, monkeypatch):
    api = make_api(env)
    monkeypatch.setattr("app.core.reorg.shutil.disk_usage", lambda p: type("U", (), {"free": 1000})())
    api.reorg_start("neu")
    assert wait_for(lambda: api.reorganizer.state.get("phase") == "error", timeout=30)
    assert "frei sind nur" in api.reorganizer.state["error"]
    api.shutdown()


def test_hint_changes_suggestion_and_is_remembered(env):
    api = make_api(env)
    text_pdf(env["inbox"] / "brief.pdf", ["Sehr geehrte Damen und Herren", "anbei die Unterlagen vom 05.10.2026",
                                          "Ihr Bankberater"])
    assert wait_for(lambda: api.pipeline.overview()["total"] == 1 and api.pipeline.overview()["working"] == 0)
    item = (api.batch("inbox")["data"] or [api.next_single("inbox")["data"]])[0]
    assert api.give_hint(item["id"], "Das gehört zur Bank")["ok"]
    assert wait_for(lambda: api.pipeline.overview()["working"] == 0)
    again = api.item(item["id"])["data"]
    assert again["suggestion"]["folder"] == "Finanzen/Bank"
    assert again["hint"] == "Das gehört zur Bank"
    hv = api.hints_view()["data"]
    assert hv["hints"][0]["text"] == "Das gehört zur Bank" and hv["hints"][0]["scope"] == "aehnlich"
    # ähnliches Dokument bekommt den Hinweis automatisch mit, ein fremdes nicht
    assert "Das gehört zur Bank" in api.hints.relevant("Sehr geehrte Damen und Herren anbei die Unterlagen Bankberater")
    assert api.hints.relevant("Rezept Apotheke Ibuprofen 400") == []
    # Regel für alle Dokumente
    rule = api.hint_add_rule("Rechnungen von Amazon gehören zu Einkäufe")["data"]
    assert "Rechnungen von Amazon gehören zu Einkäufe" in api.hints.relevant("irgendwas völlig anderes")
    api.hint_update(rule["id"], "Amazon → Einkäufe", None)
    api.hint_delete(rule["id"])
    assert len(api.hints_view()["data"]["hints"]) == 1
    api.shutdown()


def test_not_a_document_is_never_proposed_again(env):
    from PIL import Image
    api = make_api(env)
    Image.new("RGB", (1200, 900), "orange").save(env["inbox"] / "katze.jpg")
    assert wait_for(lambda: api.pipeline.overview()["total"] == 1 and api.pipeline.overview()["working"] == 0)
    item = (api.batch("inbox")["data"] or [api.next_single("inbox")["data"]])[0]
    assert api.not_document(item["id"])["ok"]
    assert (env["inbox"] / "katze.jpg").exists()  # bleibt liegen
    import time as _t
    _t.sleep(2)
    assert api.pipeline.overview()["total"] == 0
    # gleiche Datei unter anderem Namen wird ebenfalls übergangen
    shutil.copy(env["inbox"] / "katze.jpg", env["inbox"] / "katze2.jpg")
    _t.sleep(4)
    assert api.pipeline.overview()["total"] == 0
    # im Verlauf zurücknehmen → wird wieder vorgeschlagen
    entry = next(e for d in api.history_view()["data"]["days"] for e in d["entries"] if e["action"] == "ignore")
    assert entry["undoable"]
    assert api.undo(entry["id"])["ok"]
    assert wait_for(lambda: api.pipeline.overview()["total"] >= 1, timeout=20)
    api.shutdown()


def _entgelt(path, monat):
    text_pdf(path, ["Musterfirma GmbH", f"Entgeltnachweis für {monat} 2026",
                    "Gehalt brutto 3.500,00 EUR", "Lohnsteuer Sozialabgaben Auszahlung"])


def test_correction_into_new_subfolder_is_learned_and_pending_ones_rechecked(env):
    (env["lib"] / "Arbeit" / "Gehalt").mkdir(parents=True)
    api = make_api(env)
    _entgelt(env["inbox"] / "e1.pdf", "September")
    _entgelt(env["inbox"] / "e2.pdf", "Oktober")
    assert wait_for(lambda: api.pipeline.overview()["total"] == 2 and api.pipeline.overview()["working"] == 0)
    items = sorted(api.pipeline.items.values(), key=lambda i: i["name"])
    assert all(i["suggestion"]["folder"] == "Arbeit/Gehalt" for i in items)
    assert items[0]["suggestion"]["reason"]  # Begründung vorhanden
    res = api.confirm(items[0]["id"], "Arbeit/Gehalt/Entgeltnachweise", "2026-09 Entgeltnachweis")["data"]
    assert res["rechecked"] == 1
    assert wait_for(lambda: api.pipeline.overview()["working"] == 0)
    second = api.item(items[1]["id"])["data"]
    assert second["suggestion"]["folder"] == "Arbeit/Gehalt/Entgeltnachweise"
    mem = api.memory.entries[-1]
    assert mem["corrected"] and mem["ai_folder"] == "Arbeit/Gehalt" and mem["ai_reason"]
    entry = api.history.get(api.history_view()["data"]["days"][0]["entries"][0]["id"])
    assert entry["info"]["corrected"] and entry["info"]["ai_folder"] == "Arbeit/Gehalt"
    api.shutdown()


def test_new_subfolder_during_reorg_is_allowed_and_kept(env):
    api = make_api(env)
    lib = env["lib"]
    (lib / "Alt").mkdir()
    _entgelt(lib / "Alt" / "a.pdf", "Juli")
    _entgelt(lib / "Alt" / "b.pdf", "August")
    assert api.reorg_start("neu")["ok"]
    assert wait_for(lambda: api.reorganizer.state.get("phase") in ("structure_review", "error"), timeout=120)
    folders = api.reorg_structure()["data"]["folders"]
    assert any(f["path"] == "Arbeit/Gehalt" for f in folders)
    api.reorg_apply(folders)
    assert wait_for(lambda: api.pipeline.overview("reorg")["working"] == 0 and
                    api.pipeline.overview("reorg")["total"] >= 2, timeout=60)
    reorg_items = sorted([i for i in api.pipeline.items.values() if i["origin"] == "reorg"
                          and "Alt" in i["src"]], key=lambda i: i["name"])
    api.confirm(reorg_items[0]["id"], "Arbeit/Gehalt/Entgeltnachweise", "2026-07 Entgeltnachweis")
    assert "Arbeit/Gehalt/Entgeltnachweise" in api.pipeline.reorg_folders
    assert any(f["path"] == "Arbeit/Gehalt/Entgeltnachweise" for f in api.reorganizer.state["structure"])
    assert wait_for(lambda: api.pipeline.overview("reorg")["working"] == 0)
    assert api.item(reorg_items[1]["id"])["data"]["suggestion"]["folder"] == "Arbeit/Gehalt/Entgeltnachweise"
    assert any(f["path"] == "Arbeit/Gehalt/Entgeltnachweise" for f in api.folders("reorg")["data"])
    api.shutdown()


def test_queue_with_suggestions_survives_restart(env):
    api = make_api(env)
    _entgelt(env["inbox"] / "e1.pdf", "September")
    text_pdf(env["inbox"] / "k.pdf", ["Sparkasse", "Kontoauszug Girokonto vom 01.10.2026", "Kontoauszug"])
    assert wait_for(lambda: api.pipeline.overview()["total"] == 2 and api.pipeline.overview()["working"] == 0)
    before = {i["src"]: i["suggestion"]["folder"] for i in api.pipeline.items.values()}
    api.pipeline.skip(next(iter(api.pipeline.items)))
    api.shutdown()  # speichert die Warteschlange

    from app.api import Api
    api2 = Api()
    calls = []
    orig = api2.ai.chat_json
    api2.ai.chat_json = lambda *a, **k: calls.append(1) or orig(*a, **k)
    after = {i["src"]: (i["status"], i["suggestion"]["folder"]) for i in api2.pipeline.items.values()}
    assert {k: v[1] for k, v in after.items()} == before
    assert all(v[0] == "ready" for v in after.values())
    assert any(i["skip"] for i in api2.pipeline.items.values())
    api2.start_background()
    import time as _t
    _t.sleep(2)
    assert calls == []  # nichts neu berechnet
    item = next(iter(api2.pipeline.items.values()))
    assert api2.confirm(item["id"])["ok"]
    assert api2.memory.entries[-1]["text"]  # Text aus dem Zwischenspeicher wiederhergestellt
    api2.shutdown()


def test_reorg_pause_restart_resume_backup(env, monkeypatch):
    lib = env["lib"]
    (lib / "Alt").mkdir()
    for i in range(12):
        text_pdf(lib / "Alt" / f"d{i}.pdf", ["Stadtwerke", f"Stromabrechnung Nr {i} vom 01.0{1 + i % 9}.2026"])
    api = make_api(env)
    import shutil as _sh
    import time as _t
    real = _sh.copy2
    copied = []

    def slow(src, dst, *a, **k):
        if str(src).endswith(".pdf"):
            _t.sleep(0.15)
            copied.append(str(src))
        return real(src, dst, *a, **k)
    monkeypatch.setattr("app.core.reorg.shutil.copy2", slow)
    api.reorg_start("neu")
    assert wait_for(lambda: len(copied) >= 4, timeout=30)
    api.reorg_pause()
    assert wait_for(lambda: api.reorganizer.state.get("phase") == "paused", timeout=30)
    assert api.reorganizer.state["paused_phase"] == "backup"
    n_first = len(api.reorganizer.state["backed_up"])
    assert 0 < n_first < 13
    api.shutdown()

    from app.api import Api
    api2 = Api()  # „Neustart nach Update“
    assert api2.reorganizer.state["phase"] == "paused"
    api2.start_background()
    copied.clear()
    api2.reorg_resume()
    assert wait_for(lambda: api2.reorganizer.state.get("phase") in ("structure_review", "error"), timeout=120)
    assert api2.reorganizer.state["phase"] == "structure_review", api2.reorganizer.state
    assert len(copied) == 13 - n_first  # bereits gesicherte Dateien wurden nicht erneut kopiert
    backup = Path(api2.reorganizer.state["backup"]["path"])
    assert len(list(backup.rglob("*.pdf"))) == 13
    # Strukturentwurf überlebt einen Neustart
    folders = api2.reorg_structure()["data"]["folders"] + [{"path": "Testordner", "scheme": "", "example": ""}]
    api2.reorg_save_structure(folders)
    api2.shutdown()
    api3 = Api()
    assert any(f["path"] == "Testordner" for f in api3.reorg_structure()["data"]["folders"])
    api3.shutdown()


def test_restart_during_reading_resumes(env, monkeypatch):
    lib = env["lib"]
    (lib / "Alt").mkdir()
    for i in range(8):
        text_pdf(lib / "Alt" / f"r{i}.pdf", ["Finanzamt", f"Steuerbescheid {i} vom 01.02.2026"])
    api = make_api(env)
    from app.docs import reader as rd
    real = rd.read_document
    seen = []

    def slow(p, *a, **k):
        import time as _t
        _t.sleep(0.2)
        seen.append(str(p))
        return real(p, *a, **k)
    monkeypatch.setattr("app.core.reorg.reader.read_document", slow)
    api.reorg_start("neu")
    assert wait_for(lambda: len(seen) >= 3, timeout=60)
    api.reorg_pause()
    assert wait_for(lambda: api.reorganizer.state.get("phase") == "paused", timeout=30)
    assert api.reorganizer.state["paused_phase"] == "reading"
    done_first = len(api.reorganizer.state.get("docs_partial", []))
    api.shutdown()
    from app.api import Api
    api2 = Api()
    seen.clear()
    api2.reorg_resume()
    assert wait_for(lambda: api2.reorganizer.state.get("phase") == "structure_review", timeout=120)
    assert len(seen) == 9 - done_first
    assert len(api2.reorganizer.state["docs"]) == 9
    api2.shutdown()


def test_updater_detects_downloads_and_verifies(env, monkeypatch):
    from app.core import updater as up
    payload = b"MZ" + b"x" * 5000

    class Resp:
        def __init__(self, data=None, body=b""):
            self._data, self._body = data, body
            self.headers = {"Content-Length": str(len(body))}
        def raise_for_status(self): pass
        def json(self): return self._data
        def iter_content(self, n):
            for i in range(0, len(self._body), n):
                yield self._body[i:i + n]
        def __enter__(self): return self
        def __exit__(self, *a): return False

    release = {"tag_name": "v9.9.9", "body": "Neue Funktion: Suche\n\nCo-Authored-By: X\n**Installation:** …",
               "assets": [{"name": "Ordnungsliebe-Setup.exe", "size": len(payload),
                           "digest": "sha256:" + __import__("hashlib").sha256(payload).hexdigest(),
                           "browser_download_url": "https://example.invalid/setup.exe"}]}
    monkeypatch.setattr(up.requests, "get",
                        lambda url, **k: Resp(data=release) if "api.github.com" in url else Resp(body=payload))
    api = make_api(env)
    st = api.update_check()["data"]
    assert st["available"] and st["version"] == "9.9.9"
    assert st["notes"] == ["Neue Funktion: Suche"]
    assert api.update_download()["ok"]
    assert wait_for(lambda: api.updater.state == "ready", timeout=10)
    assert api.updater.file.read_bytes() == payload
    r = api.update_install()  # Testumgebung ist keine installierte Windows-Version
    assert not r["ok"]
    api.shutdown()


def _one_item(api):
    assert wait_for(lambda: api.pipeline.overview()["total"] == 1 and api.pipeline.overview()["working"] == 0)
    items = api.batch("inbox")["data"] or [api.next_single("inbox")["data"]]
    return items[0]


def test_deadlines_detected_listed_done_and_calendar_file(env, monkeypatch):
    import datetime as dt
    monkeypatch.setenv("ORDNUNGSLIEBE_NO_OPEN", "1")
    api = make_api(env)
    due = dt.date.today() + dt.timedelta(days=10)
    text_pdf(env["inbox"] / "rechnung.pdf", ["Stadtwerke Bamberg", "Stromabrechnung vom 02.11.2026",
                                             f"Der Betrag ist zahlbar bis {due.strftime('%d.%m.%Y')}."])
    item = _one_item(api)
    s = item["suggestion"]
    assert s["deadlines"] == [{"date": due.isoformat(), "what": "Frist aus dem Dokument"}]
    # Nutzer ändert den Text der Frist in der Prüfung
    res = api.confirm(item["id"], None, None, {"deadlines": [{"date": due.isoformat(), "what": "Strom bezahlen"}]})
    assert res["ok"], res
    dl = api.deadlines()["data"]
    assert len(dl) == 1 and dl[0]["what"] == "Strom bezahlen" and dl[0]["days"] == 10
    assert dl[0]["path"] == res["data"]["dst"]

    path = Path(api.deadline_ics([dl[0]["id"]])["data"])
    ics = path.read_bytes().decode("utf-8")
    assert "BEGIN:VEVENT" in ics and f"DTSTART;VALUE=DATE:{due.strftime('%Y%m%d')}" in ics
    assert "SUMMARY:Strom bezahlen" in ics and "TRIGGER:-P2D" in ics
    assert all(len(line.encode()) <= 75 for line in ics.split("\r\n"))

    assert api.deadline_done(dl[0]["id"])["ok"]
    assert api.deadlines()["data"] == []
    assert len(api.deadlines(True)["data"]) == 1
    # Datei wird zurückgenommen → Frist verschwindet
    api.deadline_done(dl[0]["id"], False)
    entry = api.history_view()["data"]["days"][0]["entries"][0]
    assert api.undo(entry["id"])["ok"]
    assert api.deadlines()["data"] == []
    api.shutdown()


def test_person_in_filename_and_subfolder(env):
    api = make_api(env)
    assert api.save_settings({"persons": ["Erika", " erika ", "Karl", ""]})["data"]["persons"] == ["Erika", "Karl"]
    text_pdf(env["inbox"] / "auszug.pdf", ["Sparkasse Bamberg", "Kontoauszug Nr. 11 vom 03.11.2026 für Erika Muster",
                                           "Girokonto Kontostand", "Kontoauszug"])
    item = _one_item(api)
    s = item["suggestion"]
    assert s["person"] == "Erika"
    assert s["folder"] == "Finanzen/Bank" and s["filename"] == "2026-11 Kontoauszug – Erika.pdf"
    # Nutzer stellt auf Karl um
    r = api.set_person(item["id"], "Karl", s["folder"], s["filename"])["data"]
    assert r["filename"] == "2026-11 Kontoauszug – Karl.pdf"
    res = api.confirm(item["id"], r["folder"], r["filename"], {"person": "Karl"})["data"]
    assert Path(res["dst"]).name == "2026-11 Kontoauszug – Karl.pdf"
    # Gedächtnis lernt den Dateinamen ohne Person, das ist keine Korrektur
    m = api.memory.similar("Kontoauszug Girokonto Sparkasse")[0]
    assert m["filename"] == "2026-11 Kontoauszug.pdf" and not m["corrected"]
    meta = api.docmeta.find_path(res["dst"])[1]
    assert meta["person"] == "Karl"

    api.save_settings({"person_mode": "unterordner"})
    text_pdf(env["inbox"] / "auszug2.pdf", ["Sparkasse Bamberg", "Kontoauszug Nr. 12 vom 01.12.2026 für Erika",
                                            "Girokonto Kontostand", "Kontoauszug"])
    item = _one_item(api)
    s = item["suggestion"]
    assert s["folder"] == "Finanzen/Bank/Erika" and s["filename"] == "2026-12 Kontoauszug.pdf"
    res = api.confirm(item["id"])["data"]
    assert Path(res["dst"]).parent == env["lib"] / "Finanzen" / "Bank" / "Erika"
    mems = [e for e in api.memory.entries if e["filename"].startswith("2026-12")]
    assert mems and mems[0]["folder"] == "Finanzen/Bank" and not mems[0]["corrected"]
    api.shutdown()


def test_search_index_and_collections(env, monkeypatch):
    import pymupdf as _pm
    monkeypatch.setenv("ORDNUNGSLIEBE_EXPORT", str(env["tmp"] / "export"))
    (env["tmp"] / "export").mkdir()
    api = make_api(env)
    # Bestand wird indiziert (auch ungelesene Dokumente)
    assert wait_for(lambda: api.search_index.count() >= 1 and not api.search_index.status["running"], timeout=30)
    hits = api.search("sparkas kontoauszug")["data"]["hits"]
    assert [h["name"] for h in hits] == ["2026-09 Kontoauszug.pdf"]
    assert "\u0002" in hits[0]["snippet"]
    assert api.search("")["data"]["hits"] == []
    assert api.search('" OR *')["ok"]  # Sonderzeichen brechen nichts

    # Neu abgelegtes Dokument ist sofort auffindbar, inkl. Steuer-Kennzeichen → Steuer-Mappe
    text_pdf(env["inbox"] / "spende.pdf", ["Tierheim Bamberg e.V.", "Zuwendungsbestätigung (Spende) vom 03.03.2026",
                                           "Betrag 50 Euro"])
    item = _one_item(api)
    assert item["suggestion"]["steuer"] is True
    dst = api.confirm(item["id"])["data"]["dst"]
    hits = api.search("Tierheim")["data"]["hits"]
    assert hits and hits[0]["path"] == dst
    cols = api.collections_list()["data"]
    assert {"id": "steuer-2026", "name": "Steuer 2026", "auto": True, "count": 1} in cols

    # Eigene Mappe: nur Verweise, Dokumente bleiben liegen
    konto = env["lib"] / "Finanzen" / "Bank" / "2026-09 Kontoauszug.pdf"
    c = api.collection_create("Antrag Wohngeld", str(konto))["data"]
    assert api.collection_add(c["id"], dst)["data"] is True
    assert api.collection_add(c["id"], dst)["data"] is False  # doppelt
    view = api.collection_view(c["id"])["data"]
    assert [i["exists"] for i in view["items"]] == [True, True]

    pdf = Path(api.collection_export(c["id"], "pdf")["data"]["path"])
    doc = _pm.open(str(pdf))
    assert doc.page_count == 3 and len(doc.get_toc()) == 3 and "Antrag Wohngeld" in doc[0].get_text()
    doc.close()
    z = Path(api.collection_export(c["id"], "zip")["data"]["path"])
    import zipfile
    assert len(zipfile.ZipFile(z).namelist()) == 2
    assert konto.exists() and Path(dst).exists()  # Originale unberührt

    # Datei wird verschoben → Mappe findet sie über die Prüfsumme wieder
    moved = env["lib"] / "Finanzen" / "Kontoauszug-verschoben.pdf"
    shutil.move(str(konto), moved)
    api._index_search()
    view = api.collection_view(c["id"])["data"]
    assert str(moved) in [i["path"] for i in view["items"]]

    assert api.collection_remove("steuer-2026", dst)["ok"]
    assert not any(x["id"] == "steuer-2026" for x in api.collections_list()["data"])
    assert api.collection_delete(c["id"])["ok"] and Path(dst).exists()
    # Öffnen nur für Dateien der Ablage
    assert not api.open_file("/etc/passwd")["ok"]
    api.shutdown()


def _skewed_scan(path, lines, angle):
    import io as _io
    from PIL import Image, ImageDraw, ImageFont
    import pymupdf as _pm
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 34)
    doc = _pm.open()
    for spec in (lines, None, lines):  # Seite 2 ist leer (Rückseite)
        img = Image.new("L", (1240, 1754), 255)
        if spec:
            d = ImageDraw.Draw(img)
            for k, line in enumerate(spec * 4):
                d.text((110, 150 + 60 * k), line, fill=0, font=font)
        else:
            d = ImageDraw.Draw(img)
            d.point([(400, 900), (401, 900), (900, 300)], fill=90)  # Staub
        img = img.rotate(angle if spec else 0, fillcolor=255, resample=Image.BICUBIC)
        buf = _io.BytesIO()
        img.save(buf, "PNG")
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=buf.getvalue())
    doc.save(str(path))
    return path


def test_scan_enhance_removes_blank_deskews_and_keeps_original(env):
    from app.docs import enhance
    from PIL import Image
    import pymupdf as _pm
    src = _skewed_scan(env["tmp"] / "schief.pdf", ["Stadtwerke Bamberg Stromabrechnung", "Abschlag Strom und Gas 80 Euro"], 2.5)
    page = _pm.open(str(src))[0]
    img = enhance._render(page, 150).convert("L")
    assert abs(enhance.skew_angle(img) + 2.5) < 0.4
    straight = img.rotate(-2.5, fillcolor=255)  # gerade gedreht
    assert abs(enhance.skew_angle(straight)) < 0.3

    api = make_api(env)
    shutil.copy(src, env["inbox"] / "Scan_0099.pdf")
    item = _one_item(api)
    res = api.confirm(item["id"])["data"]
    assert res["removed_pages"] == 1
    out = _pm.open(res["dst"])
    assert out.page_count == 2 and "Stadtwerke" in out[0].get_text()
    out.close()
    assert Path(res["dst"]).stat().st_size < src.stat().st_size
    entry = api.history_view()["data"]["days"][0]["entries"][0]
    info = api.history.get(entry["id"])["info"]
    assert info["cleaned"]["removed"] == [2] and info["cleaned"]["deskewed"] == 2
    # Original liegt unverändert bereit; Rückgängig holt es zurück
    assert Path(info["original"]).read_bytes() == src.read_bytes()
    assert api.undo(entry["id"])["ok"]
    assert (env["inbox"] / "Scan_0099.pdf").read_bytes() == src.read_bytes()
    api.shutdown()


def test_scan_enhance_can_be_switched_off_and_originals_expire(env):
    import time as _t
    import pymupdf as _pm
    api = make_api(env)
    api.save_settings({"scan_enhance": False})
    src = _skewed_scan(env["tmp"] / "s.pdf", ["Sparkasse Bamberg Kontoauszug Girokonto"], 0)
    shutil.copy(src, env["inbox"] / "Scan_1.pdf")
    item = _one_item(api)
    res = api.confirm(item["id"])["data"]
    assert res["removed_pages"] == 0 and _pm.open(res["dst"]).page_count == 3
    entry = api.history.recent(1)[0] if hasattr(api.history, "recent") else api.history.entries[-1]
    orig = Path(entry["info"]["original"])
    assert orig.exists() and api._purge_originals(30) == 0
    entry["ts"] = _t.time() - 31 * 86400
    assert api._purge_originals(30) == 1 and not orig.exists()
    api.shutdown()


def test_blank_detection_keeps_signature_and_faint_pages(env):
    import io as _io
    import pymupdf as _pm
    from PIL import Image, ImageDraw
    from app.docs import enhance

    def page_img(draw):
        img = Image.new("L", (1240, 1754), 255)
        draw(ImageDraw.Draw(img))
        buf = _io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()

    pages = [
        page_img(lambda d: [d.text((110, 150 + 40 * k), "Text " * 30, fill=0) for k in range(20)]),
        page_img(lambda d: d.line([(700, 1500), (760, 1470), (820, 1510), (900, 1480)], fill=20, width=3)),  # Unterschrift
        page_img(lambda d: d.line([(150, 800), (1000, 800)], fill=120, width=2)),  # blasse Bleistiftlinie
        page_img(lambda d: d.point([(400, 900), (900, 300)], fill=90)),  # leer mit Staub
    ]
    doc = _pm.open()
    for data in pages:
        doc.new_page(width=595, height=842).insert_image(_pm.Rect(0, 0, 595, 842), stream=data)
    texts = ["Text " * 100, "", "", ""]
    out, rep = enhance.enhance(doc, texts)
    assert rep["removed"] == [4] and out.page_count == 3
    # Ohne verlässliche Texterkennung wird nichts entfernt
    out2, rep2 = enhance.enhance(doc, ["", "", "", ""])
    assert rep2["removed"] == [] and out2.page_count == 4


def test_inventory_check_finds_tax_and_deadlines_without_moving(env):
    import datetime as dt
    lib = env["lib"]
    due = (dt.date.today() + dt.timedelta(days=20)).strftime("%d.%m.%Y")
    text_pdf(lib / "Finanzen" / "Spende Tierheim.pdf", ["Tierheim Bamberg", "Zuwendungsbestätigung Spende 50 Euro"])
    text_pdf(lib / "Wohnen" / "Strom & Gas" / "Abschlag.pdf", ["Stadtwerke", f"Abschlag zahlbar bis {due}"])
    text_pdf(lib / "Wohnen" / "Alt.pdf", ["Stadtwerke", "Rechnung zahlbar bis 01.02.2024"])
    before = sorted(str(p) for p in lib.rglob("*") if p.is_file())
    api = make_api(env)
    assert api.inspect_start()["ok"]
    assert wait_for(lambda: api.inspector.status()["phase"] == "done", timeout=60)
    st = api.inspector.status()
    assert st["total"] == 4 and st["done"] == 4 and st["found_tax"] == 1 and st["found_deadlines"] == 1
    assert sorted(str(p) for p in lib.rglob("*") if p.is_file()) == before  # nichts verschoben
    dls = api.deadlines()["data"]
    assert len(dls) == 1 and dls[0]["name"] == "Abschlag.pdf"  # alte Frist von 2024 wird nicht gezeigt
    year = str(dt.date.today().year)
    assert any(c["id"] == f"steuer-{year}" and c["count"] == 1 for c in api.collections_list()["data"])
    assert api.search("Zusammenfassung")["data"]["hits"]  # Kurzbeschreibung ist durchsuchbar
    # zweiter Lauf prüft nichts doppelt
    api.inspect_start()
    assert wait_for(lambda: api.inspector.status()["phase"] == "done", timeout=30)
    assert api.inspector.status()["found_tax"] == 0
    api.shutdown()


def test_inventory_check_pause_and_resume_after_restart(env, monkeypatch):
    lib = env["lib"]
    for i in range(12):
        text_pdf(lib / "Finanzen" / f"Brief {i}.pdf", [f"Brief Nummer {i}", "Allgemeines Schreiben ohne Frist"])
    api = make_api(env)
    orig = api.ai.chat_json

    def slow(*a, **k):
        time.sleep(0.3)
        return orig(*a, **k)
    monkeypatch.setattr(api.ai, "chat_json", slow)
    api.inspect_start()
    assert wait_for(lambda: api.inspector.status()["done"] >= 3, timeout=30)
    api.inspect_pause()
    done = api.inspector.status()["done"]
    assert api.inspector.status()["phase"] == "paused" and done < 13
    api.inspect_start()  # fortsetzen
    time.sleep(0.8)
    api.shutdown()  # Programm wird mitten drin beendet
    api2 = make_api(env)
    assert wait_for(lambda: api2.inspector.status()["phase"] == "done", timeout=60)
    assert api2.inspector.status()["done"] == 13
    assert len(api2.docmeta.all()) == 13
    api2.shutdown()


def test_refine_big_folder_moves_with_undo(env):
    lib = env["lib"]
    arbeit = lib / "Arbeit"
    arbeit.mkdir()
    for i in range(14):
        text_pdf(arbeit / f"2025-{i % 12 + 1:02d} Entgeltnachweis {i}.pdf", ["Firma Muster GmbH", f"Entgeltnachweis Monat {i}"])
    for i in range(12):
        text_pdf(arbeit / f"Arbeitsvertrag Zusatz {i}.pdf", ["Firma Muster GmbH", f"Arbeitsvertrag Änderung {i}"])
    text_pdf(arbeit / "Kantine.pdf", ["Speiseplan der Kantine"])
    api = make_api(env)
    cands = api.refine_candidates()["data"]["folders"]
    assert cands[0]["folder"] == "Arbeit" and cands[0]["count"] == 27
    assert api.refine_start("Arbeit")["ok"]
    assert wait_for(lambda: api.refiner.status()["phase"] == "review", timeout=60), api.refiner.status()
    prop = api.refine_proposal()["data"]
    subs = {s["name"]: s for s in prop["subfolders"]}
    assert set(subs) == {"Entgeltnachweise", "Vertraege"}
    assert len(subs["Entgeltnachweise"]["docs"]) == 14 and [d["name"] for d in prop["stay"]] == ["Kantine.pdf"]
    one_contract = subs["Vertraege"]["docs"][0]["i"]
    r = api.refine_apply([{"name": "Vertraege", "new_name": "Vertrag & Zusätze"}, {"name": "Entgeltnachweise", "new_name": "Entgeltnachweise"}],
                         {str(one_contract): ""})
    assert r["ok"], r
    assert wait_for(lambda: api.refiner.status()["phase"] == "done", timeout=60)
    assert api.refiner.status()["moved"] == 25
    assert len(list((arbeit / "Entgeltnachweise").glob("*.pdf"))) == 14
    assert len(list((arbeit / "Vertrag & Zusaetze").glob("*.pdf"))) == 11
    assert len(list(arbeit.glob("*.pdf"))) == 2
    # Lernen: ein neuer Entgeltnachweis landet im Unterordner
    m = api.memory.similar("Firma Muster GmbH Entgeltnachweis Monat 99")[0]
    assert m["folder"] == "Arbeit/Entgeltnachweise"
    grp = [g for g in api.history_view()["data"]["reorgs"] if g["kind"] == "feinschliff"][0]
    assert grp["count"] == 25 and grp["folder"] == "Arbeit"
    u = api.undo_reorg(grp["id"])["data"]
    assert u["ok"] == 25 and u["failed"] == 0
    assert len(list(arbeit.glob("*.pdf"))) == 27 and not (arbeit / "Entgeltnachweise").exists()
    api.shutdown()
