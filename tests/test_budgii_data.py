"""Run with: python3 -m unittest discover tests"""

import gzip
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "server"))
import budgii_data

LOGIN = "me@example.com"


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.server = budgii_data.make_server(self.root, LOGIN, 0, "127.0.0.1")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def call(self, path, body=None, login=LOGIN, headers=None):
        head = {"Tailscale-User-Login": login, "X-Budgii": "1"} | (headers or {})
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.server.server_address[1]}{path}",
            data=None if body is None else json.dumps(body).encode(),
            method="GET" if body is None else "PUT",
            headers=head,
        )
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)

    def put(self, data, sha=None, name="cfg.json", **kw):
        return self.call(f"/api/files/{name}", {"sha": sha, "data": data}, **kw)

    def test_round_trip_and_history(self):
        self.assertEqual(self.call("/api/ping")[1]["ready"], False)
        first = self.put({"a": "è"})[1]["sha"]
        self.assertEqual(self.call("/api/ping")[1]["ready"], True)
        self.assertEqual(self.call("/api/files/cfg.json"), (200, {"sha": first, "data": {"a": "è"}}))
        second = self.put({"a": 2}, first)[1]["sha"]
        self.assertEqual(self.call("/api/files")[1], [{"name": "cfg.json", "sha": second}])
        (old,) = (self.root / "history").glob("*.gz")
        self.assertEqual(json.loads(gzip.decompress(old.read_bytes())), {"a": "è"})

    def test_stale_write_is_refused(self):
        sha = self.put({"a": 1})[1]["sha"]
        self.put({"a": 2}, sha)
        self.assertEqual(self.put({"a": 3}, sha)[0], 409)
        self.assertEqual(self.put({"a": 3}, None)[0], 409)
        self.assertEqual(self.call("/api/files/cfg.json")[1]["data"], {"a": 2})

    def test_parallel_writes_have_one_winner(self):
        sha = self.put({"n": -1})[1]["sha"]
        results = []
        threads = [threading.Thread(target=lambda i=i: results.append(self.put({"n": i}, sha)[0])) for i in range(12)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(results), [200] + [409] * 11)

    def test_access(self):
        self.assertEqual(self.call("/api/files", login="other@example.com")[0], 403)
        self.assertEqual(self.call("/api/files", login="")[0], 403)
        self.assertEqual(self.put({"a": 1}, login="other@example.com")[0], 403)
        self.assertEqual(self.put({"a": 1}, headers={"X-Budgii": "0"})[0], 403)
        self.assertEqual(budgii_data.Store(self.root).list(), [])
        with self.assertRaises(SystemExit):
            budgii_data.make_server(self.root, "", 0)

    def test_bad_requests(self):
        for name in ("../cfg.json", "history", "tx-26.json", "cfg.json%00", "cfg.json/", "other.json"):
            self.assertEqual(self.put({"a": 1}, name=name)[0], 404, name)
        self.assertEqual(self.put({})[0], 400)
        self.assertEqual(self.put([1])[0], 400)
        self.assertEqual(self.call("/api/files/cfg.json", {"data": {"a": 1}})[0], 400)

    def test_history_keeps_recent_and_last_of_each_day(self):
        store = budgii_data.Store(self.root)
        for day in ("20260101", "20260102"):
            for i in range(150):
                (store.history / f"cfg.json.{day}T{i:06d}.000000Z.gz").touch()
        store._prune("cfg.json")
        names = sorted(p.name for p in store.history.iterdir())
        self.assertEqual(len(names), 201)
        self.assertIn("20260101T000099", names[0])


if __name__ == "__main__":
    unittest.main()
