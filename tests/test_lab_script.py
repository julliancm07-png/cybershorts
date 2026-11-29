"""scripts/lab.py: the request file is removed first thing, even when the config cannot be loaded."""
import importlib.util
import os
import signal
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "lab.py"


def load_script():
    spec = importlib.util.spec_from_file_location("lab_script_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class RequestFileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("APP_DIR")
        os.environ["APP_DIR"] = self._tmp.name
        self._sig = signal.getsignal(signal.SIGTERM)
        (Path(self._tmp.name) / "data").mkdir()
        self.req = Path(self._tmp.name) / "data" / "lab.request"
        self.req.write_text("x")
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        signal.signal(signal.SIGTERM, self._sig)
        if self._old is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old
        self._tmp.cleanup()

    def test_deleted_before_config_load_even_when_load_fails(self):
        mod = load_script()
        with mock.patch("cybershorts.config.load", side_effect=RuntimeError("bad yaml")):
            with self.assertRaises(RuntimeError):
                mod.main(["poll"])
        self.assertFalse(self.req.exists())

    def test_request_means_on_demand(self):
        mod = load_script()
        with mock.patch("cybershorts.config.load", return_value=object()), \
                mock.patch("cybershorts.lab.run", return_value=0) as run:
            self.assertEqual(mod.main(["poll"]), 0)
        self.assertFalse(self.req.exists())
        self.assertTrue(run.call_args.kwargs["on_demand"])

    def test_no_request_no_on_demand(self):
        self.req.unlink()
        mod = load_script()
        with mock.patch("cybershorts.config.load", return_value=object()), \
                mock.patch("cybershorts.lab.run", return_value=0) as run:
            mod.main(["poll"])
        self.assertFalse(run.call_args.kwargs["on_demand"])

    def test_ideas_leaves_the_request_alone(self):
        mod = load_script()
        with mock.patch("cybershorts.config.load", return_value=object()), \
                mock.patch("cybershorts.lab_ideas.run"):
            mod.main(["ideas"])
        self.assertTrue(self.req.exists())


if __name__ == "__main__":
    unittest.main()
