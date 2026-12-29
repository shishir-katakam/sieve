import io
import unittest

from advanced_engine import (
    _mask,
    _numeric,
    _parse_date,
    _phone,
    clean_rows,
    detect_pii,
    parse_upload,
    plan_operations,
)


class ImportTests(unittest.TestCase):
    def test_csv_tsv_and_json_schema_mapping(self):
        headers, rows, fmt, mapping = parse_upload(
            "contacts.csv",
            b"E-Mail ID,Mobile Number,DOB,City\nuser@example.com,+91 98765-43210,12/01/2026,Hyd",
        )
        self.assertEqual(fmt, "csv")
        self.assertEqual(headers, ["email", "phone", "date", "city"])
        self.assertEqual(mapping["E-Mail ID"], "email")
        self.assertEqual(mapping["Mobile Number"], "phone")
        self.assertEqual(rows[0]["email"], "user@example.com")
        self.assertEqual(rows[0]["phone"], "+91 98765-43210")

        tsv_headers, tsv_rows, tsv_fmt, tsv_mapping = parse_upload(
            "contacts.tsv", b"Name\tCity\nAsha\tHyd"
        )
        self.assertEqual(tsv_fmt, "tsv")
        self.assertEqual(tsv_headers, ["name", "city"])
        self.assertEqual(tsv_mapping["Name"], "name")
        self.assertEqual(tsv_rows[0]["city"], "Hyd")

        json_headers, json_rows, json_fmt, json_mapping = parse_upload(
            "people.json",
            b'[{"E-Mail ID":"a@example.com","City":"Hyd"},{"E-Mail ID":"b@example.com","City":"Pune"}]',
        )
        self.assertEqual(json_fmt, "json")
        self.assertEqual(json_headers, ["email", "city"])
        self.assertEqual(json_mapping["E-Mail ID"], "email")
        self.assertEqual(json_rows[1]["email"], "b@example.com")

    def test_xlsx_input(self):
        from openpyxl import Workbook

        book = Workbook()
        sheet = book.active
        sheet.append(["E-Mail ID", "Age"])
        sheet.append(["person@example.com", 19])
        stream = io.BytesIO()
        book.save(stream)
        headers, rows, fmt, mapping = parse_upload("people.xlsx", stream.getvalue())
        self.assertEqual(fmt, "xlsx")
        self.assertEqual(headers, ["email", "age"])
        self.assertEqual(mapping["E-Mail ID"], "email")
        self.assertEqual(rows[0]["age"], "19")

    def test_date_phone_and_numeric_normalization(self):
        self.assertEqual(_parse_date("12/01/2026", "DMY"), "2026-01-12")
        self.assertEqual(_parse_date("12/01/2026", "MDY"), "2026-12-01")
        self.assertEqual(_parse_date("Jan 12 2026", "DMY"), "2026-01-12")
        self.assertIsNone(_parse_date("31/02/2026", "DMY"))
        self.assertEqual(_phone("+91 98765-43210"), ("9876543210", True))
        self.assertEqual(_phone("09876543210"), ("9876543210", True))
        self.assertFalse(_phone("12345")[1])
        self.assertEqual(_numeric("₹1,25,000"), 125000)
        self.assertEqual(_numeric("(₹5,000)"), -5000)
        self.assertEqual(_numeric("12.5%"), 0.125)
        self.assertIsNone(_numeric("1e9999"))

    def test_fuzzy_duplicate_invalid_date_and_outlier_review(self):
        headers = ["name", "city", "date", "phone", "age", "salary", "marks", "email"]
        rows = [
            {"name": "rahul sharma", "city": "hyd", "date": "12/01/2026",
             "phone": "+91 98765-43210", "age": "21", "salary": "₹50,000",
             "marks": "80", "email": "rahul@example.com"},
            {"name": "rahul shrama", "city": "Hyderabad", "date": "Jan 12 2026",
             "phone": "9876543210", "age": "22", "salary": "60000",
             "marks": "85", "email": "rahul2@example.com"},
            {"name": "Old Person", "city": "blr", "date": "31/02/2026",
             "phone": "12345", "age": "250", "salary": "-5000",
             "marks": "140", "email": "old@example.com"},
            {"name": "amy shah", "city": "bombay", "date": "2026-01-12",
             "phone": "8765432109", "age": "18", "salary": "₹40,000",
             "marks": "95", "email": "amy@example.com"},
        ]
        ops, _, _ = plan_operations(headers, rows, "", "DMY", {}, True)
        result = clean_rows(headers, rows, ops)
        self.assertEqual(result["duplicates_removed"], 1)
        self.assertEqual(result["quality"]["records_before"], 4)
        self.assertEqual(result["quality"]["records_after"], 2)
        self.assertIn("Invalid date", result["held"][1]["reason"])
        self.assertTrue(any(x["column"] == "age" and x["value"] == 250 for x in result["outliers"]))
        self.assertTrue(any(x["column"] == "salary" and x["value"] == -5000 for x in result["outliers"]))
        self.assertTrue(any(x["column"] == "marks" and x["value"] == 140 for x in result["outliers"]))
        accepted = result["rows"][0]
        self.assertEqual(accepted["city"], "Hyderabad")
        self.assertEqual(accepted["date"], "2026-01-12")
        self.assertEqual(accepted["phone"], "9876543210")
        self.assertEqual(accepted["salary"], "50000")
        self.assertTrue(result["export_rows"][0]["email"].startswith("ra***@"))

    def test_missing_value_strategies(self):
        headers = ["age", "city"]
        rows = [
            {"age": "20", "city": "Hyderabad"},
            {"age": "40", "city": "Pune"},
            {"age": "", "city": ""},
        ]
        mean_result = clean_rows(headers, rows, [{"type": "fill_missing", "column": "age", "strategy": "mean"}])
        self.assertEqual(mean_result["rows"][2]["age"], "30.0")
        self.assertEqual(mean_result["filled"], [{"record": 4, "column": "age", "strategy": "mean", "value": "30.0"}])
        median_result = clean_rows(headers, rows, [{"type": "fill_missing", "column": "age", "strategy": "median"}])
        self.assertEqual(median_result["rows"][2]["age"], "30.0")
        mode_result = clean_rows(headers, rows, [{"type": "fill_missing", "column": "city", "strategy": "mode"}])
        self.assertEqual(mode_result["rows"][2]["city"], "Hyderabad")
        self.assertEqual(mode_result["filled"][0]["strategy"], "mode")
        unknown_result = clean_rows(headers, rows, [{"type": "fill_missing", "column": "city", "strategy": "Unknown"}])
        self.assertEqual(unknown_result["rows"][2]["city"], "Unknown")
        self.assertEqual(unknown_result["filled"][0]["value"], "Unknown")

    def test_instruction_is_compiled_to_typed_filter(self):
        headers = ["age", "name"]
        rows = [{"age": "17", "name": "A"}, {"age": "18", "name": "B"}, {"age": "24", "name": "C"}]
        ops, _, rule = plan_operations(headers, rows, "remove rows where age is below 18", "DMY", {})
        self.assertEqual(rule, {"type": "filter_rows", "column": "age", "operator": "lt", "value": 18.0})
        result = clean_rows(headers, rows, ops)
        self.assertEqual([r["name"] for r in result["rows"]], ["B", "C"])
        self.assertIn("Filtered by instruction", result["held"][0]["reason"])

    def test_pii_masking(self):
        self.assertEqual(_mask("rahul@example.com"), "ra***@e***")
        self.assertEqual(_mask("rahul@example"), "ra***@e***")
        self.assertEqual(_mask("ABCDE1234F"), "AB*****34F")
        self.assertEqual(_mask("AB CDE-1234-F"), "AB*****34F")
        self.assertEqual(_mask("123456789012"), "XXXX XXXX 9012")
        self.assertEqual(_mask("9876543210"), "XXXXXX3210")
        self.assertEqual(_mask("0091 9876543210"), "XXXXXXXXXX3210")
        self.assertEqual(_mask("09876543210"), "XXXXXXX3210")
        counts = detect_pii([{"email": "bad@example", "mobile": "0091 9876543210", "phone2": "09876543210"}])
        self.assertEqual(counts["email"], 1)
        self.assertEqual(counts["phone"], 2)


    def test_fuzzy_comparison_window_is_reported_for_manual_review(self):
        headers = ["name", "phone"]
        rows = [
            {"name": "Person " + chr(65 + i) * 6, "phone": "9876543210"}
            for i in range(27)
        ]
        operations, _, _ = plan_operations(headers, rows, "", "DMY", {}, True)
        result = clean_rows(headers, rows, operations)
        self.assertEqual(result["duplicates_removed"], 0)
        self.assertEqual(result["quality"]["records_after"], 27)
        self.assertTrue(
            any(
                "Fuzzy scan incomplete" in issue
                for item in result["flagged"]
                for issue in item["issues"]
            )
        )
        self.assertGreaterEqual(result["invalid_counts"]["fuzzy_review"], 1)

    def test_rejects_null_bytes_and_non_finite_json_values(self):
        with self.assertRaisesRegex(ValueError, "Null bytes"):
            parse_upload("bad.csv", b"name\nA\x00B")
        with self.assertRaisesRegex(ValueError, "finite"):
            parse_upload("bad.json", b'[{"score":NaN}]')
        with self.assertRaisesRegex(ValueError, "Null bytes"):
            parse_upload("bad.json", '[{"name":"A\\u0000B"}]'.encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
