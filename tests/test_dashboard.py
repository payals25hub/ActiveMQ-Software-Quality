"""Dashboard smoke tests against the persisted replay and saved evaluation artifacts."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from streamlit.testing.v1 import AppTest

from dashboard import app


class DashboardTest(unittest.TestCase):
    def setUp(self):
        self.ui = AppTest.from_file(str(app.ROOT / "dashboard" / "app.py"), default_timeout=25)

    def show(self, page="Overview"):
        self.ui.run()
        if page != "Overview":
            self.ui.radio[0].set_value(page).run()
        self.assertFalse(self.ui.exception)
        self.assertFalse(self.ui.error)

    def test_overview_matches_database(self):
        self.show()
        with app.read_database(app.DBS["Historical replay"]) as db:
            reference = {label: f"{db.execute(sql).fetchone()[0]:,}" for label, sql in app.COUNTS.items()}
            identity = db.execute("SELECT * FROM twin").fetchone()
        self.assertEqual({item.label: item.value for item in self.ui.metric}, reference)
        self.assertEqual(self.ui.code[0].value, identity["checkpoint"])
        self.assertTrue(any(identity["synchronized_at"] in item.value for item in self.ui.markdown))
        self.assertTrue(any("recorded mode: replay" in item.value for item in self.ui.caption))

    def test_explorer_defaults_to_queue_and_matches_risk_history(self):
        self.show("File risk explorer")
        self.assertEqual(next(widget.value for widget in self.ui.selectbox if widget.label == "File to inspect"), app.QUEUE)
        with app.read_database(app.DBS["Historical replay"]) as db:
            expected = app.table(db, app.HISTORY_SQL, (app.QUEUE,))
        self.assertEqual(list(self.ui.dataframe[1].value["raw_score"]), list(expected["raw_score"]))
        self.assertEqual(len(self.ui.get("plotly_chart")), 1)
        self.assertFalse(self.ui.info)
        self.ui.text_input[0].set_value("Queue.java").run()
        self.assertFalse(self.ui.exception)
        self.assertTrue(self.ui.dataframe[0].value["File"].str.contains("Queue.java", regex=False).all())
        self.ui.text_input[0].set_value("no-file-with-this-name").run()
        self.assertTrue(any("No files match" in item.value for item in self.ui.info))

    def test_scored_and_unscored_are_distinct(self):
        self.show("File risk explorer")
        frame = self.ui.dataframe[0].value
        self.assertTrue(frame.loc[frame["Score state"] == "Unscored", "Latest change score"].isna().all())
        self.assertTrue(frame.loc[frame["Score state"] == "Unsupported", "Latest change score"].isna().all())
        self.assertIn("Scored", set(frame["Score state"]))
        self.ui.multiselect[0].set_value(["Unsupported"]).run()
        self.assertFalse(self.ui.exception)
        self.assertEqual(set(self.ui.dataframe[0].value["Score state"]), {"Unsupported"})

    def test_alert_count_github_links_and_filter(self):
        self.show("Alerts")
        with app.read_database(app.DBS["Historical replay"]) as db:
            expected = app.table(db, app.ALERT_SQL)
        frame = self.ui.dataframe[0].value
        self.assertEqual(len(frame), len(expected))
        self.assertEqual(list(frame["Raw risk score"]), list(expected["raw_score"]))
        self.assertTrue(frame["GitHub"].str.startswith(app.UPSTREAM + "/commit/").all())
        self.assertIsNone(app.commit_url("https://github.com/other/repository", "a" * 40))
        self.ui.text_input[0].set_value(expected.iloc[0]["revision"]).run()
        self.assertFalse(self.ui.exception)
        self.assertEqual(set(self.ui.dataframe[0].value["Commit"]), {expected.iloc[0]["revision"]})

    def test_model_performance_matches_saved_reports(self):
        self.show("Model performance")
        result = app.artifact_json(app.REPORTS / "test_metrics.json")["test"]["selected_tuned"]
        metrics = {item.label: item.value for item in self.ui.metric}
        self.assertEqual(metrics["Average Precision"], f"{result['average_precision']:.4f}")
        self.assertEqual(metrics["ROC-AUC"], f"{result['roc_auc']:.4f}")
        self.assertEqual(metrics["F1"], f"{result['f1']:.4f}")
        plots = self.ui.get("plotly_chart")
        self.assertEqual(len(plots), 2)
        matrix = json.loads(plots[0].proto.spec)
        for axis in ("xaxis", "yaxis"):
            self.assertEqual(matrix["layout"][axis]["type"], "category")
            self.assertEqual(matrix["layout"][axis]["tickvals"], ["No observed link", "Observed link"])
        self.assertEqual(len(self.ui.get("image")), 2)
        self.assertEqual(len(self.ui.dataframe[1].value), 7)
        self.assertEqual(self.ui.dataframe[0].value.loc["Accuracy", "Dummy prior · 0.5"],
                         app.artifact_json(app.REPORTS / "test_metrics.json")["test"]["dummy_prior"]["accuracy"])

    def test_auto_refresh_configuration(self):
        self.show()
        self.ui.toggle[0].set_value(True).run()
        self.ui.number_input[0].set_value(7).run()
        self.assertFalse(self.ui.exception)
        self.assertFalse(self.ui.error)
        self.assertTrue(self.ui.metric)

    def test_live_source_selection(self):
        self.show()
        database = next(widget for widget in self.ui.selectbox if widget.label == "Database")
        database.set_value("Live monitoring").run()
        self.assertFalse(self.ui.exception)
        if not app.DBS["Live monitoring"].is_file():
            self.assertTrue(any("Database missing" in item.value for item in self.ui.info))

    def test_live_checkpoint_and_demo_score_match_sqlite(self):
        live_path = app.DBS["Live monitoring"]
        if not live_path.is_file():
            self.skipTest("An integrated live demonstration has not been run.")
        with app.read_database(live_path) as db:
            identity = db.execute("SELECT * FROM twin").fetchone()
            history = app.table(db, app.HISTORY_SQL, (app.QUEUE,))
            expected = {label: f"{db.execute(sql).fetchone()[0]:,}" for label, sql in app.COUNTS.items()}
        if not identity or identity["mode"] != "live" or history.empty:
            self.skipTest("This live database does not have a Queue.java demonstration.")
        self.show()
        database = next(widget for widget in self.ui.selectbox if widget.label == "Database")
        database.set_value("Live monitoring").run()
        self.assertEqual(self.ui.code[0].value, identity["checkpoint"])
        self.assertEqual({item.label: item.value for item in self.ui.metric}, expected)
        self.ui.radio[0].set_value("File risk explorer").run()
        self.assertFalse(self.ui.exception)
        actual = self.ui.dataframe[1].value
        self.assertEqual(list(actual["revision"]), list(history["revision"]))
        self.assertEqual(list(actual["raw_score"]), list(history["raw_score"]))


        parent = app.ROOT / ".venv" / "tmp"
        with tempfile.TemporaryDirectory(dir=parent) as directory:
            missing = Path(directory) / "missing.db"
            with self.assertRaises(sqlite3.OperationalError):
                with app.read_database(missing):
                    self.fail("Missing database opened as a writable file.")
            self.assertFalse(missing.exists())

    def test_empty_snapshot_and_concurrent_write(self):
        parent = app.ROOT / ".venv" / "tmp"
        with tempfile.TemporaryDirectory(dir=parent) as directory:
            path = Path(directory) / "empty.db"
            from digital_twin.state_manager import StateManager
            state = StateManager(path)
            with state.connection() as writer, app.read_database(path) as reader:
                self.assertIsNone(reader.execute("SELECT * FROM twin").fetchone())
                writer.execute("INSERT INTO sync_events(checkpoint,target,code,detail,first_seen,last_seen) "
                               "VALUES ('','target','example','detail','now','now')")
                self.assertEqual(reader.execute("SELECT count(*) FROM sync_events").fetchone()[0], 0)
                with self.assertRaises(sqlite3.OperationalError):
                    reader.execute("DELETE FROM sync_events")


if __name__ == "__main__":
    unittest.main()

