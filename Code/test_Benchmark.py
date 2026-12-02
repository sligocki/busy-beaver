#!/usr/bin/env python3
"""
Unit tests for Benchmark.py, Benchmark_Dataset.py, and Simulator max-span tracking.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from Benchmark import (
  CONFIG_PRESETS,
  PRESET_GROUPS,
  BenchConfig,
  compare_runs,
  encode_knuth10_interval,
  evaluate_verdict,
  format_cli_summary,
  load_dataset,
  load_run_results,
  parse_simulator_flags,
  run_benchmark_config,
  run_single_tm,
)
from Benchmark_Dataset import (
  CandidateTM,
  add_truth_command,
  iter_green_candidates,
  refresh_truth,
  resolve_block_size_and_profile,
  select_datasets_from_truth,
  select_diverse_subset,
  write_dataset_jsonl,
)
import IO
from Macro import Simulator, Turing_Machine
from Macro.Proof_System import ProverLevel


class BenchmarkTest(unittest.TestCase):
  def test_prover_level_hierarchy(self):
    # Level 0: prover off
    c0 = BenchConfig(name="lvl0", prover_level=ProverLevel.NONE)
    self.assertFalse(c0.prover)
    self.assertFalse(c0.recursive)
    self.assertFalse(c0.exp_linear_rules)
    self.assertFalse(c0.exp_meta_linear_rules)

    # Level 1: base prover only
    c1 = BenchConfig(name="lvl1", prover_level=ProverLevel.BASE)
    self.assertTrue(c1.prover)
    self.assertFalse(c1.recursive)
    self.assertFalse(c1.exp_linear_rules)
    self.assertFalse(c1.exp_meta_linear_rules)

    # Level 2: prover + recursive + exp_linear_rules (EXP)
    c2 = BenchConfig(name="lvl2", prover_level=ProverLevel.EXP)
    self.assertTrue(c2.prover)
    self.assertTrue(c2.recursive)
    self.assertTrue(c2.exp_linear_rules)
    self.assertFalse(c2.exp_meta_linear_rules)

    # Level 3: prover + recursive + exp_linear_rules + exp_meta_linear_rules (ITERATED)
    c3 = BenchConfig(name="lvl3", prover_level=ProverLevel.ITERATED)
    self.assertTrue(c3.prover)
    self.assertTrue(c3.recursive)
    self.assertTrue(c3.exp_linear_rules)
    self.assertTrue(c3.exp_meta_linear_rules)

    # Check preset groups reference valid presets
    for group_name, preset_names in PRESET_GROUPS.items():
      self.assertTrue(len(preset_names) > 0, group_name)
      for p in preset_names:
        self.assertIn(p, CONFIG_PRESETS)

  def test_simulator_max_span_and_backsymbol_invariance(self):
    # Verify that get_max_span() tracks peak span even when only_record_configs=False,
    # and is invariant between backsymbol=True and backsymbol=False.
    tm_str = "1RB1LB_1LA1RZ"  # 2x2-6-4: halts at step 6 with score 4, span 4
    for backsymbol in (False, True):
      cfg = BenchConfig(name="test", prover_level=ProverLevel.NONE, backsymbol=backsymbol)
      opts = cfg.to_options()
      tm = IO.parse_tm(tm_str)
      if backsymbol:
        tm = Turing_Machine.Backsymbol_Macro_Machine(tm)
      sim = Simulator.Simulator(tm, opts)
      records_seen = []
      sim.on_record_span = lambda s: records_seen.append(int(s.get_max_span()))
      sim.loop_run(50)
      self.assertEqual(sim.op_state, Turing_Machine.HALT)
      self.assertEqual(int(sim.get_max_span()), 4)
      self.assertTrue(len(records_seen) > 0)
      self.assertEqual(records_seen[-1], 4)

    # Also test with block_size=2
    tm_str_3x2 = "1RB1RZ_1LB0RC_1LC1LA"  # 3x2-14-6
    spans = []
    for backsymbol in (False, True):
      cfg = BenchConfig(name="test_b2", prover_level=ProverLevel.BASE, backsymbol=backsymbol)
      opts = cfg.to_options()
      m = Turing_Machine.Block_Macro_Machine(IO.parse_tm(tm_str_3x2), 2)
      if backsymbol:
        m = Turing_Machine.Backsymbol_Macro_Machine(m)
      sim = Simulator.Simulator(m, opts)
      sim.loop_run(50)
      self.assertEqual(sim.op_state, Turing_Machine.HALT)
      spans.append(int(sim.get_max_span()))
    self.assertEqual(spans[0], spans[1])

  def test_milestone_callback_and_undecided_modes(self):
    # Counter machine grows tape log2(steps) without halting
    with open(Path(__file__).resolve().parent.parent / "Machines" / "2x2-Counter", "rt") as f:
      counter_tm = f.readline().strip().split()[0]

    entry = {
      "tm": counter_tm,
      "name": "2x2-Counter",
      "category": "holdout",
      "block_size": 1,
      "max_loops": 200,
      "tape_limit": 50,
      "target_max_span_bi": [6],  # Reach span >= 6 (happens around loop 25)
    }
    # With prover_0_none, it won't prove infinity and will run as undecided
    cfg_off = CONFIG_PRESETS["prover_0_none"].to_dict()

    res_milestone = run_single_tm(entry, cfg_off, undecided_mode="milestone")
    self.assertEqual(res_milestone["status"], "unknown")
    self.assertEqual(res_milestone["reason"], "reached_milestone")
    self.assertTrue(res_milestone["milestone_reached"])
    self.assertIsNotNone(res_milestone["milestone_loops"])
    self.assertLess(res_milestone["total_loops"], 200)

    res_both = run_single_tm(entry, cfg_off, undecided_mode="both")
    self.assertEqual(res_both["status"], "unknown")
    self.assertEqual(res_both["reason"], "over_loops")
    self.assertTrue(res_both["milestone_reached"])
    self.assertEqual(res_both["milestone_loops"], res_milestone["milestone_loops"])
    self.assertEqual(res_both["total_loops"], 200)

  def test_resolve_block_size_guarantees_halting(self):
    # 2x6-t70 fails to halt in 15,000 loops with block_size=1 (which Block_Finder picks),
    # but halts at loop 10,498 with block_size=2.
    cand = CandidateTM(
      tm="1RB2LA1RA4LA5RA0LB_1LA3RA2RB1RZ3RB4LA",
      name="2x6-t70-test",
      source="test",
      category="halt",
      block_size=None,  # Force Block_Finder + fallback sweep
      max_loops=15_000,
    )
    entry, feats = resolve_block_size_and_profile(cand, profile_coverage=True, time_limit_sec=5.0)
    self.assertIsNotNone(entry)
    self.assertEqual(entry["block_size"], 2)
    self.assertEqual(entry["baseline_status"], "halt")
    self.assertGreater(len(feats), 20)

  def test_coverage_profiler_and_greedy_set_cover(self):
    cands = iter_green_candidates(max_states=9)[:4]  # Green 6, 7, 8, 9
    profiled = []
    for c in cands:
      c.mandatory = False
      entry, feats = resolve_block_size_and_profile(c, profile_coverage=True, time_limit_sec=2.0)
      self.assertIsNotNone(entry)
      has_line = any(f[0] == "line" for f in feats)
      has_branch = any(f[0] == "branch" for f in feats)
      has_behav = any(str(f[0]).startswith("behav_") for f in feats)
      self.assertTrue(has_line)
      self.assertTrue(has_branch)
      self.assertTrue(has_behav)
      profiled.append((entry, feats))

    selected, stats = select_diverse_subset(profiled, target_count=2, min_k_coverage=1)
    self.assertEqual(len(selected), 2)
    self.assertGreater(stats["covered_features"], 0)

  def test_compare_runs_correctness_and_coverage(self):
    base_meta = {"config_name": "default", "git_sha": "abc1234"}
    base_results = [
      {
        "tm": "TM_HALT_1",
        "name": "Halt-1",
        "category": "halt",
        "status": "halt",
        "reason": "HALT",
        "sim_time_us": 1000,
        "eval_time_us": 50,
        "total_loops": 100,
        "max_rule_level": 1,
        "halt_score": encode_knuth10_interval(42),
        "max_span": encode_knuth10_interval(10),
        "milestone_reached": False,
        "milestone_loops": None,
        "milestone_time_us": None,
        "threw_exception": False,
      },
      {
        "tm": "TM_HOLDOUT_1",
        "name": "Holdout-1",
        "category": "holdout",
        "status": "unknown",
        "reason": "over_loops",
        "sim_time_us": 5000,
        "eval_time_us": 50,
        "total_loops": 1000,
        "max_rule_level": 2,
        "halt_score": encode_knuth10_interval(None),
        "max_span": encode_knuth10_interval(500),
        "milestone_reached": True,
        "milestone_loops": 400,
        "milestone_time_us": 2000,
        "threw_exception": False,
      },
    ]

    # Valid candidate run: faster and decides a holdout TM (celebrated coverage improvement!)
    good_meta = {"config_name": "all_on", "git_sha": "abc1234"}
    good_results = [
      {
        **base_results[0],
        "sim_time_us": 500,
      },
      {
        **base_results[1],
        "status": "inf",
        "reason": "INF_PROOF_SYSTEM",
      },
    ]
    summary_ok, report_ok = compare_runs(base_meta, base_results, [(good_meta, good_results)])
    self.assertTrue(summary_ok["correctness_passed"])
    self.assertIn("0 correctness errors", report_ok)
    self.assertEqual(summary_ok["coverage"]["all_on"]["newly_decided"], ["Holdout-1"])
    self.assertIn("Newly Decided TMs", report_ok)

    # Bad candidate run: flips Halt -> Inf
    bad_meta = {"config_name": "buggy", "git_sha": "def5678"}
    bad_results = [
      {
        **base_results[0],
        "status": "inf",
        "reason": "INF_PROOF_SYSTEM",
      },
      {
        **base_results[1],
      },
    ]
    summary_bad, _ = compare_runs(base_meta, base_results, [(bad_meta, bad_results)])
    self.assertFalse(summary_bad["correctness_passed"])
    self.assertGreaterEqual(len(summary_bad["correctness_errors"]), 2)

  def test_end_to_end_dataset_and_benchmark_io(self):
    with tempfile.TemporaryDirectory() as tmp:
      tmp_dir = Path(tmp)
      ds_path = tmp_dir / "tiny.jsonl"
      truth_path = tmp_dir / "truth.jsonl"
      out_path = tmp_dir / "res.jsonl.gz"

      truth_entries = [
        {
          "tm": "1RB1LB_1LA1RZ",
          "name": "2x2-6-4",
          "source": "test",
          "category": "halt",
          "block_size": 1,
          "max_steps_in_block": 100_000,
          "max_steps_in_backsymbol": 1_000,
          "sim_decidable": True,
          "decision_loops": 4,
          "expected_score_exact": 4,
        }
      ]
      suite_entries = [
        {
          "tm": "1RB1LB_1LA1RZ",
          "name": "2x2-6-4",
          "max_loops": 100,
          "tape_limit": 50,
          "target_max_span_bi": None,
        }
      ]
      write_dataset_jsonl(truth_path, truth_entries)
      write_dataset_jsonl(ds_path, suite_entries)
      loaded_path, loaded_entries = load_dataset(ds_path, truth_path=truth_path)
      self.assertEqual(loaded_path, ds_path)
      self.assertEqual(len(loaded_entries), 1)
      self.assertEqual(loaded_entries[0]["category"], "halt")
      self.assertEqual(loaded_entries[0]["block_size"], 1)

      _, meta, results = run_benchmark_config(
        entries=loaded_entries,
        config=CONFIG_PRESETS["default"],
        dataset_name="tiny",
        jobs=1,
        out_path=out_path,
        quiet=True,
      )
      self.assertEqual(len(results), 1)
      self.assertEqual(results[0]["status"], "halt")
      self.assertEqual(results[0]["halt_score"]["exact"], 4)

      rmeta, rres = load_run_results(out_path)
      self.assertEqual(rmeta["config_name"], "default")
      self.assertEqual(len(rres), 1)

  def test_compare_lists_lost_decisions_with_exception(self):
    base_meta = {"config_name": "base", "git_sha": "abc1234"}
    cand_meta = {"config_name": "cand", "git_sha": "def5678"}
    base_rec = {
      "tm": "1RB1LB_1LA1RZ",
      "name": "2x2-6-4",
      "category": "inf",
      "status": "inf",
      "reason": "INF_PROOF_SYSTEM",
      "sim_time_us": 100,
      "eval_time_us": 10,
      "total_loops": 50,
      "max_rule_level": 2,
      "halt_score": encode_knuth10_interval(None),
      "max_span": encode_knuth10_interval(10),
      "milestone_reached": False,
      "milestone_loops": None,
      "milestone_time_us": None,
      "threw_exception": False,
      "exception_str": "",
    }
    cand_rec = {
      **base_rec,
      "status": "unknown",
      "reason": "threw_exception",
      "sim_time_us": 200,
      "total_loops": 30,
      "max_rule_level": 1,
      "threw_exception": True,
      "exception_str": "ValueError: boom",
    }
    _, report = compare_runs(base_meta, [base_rec], [(cand_meta, [cand_rec])])
    self.assertIn("### Lost Decisions (vs Baseline)", report)
    self.assertIn("**[cand]** `2x2-6-4`", report)
    self.assertIn("exception: ValueError: boom", report)

  def test_loop_multiplier_scales_max_loops(self):
    with open(Path(__file__).resolve().parent.parent / "Machines" / "2x2-Counter", "rt") as f:
      counter_tm = f.readline().strip().split()[0]

    entry = {
      "tm": counter_tm,
      "name": "2x2-Counter",
      "category": "holdout",
      "block_size": 1,
      "max_loops": 20,
      "tape_limit": 50,
    }
    cfg = CONFIG_PRESETS["prover_0_none"].to_dict()
    res_1x = run_single_tm(entry, cfg, undecided_mode="full", loop_multiplier=1.0)
    res_5x = run_single_tm(entry, cfg, undecided_mode="full", loop_multiplier=5.0)
    self.assertEqual(res_1x["status"], "unknown")
    self.assertEqual(res_5x["status"], "unknown")
    self.assertEqual(res_1x["total_loops"], 20)
    self.assertEqual(res_5x["total_loops"], 100)

  def test_matrix_invalid_baseline_config_raises(self):
    import Benchmark

    with self.assertRaises(ValueError):
      Benchmark.main(
        [
          "matrix",
          "--dataset",
          "fast",
          "--baseline-config",
          "prover_3_iterated,ablate_const_blocks",
          "--config",
          "prover_3_iterated",
        ]
      )

  def test_parse_candidate_specs_pb_file(self):
    import Benchmark_Dataset
    import IO
    from IO import TM_Record

    with tempfile.TemporaryDirectory() as tmpdir:
      pb_path = Path(tmpdir) / "sample.pb"
      tm_str = "1RB1LB_1LA1RZ"
      rec = TM_Record.TM_Record()
      TM_Record.write_tm(IO.parse_tm(tm_str), rec.proto.tm)
      rec.proto.filter.simulator.parameters.block_size = 3
      rec.proto.status.halt_status.is_decided = True
      rec.proto.status.halt_status.is_halting = True
      with IO.Proto.Writer(pb_path) as writer:
        writer.write_record(rec)

      cands = Benchmark_Dataset._parse_candidate_specs(
        [str(pb_path)],
        block_size=None,
        category="unknown",
        name_override=None,
        max_loops=1000,
        tape_limit=50,
      )
      self.assertEqual(len(cands), 1)
      self.assertEqual(cands[0].tm, tm_str)
      self.assertEqual(cands[0].name, "sample.pb:0")
      self.assertEqual(cands[0].source, "custom")
      self.assertEqual(cands[0].block_size, 3)
      self.assertEqual(cands[0].category, "halt")

      # Explicit CLI block_size, category, name, and source override protobuf metadata.
      cands_override = Benchmark_Dataset._parse_candidate_specs(
        [str(pb_path)],
        block_size=4,
        category="inf",
        name_override="custom-name",
        max_loops=1000,
        tape_limit=50,
        source_override="exceptions",
      )
      self.assertEqual(cands_override[0].name, "custom-name")
      self.assertEqual(cands_override[0].source, "exceptions")
      self.assertEqual(cands_override[0].block_size, 4)
      self.assertEqual(cands_override[0].category, "inf")

  def test_compare_reports_wide_intervals_improvements_and_regressions(self):
    from Big_Interval import BigInterval, Knuth10

    base_meta = {"config_name": "base", "git_sha": "abc1234"}
    cand_meta = {"config_name": "cand", "git_sha": "def5678"}

    tight_enc = encode_knuth10_interval(BigInterval(Knuth10(3010, 1), Knuth10(3012, 1)))
    medium_enc = encode_knuth10_interval(BigInterval(Knuth10(1000, 1), Knuth10(10001, 1)))
    wide_zero_enc = encode_knuth10_interval(BigInterval(Knuth10(0), Knuth10(442057658763040, 7)))
    wide_arrow_enc = encode_knuth10_interval(
      BigInterval(Knuth10(2161856886993690, 0, 1, 7), Knuth10(2161856886993945, 0, 1, 0, 1))
    )

    def _rec(tm, name, halt_score, max_span):
      return {
        "tm": tm,
        "name": name,
        "category": "halt",
        "status": "halt",
        "reason": "HALT",
        "sim_time_us": 100,
        "eval_time_us": 10,
        "total_loops": 50,
        "max_rule_level": 2,
        "halt_score": halt_score,
        "max_span": max_span,
        "milestone_reached": False,
        "milestone_loops": None,
        "milestone_time_us": None,
        "threw_exception": False,
        "exception_str": "",
      }

    # TM1: fixed wide interval (wide in base -> narrow in cand)
    # TM2: regressed wide interval (narrow in base -> wide in cand)
    # TM3: regressed medium interval (narrow in base -> medium in cand)
    base_results = [
      _rec("TM1", "Fixed-TM", wide_zero_enc, wide_zero_enc),
      _rec("TM2", "Regressed-TM", tight_enc, tight_enc),
      _rec("TM3", "Medium-TM", tight_enc, tight_enc),
    ]
    cand_results = [
      _rec("TM1", "Fixed-TM", tight_enc, tight_enc),
      _rec("TM2", "Regressed-TM", wide_arrow_enc, wide_arrow_enc),
      _rec("TM3", "Medium-TM", medium_enc, medium_enc),
    ]
    summary, report = compare_runs(base_meta, base_results, [(cand_meta, cand_results)])
    self.assertIn("## 4. BigInterval Quality (Wide Interval Warnings)", report)
    self.assertIn("### Fixed Wide Intervals (Improvements vs Baseline)", report)
    self.assertIn("### Newly Wide Intervals (Regressions vs Baseline)", report)
    self.assertEqual(summary["wide_intervals"]["base"]["wide_tms"], 1)
    self.assertEqual(summary["wide_intervals"]["base"]["medium_tms"], 0)
    self.assertEqual(summary["wide_intervals"]["base"]["zero_lower"], 1)
    self.assertEqual(summary["wide_intervals"]["cand"]["wide_tms"], 1)
    self.assertEqual(summary["wide_intervals"]["cand"]["medium_tms"], 1)
    self.assertEqual(summary["wide_intervals"]["cand"]["zero_lower"], 0)
    self.assertEqual(summary["wide_intervals"]["cand"]["fixed_wide"], ["Fixed-TM"])
    self.assertEqual(summary["wide_intervals"]["cand"]["new_wide"], ["Regressed-TM"])
    self.assertEqual(summary["wide_intervals"]["cand"]["new_medium"], ["Medium-TM"])

    # Single-run status summary (no candidates) renders cleanly
    status_summary, _ = compare_runs(cand_meta, cand_results, [])
    cli_status = format_cli_summary(status_summary, use_color=False)
    self.assertIn("=== Benchmark Status: cand", cli_status)
    self.assertIn("Decided TMs:", cli_status)
    self.assertIn("wide 1, medium 1", cli_status)

  def test_compare_reports_failed_proofs_improvements_and_regressions(self):
    base_meta = {"config_name": "base", "git_sha": "abc1234"}
    cand_meta = {"config_name": "cand", "git_sha": "def5678"}

    def _rec(tm, name, num_failed, num_proven):
      return {
        "tm": tm,
        "name": name,
        "category": "holdout",
        "status": "unknown",
        "reason": "over_loops",
        "sim_time_us": 100,
        "eval_time_us": 10,
        "total_loops": 50,
        "max_rule_level": 2,
        "num_rules_proven": num_proven,
        "num_failed_proofs": num_failed,
        "halt_score": encode_knuth10_interval(None),
        "max_span": encode_knuth10_interval(100),
        "milestone_reached": False,
        "milestone_loops": None,
        "milestone_time_us": None,
        "threw_exception": False,
        "exception_str": "",
      }

    # TM1: fewer failed proofs (50 -> 10, delta -40)
    # TM2: more failed proofs (5 -> 25, delta +20)
    # TM3: unchanged (0 -> 0)
    base_results = [
      _rec("TM1", "Improved-TM", 50, 10),
      _rec("TM2", "Regressed-TM", 5, 10),
      _rec("TM3", "Same-TM", 0, 5),
    ]
    cand_results = [
      _rec("TM1", "Improved-TM", 10, 15),
      _rec("TM2", "Regressed-TM", 25, 10),
      _rec("TM3", "Same-TM", 0, 5),
    ]
    summary, report = compare_runs(base_meta, base_results, [(cand_meta, cand_results)])
    self.assertIn("## 5. Failed Proofs", report)
    self.assertIn("### Largest Failed-Proof Reductions (Improvements vs Baseline)", report)
    self.assertIn("### Largest Failed-Proof Increases (Regressions vs Baseline)", report)
    self.assertIn("`50` -> `10` (`-40`)", report)
    self.assertIn("`5` -> `25` (`+20`)", report)

    fp_base = summary["failed_proofs"]["base"]
    fp_cand = summary["failed_proofs"]["cand"]
    self.assertEqual(fp_base["total_failed_proofs"], 55)
    self.assertEqual(fp_base["delta_failed_proofs"], 0)
    self.assertEqual(fp_base["tms_with_failed_proofs"], 2)
    self.assertEqual(fp_base["max_failed_proofs"], 50)
    self.assertEqual(fp_base["total_rules_proven"], 25)
    self.assertEqual(fp_cand["total_failed_proofs"], 35)
    self.assertEqual(fp_cand["delta_failed_proofs"], -20)
    self.assertEqual(fp_cand["tms_with_failed_proofs"], 2)
    self.assertEqual(fp_cand["max_failed_proofs"], 25)
    self.assertEqual(fp_cand["total_rules_proven"], 30)
    self.assertEqual(fp_cand["fewer_failed"], ["Improved-TM"])
    self.assertEqual(fp_cand["more_failed"], ["Regressed-TM"])

  def test_parse_simulator_flags_and_bench_config_from_flags(self):
    # Enable experimental/deprecated flags and disable default-on flags via -F
    cfg = BenchConfig.from_flags(["-F", "zero-exponents-start,no-const-blocks", "--no-backsymbol", "-l", "2"])
    self.assertEqual(cfg.prover_level, ProverLevel.EXP)
    self.assertTrue(cfg.feature("zero_exponents_start"))
    self.assertFalse(cfg.feature("const_blocks"))
    self.assertFalse(cfg.backsymbol)
    self.assertEqual(cfg.flag_args, ("-F", "zero-exponents-start,no-const-blocks", "--no-backsymbol", "-l", "2"))

    opts = cfg.to_options()
    self.assertEqual(opts.prover_level, ProverLevel.EXP)
    self.assertTrue(opts.zero_exponents_start)
    self.assertFalse(opts.const_blocks)
    self.assertFalse(opts.backsymbol)
    self.assertFalse(opts.compute_steps)

    # Round-trip through to_dict / from_dict preserves flag_args and features
    rt = BenchConfig.from_dict(cfg.to_dict())
    self.assertEqual(rt, cfg)

    # Backward compatibility: legacy top-level keys in older result dicts
    legacy_dict = {
      "name": "legacy",
      "prover_level": int(ProverLevel.ITERATED),
      "exp_const_blocks": False,
      "exp_mod_iterated": True,
      "use_big_interval": False,
    }
    legacy_cfg = BenchConfig.from_dict(legacy_dict)
    self.assertFalse(legacy_cfg.feature("const_blocks"))
    self.assertTrue(legacy_cfg.feature("mod_iterated"))
    self.assertFalse(legacy_cfg.feature("big_interval"))

    # Leading "--" is stripped cleanly; deprecated flags still work
    cfg2 = BenchConfig.from_flags(["--", "--only-record-configs"])
    self.assertTrue(cfg2.feature("only_record_configs"))
    self.assertEqual(cfg2.name, "--only-record-configs")

    # Unknown flags raise ValueError
    with self.assertRaises(ValueError):
      parse_simulator_flags(["--totally-fake-flag"])

    # BenchConfig.from_flags accepts bare feature names combined with simulator flags (e.g. -b, -l 2)
    mixed = BenchConfig.from_flags(["-l", "2", "mod-iterated", "-b", "no-expint-add"])
    self.assertEqual(mixed.prover_level, ProverLevel.EXP)
    self.assertFalse(mixed.backsymbol)
    self.assertTrue(mixed.feature("mod_iterated"))
    self.assertFalse(mixed.feature("expint_add"))
    self.assertEqual(mixed.name, "-l 2 mod-iterated -b no-expint-add")

    # BenchConfig.from_features supports positional feature names (space- or comma-separated)
    fcfg = BenchConfig.from_features(["mod-iterated", "no-expint-add"])
    self.assertEqual(fcfg.name, "mod-iterated,no-expint-add")
    self.assertTrue(fcfg.feature("mod_iterated"))
    self.assertFalse(fcfg.feature("expint_add"))
    self.assertEqual(fcfg.flag_args, ("-F", "mod-iterated,no-expint-add"))
    with self.assertRaises(ValueError):
      BenchConfig.from_features(["not-a-real-feature"])

  def test_evaluate_verdict_four_states(self):
    base_metrics = {
      "candidate": "cand",
      "baseline": "default",
      "correctness_errors": 0,
      "exceptions": 0,
      "base_exceptions": 0,
      "decided": 100,
      "base_decided": 100,
      "newly_decided": 0,
      "lost_decisions": 0,
      "common_decided": 100,
      "base_sim_us": 1_000_000,
      "cand_sim_us": 1_020_000,  # +2% within +/-5% noise
      "speedup": 1_000_000 / 1_020_000,
      "base_loops": 100_000,
      "cand_loops": 100_000,
      "undecided_count": 50,
      "common_milestones": 50,
      "base_ms_time_us": 1_000_000,
      "cand_ms_time_us": 1_010_000,  # +1% within +/-5% noise
      "base_ms_loops": 500_000,
      "cand_ms_loops": 500_000,
      "span_gt": 0,
      "span_eq": 50,
      "span_lt": 0,
      "wide_tms": 5,
      "base_wide_tms": 5,
      "fixed_wide": 0,
      "new_wide": 0,
      "failed_proofs_tms": 10,
      "base_failed_proofs_tms": 10,
    }

    # NEUTRAL: within +/-5% noise
    self.assertEqual(evaluate_verdict(base_metrics)["verdict"], "NEUTRAL")

    # IMPROVED: +2 decided TMs
    self.assertEqual(evaluate_verdict({**base_metrics, "newly_decided": 2})["verdict"], "IMPROVED")

    # IMPROVED: >5% faster runtime
    self.assertEqual(
      evaluate_verdict({**base_metrics, "cand_sim_us": 900_000, "speedup": 1_000_000 / 900_000})["verdict"],
      "IMPROVED",
    )

    # MIXED: wide BigIntervals increased (warning, not hard fail)
    v_mixed_wide = evaluate_verdict({**base_metrics, "newly_decided": 2, "wide_tms": 7, "new_wide": 2})
    self.assertEqual(v_mixed_wide["verdict"], "MIXED")
    self.assertIn("wide intervals +2", v_mixed_wide["soft_warnings"])

    # MIXED: TMs with failed proofs increased (warning, not hard fail)
    v_mixed_fp = evaluate_verdict({**base_metrics, "failed_proofs_tms": 12})
    self.assertEqual(v_mixed_fp["verdict"], "MIXED")
    self.assertIn("failed-proof TMs +2", v_mixed_fp["soft_warnings"])

    # REGRESSION: any lost decision (-lost > 0)
    self.assertEqual(
      evaluate_verdict({**base_metrics, "newly_decided": 5, "lost_decisions": 1})["verdict"],
      "REGRESSION",
    )

    # REGRESSION: correctness error
    self.assertEqual(evaluate_verdict({**base_metrics, "correctness_errors": 1})["verdict"], "REGRESSION")

    # REGRESSION: new exception
    self.assertEqual(evaluate_verdict({**base_metrics, "exceptions": 1})["verdict"], "REGRESSION")

    # REGRESSION: >5% slower runtime
    self.assertEqual(
      evaluate_verdict({**base_metrics, "cand_sim_us": 1_100_000, "speedup": 1_000_000 / 1_100_000})["verdict"],
      "REGRESSION",
    )

    # REGRESSION: >5% slower milestones
    self.assertEqual(evaluate_verdict({**base_metrics, "cand_ms_loops": 550_000})["verdict"], "REGRESSION")

    # REGRESSION: net negative max-span
    self.assertEqual(evaluate_verdict({**base_metrics, "span_gt": 2, "span_lt": 5})["verdict"], "REGRESSION")

  def test_format_cli_summary_output_and_color(self):
    base_meta = {"config_name": "default", "git_sha": "abc1234", "dataset": "fast"}
    cand_meta = {"config_name": "--exp-zero-exponents-start", "git_sha": "abc1234", "dataset": "fast"}
    base_rec = {
      "tm": "1RB1LB_1LA1RZ",
      "name": "2x2-6-4",
      "category": "halt",
      "status": "halt",
      "reason": "HALT",
      "sim_time_us": 1000,
      "eval_time_us": 10,
      "total_loops": 50,
      "max_rule_level": 1,
      "num_rules_proven": 5,
      "num_failed_proofs": 3,
      "halt_score": encode_knuth10_interval(4),
      "max_span": encode_knuth10_interval(4),
      "milestone_reached": False,
      "milestone_loops": None,
      "milestone_time_us": None,
      "threw_exception": False,
      "exception_str": "",
    }
    cand_rec = {**base_rec, "sim_time_us": 500, "num_failed_proofs": 0}
    summary, _ = compare_runs(base_meta, [base_rec], [(cand_meta, [cand_rec])])

    plain = format_cli_summary(summary, report_path=Path("/tmp/report.md"), use_color=False)
    self.assertIn("Failed Proofs (TMs):", plain)
    self.assertIn("0 vs 1 TMs (-1)", plain)
    self.assertIn("Verdict: IMPROVED", plain)
    self.assertIn("Full report: /tmp/report.md", plain)
    self.assertNotIn("\033[", plain)

    colored = format_cli_summary(summary, report_path=Path("/tmp/report.md"), use_color=True)
    self.assertIn("\033[32m", colored)

  def test_add_truth_updates_fast_and_full_and_select_keeps_all_in_full(self):
    with tempfile.TemporaryDirectory() as tmp:
      tmp_dir = Path(tmp)
      truth_path = tmp_dir / "truth.jsonl"
      datasets_dir = tmp_dir / "datasets"
      datasets_dir.mkdir()

      tms = [
        ("1RB1LB_1LA1RZ", "2x2-6-4"),
        ("1RB1RZ_1LB0RC_1LC1LA", "3x2-14-6"),
        ("1RB0LC_1RC1RB_1RD0LE_1LA1LD_1RZ0LA", "5x2-sample"),
      ]
      for tm_str, name in tms:
        res = add_truth_command(
          [tm_str],
          block_size=1,
          name_override=name,
          max_loops=200,
          tape_limit=50,
          time_limit_sec=2.0,
          update_datasets=True,
          truth_path=truth_path,
          datasets_dir=datasets_dir,
        )
        self.assertEqual(len(res), 1)

      _, fast_entries = load_dataset(datasets_dir / "fast.jsonl", truth_path=truth_path)
      _, full_entries = load_dataset(datasets_dir / "full.jsonl", truth_path=truth_path)
      self.assertEqual(len(fast_entries), 3)
      self.assertEqual(len(full_entries), 3)

      # select trims fast to fast_size=2, while full keeps all 3 truth TMs
      fast_path, full_path, _ = select_datasets_from_truth(
        fast_size=2,
        truth_path=truth_path,
        datasets_dir=datasets_dir,
      )
      _, fast_after = load_dataset(fast_path, truth_path=truth_path)
      _, full_after = load_dataset(full_path, truth_path=truth_path)
      self.assertEqual(len(fast_after), 2)
      self.assertEqual(len(full_after), 3)

  def test_refresh_truth_upgrades_holdout_updates_stats_and_guards_contradictions(self):
    from Benchmark import load_truth

    with tempfile.TemporaryDirectory() as tmp:
      tmp_dir = Path(tmp)
      truth_path = tmp_dir / "truth.jsonl"
      datasets_dir = tmp_dir / "datasets"
      datasets_dir.mkdir()

      # 1. Holdout TM that actually halts -> should upgrade category to 'halt' & sim_decidable=True
      # 2. Known halt TM with stale decision_loops -> should refresh decision_loops
      # 3. Contradicting TM labeled 'inf' that actually halts -> should record error & NOT overwrite category
      initial_truth = [
        {
          "tm": "1RB1LB_1LA1RZ",
          "name": "upgraded-holdout",
          "source": "test",
          "category": "holdout",
          "mandatory": False,
          "block_size": 1,
          "max_steps_in_block": 100_000,
          "max_steps_in_backsymbol": 1_000,
          "sim_decidable": False,
          "decision_reason": None,
          "decision_loops": None,
          "decision_tape_compressed": None,
          "decision_time_us": None,
          "max_rule_level": 0,
          "expected_score_exact": None,
          "expected_score_bi": None,
        },
        {
          "tm": "1RB1RZ_1LB0RC_1LC1LA",
          "name": "stale-halter",
          "source": "test",
          "category": "halt",
          "mandatory": False,
          "block_size": 1,
          "max_steps_in_block": 100_000,
          "max_steps_in_backsymbol": 1_000,
          "sim_decidable": True,
          "decision_reason": "HALT",
          "decision_loops": 999,
          "decision_tape_compressed": 10,
          "decision_time_us": 999_999,
          "max_rule_level": 0,
          "expected_score_exact": 5,
          "expected_score_bi": [[5], [5]],
        },
        {
          "tm": "1RB1LA_1RC1RZ_1LA0RB",
          "name": "contradiction-tm",
          "source": "test",
          "category": "inf",
          "mandatory": False,
          "block_size": 1,
          "max_steps_in_block": 100_000,
          "max_steps_in_backsymbol": 1_000,
          "sim_decidable": False,
          "decision_reason": None,
          "decision_loops": None,
          "decision_tape_compressed": None,
          "decision_time_us": None,
          "max_rule_level": 0,
          "expected_score_exact": None,
          "expected_score_bi": None,
        },
      ]
      write_dataset_jsonl(truth_path, initial_truth)

      _, _, stats = refresh_truth(
        truth_path=truth_path,
        jobs=1,
        time_limit_sec=2.0,
        update_full=True,
        datasets_dir=datasets_dir,
      )
      refreshed = load_truth(truth_path)
      self.assertEqual(refreshed["1RB1LB_1LA1RZ"]["category"], "halt")
      self.assertTrue(refreshed["1RB1LB_1LA1RZ"]["sim_decidable"])
      self.assertEqual(refreshed["1RB1LB_1LA1RZ"]["expected_score_exact"], 4)
      self.assertIn("upgraded-holdout", stats["upgraded_holdouts"])

      self.assertLess(refreshed["1RB1RZ_1LB0RC_1LC1LA"]["decision_loops"], 999)

      # Contradiction was caught and preserved original category
      self.assertEqual(len(stats["errors"]), 1)
      self.assertEqual(refreshed["1RB1LA_1RC1RZ_1LA0RB"]["category"], "inf")

      # full.jsonl was rebuilt with all 3 TMs
      _, full_entries = load_dataset(datasets_dir / "full.jsonl", truth_path=truth_path)
      self.assertEqual(len(full_entries), 3)


if __name__ == "__main__":
  unittest.main()
