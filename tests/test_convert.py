import json, os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import sync

STRUCT = {
    "primaryIntensityMetric": "percentOfFtp",
    "primaryLengthMetric": "duration",
    "structure": [
        {"type": "step", "length": {"value": 1, "unit": "repetition"},
         "steps": [{"name": "Warm up", "length": {"value": 600, "unit": "second"},
                    "targets": [{"minValue": 50, "maxValue": 65}]}]},
        {"type": "repetition", "length": {"value": 5, "unit": "repetition"},
         "steps": [
             {"name": "Hard", "length": {"value": 240, "unit": "second"},
              "targets": [{"minValue": 105, "maxValue": 110},
                          {"minValue": 90, "maxValue": 100, "unit": "roundOrStridePerMinute"}]},
             {"name": "Easy", "length": {"value": 120, "unit": "second"},
              "targets": [{"minValue": 55}]}]},
        {"type": "step", "length": {"value": 1, "unit": "repetition"},
         "steps": [{"name": "Cool-down", "length": {"value": 3900, "unit": "second"},
                    "targets": [{"minValue": 50, "maxValue": 50}]}]},
    ],
}

class T(unittest.TestCase):
    def test_structure(self):
        self.assertEqual(sync.structure_to_text(STRUCT),
            "- Warm up 10m 50-65%\n\n5x\n- Hard 4m 105-110% 90-100rpm\n- Easy 2m 55%\n\n- Cool down 1h5m 50%")

    def test_structure_as_string_and_event(self):
        w = {"workoutId": 42, "workoutDay": "2026-12-21T00:00:00", "workoutTypeValueId": 2,
             "title": "VO2", "description": "Go hard", "coachComments": "Fuel well",
             "structure": json.dumps(STRUCT), "totalTimePlanned": 1.5, "tssPlanned": 80}
        tp_id, e = sync.to_event(w)
        self.assertEqual(tp_id, "tp:42")
        self.assertEqual(e["type"], "Ride"); self.assertEqual(e["category"], "WORKOUT")
        self.assertIn("5x\n- Hard", e["description"])
        self.assertTrue(e["description"].endswith("(from TrainingPeaks, tp:42)"))
        self.assertEqual(sync.MARKER_RE.search(e["description"]).group(0), "tp:42")

    def test_unstructured_run_and_skips(self):
        w = {"workoutId": 7, "workoutDay": "2026-12-22T00:00:00", "workoutTypeValueId": 3,
             "title": "Easy run", "totalTimePlanned": 0.75, "distancePlanned": 8000}
        _, e = sync.to_event(w)
        self.assertEqual((e["moving_time"], e["distance"]), (2700, 8000.0))
        self.assertTrue(sync.is_unplanned_completed({"totalTime": 1.0}))
        self.assertFalse(sync.is_unplanned_completed({"totalTime": 1.0, "totalTimePlanned": 1.0}))

    def test_unknown_metric_falls_back_to_text(self):
        s = dict(STRUCT, primaryIntensityMetric="rpe")
        _, e = sync.to_event({"workoutId": 1, "workoutDay": "2026-12-22T00:00:00",
                              "workoutTypeValueId": 2, "structure": s, "totalTimePlanned": 1})
        self.assertNotIn("5x", e["description"]); self.assertEqual(e["moving_time"], 3600)

    def test_note_and_events(self):
        k, e = sync.note_to_event({"id": 9, "noteDate": "2027-01-25T00:00:00", "title": "Travel", "description": "Away"})
        self.assertEqual((k, e["category"], e["name"]), ("tpnote:9", "NOTE", "Travel"))
        self.assertEqual(sync.MARKER_RE.search(e["description"]).group(0), "tpnote:9")
        k, e = sync.race_to_event({"id": 3, "eventDate": "2027-03-21T00:00:00", "name": "Spring Classic",
                                   "eventType": "CyclingRoad", "atpPriority": "A", "goals": [{"text": "Top 10"}]})
        self.assertEqual((k, e["category"], e["type"], e["name"]), ("tpevent:3", "RACE_A", "Ride", "Spring Classic"))
        self.assertIn("* Top 10", e["description"])
        k, e = sync.race_to_event({"id": 4, "eventDate": "2027-02-13T00:00:00", "name": "Camp", "eventType": "OtherOther"})
        self.assertEqual((e["category"], e["name"]), ("NOTE", "Event: Camp"))

    def test_cookie(self):
        for raw in ["abc123", "Production_tpAuth=abc123", "foo=1; Production_tpAuth=abc123; bar=2"]:
            self.assertEqual(sync.normalise_cookie(raw), "Production_tpAuth=abc123")

if __name__ == "__main__":
    unittest.main()
