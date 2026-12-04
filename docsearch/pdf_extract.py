"""Extract a reviewable RXCatalog draft from an equipment PDF."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from time import monotonic
import unicodedata

from ge_mr_planning import matches_manual, profile_rows
from model_tables import read_model_tables

TAXONOMY = Path(__file__).resolve().parents[1] / "data" / "rxcatalog_attributes.json"
MAX_BYTES = 25 * 1024 * 1024
MAX_PAGES = 2000  # embedded text is cheap (a 563-page manual reads in ~1.6 s)
MAX_OCR_PAGES = 300  # OCR is the slow step, so longer PDFs use embedded text only
NUM = r"\d+(?:,\d{3})*(?:\.\d+)?"
BOUND = r"(?:<=|>=|≤|≥|<|>)"
SIGNED_NUM = rf"[-−+]?{NUM}"
UNIT = r"(?:°[CF]|%|[A-Za-zµμΩ]+(?:/[A-Za-z]+)?)"
TOLERANCE = r"(?:±|\+/-)"
OPTIONS = rf"{NUM}(?:\s*/\s*{NUM})+"
WORD_OPERATORS = {
    "less than or equal to": "<=", "greater than or equal to": ">=",
    "no more than": "<=", "no less than": ">=", "at most": "<=", "at least": ">=",
    "less than": "<", "greater than": ">",
}
WORD_BOUND = "|".join(WORD_OPERATORS)
POWER = rf"{NUM}\s*(?:kVA|kW|VA|W)\b"
RANGE = rf"{NUM}\s*(?:[-–—]|to)\s*{NUM}"
TEMPERATURE = rf"{NUM}\s*°?\s*[CF]\s*{TOLERANCE}\s*{NUM}\s*°?\s*[CF]"
DEGREES_RANGE = rf"[-−]?{NUM}\s*°?\s*(?:to|[–—])\s*[-−]?{NUM}\s*°\s*[CF]"

# Match nearby labels plus the value and unit. Require cooling context on shared terms.
# Values omitted by these rules stay absent from the import draft.
LABEL_RULES = (
    ("Standby/idle load", rf"\bstand\s*by\s+power\s*[: ]+((?:{BOUND}\s*)?{POWER})", ""),
    ("Peak operating load", rf"\bmomentary power\s*[: ]+((?:{BOUND}\s*)?{POWER})", ""),
    ("Maximum phase voltage imbalance", rf"((?:{BOUND}\s*)?{NUM}\s*%)\s*maximum difference between phases", "power requirements"),
    ("Maximum source impedance", rf"line imped[ae]nce\s*[: ]+((?:{BOUND}\s*)?{NUM}\s*mohms?)", ""),
    ("Voltage value(s) with tolerance", rf"\b({NUM}\s*VAC\s*(?:±|\+/-)\s*{NUM}\s*%)\s+for all line and load conditions", "power requirements"),
    ("Flow rate (L/min or GPM)", rf"\bflow rate\s*:\s*({RANGE}\s*(?:GPM|L/min))", "chilled water"),
    ("Flow rate required (L/min or GPM)", rf"\bflow rate\s*:\s*({RANGE}\s*(?:GPM|L/min))", "chilled water"),
    ("Maximum inlet pressure", rf"water pressure\s*(?:maximum|max\.?)[ :]*((?:{BOUND}\s*)?{NUM}\s*(?:PSI|bar))", "chilled water"),
    ("Maximum pressure (PSI or bar)", rf"water pressure\s*(?:maximum|max\.?)[ :]*((?:{BOUND}\s*)?{NUM}\s*(?:PSI|bar))", "chilled water"),
    ("Heat load — peak/operating", rf"\b(?:BTU discharge to the water|heat load to water)\s*[: ]+({NUM}\s*(?:BTU/HR|kW))", "chilled water"),
    ("pH range", rf"\b(?:acidity range|pH range)\s*[: ]*({NUM}\s*(?:pH\s*)?to\s*{NUM}\s*pH)", "chilled water"),
    ("Particulate matter size limit", rf"\b(?:filtration|tliration)\s*[: ]+((?:{BOUND}\s*)?{NUM}\s*[µμu]m)", "chilled water"),
    ("Filtered water", rf"\b(?:filtration|tliration)\s*[: ]+({NUM}\s*[µμu]m)", "chilled water"),
    ("Inlet temperature range", rf"\bwater temperature\s*:\s*({TEMPERATURE})", "chilled water"),
    ("Water temperature range", rf"\bwater temperature\s*:\s*({TEMPERATURE})", "chilled water"),
    ("Operating range (min-max in °C", rf"operating temperature\s*:\s*({DEGREES_RANGE})", ""),
    ("Storage/transport temperature range", rf"storage temperature\s*:\s*({DEGREES_RANGE})", ""),
    ("Operating range (min-max in % RH", rf"relative humidity[, ]+operating\s*:\s*({RANGE}\s*%)", ""),
    ("Storage/transport humidity range", rf"relative humidity[, ]+storage\s*:\s*({RANGE}\s*%)", ""),
)


class ExtractionError(ValueError):
    """The PDF or local extraction tools could not be used."""


def command(*args, timeout=55):
    try:
        return subprocess.run(args, check=True, capture_output=True, timeout=timeout,
                              env={**os.environ, "OMP_THREAD_LIMIT": "1"}).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ExtractionError("A PDF page could not be read or OCR did not finish.") from exc


def read_pages(pdf, scratch):
    """Read text in page order, using local OCR for pages without useful text.

    Args:
        pdf: Path to the PDF on disk.
        scratch: Directory for temporary page images.

    Returns:
        A list of ``(page_number, text, method)`` tuples, where ``method`` is
        ``"embedded"``, ``"ocr"``, or ``"skipped"``. ``"skipped"`` means a page
        had too little embedded text to trust (under 80 letters and digits) and
        OCR was not run because the PDF is longer than ``MAX_OCR_PAGES``; its
        embedded text is still returned.

    Raises:
        ExtractionError: Missing tools, more than ``MAX_PAGES`` pages, or OCR
        that does not finish before its deadline.

    Side effects: runs Poppler and Tesseract subprocesses and writes page
    images into ``scratch``.
    """
    if not all(shutil.which(name) for name in ("pdfinfo", "pdftotext", "pdftoppm", "tesseract")):
        raise ExtractionError("Install Poppler and Tesseract to enable PDF extraction.")
    info = command("pdfinfo", str(pdf)).decode(errors="replace")
    count = re.search(r"^Pages:\s*(\d+)", info, re.M)
    if not count or not 1 <= int(count[1]) <= MAX_PAGES:
        raise ExtractionError(f"Use a PDF with at most {MAX_PAGES} pages.")
    count = int(count[1])
    text = command("pdftotext", "-layout", str(pdf), "-").decode(errors="replace")
    embedded = text.split("\f")[:count]
    embedded += [""] * (count - len(embedded))
    if count > MAX_OCR_PAGES:
        return [(page, content, "embedded" if sum(char.isalnum() for char in content) >= 80 else "skipped")
                for page, content in enumerate(embedded, 1)]

    deadline = monotonic() + max(90, count * 0.6)

    def run(*args):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ExtractionError("OCR timed out. Try a shorter PDF.")
        return command(*args, timeout=min(55, remaining))

    def read_page(item):
        page, content = item
        if sum(char.isalnum() for char in content) >= 80:
            return page, content, "embedded"
        image = scratch / f"page-{page}.pgm"
        image.write_bytes(run("pdftoppm", "-r", "165", "-gray", "-singlefile",
                              "-f", str(page), "-l", str(page), str(pdf)))
        scanned = run("tesseract", str(image), "stdout", "--psm", "3").decode(errors="replace")
        if re.search(r"maximum cable length|ceiling heights|noise levels", scanned, re.I):
            image.write_bytes(run("pdftoppm", "-r", "250", "-gray", "-singlefile",
                                  "-f", str(page), "-l", str(page), str(pdf)))
            supplemental = run("tesseract", str(image), "stdout", "--psm", "11").decode(errors="replace")
            scanned += "\n\n" + supplemental
        image.unlink()
        return page, scanned, "ocr"

    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(read_page, enumerate(embedded, 1)))


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def measurement_qualifiers(value):
    """Keep comparator tokens in evidence independently of RXCatalog's numeric preview."""
    qualifiers = []
    for part in value.split(";"):
        scope, separator, measurement = part.strip().partition(":")
        if not separator:
            measurement, scope = scope, ""
        measurement = measurement.strip()
        bound = re.fullmatch(
            rf"(?P<operator>{BOUND})\s*(?P<value>{SIGNED_NUM})\s*(?P<unit>{UNIT})"
            r"(?:\s+\([^()]+\)|\s+at\s+.+)?",
            measurement,
        )
        tolerance = re.fullmatch(
            rf"(?P<nominal>{OPTIONS}|{SIGNED_NUM})\s*(?P<unit>{UNIT})\s*(?P<operator>{TOLERANCE})"
            rf"\s*(?P<value>{NUM})\s*(?P<tolerance_unit>{UNIT})",
            measurement,
        )
        parsed = bound or tolerance
        if parsed:
            qualifier = parsed.groupdict()
            if scope:
                qualifier["scope"] = scope.strip()
            qualifiers.append(qualifier)
    return qualifiers


def on_model(page, model):
    def tokens(text):
        return re.findall(r"[a-z]+|[0-9]+", normalized(text))
    wanted = tokens(model)
    found = tokens(page)
    if wanted and any(found[i:i + len(wanted)] == wanted for i in range(len(found))):
        return True
    # A shared heading may give the family name once, e.g. "FAMILY COMPACT/ELITE PRO".
    # Only match the right-hand model when all its words appear together on that line.
    if len(wanted) >= 3:
        for left, right in re.findall(r"\b([A-Z0-9-]+[ \t]+[A-Z0-9-]+)[ \t]*/[ \t]*([A-Z0-9 \t-]+)", page):
            if tokens(left)[:1] == wanted[:1] and tokens(right)[:len(wanted) - 1] == wanted[1:]:
                return True
    return False


WEIGHT_VALUE = rf"{NUM}\s*(?:lbs?|kg)\b(?:\s*\(\s*{NUM}\s*(?:lbs?|kg)\s*\))?"


def listed_weights(raw):
    """Read weights given on the lines below a bare ``Weight:`` label.

    Datasheets often put the label on its own line and list one weight per
    configuration underneath, wrapped over several layout lines::

        Weight:                                   (right-column text)
          • Basic unit with two batteries
            installed: 17.5 lb (7.9 kg)           (right-column text)
          • Fully featured unit: 18.5 lb
            (8.4 kg)

    Only text in the label's own column counts: each line is cut at its first
    run of three or more spaces, and lines indented well past the label are
    ignored. Reading stops at the next label in the column.

    Args:
        raw: Page text from ``pdftotext -layout`` or OCR.

    Returns:
        ``(items, evidence)`` where ``items`` is a list of
        ``(configuration, weight)`` pairs (configuration may be empty), or
        ``None`` when there is no such list or any entry has no weight.
    """
    lines = raw.splitlines()
    for index, line in enumerate(lines):
        label = re.match(r"^( *)weight *:(?: *$| {3,}(?=[^\d\s<≤]))", line.expandtabs(), re.I)
        if not label:
            continue
        indent = len(label[1])
        entries, quoted = [], [re.split(r" {3,}", line.expandtabs().strip())[0]]
        for following in lines[index + 1:index + 13]:
            column = following.expandtabs()
            text = re.split(r" {3,}", column.strip())[0] if column.strip() else ""
            depth = len(column) - len(column.lstrip())
            if not text or depth > indent + 8:
                continue  # blank, or only text from a neighboring column
            bullet = re.match(r"[•●▪◦*–-]\s*", text)
            if bullet:
                entries.append(text[bullet.end():])
            elif not entries and re.match(NUM, text):
                entries.append(text)
            elif entries and depth > indent and (not re.search(WEIGHT_VALUE, entries[-1], re.I)
                                                 or text.startswith("(")):
                entries[-1] += " " + text
            else:
                break
            quoted.append(text)
        if not entries:
            return None
        items = []
        for entry in entries:
            weight = re.search(rf"^(.*?)[\s:]*({WEIGHT_VALUE})", " ".join(entry.split()), re.I)
            if not weight:
                return None
            items.append((weight[1].strip(" :"), weight[2]))
        return items, " | ".join(quoted)
    return None


def extract_values(pages, model, taxonomy):
    """Return exact schema paths and keep candidate provenance for review."""
    by_label = {entry["attribute"]: entry for entry in taxonomy}
    found = {}
    planning_rows = profile_rows(pages) if matches_manual(pages, model) else None
    comparison_tables = {}
    if planning_rows is None:
        for page, text, method in pages:
            table = read_model_tables(text, model, method)
            if table is not None:
                comparison_tables[page] = table
    identified_pages = [page for page in pages if on_model(page[1], model)]
    anchor_pages = [page[0] for page in identified_pages]
    notes = []
    if not anchor_pages and planning_rows is None and not comparison_tables:
        notes.append("The requested model was not found in readable PDF text. No values were mapped.")
    eligible_pages = set(anchor_pages)
    for number, text, _ in pages:
        # Common equipment datasheets name the model only on their cover or title line.
        # A neighboring page with a different component manual heading stays out.
        if not comparison_tables and any(0 < number - anchor <= 2 for anchor in anchor_pages) and any(re.search(pattern, text, re.I) for pattern in (
            r"\benvironmental specifications\b", r"\bphysical characteristics\b", r"^environmental\s{2,}"
        )) and not re.search(r"\b(?:UPS installation|powerware)\b", text, re.I | re.M):
            eligible_pages.add(number)
    for page, raw, method in pages:
        if planning_rows is None and page not in eligible_pages and page not in comparison_tables:
            continue

        def add(prefix, value, evidence, *, relation=None, import_text=None, continuation=None, model_column=None):
            labels = [label for label in by_label if label.startswith(prefix)]
            if len(labels) != 1:
                raise RuntimeError(f"Non-unique RXCatalog field prefix: {prefix}")
            label = labels[0]
            entry = by_label[label]
            path = (entry["category"], entry["subgroup"], label)
            item = {"path": list(path), "value": value, "evidence": " ".join(evidence.split()),
                    "page": page, "method": method}
            if relation:
                item["relation"] = relation
            if import_text:
                item["import_text"] = import_text
            if continuation:
                item["continuation_page"] = continuation
            if model_column:
                item["model_column"] = model_column
            qualifiers = measurement_qualifiers(value)
            if qualifiers:
                item["measurement_qualifiers"] = qualifiers
                if any(qualifier["operator"] in {"<", ">", "±", "+/-"} for qualifier in qualifiers):
                    notes.append("Check strict comparisons and tolerances against the source wording. "
                                 "RXCatalog Preview may simplify their numeric display.")
            choices = found.setdefault(path, {})
            choices.setdefault(normalized(value), item)

        if planning_rows is not None:
            for label, value, evidence, relation, continuation in planning_rows.get(page, ()):
                add(label, value, evidence, relation=relation, continuation=continuation)
            continue

        if page in comparison_tables:
            rows, warnings = comparison_tables[page]
            notes.extend(f"PDF page {page}: {warning}" for warning in warnings)
            for attribute, value, row_label, header, cell, header_line, row_line in rows:
                add(attribute, value, f"{header_line}\n{row_line}",
                    model_column={"header": header, "row": row_label, "cell": cell})
            continue

        def match(pattern, text=raw):
            return re.search(pattern, text, re.I)

        for label, pattern, context in LABEL_RULES:
            if context and context not in normalized(raw):
                continue
            hit = match(pattern)
            if hit:
                value = " ".join(hit[1].split())
                if label.startswith(("Inlet temperature", "Water temperature")):
                    degrees = re.findall(NUM, value)
                    scale = re.findall("[CF]", value, re.I)
                    if len(degrees) == 2 and scale:
                        value = f"{degrees[0]} ± {degrees[1]} °{scale[-1].upper()}"
                if label == "Filtered water":
                    value = "Yes — filtration " + re.sub(r"[µμu]m\b", "µm", value, flags=re.I)
                if label.startswith("Particulate"):
                    micrometers = re.search(NUM, value)[0].replace(",", "")
                    millimeters = Decimal(micrometers) / 1000
                    bound = re.match(BOUND, value)
                    operator = bound[0] if bound else "<="
                    value = f"{operator} {millimeters:f} mm ({micrometers} µm)"
                if label == "pH range":
                    value = " to ".join(re.findall(NUM, value))
                    notes.append("RXCatalog Preview may import pH as wording only. Review the numeric bounds.")
                if (label.startswith(("Maximum phase", "Maximum source", "Maximum inlet", "Maximum pressure"))
                        and not re.match(BOUND, value)):
                    value = "<= " + value
                add(label, value, hit[0])

        if match(r"\bpower requirements\b"):
            frequency = match(r"\bFREQUENCY\s*:\s*(\d{2})\s*Hz\s*(?:±|\+/-)\s*(\d+(?:\.\d+)?)\s*Hz\b")
            if frequency:
                add("Frequency value(s) with tolerance", f"{frequency[1]} Hz ± {frequency[2]} Hz", frequency[0])
            if method == "ocr" and match(r"\b(?:\d+\s*VAC|\d+\s*(?:Hz|fz))\s*\+\s*\d+"):
                notes.append(f"Review voltage and frequency tolerances on PDF page {page}. The OCR sign is ambiguous.")
            long = match(rf"\bhighest average power\s*[: ]+({POWER})")
            peak = match(rf"\bmomentary power\s*[: ]+({POWER})")
            if long and peak:
                add("Peak vs. continuous", f"{long[1]} highest average; {peak[1]} momentary",
                    f"{long[0]} | {peak[0]}")

        for label, heading, unit, tolerance_unit in (
            ("Multiple voltage options", r"POWER SUPPLY", "V", "%"),
            ("Frequency value(s) with tolerance", r"FREQUENCIES", "Hz", "Hz"),
        ):
            option = re.search(
                rf"^[ \t]*{heading}[ \t]+({OPTIONS})[ \t]*{unit}[ \t]*({TOLERANCE})"
                rf"[ \t]*({NUM})[ \t]*{tolerance_unit}(?![a-z0-9])",
                raw, re.I | re.M,
            )
            if option:
                values = re.sub(r"\s+", "", option[1])
                tolerance = f"{option[3]}%" if tolerance_unit == "%" else f"{option[3]} {tolerance_unit}"
                suffix = f"{unit} {option[2]} {tolerance}"
                separated = "; ".join(f"{number} {suffix}" for number in values.split("/"))
                add(label, f"{values} {suffix}", option[0], relation="alternative", import_text=separated)

        water = match(r"\bchilled water supply is required\b[^.]+")
        if water:
            add("Equipment cooling water required", "Yes — " + " ".join(water[0].split()), water[0])
            if method == "ocr" and not match(rf"water temperature\s*:\s*{TEMPERATURE}"):
                notes.append(f"Review water temperature and its tolerance on PDF page {page}.")
        point = match(r"water requirements to be measured at the [A-Z ]+? cabinet")
        if point:
            add("Connection point location", " ".join(point[0].split()), point[0])

        # Read the equipment row with its W / D / H table header, or separately labeled dimensions.
        dimension_table = match(r"weight\s*\|?.{0,80}?dimensions \(inches\)", normalized(raw))
        if dimension_table:
            equipment = re.search(
                rf"^([^\n]*\bmagnet with covers and patient table)\s+({NUM})\s+{NUM}\s+({NUM})\s+({NUM})\s+({NUM})[ \t]*$",
                raw, re.I | re.M)
            if equipment:
                for prefix, group, unit in (("Weight (kg", 2, "lb"), ("Width (mm", 3, "in"),
                                             ("Depth (mm", 4, "in"), ("Height (mm", 5, "in")):
                    add(prefix, equipment[group] + " " + unit, equipment[0])

        for prefix, pattern in (
            ("Height (mm", rf"height\s*:\s*({NUM}\s*(?:in(?:ches)?\b|cm\b|mm\b))"),
            ("Depth (mm", rf"depth\s*:\s*({NUM}\s*(?:in(?:ches)?\b|cm\b|mm\b))"),
            ("Width (mm", rf"width\s*:\s*({NUM}\s*(?:in(?:ches)?\b|cm\b|mm\b))"),
            ("Weight (kg", rf"weight\s*:\s*({NUM}\s*(?:lb[s]?\b|kg\b))"),
        ):
            measurement = re.search(r"^[ \t]*" + pattern, raw, re.I | re.M)
            if measurement:
                add(prefix, measurement[1], measurement[0])

        listed = listed_weights(raw)
        if listed:
            items, quote = listed
            if len(items) == 1:
                add("Weight (kg", items[0][1], quote)
            else:
                value = "; ".join(f"{name}: {weight}" if name else weight for name, weight in items)
                add("Weight (kg", value, quote, relation="alternative")
                add("Configuration variants affecting weight", value, quote, relation="alternative")

        ups = match(r"\b[A-Za-z]+\s+\d+\s+UPS\s+WITH\s+\w+\s+\(OPTION(?:AL)?\)")
        if ups:
            add("UPS (Uninterruptible Power Supply)", "Optional — " + ups[0], ups[0])

        battery = match(r"dual battery\s*:\s*capability with automatic switching")
        if battery:
            add("Battery (Internal)", "Yes — dual battery with automatic switching", battery[0])

        if match(r"\bceiling heights\b"):
            heights = []
            for name in ("exam", "control", "equipment"):
                height = match(rf"\b{name} room\s+(\d{{1,2}})\s*['’′]\s*[-—–]\s*(\d{{1,2}})[\"”″]*\s+minimum")
                if height and int(height[2]) < 12:
                    inches = int(height[1]) * 12 + int(height[2])
                    heights.append((f"{name.title()} room: >= {inches} in", height[0]))
            if len(heights) == 3:
                add("Minimum ceiling height", "; ".join(value for value, _ in heights),
                    " | ".join(quote for _, quote in heights), relation="zone")

        if match(r"\bnoise levels\b"):
            control = match(rf"control room\s*:?\s*({BOUND})\s*({NUM})")
            exam = match(r"(\d+\.\d+)\s*dB\(A\)\s+average\s*\.?\s*value")
            equipment = match(rf"equipment room\s*:?\s*({BOUND})\s*({NUM})")
            if control and exam and equipment:
                add("Noise level generated", f"Control room: {control[1]}{control[2]} dBA; examination room: "
                    f"{exam[1]} dBA average; equipment room: {equipment[1]}{equipment[2]} dBA",
                    f"{control[0]} | {exam[0]} | {equipment[0]}", relation="zone")
        if match(r"\bsystem noise level\b"):
            noise = match(
                rf"noise level produced by the system in the ([a-z ]+? room) is "
                rf"({WORD_BOUND})\s+({NUM})\s*dBA"
                rf"((?:[ \t]+at[ \t]+(?:one|{NUM})[ \t]+(?:meter|metre)s?\b"
                r"(?:[ \t]+\[[^\]\n]+\])?(?:\s+from any surface of the system)?)?)"
            )
            if noise:
                operator = WORD_OPERATORS[noise[2].lower()]
                location = " ".join(noise[4].split())
                distance = f" {location}" if location else ""
                add("Noise level generated", f"{noise[1].capitalize()}: {operator} {noise[3]} dBA{distance}", noise[0])
    draft = {}
    evidence = []
    conflicts = []
    for (category, group, label), alternatives in sorted(found.items()):
        items = list(alternatives.values())
        if len(items) > 1:
            conflicts.extend(items)
            continue
        item = items[0]
        draft.setdefault(category, {}).setdefault(group, {})[label] = item["value"]
        evidence.append(item)
    return draft, evidence, conflicts, list(dict.fromkeys(notes))


def build_import_draft(evidence, default_source=None):
    """Build Load Extraction JSON from the accepted evidence rows."""
    draft = {"attributes": {}, "locators": {}}
    if default_source:
        draft["default_source"] = default_source
    for row in evidence:
        category, group, label = row["path"]
        path = " / ".join(row["path"])
        wording = row.get("import_text", row["value"])
        value = {"text": wording, "relation": row["relation"]} if "relation" in row else wording
        draft["attributes"].setdefault(category, {}).setdefault(group, {})[label] = value
        locator = f"p. {row['page']}"
        if "continuation_page" in row:
            locator += f", continued p. {row['continuation_page']}"
        draft["locators"][path] = locator
        source = row.get("source")
        if source and source != default_source:
            draft.setdefault("sources", {})[path] = source
    return draft


def extract(pdf_bytes, model, filename=""):
    if not pdf_bytes.startswith(b"%PDF-") or len(pdf_bytes) > MAX_BYTES:
        raise ExtractionError("Choose a valid PDF under 25 MB.")
    if not model.strip() or len(model) > 120:
        raise ExtractionError("Enter the equipment model named in the PDF.")
    with tempfile.TemporaryDirectory(prefix="medequidoc-pdf-") as directory:
        scratch = Path(directory)
        pdf = scratch / "equipment.pdf"
        pdf.write_bytes(pdf_bytes)
        pages = read_pages(pdf, scratch)
    schema = json.loads(TAXONOMY.read_text(encoding="utf-8"))["attributes"]
    _, evidence, conflicts, warnings = extract_values(pages, model, schema)
    skipped = sum(method == "skipped" for _, _, method in pages)
    if skipped:
        warnings.append(f"This PDF has more than {MAX_OCR_PAGES} pages, so {skipped} page(s) with little or no embedded "
                        "text were not OCR'd. Values on scanned pages may be missing.")
    digest = hashlib.sha256(pdf_bytes).hexdigest()
    filename = Path(filename.replace("\\", "/")).name
    if filename and (not filename.lower().endswith(".pdf") or any(ord(char) < 32 for char in filename)):
        raise ExtractionError("Use a valid PDF filename.")
    source = {"file": filename, "sha256": digest} if filename else None
    if source:
        for row in evidence + conflicts:
            row["source"] = source
    return {
        "draft": build_import_draft(evidence, source),
        "evidence": evidence,
        "conflicts": conflicts,
        "warnings": warnings,
        "document": {"sha256": digest, "pages": len(pages),
                     "ocr_pages": sum(method == "ocr" for _, _, method in pages),
                     "skipped_pages": skipped, "model": model,
                     **({"file": filename} if filename else {})},
        "coverage": {"mapped": len(evidence), "taxonomy_fields": len(schema)},
    }


def combine_extractions(results):
    """Combine model-specific manuals, holding contradictory values for review."""
    by_path = {}
    for result in results:
        for row in result["evidence"] + result["conflicts"]:
            by_path.setdefault(tuple(row["path"]), []).append(row)
    evidence, conflicts = [], []
    for rows in by_path.values():
        if len({(normalized(row["value"]), row.get("relation")) for row in rows}) > 1:
            conflicts.extend(rows)
        else:
            evidence.append(rows[0])
    return {
        "draft": build_import_draft(evidence),
        "evidence": evidence,
        "conflicts": conflicts,
        "warnings": [
            f"{result['document']['file']}: {warning}"
            for result in results for warning in result["warnings"]
        ],
        "documents": [result["document"] for result in results],
        "coverage": {"mapped": len(evidence), "taxonomy_fields": results[0]["coverage"]["taxonomy_fields"]},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, nargs="+")
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    try:
        results = [extract(pdf.read_bytes(), args.model, pdf.name) for pdf in args.pdf]
        output = results[0] if len(results) == 1 else combine_extractions(results)
        print(json.dumps(output, ensure_ascii=False))
    except (ExtractionError, OSError) as exc:
        parser.exit(2, str(exc) + "\n")
