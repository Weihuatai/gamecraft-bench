"""Offline tournament checks. No model calls or Godot runtime required."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

from gamecraft_bench.auto_research import idea8_pareto_pdr as selector


class TournamentTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.args = SimpleNamespace(
            candidates_json=self.root / "candidates.json",
            instruction=self.root / "instruction.md",
            output_dir=self.root,
            flash_model=selector.FLASH_MODEL,
            seed=8,
        )
        self.args.instruction.write_text("Compare the replays.")

    def run_bracket(self, names, votes):
        entries = []
        for name in names:
            folder = self.root / name
            folder.mkdir(exist_ok=True)
            (folder / "frame_00000.png").write_bytes(b"mock frame")
            entries.append({"name": name, "frames_dir": str(folder)})
        self.args.candidates_json.write_text(json.dumps(entries))
        with patch.object(selector, "flash_json", side_effect=[{"winner": v} for v in votes]):
            selector.tournament_select(self.args)
        return json.loads((self.root / "tournament_bracket.json").read_text())

    def test_ties_draw_from_current_pair_and_record_the_winner(self):
        draws = ["branch_da", "branch_mv", "branch_mv"]
        with patch.object(selector.random, "choice", side_effect=draws) as choose:
            result = self.run_bracket(selector.CANDIDATES, ["tie"] * 3)
        self.assertEqual(choose.call_args_list, [
            call(("p0", "branch_da")),
            call(("branch_mv", "branch_fused")),
            call(("branch_da", "branch_mv")),
        ])
        self.assertEqual([m["winner_name"] for m in result["matches"]], draws)
        self.assertEqual([m["winner"] for m in result["matches"]], ["tie"] * 3)
        self.assertEqual(result["winner_name"], draws[-1])

    def test_two_way_tie_can_pick_either_build_with_same_label_seed(self):
        pair = ("p0", "branch_da")
        with patch.object(selector.random, "choice", side_effect=pair):
            results = [self.run_bracket(pair, ["tie"]) for _ in pair]
        self.assertEqual(tuple(r["winner_name"] for r in results), pair)
        self.assertEqual(*[r["matches"][0]["blind_map"] for r in results])

    def test_decisive_votes_and_byes_never_draw(self):
        with patch.object(selector.random, "choice") as choose:
            result = self.run_bracket(["p0", "branch_da", "branch_mv"], ["A", "B"])
            choose.assert_not_called()
        for match in result["matches"]:
            self.assertEqual(match["winner_name"], match["blind_map"][match["winner"]])
        self.assertEqual(result["winner_name"], result["matches"][-1]["winner_name"])


if __name__ == "__main__":
    unittest.main()
