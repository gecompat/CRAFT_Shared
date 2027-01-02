"""Project visible cells from a bounded Transitional XLSX package."""

from dataclasses import dataclass
from io import BytesIO
from math import isfinite
import re
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo
from zlib import error as ZlibError


_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"
_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
_M = f"{{{_MAIN}}}"
_R = f"{{{_OFFICE}}}"
_P = f"{{{_PACKAGE}}}"
_T = f"{{{_TYPES}}}"
_WORKBOOK = "xl/workbook.xml"
_RELATIONS = "xl/_rels/workbook.xml.rels"
_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml."
_CORE = "application/vnd.openxmlformats-package.core-properties+xml"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_EXTENDED = "application/vnd.openxmlformats-officedocument.extended-properties+xml"
_REL_MIME = "application/vnd.openxmlformats-package.relationships+xml"
_TYPES_PATH = "[Content_Types].xml"
_MAX_INPUT = 8 * 1024 * 1024
_MAX_PART = 8 * 1024 * 1024
_MAX_UNPACKED = 24 * 1024 * 1024
_MAX_SHEETS = 64
_MAX_CELLS = 100_000
_MAX_TEXT = 32_767
_MAX_PROJECTED_TEXT = 4 * 1024 * 1024
_VISIBLE = (None, "0", "false")
_COORDINATE = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")
_CONSTANT_FORMULA = re.compile(r"[0-9]+(?:[+*/-][0-9]+)*")
_SHEET = re.compile(r"xl/worksheets/sheet[0-9]+\.xml")
_SIMPLE_PARTS = {
    "sharedStrings": ("xl/sharedStrings.xml", _MIME + "sharedStrings+xml"),
    "styles": ("xl/styles.xml", _MIME + "styles+xml"),
    "theme": ("xl/theme/theme1.xml", "application/vnd.openxmlformats-officedocument.theme+xml"),
}
_ROOT_PARTS = {
    _OFFICE + "/officeDocument": (_WORKBOOK, _MIME + "sheet.main+xml"),
    _PACKAGE + "/metadata/core-properties": ("docProps/core.xml", _CORE),
    _OFFICE + "/extended-properties": ("docProps/app.xml", _EXTENDED),
}


class XlsxProjectionError(ValueError):
    """Safe projection failure. The caller owns request diagnostics and references."""

    component = "xlsx"
    operation = "project_visible_literals"

    def __init__(self, category):
        self.category = category
        self.reference = uuid4().hex
        super().__init__("The spreadsheet preview could not be prepared. "
                         "Open the original using an authorized spreadsheet application. "
                         f"Reference {self.reference}.")


@dataclass(frozen=True)
class LiteralCell:
    """Original sheet identity and A1 address of a projected cell."""

    sheet_name: str
    sheet_id: int
    address: str


@dataclass(frozen=True)
class LiteralProjection:
    """Fresh workbook bytes and the original coordinates included in those bytes."""

    workbook: bytes | None
    cells: tuple[LiteralCell, ...]


@dataclass(frozen=True)
class FormulaPrintCell:
    """Position and availability of one formula result in the print projection."""

    position: LiteralCell
    stored: bool


@dataclass(frozen=True)
class FormulaPrintProjection:
    """Static print workbook and its original literal and formula coordinates."""

    workbook: bytes | None
    literals: tuple[LiteralCell, ...]
    formulas: tuple[FormulaPrintCell, ...]


def _require(condition):
    if not condition:
        raise XlsxProjectionError("unsupported_structure")


def _bounded(condition):
    if not condition:
        raise XlsxProjectionError("processing_limit")


def _read_parts(source):
    _bounded(len(source) <= _MAX_INPUT)
    with ZipFile(BytesIO(source)) as archive:
        members = archive.infolist()
        _bounded(len(members) <= 128 and sum(item.file_size for item in members) <= _MAX_UNPACKED)
        parts = {}
        folded = set()
        for item in members:
            name = item.filename
            _bounded(item.file_size <= _MAX_PART)
            _require(name == item.orig_filename and name.casefold() not in folded
                     and not item.flag_bits & 1 and item.compress_type in {ZIP_STORED, ZIP_DEFLATED}
                     and re.fullmatch(r"[A-Za-z0-9_./\[\]-]+", name)
                     and not any(piece in {"", ".", ".."} for piece in name.split("/")))
            folded.add(name.casefold())
            with archive.open(item) as stream:
                raw = stream.read(item.file_size + 1)
            _require(len(raw) == item.file_size)
            parts[name] = raw
    return parts


def _xml(parts, name, tag):
    _require(name in parts)
    raw = parts[name].decode("utf-8-sig")
    _require("\x00" not in raw and "<!DOCTYPE" not in raw and "<!ENTITY" not in raw)
    root = ET.fromstring(raw)
    _require(root.tag == tag)
    return root


def _relations(parts, name, prefix=""):
    root = _xml(parts, name, _P + "Relationships")
    relations = {}
    targets = set()
    for item in root:
        kind, key, target = (item.get(field) for field in ("Type", "Id", "Target"))
        _require(item.tag == _P + "Relationship" and not len(item)
                 and kind and key and key not in relations and target
                 and item.get("TargetMode") in {None, "Internal"})
        path = target[1:] if target.startswith("/") else prefix + target
        _require(path in parts and path not in targets)
        targets.add(path)
        relations[key] = kind, path
    return relations


def _validate_types(parts, expected):
    types = _xml(parts, _TYPES_PATH, _T + "Types")
    declared = {}
    defaults = {}
    for entry in types:
        mime = entry.get("ContentType")
        _require(mime and not len(entry))
        if entry.tag == _T + "Default":
            extension = entry.get("Extension")
            _require(extension in {"xml", "rels"} and extension not in defaults)
            _require(mime == {"xml": "application/xml", "rels": _REL_MIME}[extension])
            defaults[extension] = mime
        else:
            name = entry.get("PartName", "")
            _require(entry.tag == _T + "Override" and name.startswith("/")
                     and name[1:] in expected and name[1:] not in declared)
            declared[name[1:]] = mime
    _require(set(parts) == {*expected, _TYPES_PATH})
    for name, mime in expected.items():
        _require(declared.get(name, defaults.get(name.rsplit(".", 1)[-1])) == mime)


def _classify_parts(parts):
    expected = {"_rels/.rels": _REL_MIME, _RELATIONS: _REL_MIME}
    for kind, path in _relations(parts, "_rels/.rels").values():
        _require(kind in _ROOT_PARTS and path == _ROOT_PARTS[kind][0])
        expected[path] = _ROOT_PARTS[kind][1]
    _require(_WORKBOOK in expected)
    workbook_links = _relations(parts, _RELATIONS, "xl/")
    sheets = {}
    strings = None
    for key, (kind, path) in workbook_links.items():
        _require(kind.startswith(_OFFICE + "/"))
        suffix = kind.removeprefix(_OFFICE + "/")
        if suffix == "worksheet":
            _require(_SHEET.fullmatch(path))
            sheets[key] = path
            expected[path] = _MIME + "worksheet+xml"
        else:
            _require(suffix in _SIMPLE_PARTS and path == _SIMPLE_PARTS[suffix][0])
            expected[path] = _SIMPLE_PARTS[suffix][1]
            if suffix == "sharedStrings":
                strings = path
    _validate_types(parts, expected)
    return sheets, strings


def _integer(raw, maximum, minimum=1):
    _require(raw is not None and re.fullmatch(r"[0-9]{1,10}", raw))
    value = int(raw)
    _require(minimum <= value <= maximum)
    return value


def _address(raw):
    match = _COORDINATE.fullmatch(raw or "")
    _require(match is not None)
    letters, row = match.groups()
    column = 0
    for letter in letters:
        column = column * 26 + ord(letter) - ord("A") + 1
    _require(column <= 16_384 and int(row) <= 1_048_576)
    return column, int(row)


def _single(element, tag, *, required=False):
    found = element.findall(_M + tag)
    _require(len(found) <= 1 and (found or not required))
    return found[0] if found else None


def _sheet_specs(parts, links):
    workbook = _xml(parts, _WORKBOOK, _M + "workbook")
    sheets = _single(workbook, "sheets", required=True)
    _bounded(0 < len(sheets) <= _MAX_SHEETS)
    _require(all(child.tag in {_M + name for name in (
        "fileVersion", "workbookPr", "bookViews", "sheets", "definedNames", "calcPr"
    )} for child in workbook))
    date_options = _single(workbook, "workbookPr")
    date1904 = date_options.get("date1904") if date_options is not None else None
    _require(date1904 in (*_VISIBLE, "1", "true"))
    identifiers = set()
    names = set()
    used_links = set()
    specs = []
    for sheet in sheets:
        key, name = sheet.get(_R + "id"), sheet.get("name")
        sheet_id = _integer(sheet.get("sheetId"), 4_294_967_295)
        _require(sheet.tag == _M + "sheet" and not len(sheet) and key in links and key not in used_links
                 and name and len(name) <= 31 and not re.search(r"[\\/*?:\[\]\x00-\x1f]", name)
                 and not (name.startswith("'") or name.endswith("'"))
                 and sheet_id not in identifiers and name.casefold() not in names)
        names.add(name.casefold())
        identifiers.add(sheet_id)
        used_links.add(key)
        if sheet.get("state") in {None, "visible"}:
            specs.append((name, sheet_id, links[key]))
    _require(used_links == set(links))
    return specs, date1904 in {"1", "true"}


def _display_size(raw):
    """A missing dimension inherits the default. Ambiguous values are not visible."""
    if raw is None:
        return True
    return bool(len(raw) <= 32 and _NUMBER.fullmatch(raw) and 0 < float(raw) < 1e6)


def _column_visibility(columns, default_width):
    visible = bytearray([_display_size(default_width)]) * 16_385
    if columns is None:
        return visible
    assigned = bytearray(16_385)
    _bounded(len(columns) <= 16_384)
    for col in columns:
        lo = _integer(col.get("min"), 16_384)
        hi = _integer(col.get("max"), 16_384)
        _require(col.tag == _M + "col" and not len(col) and lo <= hi and not any(assigned[lo:hi + 1]))
        assigned[lo:hi + 1] = b"\x01" * (hi - lo + 1)
        shown = (col.get("hidden") in _VISIBLE and col.get("collapsed") in _VISIBLE
                 and col.get("style") in {None, "0"}
                 and _display_size(col.get("width", default_width)))
        visible[lo:hi + 1] = bytes([shown]) * (hi - lo + 1)
    return visible


def _text(element):
    pieces = []
    for part in element:
        if part.tag == _M + "r":
            run_text = _single(part, "t", required=True)
            _require(all(child.tag in {_M + "rPr", _M + "t"} for child in part))
            if _single(part, "rPr") is not None:
                return None
            part = run_text
        _require(part.tag == _M + "t" and not len(part))
        pieces.append(part.text or "")
    _require(not (element.find(_M + "t") is not None and len(element) != 1))
    value = "".join(pieces)
    _bounded(len(value) <= _MAX_TEXT)
    return value


def _theme_black(parts):
    path = _SIMPLE_PARTS["theme"][0]
    if path not in parts:
        return False
    theme = _xml(parts, path, _A + "theme")
    def matches(key, rgb, system):
        entries = theme.findall(f"{_A}themeElements/{_A}clrScheme/{_A}{key}")
        if len(entries) != 1 or len(entries[0]) != 1:
            return False
        color = entries[0][0]
        return not len(color) and (
            (color.tag == _A + "srgbClr" and color.attrib == {"val": rgb})
            or (color.tag == _A + "sysClr" and color.attrib == {"val": system, "lastClr": rgb})
        )

    return matches("dk1", "000000", "windowText") and matches("lt1", "FFFFFF", "window")


def _plain_font(font, parts):
    allowed = {"name", "family", "color", "sz", "scheme", "charset"}
    names = [entry.tag for entry in font]
    if (font.tag != _M + "font" or len(names) != len(set(names))
            or any(entry.tag not in {_M + name for name in allowed} or len(entry) for entry in font)):
        return False
    size = font.find(_M + "sz")
    if size is not None and size.get("val") not in {"10", "11", "12"}:
        return False
    name = font.find(_M + "name")
    if name is not None and name.get("val") not in {"Arial", "Calibri", "Aptos", "Aptos Narrow"}:
        return False
    color = font.find(_M + "color")
    return (color is None or color.attrib == {"rgb": "FF000000"}
            or (color.attrib == {"theme": "1"} and _theme_black(parts)))


def _neutral_style(parts):
    path = _SIMPLE_PARTS["styles"][0]
    if path not in parts:
        return True
    styles = _xml(parts, path, _M + "styleSheet")
    _require(all(child.tag in {_M + name for name in (
        "numFmts", "fonts", "fills", "borders", "cellStyleXfs", "cellXfs", "cellStyles",
        "dxfs", "tableStyles", "colors",
    )} for child in styles))
    custom_formats = _single(styles, "numFmts")
    if custom_formats is not None:
        identifiers = set()
        for entry in custom_formats:
            key = _integer(entry.get("numFmtId"), 65_535, minimum=164)
            _require(entry.tag == _M + "numFmt" and key not in identifiers)
            identifiers.add(key)
    groups = [_single(styles, tag, required=True)
              for tag in ("cellXfs", "cellStyleXfs", "fonts", "fills", "borders")]
    _require(all(len(group) for group in groups))
    xf, base, font, fill, border = [group[0] for group in groups]
    identifiers = {"numFmtId", "fontId", "fillId", "borderId", "xfId"}
    flags = {"pivotButton", "quotePrefix"}
    for style in (xf, base):
        if (style.tag != _M + "xf" or len(style) or set(style.attrib) - (identifiers | flags)
                or any(style.get(key, "0") != "0" for key in identifiers)
                or any(style.get(key) not in _VISIBLE for key in flags)):
            return False
    pattern = _single(fill, "patternFill")
    return (_plain_font(font, parts) and fill.tag == _M + "fill" and len(fill) == 1
            and pattern is not None and not len(pattern) and pattern.get("patternType") in {None, "none"}
            and border.tag == _M + "border" and all(not edge.attrib and not len(edge) for edge in border))


def _literal(cell, shared):
    formula = _single(cell, "f")
    if (formula is not None or cell.get("s") not in {None, "0"}
            or any(cell.get(key) is not None for key in ("cm", "vm"))):
        return None
    kind = cell.get("t", "n")
    value = _single(cell, "v")
    text = _single(cell, "is")
    _require(all(child.tag in {_M + "v", _M + "is"} for child in cell)
             and not (value is not None and text is not None)
             and (value is None or not len(value)))
    if kind == "inlineStr":
        _require(text is not None)
        plain = _text(text)
        return ("inlineStr", plain) if plain is not None else None
    _require(text is None)
    if value is None or value.text is None:
        return None
    raw = value.text
    if kind == "s":
        index = _integer(raw, len(shared) - 1, minimum=0)
        plain = _text(shared[index])
        return ("inlineStr", plain) if plain is not None else None
    if kind == "n":
        _require(len(raw) <= 64 and _NUMBER.fullmatch(raw) and isfinite(float(raw)))
        return kind, raw
    if kind == "b":
        _require(raw in {"0", "1"})
        return kind, raw
    _require(kind in {"str", "d", "e"})
    return None


def _static_formula(cell, label):
    formula = _single(cell, "f")
    if (formula is None or formula.attrib or cell.get("t", "n") != "n" or cell.get("s") not in {None, "0"}
            or any(cell.get(key) is not None for key in ("cm", "vm"))):
        return None
    expression = formula.text or ""
    if len(expression) > 128 or not _CONSTANT_FORMULA.fullmatch(expression):
        return None
    value = _single(cell, "v")
    _require(not len(formula) and all(child.tag in {_M + "f", _M + "v"} for child in cell)
             and (value is None or not len(value)))
    if value is None or not value.text:
        return ("inlineStr", label), False
    raw = value.text
    if len(raw) > 64 or not _NUMBER.fullmatch(raw) or not isfinite(float(raw)):
        return None
    return ("n", raw), True


def _source_cells(sheet, budget):
    _require(all(child.tag in {_M + name for name in (
        "sheetPr", "dimension", "sheetViews", "sheetFormatPr", "cols", "sheetData",
        "sheetProtection", "autoFilter", "mergeCells", "conditionalFormatting", "dataValidations",
        "printOptions", "pageMargins", "pageSetup", "headerFooter",
    )} for child in sheet))
    # Merged regions can attach visible content to a range whose source scope is
    # ambiguous. Multi-cell formula results can be cached in cells with no <f>.
    _require(_single(sheet, "mergeCells") is None)
    _require(sheet.find(_M + "conditionalFormatting") is None)
    auto_filter = _single(sheet, "autoFilter")
    _require(auto_filter is None or not len(auto_filter))
    properties = _single(sheet, "sheetPr")
    _require(properties is None or properties.get("filterMode") in _VISIBLE)
    sheet_format = _single(sheet, "sheetFormatPr")
    defaults = sheet_format.attrib if sheet_format is not None else {}
    columns = _column_visibility(_single(sheet, "cols"), defaults.get("defaultColWidth"))
    sheet_data = _single(sheet, "sheetData", required=True)
    previous_row = 0
    for row in sheet_data:
        number = _integer(row.get("r"), 1_048_576)
        _require(row.tag == _M + "row" and number > previous_row)
        previous_row = number
        explicit_visibility = row.get("hidden")
        style = row.get("s")
        formatting = row.get("customFormat")
        row_visible = (explicit_visibility in _VISIBLE and row.get("collapsed") in _VISIBLE
                       and style in {None, "0"}
                       and (formatting in _VISIBLE or (formatting in {"1", "true"} and style == "0"))
                       and (defaults.get("zeroHeight") in _VISIBLE or explicit_visibility is not None)
                       and _display_size(row.get("ht", defaults.get("defaultRowHeight"))))
        previous_column = 0
        for cell in row:
            budget[0] += 1
            _bounded(budget[0] <= _MAX_CELLS)
            column, cell_row = _address(cell.get("r"))
            _require(cell.tag == _M + "c" and cell_row == number and column > previous_column)
            previous_column = column
            formula = _single(cell, "f")
            _require(formula is None or (formula.get("ref") is None
                     and formula.get("t") in {None, "normal", "shared"}))
            if row_visible and columns[column]:
                yield cell


def _print_layout(sheet, missing_columns, label):
    properties = ET.Element("sheetPr")
    ET.SubElement(properties, "pageSetUpPr", fitToPage="1")
    sheet.insert(0, properties)
    columns = ET.Element("cols")
    for column in sorted(missing_columns):
        ET.SubElement(columns, "col", min=str(column), max=str(column),
                      width=str(max(22, 2 * len(label) + 4)), customWidth="1")
    sheet.insert(1, columns)
    ET.SubElement(sheet, "pageSetup", fitToWidth="1", fitToHeight="0")


def _renderable_sheet(parts, path, shared, budget, missing_label):
    sheet = _xml(parts, path, _M + "worksheet")
    output = ET.Element("worksheet", xmlns=_MAIN)
    data = ET.SubElement(output, "sheetData")
    last_row = None
    addresses = []
    formulas = []
    missing_columns = set()
    for cell in _source_cells(sheet, budget):
        formula = _static_formula(cell, missing_label) if missing_label is not None else None
        rendered = formula[0] if formula is not None else _literal(cell, shared)
        if rendered is None:
            continue
        kind, text = rendered
        budget[1] += len(text.encode("utf-8"))
        _bounded(budget[1] <= _MAX_PROJECTED_TEXT)
        address = cell.attrib["r"]
        column, row = _address(address)
        number = str(row)
        if last_row is None or last_row.get("r") != number:
            last_row = ET.SubElement(data, "row", r=number)
        target = ET.SubElement(last_row, "c", r=address, t=kind)
        if kind == "inlineStr":
            value = ET.SubElement(ET.SubElement(target, "is"), "t", {"xml:space": "preserve"})
        else:
            value = ET.SubElement(target, "v")
        value.text = text
        if formula is None:
            addresses.append(address)
        else:
            stored = formula[1]
            formulas.append((address, stored))
            if not stored:
                missing_columns.add(column)
    if missing_columns:
        _print_layout(output, missing_columns, missing_label)
    return output, addresses, formulas


def _write_workbook(sheets, date1904):
    # Use explicit namespace declarations and uncompressed ZIP members so
    # global XML registrations and platform compression builds cannot alter bytes.
    types = ET.Element("Types", xmlns=_TYPES)
    ET.SubElement(types, "Default", Extension="rels", ContentType=_REL_MIME)
    ET.SubElement(types, "Override", PartName="/" + _WORKBOOK,
                  ContentType=_MIME + "sheet.main+xml")
    root = ET.Element("Relationships", xmlns=_PACKAGE)
    ET.SubElement(root, "Relationship", Id="rId1",
                  Type=_OFFICE + "/officeDocument", Target=_WORKBOOK)
    workbook = ET.Element("workbook", {"xmlns": _MAIN, "xmlns:r": _OFFICE})
    if date1904:
        ET.SubElement(workbook, "workbookPr", date1904="1")
    entries = ET.SubElement(workbook, "sheets")
    links = ET.Element("Relationships", xmlns=_PACKAGE)
    members = {_TYPES_PATH: types, "_rels/.rels": root, _WORKBOOK: workbook, _RELATIONS: links}
    for index, (name, sheet_id, sheet) in enumerate(sheets, start=1):
        key = f"rId{index}"
        path = f"worksheets/sheet{index}.xml"
        ET.SubElement(entries, "sheet", {"name": name, "sheetId": str(sheet_id), "r:id": key})
        ET.SubElement(links, "Relationship", Id=key, Type=_OFFICE + "/worksheet", Target=path)
        ET.SubElement(types, "Override", PartName="/xl/" + path,
                      ContentType=_MIME + "worksheet+xml")
        members["xl/" + path] = sheet
    stream = BytesIO()
    total = 0
    with ZipFile(stream, "w") as archive:
        for name, element in members.items():
            data = ET.tostring(element, encoding="utf-8")
            total += len(data)
            _bounded(len(data) <= _MAX_PART and total <= _MAX_UNPACKED)
            info = ZipInfo(name)
            info.create_system = 0
            archive.writestr(info, data)
    _bounded(stream.tell() <= _MAX_INPUT)
    return stream.getvalue()


def _project(source, *, missing_label=None):
    parts = _read_parts(source)
    links, string_part = _classify_parts(parts)
    specs, date1904 = _sheet_specs(parts, links)
    if not _neutral_style(parts):
        return None, (), ()
    strings = _xml(parts, string_part, _M + "sst") if string_part else ()
    _bounded(len(strings) <= _MAX_CELLS)
    _require(all(entry.tag == _M + "si" for entry in strings))
    sheets = []
    cells = []
    formulas = []
    budget = [0, 0]
    for name, sheet_id, path in specs:
        sheet, addresses, results = _renderable_sheet(parts, path, strings, budget, missing_label)
        if addresses or results:
            sheets.append((name, sheet_id, sheet))
            cells.extend(LiteralCell(name, sheet_id, address) for address in addresses)
            formulas.extend(FormulaPrintCell(LiteralCell(name, sheet_id, address), stored)
                            for address, stored in results)
    return _write_workbook(sheets, date1904) if sheets else None, tuple(cells), tuple(formulas)


def _checked_project(source, *, missing_label=None):
    _require(type(source) is bytes and source)
    try:
        return _project(source, missing_label=missing_label)
    except (BadZipFile, ET.ParseError, UnicodeError, EOFError, OSError, RuntimeError, ZlibError):
        raise XlsxProjectionError("invalid_workbook") from None


def project_visible_literals(source: bytes) -> LiteralProjection:
    """Project already-authorized immutable bytes. This operation performs no I/O."""
    workbook, cells, _ = _checked_project(source)
    return LiteralProjection(workbook, cells)


def project_formula_print(source: bytes, *, missing_label: str) -> FormulaPrintProjection:
    """Create a formula-free print view of literals and supported stored formula results."""
    try:
        if (type(missing_label) is not str or not 1 <= len(missing_label) <= 32
                or not missing_label.strip() or not missing_label.isprintable()):
            raise XlsxProjectionError("invalid_print_label")
        return FormulaPrintProjection(*_checked_project(source, missing_label=missing_label))
    except XlsxProjectionError as error:
        error.operation = "project_formula_print"
        raise
