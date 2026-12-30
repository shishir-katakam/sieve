import base64
import json
import unittest
import zipfile
from io import BytesIO

from data_quality import (
    apply_dataset,
    build_report_pdf,
    build_sql,
    build_xlsx,
    infer_types,
    mask_value,
    normalize_input,
    parse_typed_rules,
)


class DataQualityTests(unittest.TestCase):
    def test_date_phone_name_city_and_schema_normalization(self):
        headers = ["Full Name", "Mobile Number", "Date", "City", "E-Mail ID", "Age"]
        rows = {
            2: ("  rahul   sharma ", "+91 98765-43210", "12/01/2026", " hyd ", "RAHUL@EXAMPLE.COM", "21"),
            3: ("Rahul Shrama", "9876543210", "Jan 12 2026", "Hyderabad", "other@example.com", "22"),
            4: ("Bad date", "9876543211", "31/02/2026", "Mumbai", "bad@example.com", "22"),
        }
        mapped, cleaned, held, trace, meta = apply_dataset(headers, rows, {})
        self.assertEqual(mapped, ["name", "phone", "date", "city", "email", "age"])
        self.assertEqual(cleaned[2][0], "Rahul Sharma")
        self.assertEqual(cleaned[2][1], "+919876543210")
        self.assertEqual(cleaned[2][2], "2026-01-12")
        self.assertEqual(cleaned[2][3], "Hyderabad")
        self.assertEqual(cleaned[2][4], "rahul@example.com")
        self.assertEqual(held[3], "Fuzzy duplicate (same phone)")
        self.assertEqual(held[4], "Invalid date: date")
        self.assertEqual(meta["schema_mapping"]["E-Mail ID"], "email")
        self.assertTrue(trace)

    def test_date_formats_converge_and_invalid_dates_stay_invalid(self):
        from data_quality import _date_value
        values = ["12/01/2026", "Jan 12 2026", "2026-01-12"]
        self.assertEqual({_date_value(v) for v in values}, {"2026-01-12"})
        self.assertIsNone(_date_value("31/02/2026"))

    def test_numeric_currency_and_outliers(self):
        headers = ["age", "salary", "marks"]
        rows = {
            2: ("20", "₹50,000", "80"),
            3: ("21", "51000", "90"),
            4: ("22", "52000", "95"),
            5: ("23", "53000", "98"),
            6: ("250", "-5000", "140"),
        }
        mapped, cleaned, held, _, _ = apply_dataset(headers, rows, {})
        self.assertEqual(cleaned[2][1], "50000")
        self.assertEqual(held[6], "Outlier: age")

        salary_rows = {
            2: ("20", "50000", "80"),
            3: ("21", "51000", "90"),
            4: ("22", "52000", "95"),
            5: ("23", "-5000", "98"),
        }
        _, _, salary_held, _, _ = apply_dataset(headers, salary_rows, {})
        self.assertEqual(salary_held[5], "Outlier: salary")

        marks_rows = {
            2: ("20", "50000", "80"),
            3: ("21", "51000", "90"),
            4: ("22", "52000", "95"),
            5: ("23", "53000", "140"),
        }
        _, _, marks_held, _, _ = apply_dataset(headers, marks_rows, {})
        self.assertEqual(marks_held[5], "Outlier: marks")

    def test_adjacent_transposition_is_detected_as_fuzzy_duplicate(self):
        headers = ["name", "phone"]
        rows = {
            2: ("Rahul Sharma", "+91 98765 43210"),
            3: ("Rahul Shrama", "9876543210"),
        }
        _, cleaned, held, _, _ = apply_dataset(headers, rows, {})
        self.assertIn(2, cleaned)
        self.assertEqual(held[3], "Fuzzy duplicate (same phone)")

    def test_iqr_detects_statistical_outlier_without_domain_rules(self):
        headers = ["salary"]
        values = [10, 11, 12, 13, 14, 15, 16, 17, 1000]
        rows = {i + 2: (str(value),) for i, value in enumerate(values)}
        _, cleaned, held, _, _ = apply_dataset(headers, rows, {})
        self.assertEqual(held[10], "Outlier: salary")
        self.assertIn(2, cleaned)

    def test_xlsx_date_serial_and_workbook_relationship_are_read(self):
        workbook = b"""<?xml version='1.0'?>
        <workbook xmlns='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
          xmlns:r='http://schemas.openxmlformats.org/officeDocument/2006/relationships'>
          <sheets><sheet name='Data' sheetId='7' r:id='rId7'/></sheets>
        </workbook>"""
        rels = b"""<?xml version='1.0'?>
        <Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>
          <Relationship Id='rId7' Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet'
            Target='worksheets/data.xml'/>
        </Relationships>"""
        styles = b"""<?xml version='1.0'?>
        <styleSheet xmlns='http://schemas.openxmlformats.org/spreadsheetml/2006/main'>
          <numFmts count='0'/>
          <cellXfs count='2'><xf numFmtId='0'/><xf numFmtId='14'/></cellXfs>
        </styleSheet>"""
        sheet = b"""<?xml version='1.0'?>
        <worksheet xmlns='http://schemas.openxmlformats.org/spreadsheetml/2006/main'>
          <sheetData>
            <row r='1'><c r='A1' t='inlineStr'><is><t>Date</t></is></c></row>
            <row r='2'><c r='A2' s='1'><v>46034</v></c></row>
          </sheetData>
        </worksheet>"""
        archive = BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as workbook_zip:
            workbook_zip.writestr("xl/workbook.xml", workbook)
            workbook_zip.writestr("xl/_rels/workbook.xml.rels", rels)
            workbook_zip.writestr("xl/styles.xml", styles)
            workbook_zip.writestr("xl/worksheets/data.xml", sheet)
        encoded = base64.b64encode(archive.getvalue()).decode("ascii")
        csv_text, delimiter = normalize_input(encoded, "xlsx")
        self.assertEqual(delimiter, ",")
        self.assertEqual(csv_text, "Date\\n2026-01-12\\n")

    def test_negative_currency_symbol_order_is_parsed(self):
        from data_quality import _number
        self.assertEqual(_number("-₹5,000"), ("-5000", False))
        self.assertEqual(_number("₹-5,000"), ("-5000", False))
        self.assertEqual(_number("$1,250"), ("1250", False))

    def test_invalid_phone_is_held_and_indian_prefix_is_normalized(self):
        headers = ["name", "phone"]
        rows = {2: ("Asha", "98765 43210"), 3: ("Bala", "12345")}
        _, cleaned, held, _, _ = apply_dataset(headers, rows, {})
        self.assertEqual(cleaned[2][1], "+919876543210")
        self.assertEqual(held[3], "Invalid phone: phone")

    def test_type_inference_does_not_misclassify_email_opt_in(self):
        headers = ["E-Mail ID", "Email opt-in", "Phone Number", "DOB", "Age"]
        rows = [("a@b.com", "YES", "9876543210", "2026-01-12", "21")]
        types = infer_types(headers, rows)
        self.assertEqual(types["E-Mail ID"], "email")
        self.assertEqual(types["Email opt-in"], "categorical")
        self.assertEqual(types["Phone Number"], "phone")
        self.assertEqual(infer_types(["contact"], [("9876543210",), ("9123456789",)])["contact"], "phone")
        self.assertEqual(types["DOB"], "date")
        self.assertEqual(types["Age"], "numeric")

    def test_missing_strategies_mean_median_mode_unknown_and_review(self):
        headers = ["age", "city", "salary"]
        rows = {
            2: ("10", "Hyderabad", "100"),
            3: ("20", "Hyderabad", "200"),
            4: ("", "", ""),
        }
        _, mean_rows, mean_held, _, _ = apply_dataset(
            headers, rows, {"missing": {"age": "mean", "salary": "median", "city": "mode"}}
        )
        self.assertEqual(mean_rows[4], ("15", "Hyderabad", "150"))
        self.assertFalse(mean_held)

        _, unknown_rows, _, _, _ = apply_dataset(
            headers, rows, {"missing": {"age": "unknown"}}
        )
        self.assertEqual(unknown_rows[4][0], "Unknown")

        _, _, review_held, _, _ = apply_dataset(
            headers, rows, {"missing": {"city": "review"}}
        )
        self.assertEqual(review_held[4], "Missing value requires review: city")

    def test_missing_settings_from_previous_schema_are_ignored(self):
        headers = ["name", "city"]
        rows = {2: ("Asha", "Hyd"), 3: ("Bala", "Pune")}
        _, cleaned, held, _, _ = apply_dataset(
            headers,
            rows,
            {"missing": {"product": "leave", "units": "mean", "city": "mode"}},
        )
        self.assertEqual(cleaned[2][1], "Hyderabad")
        self.assertEqual(cleaned[3][1], "Pune")
        self.assertFalse(held)

    def test_unknown_fill_is_safe_for_numeric_outlier_checks(self):
        headers = ["age"]
        rows = {2: ("20",), 3: ("21",), 4: ("22",), 5: ("",)}
        _, cleaned, held, _, _ = apply_dataset(headers, rows, {"missing": {"age": "unknown"}})
        self.assertEqual(cleaned[5][0], "Unknown")
        self.assertFalse(held)

    def test_natural_language_rule_is_a_typed_predicate(self):
        headers = ["name", "age"]
        types = {"name": "categorical", "age": "numeric"}
        rules = parse_typed_rules("remove rows where age is below 18", headers, types)
        self.assertEqual(rules, [{"op": "lt", "column": "age", "value": 18.0, "on_match": "hold"}])
        _, cleaned, held, _, meta = apply_dataset(
            headers,
            {2: ("Asha", "17"), 3: ("Bala", "20")},
            {"parse_goal": "remove rows where age is below 18"},
        )
        self.assertEqual(held[2], "Matched rule: age lt")
        self.assertIn(3, cleaned)
        self.assertEqual(meta["typed_rules"], rules)

    def test_pii_masking(self):
        self.assertEqual(mask_value("1234 5678 9012", "aadhaar"), "XXXX XXXX 9012")
        self.assertEqual(mask_value("ABCDE1234F", "pan"), "AB******4F")
        self.assertEqual(mask_value("+919876543210", "phone"), "+********3210")
        self.assertEqual(mask_value("alice@example.com", "email"), "a***@example.com")

    def test_json_import_and_exportable_rows(self):
        raw = json.dumps([{"E-Mail ID": "A@B.COM", "City": "Hyd"}, {"E-Mail ID": "b@b.com", "City": "Pune"}])
        csv_text, delimiter = normalize_input(raw, "json")
        self.assertEqual(delimiter, ",")
        self.assertIn("E-Mail ID,City", csv_text)
        self.assertIn("A@B.COM", csv_text)

    def test_xlsx_import_and_output_are_valid_zip_workbooks(self):
        content = build_xlsx(["name", "age"], [["Asha", "20"], ["Bala", "21"]])
        raw = base64.b64decode(content)
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            self.assertIn("xl/workbook.xml", archive.namelist())
            self.assertIn("xl/worksheets/sheet1.xml", archive.namelist())
        csv_text, delimiter = normalize_input(content, "xlsx")
        self.assertEqual(delimiter, ",")
        self.assertIn("name,age", csv_text)
        self.assertIn("Asha,20", csv_text)

    def test_sql_export_quotes_values_and_identifiers(self):
        sql = build_sql(["name", "notes; drop table"], [["O'Brien", "safe"]])
        self.assertIn("'O''Brien'", sql)
        self.assertIn('"notes_drop_table"', sql)
        self.assertIn('INSERT INTO "cleaned_data"', sql)
        collision = build_sql(["city-name", "city name"], [["Hyd", "Pune"]])
        self.assertIn('"city_name", "city_name_2"', collision)

    def test_pdf_report_has_a_valid_pdf_header_and_xref(self):
        encoded = build_report_pdf({
            "total": 10, "kept": 8, "held": 2, "invalid": 1,
            "duplicates": 1, "completeness": 80, "after_completeness": 100,
        })
        pdf = base64.b64decode(encoded)
        self.assertTrue(pdf.startswith(b"%PDF-1.4\n"))
        self.assertIn(b"xref\n", pdf)
        self.assertIn(b"startxref\n", pdf)
        self.assertIn(b"ROW ACCOUNTING", pdf)
        self.assertIn(b"Outliers: 0", pdf)


if __name__ == "__main__":
    unittest.main()
