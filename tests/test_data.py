"""Tests for DATA tools in omniconvert.engines.data."""

from __future__ import annotations

import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import openpyxl
import yaml

from omniconvert import registry
from omniconvert.models import ConversionError
from tests import fixtures


class TestDataEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from omniconvert.engines import data as data_engine

        cls.specs = data_engine.register_data()

    def test_00_registration_count_and_metadata(self) -> None:
        expected_ids = {
            "data_json_yaml",
            "data_json_toml",
            "data_json_xml",
            "data_yaml_toml_xml",
            "data_tabular_convert",
            "data_to_xlsx",
            "data_xlsx_export",
            "data_xlsx_sheets",
            "data_env_ini",
            "data_format_lint",
            "data_table_clean",
            "data_sqlite",
            "data_diff",
            "data_schema_infer",
            "data_table_pdf",
        }
        self.assertEqual(len(self.specs), 15)
        self.assertEqual({s.id for s in self.specs}, expected_ids)
        self.assertTrue(all(s.category == "DATA" for s in self.specs))
        loaded = registry.load_all_engines()
        self.assertIn("omniconvert.engines.data", loaded)
        listed = registry.list_tools(category="DATA")
        self.assertEqual({item["id"] for item in listed}, expected_ids)
        json.dumps(listed)

    def test_34_data_json_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"
            payload = {"service": "omni", "port": 8765, "features": ["a", "b"], "enabled": True}
            src = d / "cfg.json"
            src.write_text(json.dumps(payload), encoding="utf-8")

            r1 = registry.run_tool("data_json_yaml", src, output_dir=out_dir)
            self.assertTrue(r1.ok)
            yml_path = Path(r1.outputs[0])
            self.assertEqual(yml_path.suffix, ".yaml")
            self.assertEqual(yaml.safe_load(yml_path.read_text(encoding="utf-8")), payload)

            r2 = registry.run_tool("data_json_yaml", yml_path, output_dir=out_dir)
            json_back = Path(r2.outputs[0])
            self.assertEqual(json_back.suffix, ".json")
            self.assertEqual(json.loads(json_back.read_text(encoding="utf-8")), payload)

            bad = d / "bad.yaml"
            bad.write_text("a: [1, 2\nb: 3", encoding="utf-8")
            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("data_json_yaml", bad, output_dir=out_dir)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_35_data_json_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"
            payload = {"title": "Omni", "database": {"ports": [8001, 8002], "enabled": True}}
            src = d / "cfg.json"
            src.write_text(json.dumps(payload), encoding="utf-8")

            r1 = registry.run_tool("data_json_toml", src, output_dir=out_dir)
            toml_path = Path(r1.outputs[0])
            self.assertEqual(toml_path.suffix, ".toml")

            r2 = registry.run_tool("data_json_toml", toml_path, output_dir=out_dir)
            json_back = Path(r2.outputs[0])
            self.assertEqual(json.loads(json_back.read_text(encoding="utf-8")), payload)

            bad = d / "bad.toml"
            bad.write_text("[broken\nkey = ", encoding="utf-8")
            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("data_json_toml", bad, output_dir=out_dir)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_36_data_json_xml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"
            payload = {"config": {"name": "omni", "mode": "offline", "tag": ["one", "two"]}}
            src = d / "cfg.json"
            src.write_text(json.dumps(payload), encoding="utf-8")

            r1 = registry.run_tool("data_json_xml", src, output_dir=out_dir)
            xml_path = Path(r1.outputs[0])
            self.assertEqual(xml_path.suffix, ".xml")
            self.assertIn("<config>", xml_path.read_text(encoding="utf-8"))

            r2 = registry.run_tool("data_json_xml", xml_path, output_dir=out_dir)
            back = json.loads(Path(r2.outputs[0]).read_text(encoding="utf-8"))
            self.assertEqual(back, payload)

            attr_xml = d / "attr.xml"
            attr_xml.write_text('<item id="7">hello</item>', encoding="utf-8")
            r_attr = registry.run_tool("data_json_xml", attr_xml, output_dir=out_dir)
            attr_json = json.loads(Path(r_attr.outputs[0]).read_text(encoding="utf-8"))
            self.assertEqual(attr_json, {"item": {"@id": "7", "#text": "hello"}})
            r_attr_back = registry.run_tool("data_json_xml", Path(r_attr.outputs[0]), output_dir=out_dir)
            self.assertIn('id="7"', Path(r_attr_back.outputs[0]).read_text(encoding="utf-8"))

            secret = d / "secret.txt"
            secret.write_text("TOP_SECRET", encoding="utf-8")
            xxe = d / "xxe.xml"
            xxe.write_text(
                f'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "{secret.as_uri()}">]><root>&xxe;</root>',
                encoding="utf-8",
            )
            with self.assertRaises(ConversionError) as ctx_xxe:
                registry.run_tool("data_json_xml", xxe, output_dir=out_dir)
            self.assertEqual(ctx_xxe.exception.code, "INVALID_INPUT")

            bad = d / "bad.xml"
            bad.write_text("<root><unclosed></root>", encoding="utf-8")
            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("data_json_xml", bad, output_dir=out_dir)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_37_data_yaml_toml_xml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"
            payload = {"app": {"name": "omni", "debug": "false"}}
            yml = d / "cfg.yaml"
            yml.write_text(yaml.safe_dump(payload), encoding="utf-8")

            r_toml = registry.run_tool("data_yaml_toml_xml", yml, params={"target": "toml"}, output_dir=out_dir)
            toml_p = Path(r_toml.outputs[0])
            self.assertEqual(toml_p.suffix, ".toml")

            r_xml = registry.run_tool("data_yaml_toml_xml", toml_p, params={"target": "xml"}, output_dir=out_dir)
            xml_p = Path(r_xml.outputs[0])
            self.assertEqual(xml_p.suffix, ".xml")

            r_yml = registry.run_tool("data_yaml_toml_xml", xml_p, params={"target": "yaml"}, output_dir=out_dir)
            yml_back = Path(r_yml.outputs[0])
            self.assertEqual(yaml.safe_load(yml_back.read_text(encoding="utf-8")), payload)

    def test_38_data_tabular_convert(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"
            src = d / "users.csv"
            src.write_text("id,name,role\n1,Alice,admin\n2,Bob,user\n", encoding="utf-8")

            r_tsv = registry.run_tool("data_tabular_convert", src, params={"target": "tsv"}, output_dir=out_dir)
            tsv_p = Path(r_tsv.outputs[0])
            self.assertIn("1\tAlice\tadmin", tsv_p.read_text(encoding="utf-8"))

            r_json = registry.run_tool("data_tabular_convert", tsv_p, params={"target": "json"}, output_dir=out_dir)
            json_p = Path(r_json.outputs[0])
            rows = json.loads(json_p.read_text(encoding="utf-8"))
            self.assertEqual(rows, [{"id": "1", "name": "Alice", "role": "admin"}, {"id": "2", "name": "Bob", "role": "user"}])

            r_jsonl = registry.run_tool("data_tabular_convert", json_p, params={"target": "jsonl"}, output_dir=out_dir)
            jsonl_p = Path(r_jsonl.outputs[0])
            lines = [json.loads(line) for line in jsonl_p.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(lines, rows)

            r_csv = registry.run_tool("data_tabular_convert", jsonl_p, params={"target": "csv"}, output_dir=out_dir)
            csv_p = Path(r_csv.outputs[0])
            with csv_p.open("r", encoding="utf-8", newline="") as fh:
                parsed = list(csv.DictReader(fh))
            self.assertEqual(parsed, rows)

            bad_jsonl = d / "bad.jsonl"
            bad_jsonl.write_text('{"a": 1}\n{not json}\n', encoding="utf-8")
            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("data_tabular_convert", bad_jsonl, params={"target": "csv"}, output_dir=out_dir)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_39_data_to_xlsx(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"
            rows = [{"id": 1, "description": "Very long product description value", "price": 19.5}]
            src = d / "products.json"
            src.write_text(json.dumps(rows), encoding="utf-8")

            res = registry.run_tool(
                "data_to_xlsx",
                src,
                params={"sheet_name": "Catalog", "auto_width": True, "bold_header": True, "freeze_header": True},
                output_dir=out_dir,
            )
            xlsx_p = Path(res.outputs[0])
            self.assertEqual(xlsx_p.suffix, ".xlsx")
            wb = openpyxl.load_workbook(xlsx_p)
            try:
                self.assertEqual(wb.sheetnames, ["Catalog"])
                ws = wb["Catalog"]
                self.assertTrue(ws["A1"].font.bold)
                self.assertTrue(ws["B1"].font.bold)
                self.assertEqual(ws.freeze_panes, "A2")
                self.assertGreater(ws.column_dimensions["B"].width, 20)
                self.assertEqual(ws["A2"].value, 1)
                self.assertEqual(ws["C2"].value, 19.5)
            finally:
                wb.close()

    def test_40_data_xlsx_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"
            xlsx_p = fixtures.make_xlsx(d)

            r_csv = registry.run_tool("data_xlsx_export", xlsx_p, params={"target": "csv"}, output_dir=out_dir)
            self.assertIn("1,alpha,42", Path(r_csv.outputs[0]).read_text(encoding="utf-8"))

            r_json = registry.run_tool("data_xlsx_export", xlsx_p, params={"target": "json"}, output_dir=out_dir)
            data = json.loads(Path(r_json.outputs[0]).read_text(encoding="utf-8"))
            self.assertEqual(data[0]["name"], "alpha")
            self.assertEqual(data[1]["value"], 99)

            r_html = registry.run_tool("data_xlsx_export", xlsx_p, params={"target": "html"}, output_dir=out_dir)
            html_txt = Path(r_html.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("<table>", html_txt)
            self.assertIn("<th>name</th>", html_txt)
            self.assertIn("<td>alpha</td>", html_txt)

            r_md = registry.run_tool("data_xlsx_export", xlsx_p, params={"target": "md"}, output_dir=out_dir)
            md_txt = Path(r_md.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("| id | name | value |", md_txt)
            self.assertIn("| 1 | alpha | 42 |", md_txt)

            r_sql = registry.run_tool(
                "data_xlsx_export",
                xlsx_p,
                params={"target": "sql", "table_name": "items_export"},
                output_dir=out_dir,
            )
            sql_txt = Path(r_sql.outputs[0]).read_text(encoding="utf-8")
            self.assertIn('INSERT INTO "items_export"', sql_txt)
            conn = sqlite3.connect(":memory:")
            try:
                conn.execute("CREATE TABLE items_export (id INTEGER, name TEXT, value INTEGER)")
                conn.executescript(sql_txt)
                fetched = conn.execute("SELECT id, name, value FROM items_export ORDER BY id").fetchall()
                self.assertEqual(fetched, [(1, "alpha", 42), (2, "beta", 99)])
            finally:
                conn.close()

            with self.assertRaises(ConversionError) as ctx_inj:
                registry.run_tool(
                    "data_xlsx_export",
                    xlsx_p,
                    params={"target": "sql", "table_name": "items; DROP TABLE items;--"},
                    output_dir=out_dir,
                )
            self.assertEqual(ctx_inj.exception.code, "INVALID_INPUT")

            bad_xlsx = fixtures.make_corrupt_file(d, "broken.xlsx")
            with self.assertRaises(ConversionError) as ctx_bad:
                registry.run_tool("data_xlsx_export", bad_xlsx, params={"target": "csv"}, output_dir=out_dir)
            self.assertEqual(ctx_bad.exception.code, "INVALID_INPUT")

    def test_41_data_xlsx_sheets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"
            c1 = d / "users.csv"
            c2 = d / "orders.csv"
            c1.write_text("id,name\n1,Ada\n", encoding="utf-8")
            c2.write_text("order_id,total\n10,55\n", encoding="utf-8")

            merged = registry.run_tool("data_xlsx_sheets", [c1, c2], params={"mode": "merge"}, output_dir=out_dir)
            self.assertEqual(len(merged.outputs), 1)
            merged_p = Path(merged.outputs[0])
            wb = openpyxl.load_workbook(merged_p)
            try:
                self.assertEqual(wb.sheetnames, ["users", "orders"])
                self.assertTrue(wb["users"]["A1"].font.bold)
            finally:
                wb.close()

            split_res = registry.run_tool("data_xlsx_sheets", merged_p, params={"mode": "split"}, output_dir=out_dir)
            self.assertEqual(len(split_res.outputs), 2)
            texts = [Path(p).read_text(encoding="utf-8") for p in split_res.outputs]
            self.assertTrue(any("Ada" in t for t in texts))
            self.assertTrue(any("55" in t for t in texts))

    def test_42_data_env_ini(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"

            ini_p = d / "app.ini"
            ini_p.write_text("[server]\nhost = 127.0.0.1\nport = 8765\n", encoding="utf-8")
            r_json = registry.run_tool("data_env_ini", ini_p, output_dir=out_dir)
            ini_data = json.loads(Path(r_json.outputs[0]).read_text(encoding="utf-8"))
            self.assertEqual(ini_data["server"]["port"], "8765")

            r_ini = registry.run_tool("data_env_ini", Path(r_json.outputs[0]), params={"target": "ini"}, output_dir=out_dir)
            self.assertIn("[server]", Path(r_ini.outputs[0]).read_text(encoding="utf-8"))

            env_p = d / "sample.env"
            env_p.write_text('# comment\nexport APP_NAME="Omni Convert"\nPORT=8080\n', encoding="utf-8")
            r_env_json = registry.run_tool("data_env_ini", env_p, output_dir=out_dir)
            env_data = json.loads(Path(r_env_json.outputs[0]).read_text(encoding="utf-8"))
            self.assertEqual(env_data, {"APP_NAME": "Omni Convert", "PORT": "8080"})

            r_env_back = registry.run_tool("data_env_ini", Path(r_env_json.outputs[0]), params={"target": "env"}, output_dir=out_dir)
            env_text = Path(r_env_back.outputs[0]).read_text(encoding="utf-8")
            self.assertIn('APP_NAME="Omni Convert"', env_text)
            self.assertIn("PORT=8080", env_text)

            prop_p = d / "config.properties"
            prop_p.write_text("app.mode=offline\napp.retries: 3\n", encoding="utf-8")
            r_prop_json = registry.run_tool("data_env_ini", prop_p, output_dir=out_dir)
            self.assertEqual(
                json.loads(Path(r_prop_json.outputs[0]).read_text(encoding="utf-8")),
                {"app.mode": "offline", "app.retries": "3"},
            )

            bad_env = d / "bad.env"
            bad_env.write_text("VALID=1\nINVALID_LINE_WITHOUT_EQUALS\n", encoding="utf-8")
            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("data_env_ini", bad_env, output_dir=out_dir)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_43_data_format_lint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"

            valid_samples = {
                "sample.json": '{"b":2,"a":1}',
                "sample.yaml": "a: 1\nb:\n  - x\n",
                "sample.xml": "<root><a>1</a><b>2</b></root>",
                "sample.html": "<!DOCTYPE html><html><body><p>Hi</p><br></body></html>",
                "sample.css": "body { color: #fff; margin: 0; }",
                "sample.sql": "select id, name from items where id = 1;",
            }
            for fname, body in valid_samples.items():
                p = d / fname
                p.write_text(body, encoding="utf-8")
                r_pretty = registry.run_tool("data_format_lint", p, params={"mode": "pretty"}, output_dir=out_dir)
                self.assertTrue(Path(r_pretty.outputs[0]).stat().st_size > 0)
                r_min = registry.run_tool("data_format_lint", p, params={"mode": "minify"}, output_dir=out_dir)
                self.assertTrue(Path(r_min.outputs[0]).stat().st_size > 0)
                r_val = registry.run_tool("data_format_lint", p, params={"mode": "validate"}, output_dir=out_dir)
                self.assertTrue(r_val.data["valid"])

            invalid_samples = {
                "bad.json": '{"a": 1,}',
                "bad.yaml": "a: [1, 2\n",
                "bad.xml": "<root><a></root>",
                "bad.html": "<div><span></div>",
                "bad.css": "body { color: red; ",
                "bad_plain.css": "not valid css rules",
                "bad.sql": "SELECT * FROM items WHERE name = 'unclosed",
            }
            for fname, body in invalid_samples.items():
                p = d / fname
                p.write_text(body, encoding="utf-8")
                with self.assertRaises(ConversionError, msg=f"Expected INVALID_INPUT for {fname}") as ctx:
                    registry.run_tool("data_format_lint", p, params={"mode": "validate"}, output_dir=out_dir)
                self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_44_data_table_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"
            src = d / "dirty.csv"
            src.write_text(
                " id , name , score , extra \n"
                " 1 ,  Alice  , 10 , x \n"
                "   ,   ,   ,   \n"
                " 1 , Alice , 10 , x \n"
                " 2 , Bob , 30 , y \n"
                " 3 , Cara , 5 , z \n",
                encoding="utf-8",
            )
            res = registry.run_tool(
                "data_table_clean",
                src,
                params={
                    "trim": True,
                    "drop_empty": True,
                    "dedup": True,
                    "filter_expr": "score>=10",
                    "sort_by": "-score",
                    "select_cols": "name,score",
                    "rename_cols": "score:points",
                    "target": "csv",
                },
                output_dir=out_dir,
            )
            out_p = Path(res.outputs[0])
            with out_p.open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(rows, [{"name": "Bob", "points": "30"}, {"name": "Alice", "points": "10"}])

            xlsx_in = fixtures.make_xlsx(d)
            res_xlsx = registry.run_tool(
                "data_table_clean",
                xlsx_in,
                params={"filter_expr": "value>50", "target": "xlsx"},
                output_dir=out_dir,
            )
            self.assertEqual(res_xlsx.data["rows_after"], 1)
            self.assertTrue(Path(res_xlsx.outputs[0]).suffix == ".xlsx")

            with self.assertRaises(ConversionError) as ctx_bad_filter:
                registry.run_tool("data_table_clean", src, params={"filter_expr": "missing_col=1"}, output_dir=out_dir)
            self.assertEqual(ctx_bad_filter.exception.code, "INVALID_INPUT")

    def test_45_data_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"
            db_p = fixtures.make_sqlite(d)

            r_insp = registry.run_tool("data_sqlite", db_p, params={"mode": "inspect"}, output_dir=out_dir)
            self.assertIn("items", r_insp.data["table_names"])
            self.assertEqual(r_insp.data["tables"]["items"]["row_count"], 2)

            r_exp_csv = registry.run_tool(
                "data_sqlite", db_p, params={"mode": "export_csv", "table": "items"}, output_dir=out_dir
            )
            self.assertIn("alpha", Path(r_exp_csv.outputs[0]).read_text(encoding="utf-8"))

            r_exp_json = registry.run_tool(
                "data_sqlite", db_p, params={"mode": "export_json", "table": "items"}, output_dir=out_dir
            )
            exported = json.loads(Path(r_exp_json.outputs[0]).read_text(encoding="utf-8"))
            self.assertEqual(len(exported), 2)

            csv_in = d / "people.csv"
            csv_in.write_text("id,name,score\n10,Zed,4.5\n11,Mia,9.0\n", encoding="utf-8")
            r_imp = registry.run_tool(
                "data_sqlite", csv_in, params={"mode": "import", "table": "people"}, output_dir=out_dir
            )
            new_db = Path(r_imp.outputs[0])
            conn = sqlite3.connect(str(new_db))
            try:
                rows = conn.execute("SELECT id, name, score FROM people ORDER BY id").fetchall()
                self.assertEqual(rows, [(10, "Zed", 4.5), (11, "Mia", 9.0)])
            finally:
                conn.close()

            for bad_table in ("items; DROP TABLE items;--", "123bad", "bad name"):
                with self.assertRaises(ConversionError) as ctx:
                    registry.run_tool(
                        "data_sqlite", db_p, params={"mode": "export_csv", "table": bad_table}, output_dir=out_dir
                    )
                self.assertEqual(ctx.exception.code, "INVALID_INPUT")

            bad_db = fixtures.make_corrupt_file(d, "bad.db")
            with self.assertRaises(ConversionError) as ctx_bad:
                registry.run_tool("data_sqlite", bad_db, params={"mode": "inspect"}, output_dir=out_dir)
            self.assertEqual(ctx_bad.exception.code, "INVALID_INPUT")

            blob_db = d / "blob.db"
            bconn = sqlite3.connect(str(blob_db))
            try:
                bconn.execute("CREATE TABLE files (id INTEGER, raw BLOB)")
                bconn.execute("INSERT INTO files VALUES (1, ?)", (b"\xde\xad\xbe\xef",))
                bconn.commit()
            finally:
                bconn.close()
            r_blob = registry.run_tool(
                "data_sqlite", blob_db, params={"mode": "export_json", "table": "files"}, output_dir=out_dir
            )
            self.assertEqual(json.loads(Path(r_blob.outputs[0]).read_text(encoding="utf-8")), [{"id": 1, "raw": "deadbeef"}])

            with self.assertRaises(ConversionError):
                registry.run_tool("data_sqlite", csv_in, params={"mode": "import", "table": "bad;table"}, output_dir=out_dir)
            self.assertFalse(any(p.name.startswith(".tmp_omni_") for p in out_dir.iterdir()))

    def test_46_data_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"
            a = d / "a.json"
            b = d / "b.json"
            c = d / "c.json"
            a.write_text('{"b": 2, "a": 1}', encoding="utf-8")
            b.write_text('{"a": 1, "b": 2}', encoding="utf-8")
            c.write_text('{"a": 1, "b": 99, "added": true}', encoding="utf-8")

            r_same = registry.run_tool(
                "data_diff", [a, b], params={"output_format": "txt", "canonical": True}, output_dir=out_dir
            )
            self.assertTrue(r_same.data["identical"])

            r_txt = registry.run_tool(
                "data_diff", [a, c], params={"output_format": "txt"}, output_dir=out_dir
            )
            self.assertFalse(r_txt.data["identical"])
            txt_diff = Path(r_txt.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("99", txt_diff)

            r_html = registry.run_tool(
                "data_diff", [a, c], params={"output_format": "html"}, output_dir=out_dir
            )
            html_diff = Path(r_html.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("<table", html_diff)
            self.assertIn("added", html_diff)

            with self.assertRaises(ConversionError) as ctx_one:
                registry.run_tool("data_diff", [a], output_dir=out_dir)
            self.assertEqual(ctx_one.exception.code, "INVALID_INPUT")

            empty_json = fixtures.make_empty_file(d, "empty.json")
            with self.assertRaises(ConversionError) as ctx_empty:
                registry.run_tool("data_json_yaml", empty_json, output_dir=out_dir)
            self.assertEqual(ctx_empty.exception.code, "INVALID_INPUT")

            r_default_dir = registry.run_tool("data_json_yaml", a)
            default_out = Path(r_default_dir.outputs[0])
            self.assertEqual(default_out.parent.name, "omniconvert_out")
            self.assertEqual(a.read_text(encoding="utf-8"), '{"b": 2, "a": 1}')

    def test_47_data_schema_infer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"
            records = [
                {"id": 1, "email": "ada@example.com", "active": True, "score": 9.5, "tags": ["dev"]},
                {"id": 2, "email": "bob@example.com", "active": False, "score": 8, "tags": []},
            ]
            src_json = d / "users.json"
            src_json.write_text(json.dumps(records), encoding="utf-8")

            res = registry.run_tool(
                "data_schema_infer",
                src_json,
                params={"output_format": "both", "title": "UserRecord"},
                output_dir=out_dir,
            )
            self.assertEqual(len(res.outputs), 2)
            schema_p = next(Path(p) for p in res.outputs if p.endswith(".json"))
            md_p = next(Path(p) for p in res.outputs if p.endswith(".md"))

            schema = json.loads(schema_p.read_text(encoding="utf-8"))
            self.assertEqual(schema["$schema"], "http://json-schema.org/draft-07/schema#")
            self.assertEqual(schema["title"], "UserRecord")
            self.assertEqual(schema["type"], "array")
            item_props = schema["items"]["properties"]
            self.assertEqual(item_props["id"]["type"], "integer")
            self.assertEqual(item_props["email"]["format"], "email")
            self.assertEqual(item_props["active"]["type"], "boolean")
            self.assertEqual(item_props["score"]["type"], "number")
            self.assertEqual(item_props["tags"]["type"], "array")

            md_txt = md_p.read_text(encoding="utf-8")
            self.assertIn("| Field Path |", md_txt)
            self.assertIn("email", md_txt)

            src_csv = d / "sample.csv"
            src_csv.write_text("id,name,active\n1,Ada,true\n2,Bob,false\n", encoding="utf-8")
            res_csv = registry.run_tool(
                "data_schema_infer", src_csv, params={"output_format": "schema"}, output_dir=out_dir
            )
            csv_schema = json.loads(Path(res_csv.outputs[0]).read_text(encoding="utf-8"))
            self.assertEqual(csv_schema["items"]["properties"]["id"]["type"], "integer")
            self.assertEqual(csv_schema["items"]["properties"]["active"]["type"], "boolean")

            bad_json = d / "bad.json"
            bad_json.write_text("{broken", encoding="utf-8")
            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("data_schema_infer", bad_json, output_dir=out_dir)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_48_table_exports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"
            src = d / "people.csv"
            src.write_text("id,name\n1,Ada\n2,Bob\n", encoding="utf-8")

            md_res = registry.run_tool("data_tabular_convert", src, params={"target": "md"}, output_dir=out_dir)
            md_text = Path(md_res.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("| id | name |", md_text)
            self.assertIn("| 1 | Ada |", md_text)

            html_res = registry.run_tool("data_tabular_convert", src, params={"target": "html"}, output_dir=out_dir)
            self.assertIn("<table>", Path(html_res.outputs[0]).read_text(encoding="utf-8"))

            sql_res = registry.run_tool("data_tabular_convert", src, params={"target": "sql"}, output_dir=out_dir)
            self.assertIn("INSERT INTO", Path(sql_res.outputs[0]).read_text(encoding="utf-8"))

            pdf_res = registry.run_tool("data_table_pdf", src, params={"page_size": "a4"}, output_dir=out_dir)
            self.assertTrue(Path(pdf_res.outputs[0]).read_bytes().startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
