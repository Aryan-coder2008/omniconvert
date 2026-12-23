"""Tests for OmniConvert local HTTP server, security guards, and CLI."""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

from PIL import Image

from omniconvert import cli, server
from tests import fixtures


def _build_multipart(
    fields: dict[str, str],
    files: list[tuple[str, str, bytes, str]],
) -> tuple[bytes, str]:
    boundary = "----OmniTestBoundary7a9f3e"
    chunks: list[bytes] = []
    for name, val in fields.items():
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{val}\r\n"
            ).encode("utf-8")
        )
    for field_name, filename, data, ctype in files:
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
                f"Content-Type: {ctype}\r\n\r\n"
            ).encode("utf-8")
            + data
            + b"\r\n"
        )
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class TestOmniServer(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.sessions_root = self.tmp_path / "sessions"
        self.presets_path = self.tmp_path / "presets.json"
        self.httpd = server.create_server(
            port=0,
            sessions_root=self.sessions_root,
            presets_path=self.presets_path,
            default_output_dir=self.tmp_path / "default_out",
        )
        self.port = self.httpd.server_port
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.token = self.httpd.token
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)
        self._tmp.cleanup()

    def _request_raw(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, raw
        finally:
            conn.close()

    def _post_json(
        self,
        path: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        hdrs = {
            "Content-Type": "application/json",
            "X-Omni-Token": self.token,
            "Origin": self.base_url,
        }
        if headers is not None:
            hdrs.update(headers)
        status, _, raw = self._request_raw("POST", path, json.dumps(payload).encode("utf-8"), hdrs)
        return status, json.loads(raw.decode("utf-8"))

    def test_binds_to_loopback_and_injects_token(self) -> None:
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")
        status, headers, raw = self._request_raw("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("content-type", ""))
        html = raw.decode("utf-8")
        self.assertNotIn("__OMNI_TOKEN__", html)
        self.assertIn(self.token, html)

    def test_static_asset_and_traversal_block(self) -> None:
        status, headers, _ = self._request_raw("GET", "/styles/app.css")
        self.assertEqual(status, 200)
        self.assertIn("text/css", headers.get("content-type", ""))

        for bad_path in ("/../omniconvert/models.py", "/%2e%2e/omniconvert/models.py"):
            st, _, raw = self._request_raw("GET", bad_path)
            self.assertEqual(st, 403, f"Expected 403 for {bad_path}, got {st}")
            data = json.loads(raw.decode("utf-8"))
            self.assertFalse(data["ok"])
            self.assertEqual(data["error"]["code"], "SAFETY_BLOCK")

    def test_post_security_token_and_origin_enforcement(self) -> None:
        payload = json.dumps({"tool_id": "util_encode", "local_paths": [], "params": {"text": "hi"}}).encode("utf-8")

        # Missing token -> 403 SAFETY_BLOCK
        st, _, raw = self._request_raw(
            "POST",
            "/api/run",
            payload,
            {"Content-Type": "application/json", "Origin": self.base_url},
        )
        self.assertEqual(st, 403)
        self.assertEqual(json.loads(raw)["error"]["code"], "SAFETY_BLOCK")

        # Bad token -> 403 SAFETY_BLOCK
        st, _, raw = self._request_raw(
            "POST",
            "/api/run",
            payload,
            {"Content-Type": "application/json", "X-Omni-Token": "wrong-token", "Origin": self.base_url},
        )
        self.assertEqual(st, 403)
        self.assertEqual(json.loads(raw)["error"]["code"], "SAFETY_BLOCK")

        # Cross-origin Origin -> 403 SAFETY_BLOCK on all POST routes
        for route in ("/api/run", "/api/inspect", "/api/batch", "/api/presets"):
            for bad_origin in ("https://evil.example", f"http://127.0.0.1:{self.port + 1}", "null"):
                st, _, raw = self._request_raw(
                    "POST",
                    route,
                    payload,
                    {
                        "Content-Type": "application/json",
                        "X-Omni-Token": self.token,
                        "Origin": bad_origin,
                    },
                )
                self.assertEqual(st, 403, f"Expected 403 for {route} origin={bad_origin}")
                self.assertEqual(json.loads(raw)["error"]["code"], "SAFETY_BLOCK")

        # Spoofed Host header -> 403 SAFETY_BLOCK
        st, _, raw = self._request_raw(
            "POST",
            "/api/run",
            payload,
            {
                "Content-Type": "application/json",
                "X-Omni-Token": self.token,
                "Host": "evil.example:8765",
            },
        )
        self.assertEqual(st, 403)
        self.assertEqual(json.loads(raw)["error"]["code"], "SAFETY_BLOCK")

        # Localhost origin on same port -> allowed
        st, data = self._post_json(
            "/api/run",
            {"tool_id": "util_encode", "local_paths": [], "params": {"text": "hi"}},
            headers={"Origin": f"http://localhost:{self.port}"},
        )
        self.assertEqual(st, 200)
        self.assertTrue(data["ok"])

    def test_health_and_tools_endpoints(self) -> None:
        st, _, raw = self._request_raw("GET", "/api/health")
        self.assertEqual(st, 200)
        health = json.loads(raw.decode("utf-8"))
        self.assertTrue(health["ok"])
        self.assertTrue(health["engines"]["python"])
        self.assertIsInstance(health["engines"]["ffmpeg"], bool)
        self.assertIsInstance(health["engines"]["7z"], bool)
        self.assertIsInstance(health["engines"]["woff2"], bool)
        self.assertEqual(health["capabilities"]["python"], True)
        self.assertIn("python_version", health)
        self.assertIn("output_dir", health)

        st, _, raw = self._request_raw("GET", "/api/tools")
        self.assertEqual(st, 200)
        tools_payload = json.loads(raw.decode("utf-8"))
        self.assertTrue(tools_payload["ok"])
        self.assertEqual(tools_payload["count"], len(tools_payload["tools"]))
        ids = {tool["id"] for tool in tools_payload["tools"]}
        self.assertTrue({
            "pdf_crop", "pdf_form_fill", "pdf_ocr", "doc_office_pdf", "sub_convert",
            "sub_transcribe", "img_remove_background", "ebook_convert", "ebook_metadata",
        }.issubset(ids))

        st, _, raw = self._request_raw("GET", "/api/tools?category=IMG&query=resize")
        self.assertEqual(st, 200)
        filtered = json.loads(raw.decode("utf-8"))
        self.assertTrue(any(t["id"] == "img_resize" for t in filtered["tools"]))

    def test_show_output_only_opens_a_saved_conversion_folder(self) -> None:
        png = fixtures.make_png(self.tmp_path, "show-output.png")
        out_dir = self.tmp_path / "Saved Files"
        with patch.object(server.os, "startfile", create=True) as show_folder:
            status, result = self._post_json("/api/run", {
                "tool_id": "img_convert",
                "local_paths": [str(png)],
                "output_dir": str(out_dir),
                "params": {"format": "JPG"},
            })
            self.assertEqual(status, 200)
            location, = result["output_locations"]
            self.assertEqual(Path(location["folder"]), out_dir.resolve())
            status, _ = self._post_json("/api/show-output", {"id": location["id"]}, {"X-Omni-Token": "wrong"})
            self.assertEqual(status, 403)
            status, _ = self._post_json("/api/show-output", {"id": str(png)})
            self.assertEqual(status, 404)
            show_folder.assert_not_called()
            status, result = self._post_json("/api/show-output", {"id": location["id"]})
            self.assertEqual((status, result), (200, {"ok": True}))
            show_folder.assert_called_once_with(str(out_dir.resolve()))

    def test_inspect_multipart_and_local_paths(self) -> None:
        png = fixtures.make_png(self.tmp_path, "inspect_sample.png")
        pdf = fixtures.make_pdf(self.tmp_path, "inspect_sample.pdf")

        # JSON local_paths inspect
        st, data = self._post_json("/api/inspect", {"local_paths": [str(png), str(pdf)]})
        self.assertEqual(st, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["files"][0]["width"], 64)
        self.assertEqual(data["files"][0]["height"], 64)
        self.assertEqual(data["files"][1]["pages"], 2)

        # Inspect multiple uploads alongside a local input.
        body, ctype = _build_multipart(
            {"local_paths": json.dumps([str(pdf)])},
            [
                ("files", "up.png", png.read_bytes(), "image/png"),
                ("files", "second.png", png.read_bytes(), "image/png"),
            ],
        )
        st, _, raw = self._request_raw(
            "POST",
            "/api/inspect",
            body,
            {"Content-Type": ctype, "X-Omni-Token": self.token, "Origin": self.base_url},
        )
        self.assertEqual(st, 200)
        mp_data = json.loads(raw.decode("utf-8"))
        self.assertTrue(mp_data["ok"])
        self.assertEqual(mp_data["count"], 3)
        self.assertEqual([item["name"] for item in mp_data["files"]], ["up.png", "second.png", pdf.name])
        self.assertEqual(mp_data["files"][0]["width"], 64)
        self.assertEqual(mp_data["files"][2]["pages"], 2)

    def test_background_job_reports_elapsed_time_and_result(self) -> None:
        png = fixtures.make_png(self.tmp_path, "job.png")
        status, started = self._post_json("/api/jobs", {
            "tool_id": "img_convert",
            "local_paths": [str(png)],
            "output_dir": str(self.tmp_path / "job_out"),
            "params": {"format": "WEBP"},
        })
        self.assertEqual(status, 202)
        self.assertTrue(started["ok"])
        self.assertEqual(started["status"], "running")
        self.assertTrue(started["job_id"])

        missing_token, _, raw = self._request_raw("GET", f"/api/jobs/{started['job_id']}")
        self.assertEqual(missing_token, 403)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["code"], "SAFETY_BLOCK")

        deadline = time.time() + 10
        snapshot = started
        while time.time() < deadline:
            st, _, raw = self._request_raw(
                "GET",
                f"/api/jobs/{started['job_id']}",
                headers={"X-Omni-Token": self.token},
            )
            self.assertEqual(st, 200)
            snapshot = json.loads(raw.decode("utf-8"))
            self.assertGreaterEqual(snapshot["elapsed_ms"], 0)
            if snapshot["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(snapshot["status"], "done")
        self.assertTrue(snapshot["result"]["ok"])
        self.assertEqual(snapshot["result"]["tool_id"], "img_convert")
        self.assertTrue(Path(snapshot["result"]["outputs"][0]).is_file())
        self.assertGreaterEqual(snapshot["result"]["duration_ms"], 0)

    def test_multipart_run_and_download_and_traversal_block(self) -> None:
        png = fixtures.make_png(self.tmp_path, "upload_me.png")
        body, ctype = _build_multipart(
            {
                "tool_id": "img_convert",
                "params": json.dumps({"format": "JPG", "quality": 85}),
            },
            # Attempt path traversal in uploaded filename; server must strip directory components.
            [("files", "../../evil_name.png", png.read_bytes(), "image/png")],
        )
        st, _, raw = self._request_raw(
            "POST",
            "/api/run",
            body,
            {"Content-Type": ctype, "X-Omni-Token": self.token, "Origin": self.base_url},
        )
        self.assertEqual(st, 200)
        res = json.loads(raw.decode("utf-8"))
        self.assertTrue(res["ok"])
        self.assertEqual(res["tool_id"], "img_convert")
        self.assertRegex(res["session"], r"^[A-Za-z0-9_-]+$")
        self.assertEqual(len(res["download_urls"]), 1)
        self.assertEqual(len(res["downloads"]), 1)
        dl_url = res["download_urls"][0]
        self.assertTrue(dl_url.startswith(f"/api/download/{res['session']}/"))
        self.assertEqual(res["downloads"][0]["url"], dl_url)

        # Fetch converted file via download endpoint
        st_dl, hdrs_dl, dl_bytes = self._request_raw("GET", dl_url)
        self.assertEqual(st_dl, 200)
        self.assertIn("attachment", hdrs_dl.get("content-disposition", ""))
        self.assertEqual(dl_bytes[:3], b"\xff\xd8\xff")

        # Traversal attempts on /api/download/ -> 403 SAFETY_BLOCK
        sess = res["session"]
        for bad_dl in (
            f"/api/download/{sess}/../../secret.txt",
            f"/api/download/{sess}/../in/evil_name.png",
            f"/api/download/{sess}/%2e%2e/in/evil_name.png",
            "/api/download/bad$session/evil_name.webp",
            f"/api/download/{sess}/sub/../../evil.txt",
        ):
            st_bad, _, raw_bad = self._request_raw("GET", bad_dl)
            self.assertEqual(st_bad, 403, f"Expected 403 for {bad_dl}, got {st_bad}")
            err = json.loads(raw_bad.decode("utf-8"))
            self.assertEqual(err["error"]["code"], "SAFETY_BLOCK")

        # Symlink inside session out dir pointing outside -> 403 SAFETY_BLOCK
        outside = self.tmp_path / "outside_secret.txt"
        outside.write_text("secret", encoding="utf-8")
        out_root = self.sessions_root / sess / "out"
        link_path = out_root / "leak.txt"
        try:
            os.symlink(outside, link_path)
        except OSError:
            pass
        else:
            st_sym, _, raw_sym = self._request_raw("GET", f"/api/download/{sess}/leak.txt")
            self.assertEqual(st_sym, 403)
            self.assertEqual(json.loads(raw_sym)["error"]["code"], "SAFETY_BLOCK")

    def test_json_local_paths_run_and_param_only_run(self) -> None:
        png = fixtures.make_png(self.tmp_path, "local.png")
        out_dir = self.tmp_path / "local_out"
        st, res = self._post_json(
            "/api/run",
            {
                "tool_id": "img_convert",
                "local_paths": [str(png)],
                "params": {"format": "WEBP"},
                "output_dir": str(out_dir),
            },
        )
        self.assertEqual(st, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["outputs"]), 1)
        out_file = Path(res["outputs"][0])
        self.assertTrue(out_file.is_file())
        self.assertEqual(out_file.parent.resolve(), out_dir.resolve())
        with Image.open(out_file) as im:
            self.assertEqual(im.format, "WEBP")

        # Parameter-only tool (util_encode without files)
        st2, res2 = self._post_json(
            "/api/run",
            {
                "tool_id": "util_encode",
                "local_paths": [],
                "params": {"codec": "base64", "mode": "encode", "text": "omniconvert"},
            },
        )
        self.assertEqual(st2, 200)
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["data"]["result"], "b21uaWNvbnZlcnQ=")

    def test_batch_endpoint_success_and_error_aggregation(self) -> None:
        png1 = fixtures.make_png(self.tmp_path, "batch1.png")
        png2 = fixtures.make_png(self.tmp_path, "batch2.png")
        body, ctype = _build_multipart(
            {
                "tool_id": "img_convert",
                "params": json.dumps({"format": "JPG"}),
            },
            [
                ("files", "batch1.png", png1.read_bytes(), "image/png"),
                ("files", "batch2.png", png2.read_bytes(), "image/png"),
            ],
        )
        st, _, raw = self._request_raw(
            "POST",
            "/api/batch",
            body,
            {"Content-Type": ctype, "X-Omni-Token": self.token, "Origin": self.base_url},
        )
        self.assertEqual(st, 200)
        res = json.loads(raw.decode("utf-8"))
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["download_urls"]), 2)
        self.assertEqual(len(res["items"]), 2)
        self.assertEqual(res["errors"], [])

        # Partial failure: one valid PNG and one invalid bytes file
        body_partial, ctype_partial = _build_multipart(
            {
                "tool_id": "img_convert",
                "params": json.dumps({"format": "WEBP"}),
            },
            [
                ("files", "good.png", png1.read_bytes(), "image/png"),
                ("files", "bad.png", b"not-a-valid-image", "image/png"),
            ],
        )
        st_p, _, raw_p = self._request_raw(
            "POST",
            "/api/batch",
            body_partial,
            {"Content-Type": ctype_partial, "X-Omni-Token": self.token, "Origin": self.base_url},
        )
        self.assertEqual(st_p, 200)
        res_p = json.loads(raw_p.decode("utf-8"))
        self.assertTrue(res_p["ok"])
        self.assertEqual(len(res_p["download_urls"]), 1)
        self.assertEqual(len(res_p["errors"]), 1)

    def test_presets_get_and_post(self) -> None:
        st, _, raw = self._request_raw("GET", "/api/presets")
        self.assertEqual(st, 200)
        empty_res = json.loads(raw.decode("utf-8"))
        self.assertTrue(empty_res["ok"])
        self.assertEqual(empty_res["presets"], [])

        steps = json.dumps([{"tool_id": "img_convert", "params": {"format": "WEBP"}}])
        st_post, post_res = self._post_json(
            "/api/presets",
            {
                "name": "web_webp",
                "tool_id": "util_pipeline",
                "params": {"action": "run", "steps": steps},
            },
        )
        self.assertEqual(st_post, 200)
        self.assertTrue(post_res["ok"])

        st_get, _, raw_get = self._request_raw("GET", "/api/presets")
        self.assertEqual(st_get, 200)
        get_res = json.loads(raw_get.decode("utf-8"))
        self.assertEqual(len(get_res["presets"]), 1)
        self.assertEqual(get_res["presets"][0]["name"], "web_webp")
        self.assertEqual(get_res["presets"][0]["tool_id"], "util_pipeline")

        # Verify util_pipeline run_preset executes the saved preset directly
        png = fixtures.make_png(self.tmp_path, "preset_src.png")
        out_dir = self.tmp_path / "preset_out"
        st_run, run_res = self._post_json(
            "/api/run",
            {
                "tool_id": "util_pipeline",
                "local_paths": [str(png)],
                "params": {
                    "action": "run_preset",
                    "preset_name": "web_webp",
                    "presets_path": str(self.presets_path),
                },
                "output_dir": str(out_dir),
            },
        )
        self.assertEqual(st_run, 200)
        self.assertTrue(run_res["ok"])
        self.assertEqual(len(run_res["outputs"]), 1)
        self.assertTrue(Path(run_res["outputs"][0]).is_file())

    def test_failed_multipart_run_and_batch_clean_up_sessions(self) -> None:
        before = set(self.sessions_root.iterdir())
        bad_body, bad_ctype = _build_multipart(
            {"tool_id": "img_convert", "params": json.dumps({"format": "WEBP"})},
            [("files", "corrupt.png", b"not-an-image", "image/png")],
        )
        st_run, _, raw_run = self._request_raw(
            "POST",
            "/api/run",
            bad_body,
            {"Content-Type": bad_ctype, "X-Omni-Token": self.token, "Origin": self.base_url},
        )
        self.assertEqual(st_run, 400)
        self.assertFalse(json.loads(raw_run)["ok"])
        self.assertEqual(set(self.sessions_root.iterdir()), before)

        st_batch, _, raw_batch = self._request_raw(
            "POST",
            "/api/batch",
            bad_body,
            {"Content-Type": bad_ctype, "X-Omni-Token": self.token, "Origin": self.base_url},
        )
        self.assertEqual(st_batch, 400)
        batch_data = json.loads(raw_batch)
        self.assertFalse(batch_data["ok"])
        self.assertIsNone(batch_data["session"])
        self.assertEqual(set(self.sessions_root.iterdir()), before)


class TestOmniCLI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_cli_list_inspect_run_and_errors(self) -> None:
        # list
        rc_list = cli.main(["list", "--category", "IMG", "--query", "resize"])
        self.assertEqual(rc_list, 0)

        # inspect valid
        rc_insp = cli.main(["inspect", "img_convert"])
        self.assertEqual(rc_insp, 0)

        # inspect unknown -> non-zero
        rc_bad_insp = cli.main(["inspect", "no_such_tool_xyz"])
        self.assertNotEqual(rc_bad_insp, 0)

        # run conversion via python -m omniconvert subprocess with --json
        png = fixtures.make_png(self.tmp_path, "cli_in.png")
        out_dir = self.tmp_path / "cli_out"
        repo_root = Path(__file__).resolve().parent.parent
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "omniconvert",
                "run",
                "img_convert",
                str(png),
                "--param",
                "format=WEBP",
                "--out",
                str(out_dir),
                "--json",
            ],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(Path(payload["outputs"][0]).is_file())

        # parameter-only run with 0 file inputs
        proc_enc = subprocess.run(
            [
                sys.executable,
                "-m",
                "omniconvert",
                "run",
                "util_encode",
                "--param",
                "text=hello",
                "--param",
                "codec=hex",
                "--json",
            ],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc_enc.returncode, 0, proc_enc.stderr)
        self.assertEqual(json.loads(proc_enc.stdout)["data"]["result"], "68656c6c6f")

        # ConversionError exits non-zero
        proc_err = subprocess.run(
            [
                sys.executable,
                "-m",
                "omniconvert",
                "run",
                "img_convert",
                str(self.tmp_path / "missing.png"),
                "--json",
            ],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(proc_err.returncode, 0)
        err_payload = json.loads(proc_err.stdout)
        self.assertFalse(err_payload["ok"])
        self.assertEqual(err_payload["error"]["code"], "INVALID_INPUT")

        # serve parser defaults
        parser = cli.build_parser()
        args = parser.parse_args(["serve", "--port", "8765", "--no-open"])
        self.assertEqual(args.command, "serve")
        self.assertEqual(args.port, 8765)
        self.assertTrue(args.no_open)


if __name__ == "__main__":
    unittest.main()
