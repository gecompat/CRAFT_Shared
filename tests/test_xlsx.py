"""Synthetic tests for the public literal XLSX projection contract."""

from hashlib import sha256
from io import BytesIO
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from craft_shared.xlsx import FormulaPrintCell, LiteralCell, XlsxProjectionError
from craft_shared.xlsx import project_formula_print, project_visible_literals


MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"
TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml."
NEUTRAL_STYLES = f'''<styleSheet xmlns="{MAIN}">
<fonts><font><name val="Calibri"/><sz val="11"/><color rgb="FF000000"/></font></fonts>
<fills><fill><patternFill patternType="none"/></fill></fills><borders><border/></borders>
<cellStyleXfs><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
<xf numFmtId="165"/></cellXfs></styleSheet>'''
WORKSHEET = """
<cols><col min="2" max="3" hidden="1"/><col min="4" max="5" hidden="unclear"/></cols>
<sheetData>
  <row r="1">
    <c r="A1" t="s"><v>0</v></c>
    <c r="B1" t="s"><v>1</v></c>
    <c r="C1" t="inlineStr"><is><t>hidden-column</t></is></c>
    <c r="E1" t="s"><v>2</v></c>
    <c r="F1"><f>2+3</f><v>3</v></c>
    <c r="G1"><f>0</f><v>0</v></c>
    <c r="H1"><f>2+5</f></c>
    <c r="I1"><f>2+6</f><v/></c>
    <c r="J1" t="n"><v>0</v></c>
    <c r="K1" t="b"><v>1</v></c>
  </row>
  <row r="2" hidden="1"><c r="A2" t="s"><v>2</v></c></row>
  <row r="3" hidden="unclear"><c r="A3" t="s"><v>2</v></c></row>
  <row r="4"><c r="A4" t="inlineStr"><is><t>visible</t></is></c></row>
</sheetData>"""


def fixture(first=WORKSHEET, *, state="visible", relationship_mode="", extra_parts=None, styles=None):
    sheets = (("Primary", 27, state, first), ("Private", 11, "hidden", first),
              ("Background", 13, "veryHidden", first), ("Unknown", 52, "unclear", first),
              ("Sibling", 8, "", '<sheetData><row r="1"><c r="A1" t="s"><v>0</v></c>'
                                   '</row></sheetData>'))
    workbook_links = []
    workbook_sheets = []
    overrides = {"xl/workbook.xml": "sheet.main+xml", "xl/sharedStrings.xml": "sharedStrings+xml"}
    members = {}
    for idx, (name, sheet_id, status, content) in enumerate(sheets):
        key = f"rId{idx * 9 + 1}"
        path = f"worksheets/sheet{5 - idx}.xml"
        target = f"/xl/{path}" if idx % 2 else path
        workbook_links.append(f'<Relationship Id="{key}" Type="{OFFICE}/worksheet" '
                              f'Target="{target}" {relationship_mode}/>')
        visibility = f' state="{status}"' if status else ""
        workbook_sheets.append(f'<sheet name="{name}" sheetId="{sheet_id}" '
                               f'r:id="{key}"{visibility}/>')
        overrides["xl/" + path] = "worksheet+xml"
        members["xl/" + path] = f'<worksheet xmlns="{MAIN}">{content}</worksheet>'
    workbook_links.append(f'<Relationship Id="strings" Type="{OFFICE}/sharedStrings" '
                          'Target="sharedStrings.xml"/>')
    if styles is not None:
        workbook_links.append(f'<Relationship Id="styles" Type="{OFFICE}/styles" Target="styles.xml"/>')
        members["xl/styles.xml"] = styles
        overrides["xl/styles.xml"] = "styles+xml"
    members.update({
        "xl/workbook.xml": f'<workbook xmlns="{MAIN}" xmlns:r="{OFFICE}">'
                           f'<sheets>{"".join(workbook_sheets)}</sheets></workbook>',
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{PACKAGE}">'
                                     f'{"".join(workbook_links)}</Relationships>',
        "_rels/.rels": f'<Relationships xmlns="{PACKAGE}"><Relationship Id="book" '
                      f'Type="{OFFICE}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/sharedStrings.xml": f'<sst xmlns="{MAIN}"><si><r><t>visi</t></r><r><t>ble</t></r></si>'
                                '<si><t>hidden-value</t></si><si><t>unclear-value</t></si></sst>',
    })
    types = "".join(f'<Override PartName="/{part}" ContentType="{MIME}{kind}"/>'
                    for part, kind in overrides.items())
    members["[Content_Types].xml"] = (f'<Types xmlns="{TYPES}"><Default Extension="rels" '
                                    'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                                    f'{types}</Types>')
    members.update(extra_parts or {})
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for name, body in reversed(tuple(members.items())):
            archive.writestr(name, body)
    return stream.getvalue()


class ProjectionTests(unittest.TestCase):
    def assert_rejection(self, raw, category="unsupported_structure"):
        with self.assertRaises(XlsxProjectionError) as raised:
            project_visible_literals(raw)
        self.assertEqual(raised.exception.category, category)
        self.assertEqual(raised.exception.component, "xlsx")
        self.assertEqual(raised.exception.operation, "project_visible_literals")
        self.assertRegex(raised.exception.reference, r"^[0-9a-f]{32}$")
        self.assertIn(raised.exception.reference, str(raised.exception))
        self.assertNotIn("hidden", str(raised.exception))

    def test_cells_and_package_are_rebuilt_from_visible_literals_only(self):
        raw = fixture()
        result = project_visible_literals(raw)
        self.assertEqual(result.cells, (
            LiteralCell("Primary", 27, "A1"), LiteralCell("Primary", 27, "J1"),
            LiteralCell("Primary", 27, "K1"), LiteralCell("Primary", 27, "A4"),
            LiteralCell("Sibling", 8, "A1"),
        ))
        self.assertEqual(project_visible_literals(raw), result)
        self.assertEqual(sha256(result.workbook).hexdigest(),
                         "fad14327d7a488587591e3aa48917f5779a75a7155f1d4747f93e668e293a1f4")
        with ZipFile(BytesIO(result.workbook)) as archive:
            members = set(archive.namelist())
            self.assertEqual(members, {"xl/workbook.xml", "xl/worksheets/sheet1.xml",
                                       "xl/worksheets/sheet2.xml", "xl/_rels/workbook.xml.rels",
                                       "_rels/.rels", "[Content_Types].xml"})
            for name in members:
                for marker in (b"hidden-value", b"hidden-column", b"unclear-value", b"2+3",
                               b"2+5", b"2+6", b"Background", b"Private", b"Unknown"):
                    self.assertNotIn(marker, archive.read(name))
            root = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
            namespace = {"s": MAIN}
            values = [(cell.get("r"), cell.get("t"),
                       cell.findtext("s:is/s:t", namespaces=namespace)
                       if cell.get("t") == "inlineStr" else cell.findtext("s:v", namespaces=namespace))
                      for cell in root.findall(".//s:c", namespace)]
            self.assertEqual(values, [("A1", "inlineStr", "visible"), ("J1", "n", "0"),
                                      ("K1", "b", "1"), ("A4", "inlineStr", "visible")])
            self.assertEqual(root.findall(".//s:f", namespace), [])
        self.assertEqual(project_visible_literals(result.workbook), result)

    def test_unknown_sheet_status_does_not_remove_visible_sibling(self):
        self.assertEqual(project_visible_literals(fixture(state="ambiguous")).cells,
                         (LiteralCell("Sibling", 8, "A1"),))

    def test_formula_print_copies_only_supported_visible_results_as_static_cells(self):
        markup = WORKSHEET.replace('</row>', '''
          <c r="L1"><f>Private!A1</f><v>971284</v></c>
          <c r="M1"><f>A2+1</f><v>971285</v></c>
          <c r="N1"><f>2+3</f><v>NaN</v></c>
          <c r="O1" s="1"><f>2+3</f><v>971286</v></c>
          <c r="P1" t="str"><f>2+3</f><v>971287</v></c>
          </row>''', 1).replace('<c r="A2" t="s"><v>2</v></c>',
                                    '<c r="A2"><f>1+1</f><v>971288</v></c>')
        raw = fixture(markup)
        result = project_formula_print(raw, missing_label="Formula value missing")
        self.assertEqual(result.literals, project_visible_literals(raw).cells)
        self.assertEqual(result.formulas, tuple(
            FormulaPrintCell(LiteralCell("Primary", 27, address), stored)
            for address, stored in (("F1", True), ("G1", True), ("H1", False), ("I1", False))
        ))
        self.assertEqual(result, project_formula_print(fixture(markup.replace("971284", "971289")),
                                                       missing_label="Formula value missing"))
        sheet = f"{{{MAIN}}}"
        with ZipFile(BytesIO(result.workbook)) as archive:
            body = archive.read("xl/worksheets/sheet1.xml")
            for marker in (b"Private!A1", b"A2+1", b"2+3", b"97128", b"NaN"):
                self.assertNotIn(marker, body)
            root = ET.fromstring(body)
            self.assertEqual(root.findall(f".//{sheet}f"), [])
            values = {cell.attrib["r"]: (cell.attrib["t"],
                      cell.findtext(sheet + "v", cell.findtext(f"{sheet}is/{sheet}t")))
                      for cell in root.findall(f"{sheet}sheetData/{sheet}row/{sheet}c")}
            self.assertEqual({key: values[key] for key in ("F1", "G1", "H1", "I1")},
                             {"F1": ("n", "3"), "G1": ("n", "0"),
                              "H1": ("inlineStr", "Formula value missing"),
                              "I1": ("inlineStr", "Formula value missing")})
            self.assertEqual({col.get("min") for col in root.findall(f"{sheet}cols/{sheet}col")}, {"8", "9"})
            self.assertEqual(root.find(sheet + "pageSetup").attrib, {"fitToWidth": "1", "fitToHeight": "0"})
            sibling = ET.fromstring(archive.read("xl/worksheets/sheet2.xml"))
            self.assertIsNone(sibling.find(sheet + "cols"))

    def test_formula_print_failure_identifies_the_public_operation(self):
        for raw, label, category in ((b"invalid", "Missing", "invalid_workbook"),
                                     (b"invalid", "bad\nlabel", "invalid_print_label"),
                                     (b"invalid", " " * 33, "invalid_print_label")):
            with self.subTest(category=category), self.assertRaises(XlsxProjectionError) as raised:
                project_formula_print(raw, missing_label=label)
            self.assertEqual(raised.exception.category, category)
            self.assertEqual(raised.exception.operation, "project_formula_print")
            self.assertIn(raised.exception.reference, str(raised.exception))
            self.assertNotIn(label, str(raised.exception))

    def test_formula_only_sheet_produces_a_print_workbook(self):
        raw = fixture('<sheetData><row r="1"><c r="A1"><f>3+5</f></c></row></sheetData>', extra_parts={
            "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{MAIN}"><sheetData/></worksheet>',
        })
        result = project_formula_print(raw, missing_label="Formula value missing")
        self.assertEqual(result.literals, ())
        self.assertEqual(result.formulas, (FormulaPrintCell(LiteralCell("Primary", 27, "A1"), False),))
        with ZipFile(BytesIO(result.workbook)) as archive:
            self.assertIn(b"Formula value missing", archive.read("xl/worksheets/sheet1.xml"))

    def test_no_visible_literals_has_no_renderable_workbook(self):
        workbook = fixture(state="hidden")
        with ZipFile(BytesIO(workbook)) as source, BytesIO() as raw:
            with ZipFile(raw, "w") as target:
                for name in source.namelist():
                    content = source.read(name)
                    if name == "xl/workbook.xml":
                        content = content.replace(b'name="Sibling"', b'name="Sibling" state="hidden"')
                    target.writestr(name, content)
            result = project_visible_literals(raw.getvalue())
        self.assertEqual(result.cells, ())
        self.assertIsNone(result.workbook)

    def test_fails_closed_for_ambiguous_sheet_content(self):
        invalid = (
            WORKSHEET.replace('min="4"', 'min="3"'),
            WORKSHEET.replace('r="B1"', 'r="A1"'),
            WORKSHEET.replace('r="B1"', 'r="B2"'),
            WORKSHEET.replace('<f>2+3</f>', '<f t="array" ref="F1:F2">2+3</f>'),
            WORKSHEET.replace('<v>0</v></c>', '<v>9</v></c>', 1),
            WORKSHEET + '<mergeCells><mergeCell ref="A1:A2"/></mergeCells>',
            WORKSHEET + '<autoFilter ref="A1:A4"><filterColumn colId="0"/></autoFilter>',
            WORKSHEET + '<alternateSheetData/>',
        )
        for first in invalid:
            with self.subTest(case=invalid.index(first)):
                self.assert_rejection(fixture(first))

    def test_external_active_or_ambiguous_parts_are_rejected(self):
        self.assert_rejection(fixture(relationship_mode='TargetMode="External"'))
        self.assert_rejection(fixture(extra_parts={"xl/vbaProject.bin": b"synthetic"}))
        self.assert_rejection(fixture(extra_parts={"XL/Workbook.xml": b"duplicate"}))
        self.assert_rejection(fixture(extra_parts={"xl/worksheets/_rels/sheet1.xml.rels": b"link"}))
        self.assert_rejection(fixture(extra_parts={
            "xl/workbook.xml": '<!DOCTYPE workbook><workbook/>',
        }))
        self.assert_rejection(b"not a workbook", "invalid_workbook")

    def test_dimension_and_processing_limits(self):
        revised = WORKSHEET.replace('<row r="4">', '<row r="4" ht="0">')
        self.assertNotIn(LiteralCell("Primary", 27, "A4"), project_visible_literals(fixture(revised)).cells)
        with patch("craft_shared.xlsx._MAX_CELLS", 4):
            self.assert_rejection(fixture(), "processing_limit")
        with patch("craft_shared.xlsx._MAX_PROJECTED_TEXT", 4):
            self.assert_rejection(fixture(), "processing_limit")
        with patch("craft_shared.xlsx._MAX_INPUT", 8):
            self.assert_rejection(fixture(), "processing_limit")
        self.assert_rejection(bytearray(fixture()))

    def test_only_neutral_styles_are_visible(self):
        source = WORKSHEET.replace('<c r="A1" t="s">', '<c r="A1" t="s" s="0">')
        self.assertIn(LiteralCell("Primary", 27, "A1"),
                      project_visible_literals(fixture(source, styles=NEUTRAL_STYLES)).cells)
        hidden_style = NEUTRAL_STYLES.replace('numFmtId="0"', 'numFmtId="165"', 1).replace(
            "<fonts>", '<numFmts><numFmt numFmtId="165" formatCode=";;;"/></numFmts><fonts>')
        self.assertIsNone(project_visible_literals(fixture(styles=hidden_style)).workbook)
        ambiguous_style = hidden_style.replace('<numFmt numFmtId="165"', '<numFmt numFmtId="0"')
        self.assert_rejection(fixture(styles=ambiguous_style))
        styled = source.replace('<c r="A1" t="s" s="0">', '<c r="A1" t="s" s="1">').replace(
            '<row r="4">', '<row r="4" s="1" customFormat="1">').replace(
            '<cols>', '<cols><col min="10" max="10" style="1"/>')
        cells = project_visible_literals(fixture(styled, styles=NEUTRAL_STYLES)).cells
        self.assertEqual(cells, (LiteralCell("Primary", 27, "K1"), LiteralCell("Sibling", 8, "A1")))
        hidden_run = (f'<sst xmlns="{MAIN}"><si><r><rPr><color rgb="FFFFFFFF"/></rPr>'
                      '<t>hidden-run</t></r></si><si/><si/></sst>')
        result = project_visible_literals(fixture(extra_parts={"xl/sharedStrings.xml": hidden_run}))
        self.assertFalse(any(cell.address == "A1" for cell in result.cells))
        self.assert_rejection(fixture(WORKSHEET + '<conditionalFormatting sqref="A1"/>'))


if __name__ == "__main__":
    unittest.main()
