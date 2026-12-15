"""Datei- und Ordnernamen: bereinigen, eindeutig machen."""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
MAX_NAME = 80


_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss", "ẞ": "SS"})


def ascii_umlauts(text: str) -> str:
    """ä→ae, ö→oe, ü→ue, ß→ss, andere Akzente weg (é→e).

    iPhone/Mac speichern Umlaute zerlegt (u + ¨), Windows zusammengesetzt (ü). iCloud für Windows
    hält beide Schreibweisen für verschiedene Namen, legt Doppel an und bleibt beim Hochladen
    hängen. Namen, die Ordnungsliebe neu vergibt, enthalten deshalb keine Umlaute/Akzente."""
    text = unicodedata.normalize("NFC", text or "").translate(_UMLAUTS)
    if text.isascii():
        return text
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return unicodedata.normalize("NFC", text)


def fold(name: str) -> str:
    """Vergleichsschlüssel: gleich für „Steuererklärung“ (beide Schreibweisen), „Steuererklaerung“, „steuererklärung“."""
    return ascii_umlauts(name).casefold()


def clean_part(name: str, fallback: str = "Dokument", ascii: bool = True) -> str:
    """Ein einzelner Datei- oder Ordnername ohne verbotene Zeichen (Windows/iCloud-tauglich).

    ascii=False nur für reine Anzeigenamen (z. B. Personen in den Einstellungen)."""
    name = ascii_umlauts(name) if ascii else unicodedata.normalize("NFC", name or "")
    name = _BAD.sub(" ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if len(name) > MAX_NAME:
        name = name[:MAX_NAME].rstrip(" .")
    if not name:
        name = fallback
    if name.split(".")[0].strip().upper() in _RESERVED:
        name = "_" + name
    return name


MAX_LEVELS = 4  # höchstens vier Ordner-Ebenen


def clean_folder(path: str) -> str:
    """Relativer Ordnerpfad mit „/“, höchstens vier Ebenen, jede Ebene bereinigt."""
    parts = [p for p in re.split(r"[/\\]+", path or "") if p.strip()]
    parts = [clean_part(p, "Sonstiges") for p in parts][:MAX_LEVELS]
    return "/".join(parts)


def clean_filename(stem: str, suffix: str) -> str:
    stem = stem or ""
    if suffix and stem.lower().endswith(suffix.lower()):
        stem = stem[: -len(suffix)]
    return clean_part(stem) + suffix.lower()


MAX_PATH = 240


def fit_path(target: Path) -> Path:
    """Kürzt den Dateinamen, falls der ganze Pfad für Windows zu lang würde."""
    total = len(str(target))
    if total <= MAX_PATH:
        return target
    stem = target.stem[: max(12, len(target.stem) - (total - MAX_PATH))].rstrip(" .")
    return target.with_name(stem + target.suffix)


def unique_path(target: Path) -> Path:
    target = fit_path(target)
    if not target.exists():
        return target
    stem, suffix = target.stem, target.suffix
    i = 2
    while True:
        candidate = target.with_name(f"{stem} ({i}){suffix}")
        if not candidate.exists():
            return candidate
        i += 1


def _existing_dir(parent: Path, name: str) -> str:
    """Vorhandener Unterordner mit gleichem Schlüssel (andere Umlaut-Schreibweise/Großschreibung) oder name."""
    key = fold(name)
    try:
        with os.scandir(parent) as it:
            same = [e.name for e in it if fold(e.name) == key and e.is_dir()]
    except OSError:
        return name
    if not same or name in same:
        return name
    # Gibt es beide Schreibweisen schon, den Ordner vom iPhone/Mac (zerlegte Umlaute) nehmen: das ist das Original
    same.sort(key=lambda n: (n == unicodedata.normalize("NFC", n), n))
    return same[0]


def resolve_folder(root: Path, folder: str) -> str:
    """Bereinigter Ordnerpfad; Ebenen, die es schon gibt, in ihrer Schreibweise auf der Platte."""
    rel = clean_folder(folder)
    parts, current = [], root
    for part in rel.split("/") if rel else []:
        part = _existing_dir(current, part)
        parts.append(part)
        current = current / part
    return "/".join(parts)


def folder_to_path(root: Path, folder: str) -> Path:
    rel = resolve_folder(root, folder)
    return root.joinpath(*rel.split("/")) if rel else root


def same_folder(a: str, b: str) -> bool:
    return fold(a or "") == fold(b or "")


def display_folder(folder: str) -> str:
    return " › ".join(p for p in folder.split("/") if p)


# --- Personen im Haushalt ----------------------------------------------------------

PERSON_SEP = " – "


def _split_suffix(filename: str) -> tuple[str, str]:
    m = re.match(r"^(.*?)(\.[A-Za-z0-9]{1,5})?$", filename or "")
    return (m.group(1) or ""), (m.group(2) or "")


def strip_person(folder: str, filename: str, persons: list[str]) -> tuple[str, str]:
    """Entfernt einen Personennamen aus Ordner (letzte Ebene) und Dateiname (Endung „ – Name“)."""
    names = {fold(p.strip()) for p in persons if p and p.strip()}
    parts = [p for p in (folder or "").split("/") if p]
    if len(parts) > 1 and fold(parts[-1]) in names:
        parts = parts[:-1]
    stem, suffix = _split_suffix(filename)
    for name in names:
        tail = fold(PERSON_SEP) + name
        if fold(stem).endswith(tail):
            # Länge im Original bestimmen: Schlüssel und Original können verschieden lang sein (ü → ue)
            for cut in range(len(stem), -1, -1):
                if fold(stem[cut:]) == tail:
                    stem = stem[:cut].rstrip()
                    break
            break
    return "/".join(parts), stem + suffix


def apply_person(folder: str, filename: str, person: str, persons: list[str], mode: str) -> tuple[str, str]:
    """Setzt die Person je nach Einstellung in den Dateinamen oder als Unterordner (vorher alte entfernen)."""
    folder, filename = strip_person(folder, filename, persons)
    person = clean_part(person or "", "")
    if not person or mode == "merken":
        return folder, filename
    parts = [p for p in folder.split("/") if p]
    if mode == "unterordner" and parts and len(parts) < MAX_LEVELS:
        return "/".join(parts + [person]), filename
    stem, suffix = _split_suffix(filename)
    return folder, f"{stem}{PERSON_SEP}{person}{suffix}"
