"""Read labeled comparison tables without borrowing neighboring model values."""
import re
import unicodedata


MODEL_HEADER = re.compile(r"(?:models?(?: (?:name|number)s?)?|models compared)", re.I)
ATTRIBUTE_HEADER = re.compile(r"(?:specifications?|attributes?|parameters?|features?)", re.I)
VALUE = r"(?:<=|>=|<|>|≤|≥)?\s*[−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
DIMENSION = r"(?:mm|cm|m|in(?:ch(?:es)?)?|ft)"
MASS = r"(?:kg|lbs?|pounds?|g)"
RANGE = rf"{VALUE}\s*(?:[-–—]|to)\s*{VALUE}"
ROW_RULES = (
    (r"(?:overall |device )?width", "Width (mm", rf"{VALUE}\s*{DIMENSION}"),
    (r"(?:overall |device )?depth", "Depth (mm", rf"{VALUE}\s*{DIMENSION}"),
    (r"(?:overall |device )?height", "Height (mm", rf"{VALUE}\s*{DIMENSION}"),
    (r"(?:device |net )?weight", "Weight (kg", rf"{VALUE}\s*{MASS}"),
    (r"operating temperature", "Operating range (min-max in °C", rf"{RANGE}\s*°\s*[CF]"),
    (r"storage temperature", "Storage/transport temperature range", rf"{RANGE}\s*°\s*[CF]"),
    (r"operating (?:relative )?humidity", "Operating range (min-max in % RH", rf"{RANGE}\s*%(?:\s*RH)?"),
    (r"standby power", "Standby/idle load", rf"{VALUE}\s*(?:W|kW|VA|kVA)"),
)
MODEL_LIKE = re.compile(r"[a-z].*\d|\d.*[a-z]|^\d{3,}$", re.I)


def _key(text):
    text = unicodedata.normalize("NFKC", text.replace("™", "").replace("®", "")).casefold()
    return tuple(re.findall(r"[a-z0-9]+", text))


def _columns(line, pipe):
    pattern = r"[^|]+" if pipe else r"[^\s](?:[^\t ]|[ ](?=\S))*"
    return [(m.group().strip(), m.start() + len(m.group()) - len(m.group().lstrip()), m.end())
            for m in re.finditer(pattern, line.expandtabs(8)) if m.group().strip()]


def _model_headers(line):
    pipe = "|" in line
    cells = _columns(line, pipe)
    if len(cells) < 3:
        return None
    label, *models = cells
    if MODEL_HEADER.fullmatch(label[0]) or (
        ATTRIBUTE_HEADER.fullmatch(label[0]) and all(MODEL_LIKE.search(cell[0]) for cell in models)
    ):
        return pipe, cells
    return None


def _row_for_column(line, headers, index, pipe):
    if pipe:
        # A blank cell keeps its place between delimiters.
        cells = line.strip().removeprefix("|").removesuffix("|").split("|")
        if len(cells) == len(headers):
            return cells[0].strip(), cells[index].strip()
        return None
    cells = _columns(line, False)
    if len(cells) < 2 or abs(cells[0][1] - headers[0][1]) > 5:
        return None
    centers = [(start + stop) / 2 for _, start, stop in headers[1:]]
    assigned = {}
    for value, start, stop in cells[1:]:
        center = (start + stop) / 2
        distances = [abs(center - column) for column in centers]
        closest = min(range(len(centers)), key=distances.__getitem__)
        gap = min(abs(centers[closest] - other) for j, other in enumerate(centers) if j != closest)
        if distances[closest] > gap / 3 or closest + 1 in assigned:
            return None
        assigned[closest + 1] = value
    return cells[0][0], assigned.get(index, "")


def read_model_tables(text, model, method):
    """Return evidence and warnings, or None for a page without a recognized comparison."""
    lines = text.splitlines()
    headers = [(index, header) for index, line in enumerate(lines) if (header := _model_headers(line))]
    if not headers:
        # Some family sheets use configuration columns (e.g. litter widths) and
        # list the models below them. Those positions are not a unique model header.
        joined = "\n".join(lines)
        if re.search(r"\bSpecifications[ \t]{2,}[^\n]+[ \t]{2,}[^\n]+\n[^\n]*\bModel numbers?\b",
                     joined, re.I):
            return [], ["Configuration columns are separate from the model numbers. Select a variant in the source manually."]
        for line in lines:
            columns = [cell[0] for cell in _columns(line, "|" in line)]
            if len(columns) < 2:
                continue
            label, separator, first_value = columns[0].partition(":")
            values = ([first_value] if separator else []) + columns[1:]
            for row_name, _, value_pattern in ROW_RULES:
                if re.fullmatch(row_name, label.strip(), re.I) and sum(
                    bool(re.fullmatch(value_pattern, value.strip(), re.I)) for value in values
                ) > 1:
                    return [], ["This page has multiple values in the same row without a verified model header."]
        return None

    rows, warnings = [], []
    for offset, (line_index, (pipe, columns)) in enumerate(headers):
        names = [column[0] for column in columns]
        matches = [index for index, name in enumerate(names[1:], 1) if _key(name) == _key(model)]
        if len(matches) != 1:
            warnings.append("The table does not have a unique column with the exact requested model.")
            continue
        if method != "embedded":
            warnings.append("The comparison table was read by OCR. Review the model columns in the PDF.")
            continue
        selected = matches[0]
        stop = headers[offset + 1][0] if offset + 1 < len(headers) else len(lines)
        found_row = False
        for line in lines[line_index + 1:stop]:
            if not line.strip() and found_row:
                break
            if pipe and re.fullmatch(r"[ |:─━-]+", line):
                continue
            candidate = _row_for_column(line, columns, selected, pipe)
            if candidate is None:
                if found_row:
                    break
                continue
            label, cell = candidate
            label_match = re.fullmatch(r"(.+?)(?:\s*\(([^()]+)\))?\s*:?\s*", label)
            if not label_match:
                continue
            label, unit = label_match.groups()
            for row_name, attribute, value_pattern in ROW_RULES:
                if not re.fullmatch(row_name, label.strip(), re.I):
                    continue
                found_row = True
                value = f"{cell} {unit}" if unit and re.fullmatch(rf"(?:{RANGE}|{VALUE})", cell, re.I) else cell
                if re.fullmatch(value_pattern, value, re.I):
                    rows.append((attribute, value, label, names[selected], cell, lines[line_index], line))
                else:
                    warnings.append(f"The {label} cell for {names[selected]} is blank or ambiguous.")
                break
        if not found_row:
            warnings.append("No supported rows could be aligned with the selected model column.")
    return rows, warnings
