#!/usr/bin/env python3
"""
Large-scale regression and benchmark runner for the Macro Simulator.

Evaluates configurations and git snapshots across three pillars:
1. Correctness: No Halt <-> Inf flips, ground-truth violations, or score mismatches.
2. Coverage: Decidability counts (Halt / Inf by reason), newly decided TMs, and regressions.
3. Runtime & Progress:
   - Decided TMs: Pure simulation runtime, post-eval (BigInterval) runtime, and total_loops.
   - Undecided TMs: Runtime/loops to reach a pre-recorded target_max_span milestone,
     plus comparison of final max_span reached at max_loops.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import dataclasses
from dataclasses import dataclass
import datetime
import gzip
import json
import math
import optparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import Any

from Big_Interval import BigInterval, IntervalWidth, Knuth10
import Exp_Int
import Features
import IO
import io_pb2
from Macro import Proof_System, Simulator, Turing_Machine
from Macro.Proof_System import ProverLevel
from NatExpr import approx_str, big_interval_str, to_BigInterval
from Time_Limit import TimeLimit


ROOT_DIR = Path(__file__).resolve().parent.parent
BENCH_DIR = ROOT_DIR / "benchmarks"
TRUTH_FILE = BENCH_DIR / "truth.jsonl"
DATASETS_DIR = BENCH_DIR / "datasets"
RESULTS_DIR = BENCH_DIR / "results"

NOISE_TOLERANCE = 0.05


def _safe_slug(text: str) -> str:
  """Convert a config/flag/ref label into a filesystem-safe filename slug."""
  slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("_-.")
  return slug[:80] if slug else "run"


class _RaisingOptionParser(optparse.OptionParser):
  """OptionParser subclass that raises ValueError instead of calling sys.exit."""

  def error(self, msg: str) -> None:
    raise ValueError(msg)

  def exit(self, status: int = 0, msg: str | None = None) -> None:
    raise ValueError(msg or f"Option parser exited with status {status}")


def parse_simulator_flags(
  flag_args: list[str] | tuple[str, ...],
  default_prover_level: ProverLevel = ProverLevel.ITERATED,
) -> optparse.Values:
  """Parse simulator/prover/macro CLI flags and/or bare feature names."""
  cleaned = list(flag_args)
  if cleaned and cleaned[0] == "--":
    cleaned = cleaned[1:]
  parser = _RaisingOptionParser(add_help_option=False)
  Simulator.add_option_group(parser, default_prover_level=default_prover_level)
  try:
    opts, remaining = parser.parse_args(cleaned)
    for token in remaining:
      Features.apply_feature_arg(opts, token)
  except optparse.OptParseError as e:
    raise ValueError(str(e)) from e
  opts.compute_steps = False
  opts.verbose_simulator = False
  opts.verbose_prover = False
  opts.html_format = False
  opts.full_reps = False
  return opts


@dataclass(frozen=True)
class BenchConfig:
  """Configuration for a Macro Simulator benchmark run.

  Prover hierarchy (each level enables all previous levels):
    0 (NONE): prover off
    1 (BASE): Level 1 Diff rules only (plain ints)
    2 (EXP): + Recursive proofs & exponential acceleration (ExpInt)
    3 (ITERATED): + Arbitrary iterated / meta-linear rules (Iterated_Expression)
  """

  name: str
  prover_level: ProverLevel = ProverLevel.ITERATED
  backsymbol: bool = True
  features: dict[str, bool] = dataclasses.field(default_factory=Features.default_feature_values)
  debug_reprove: bool = False
  compute_steps: bool = False
  flag_args: tuple[str, ...] = ()

  def __post_init__(self):
    assert ProverLevel.NONE <= self.prover_level <= Proof_System.MAX_PROVER_LEVEL, (
      f"Invalid prover_level: {self.prover_level}"
    )

  def feature(self, name: str) -> bool:
    """Return the effective boolean setting for a registered feature flag."""
    spec = Features.FEATURES_BY_NAME[name]
    return bool(self.features.get(name, spec.default))

  @property
  def prover(self) -> bool:
    return self.prover_level >= ProverLevel.BASE

  @property
  def recursive(self) -> bool:
    return self.prover_level >= ProverLevel.EXP

  @property
  def exp_linear_rules(self) -> bool:
    return self.prover_level >= ProverLevel.EXP

  @property
  def exp_meta_linear_rules(self) -> bool:
    return self.prover_level >= ProverLevel.ITERATED

  @property
  def file_slug(self) -> str:
    return _safe_slug(self.name)

  @classmethod
  def from_flags(
    cls,
    flag_args: list[str] | tuple[str, ...],
    name: str | None = None,
  ) -> BenchConfig:
    """Build a BenchConfig by applying simulator/prover CLI flags on top of default."""
    cleaned = list(flag_args)
    if cleaned and cleaned[0] == "--":
      cleaned = cleaned[1:]
    opts = parse_simulator_flags(cleaned, default_prover_level=ProverLevel.ITERATED)
    cfg_name = name or (" ".join(cleaned) if cleaned else "default")
    features = {spec.name: bool(getattr(opts, spec.name, spec.default)) for spec in Features.FEATURES}
    return cls(
      name=cfg_name,
      prover_level=ProverLevel(opts.prover_level),
      backsymbol=bool(opts.backsymbol),
      features=features,
      debug_reprove=bool(opts.debug_reprove),
      compute_steps=False,
      flag_args=tuple(cleaned),
    )

  @classmethod
  def from_features(
    cls,
    feature_specs: list[str] | tuple[str, ...],
    name: str | None = None,
  ) -> BenchConfig:
    """Build a BenchConfig by applying feature names (e.g. ['mod-iterated', 'no-const-blocks'])."""
    joined = ",".join(feature_specs)
    return cls.from_flags(["-F", joined], name=name or joined)

  def to_options(self) -> optparse.Values:
    if self.flag_args:
      options = parse_simulator_flags(self.flag_args, default_prover_level=self.prover_level)
    else:
      options = Simulator.create_default_options()
    options.backsymbol = self.backsymbol
    options.prover_level = self.prover_level
    for spec in Features.FEATURES:
      val = self.feature(spec.name)
      setattr(options, spec.name, val if (not spec.requires_prover or self.prover) else False)
    options.debug_reprove = self.debug_reprove if self.prover else False
    options.compute_steps = self.compute_steps and not self.exp_linear_rules
    options.verbose_simulator = False
    options.verbose_prover = False
    options.html_format = False
    options.full_reps = False
    return options

  def to_dict(self) -> dict[str, Any]:
    d = dataclasses.asdict(self)
    d["features"] = dict(self.features)
    d["flag_args"] = list(self.flag_args)
    return d

  @classmethod
  def from_dict(cls, d: dict[str, Any]) -> BenchConfig:
    valid_fields = {f.name for f in dataclasses.fields(cls)}
    filtered = {k: v for k, v in d.items() if k in valid_fields}
    if "flag_args" in filtered and filtered["flag_args"] is not None:
      filtered["flag_args"] = tuple(filtered["flag_args"])
    if "prover_level" in filtered:
      filtered["prover_level"] = ProverLevel(filtered["prover_level"])
    # Load features from 'features' dict, falling back to legacy top-level keys in older result files.
    features = Features.default_feature_values()
    raw_features = d.get("features")
    if isinstance(raw_features, dict):
      for spec in Features.FEATURES:
        if spec.name in raw_features:
          features[spec.name] = bool(raw_features[spec.name])
    else:
      for spec in Features.FEATURES:
        if spec.name in d:
          features[spec.name] = bool(d[spec.name])
        elif spec.legacy_attr and spec.legacy_attr in d:
          features[spec.name] = bool(d[spec.legacy_attr])
    filtered["features"] = features
    return cls(**filtered)


CONFIG_PRESETS: dict[str, BenchConfig] = {
  "all_off": BenchConfig(
    name="all_off",
    prover_level=ProverLevel.NONE,
    backsymbol=False,
    features=Features.all_off_feature_values(),
  ),
  "default": BenchConfig(
    name="default",
  ),
  "all_on": BenchConfig(
    name="all_on",
    prover_level=ProverLevel.ITERATED,
    features=Features.all_on_feature_values(),
  ),
  # Cumulative Prover Hierarchy Ladder
  "prover_0_none": BenchConfig(
    name="prover_0_none",
    prover_level=ProverLevel.NONE,
  ),
  "prover_1_base": BenchConfig(
    name="prover_1_base",
    prover_level=ProverLevel.BASE,
  ),
  "prover_2_exp": BenchConfig(
    name="prover_2_exp",
    prover_level=ProverLevel.EXP,
  ),
  "prover_3_iterated": BenchConfig(
    name="prover_3_iterated",
    prover_level=ProverLevel.ITERATED,
  ),
}

PRESET_GROUPS: dict[str, list[str]] = {
  "core": ["all_off", "prover_1_base", "prover_2_exp", "prover_3_iterated", "all_on"],
  "ladder": ["prover_0_none", "prover_1_base", "prover_2_exp", "prover_3_iterated"],
  "all": list(CONFIG_PRESETS.keys()),
}


def encode_knuth10_interval(val, use_big_interval: bool = True) -> dict[str, Any]:
  """Serialize a numeric/NatExpr value into exact int (if small), Knuth10 bounds, and display string."""
  if val is None:
    return {"exact": None, "bi": None, "str": "N/A"}

  exact_int = Exp_Int.try_eval(val)
  if exact_int is not None and abs(int(exact_int)) < 10**300:
    exact_int = int(exact_int)
    if use_big_interval:
      bi = BigInterval(exact_int)
      return {
        "exact": exact_int,
        "bi": [list(bi.lower.args), list(bi.upper.args)],
        "str": big_interval_str(exact_int),
      }
    return {
      "exact": exact_int,
      "bi": [[exact_int], [exact_int]],
      "str": str(exact_int),
    }

  if use_big_interval:
    try:
      bi = to_BigInterval(val)
      return {
        "exact": None,
        "bi": [list(bi.lower.args), list(bi.upper.args)],
        "str": big_interval_str(val),
      }
    except Exception:
      pass

  # Fallback when use_big_interval is False or to_BigInterval is unsupported
  if exact_int is not None:
    k_low = Knuth10.lower_bound_from_int(int(exact_int))
    k_high = Knuth10.upper_bound_from_int(int(exact_int))
    return {
      "exact": None,
      "bi": [list(k_low.args), list(k_high.args)],
      "str": approx_str(val),
    }
  return {
    "exact": None,
    "bi": None,
    "str": approx_str(val),
  }


def knuth10_ge(val_expr, target_args: list[int]) -> bool:
  """Check if val_expr >= Knuth10(*target_args) quickly."""
  target_k = Knuth10(*target_args)
  if len(target_k.args) == 1:
    target_int = target_k.args[0]
    exact = Exp_Int.try_eval(val_expr)
    if exact is not None:
      return int(exact) >= target_int
    # If try_eval is None, val_expr is >= 10^1000, while len(target_k.args) == 1 means < 10^1000.
    return True
  try:
    bi = to_BigInterval(val_expr)
    return bi.lower >= target_k
  except Exception:
    return False


def compare_encoded_values(enc_a: dict[str, Any], enc_b: dict[str, Any]) -> int | None:
  """Compare two encoded values: returns -1 if a < b, 0 if equal/overlapping, 1 if a > b, None if unknown."""
  if enc_a.get("exact") is not None and enc_b.get("exact") is not None:
    va = int(enc_a["exact"])
    vb = int(enc_b["exact"])
    return (va > vb) - (va < vb)

  bi_a = enc_a.get("bi")
  bi_b = enc_b.get("bi")
  if bi_a and bi_b:
    low_a, high_a = Knuth10(*bi_a[0]), Knuth10(*bi_a[1])
    low_b, high_b = Knuth10(*bi_b[0]), Knuth10(*bi_b[1])
    if high_a < low_b:
      return -1
    if high_b < low_a:
      return 1
    return 0
  return None


def decode_encoded_big_interval(enc: dict[str, Any] | None) -> BigInterval | None:
  """Reconstruct a BigInterval from an encoded benchmark value dict, or None if unavailable."""
  if not enc:
    return None
  bi_args = enc.get("bi")
  if not bi_args or len(bi_args) != 2:
    return None
  return BigInterval(Knuth10(*bi_args[0]), Knuth10(*bi_args[1]))


def encoded_interval_width(enc: dict[str, Any] | None) -> IntervalWidth:
  """Return the 3-level IntervalWidth (NARROW/MEDIUM/WIDE) for an encoded benchmark value."""
  bi = decode_encoded_big_interval(enc)
  return bi.width() if bi is not None else IntervalWidth.NARROW


def is_wide_encoded(enc: dict[str, Any] | None) -> bool:
  """Return True if an encoded benchmark value has a WIDE BigInterval."""
  return encoded_interval_width(enc) == IntervalWidth.WIDE


def scores_consistent(enc_a: dict[str, Any], enc_b: dict[str, Any]) -> bool:
  """Check whether two halting scores are consistent (identical exact value or overlapping BigIntervals)."""
  if enc_a.get("exact") is not None and enc_b.get("exact") is not None:
    return int(enc_a["exact"]) == int(enc_b["exact"])
  cmp_res = compare_encoded_values(enc_a, enc_b)
  if cmp_res is not None:
    return cmp_res == 0
  # If one or both runs lack BigInterval bounds (e.g. --no-big-interval or pre-BigInterval git commits),
  # only compare strings if neither is a BigInterval "[low, high]" range string.
  str_a = enc_a.get("str", "")
  str_b = enc_b.get("str", "")
  if str_a.startswith("[") != str_b.startswith("["):
    return True
  return str_a == str_b


def run_single_tm(
  entry: dict[str, Any],
  config_dict: dict[str, Any],
  undecided_mode: str = "both",
  max_loops_override: int | None = None,
  time_limit_sec: float = 15.0,
  loop_multiplier: float = 1.0,
) -> dict[str, Any]:
  """Simulate a single dataset TM entry under the given BenchConfig."""
  config = BenchConfig.from_dict(config_dict)
  options = config.to_options()

  tm_str = entry["tm"]
  block_size = int(entry.get("block_size", 1))
  base_max_loops = int(max_loops_override if max_loops_override is not None else entry.get("max_loops", 10_000))
  max_loops = max(1, int(round(base_max_loops * loop_multiplier))) if base_max_loops > 0 else 0
  tape_limit = int(entry.get("tape_limit", 50))
  max_steps_in_block = int(entry.get("max_steps_in_block", 100_000))
  max_steps_in_backsymbol = int(entry.get("max_steps_in_backsymbol", 1_000))
  target_span_args = entry.get("target_max_span_bi")

  options.block_size = block_size
  options.max_loops = max_loops
  options.tape_limit = tape_limit

  base_tm = IO.parse_tm(tm_str)
  time_limit = TimeLimit()
  base_tm.time_limit = time_limit

  machine: Turing_Machine.Turing_Machine = base_tm
  if block_size != 1:
    machine = Turing_Machine.Block_Macro_Machine(machine, block_size, max_sim_steps_per_symbol=max_steps_in_block)
  if config.backsymbol:
    machine = Turing_Machine.Backsymbol_Macro_Machine(machine, max_sim_steps_per_symbol=max_steps_in_backsymbol)

  sim = Simulator.Simulator(machine, options)

  milestone_reached = False
  milestone_loops: int | None = None
  milestone_time_us: int | None = None
  stop_at_milestone = False

  start_sim = time.perf_counter()

  if target_span_args is not None:
    if knuth10_ge(sim.get_max_span(), target_span_args):
      milestone_reached = True
      milestone_loops = 0
      milestone_time_us = 0

    def _on_record(s: Simulator.Simulator):
      nonlocal milestone_reached, milestone_loops, milestone_time_us, stop_at_milestone
      if not milestone_reached and knuth10_ge(s.get_max_span(), target_span_args):
        milestone_reached = True
        milestone_loops = s.total_loops
        milestone_time_us = int((time.perf_counter() - start_sim) * 1e6)
        if undecided_mode == "milestone" and (
          entry.get("baseline_status") == "unknown" or entry.get("category") in ("holdout", "unknown")
        ):
          stop_at_milestone = True

    sim.on_record_span = _on_record

  threw_exception = False
  exception_str = ""
  timed_out = False
  max_tape_compressed = sim.tape.compressed_size()

  time_limit.start(time_limit_sec)
  try:
    while (
      (max_loops == 0 or sim.total_loops < max_loops)
      and sim.op_state == Turing_Machine.RUNNING
      and sim.tape.compressed_size() <= tape_limit
      and not stop_at_milestone
    ):
      sim.step(max_loops=max_loops)
      cur_tape_comp = sim.tape.compressed_size()
      if cur_tape_comp > max_tape_compressed:
        max_tape_compressed = cur_tape_comp
      if machine.time_limit.timed_out:
        timed_out = True
        break
  except Exception as e:
    threw_exception = True
    exception_str = f"{type(e).__name__}: {e}"
  finally:
    time_limit.cancel()

  sim_time_us = int((time.perf_counter() - start_sim) * 1e6)

  # Post-simulation evaluation (halt_score & max_span)
  eval_start = time.perf_counter()
  status = "unknown"
  reason = ""
  score_encoded = {"exact": None, "bi": None, "str": "N/A"}

  if threw_exception:
    status = "unknown"
    reason = "threw_exception"
  elif sim.op_state in (Turing_Machine.HALT, Turing_Machine.UNDEFINED):
    status = "halt"
    reason = "HALT" if sim.op_state == Turing_Machine.HALT else "UNDEFINED"
    try:
      nonzeros = sim.get_nonzeros()
      score_encoded = encode_knuth10_interval(nonzeros, use_big_interval=config.feature("big_interval"))
    except Exp_Int.ExpIntGaveUp as e:
      status = "unknown"
      reason = f"over_expression_too_complex:{e}"
    except Exception as e:
      threw_exception = True
      exception_str = f"get_nonzeros {type(e).__name__}: {e}"
      status = "unknown"
      reason = "threw_exception"
  elif sim.op_state == Turing_Machine.INF_REPEAT:
    status = "inf"
    reason = io_pb2.InfReason.Name(sim.inf_reason)
  elif timed_out:
    status = "unknown"
    reason = "over_time"
  elif stop_at_milestone:
    status = "unknown"
    reason = "reached_milestone"
  elif sim.tape.compressed_size() > tape_limit:
    status = "unknown"
    reason = "over_tape"
  elif sim.op_state in (Turing_Machine.RUNNING, Turing_Machine.OVER_LOOPS):
    status = "unknown"
    reason = "over_loops"
  elif sim.op_state == Turing_Machine.OVER_STEPS_IN_MACRO:
    status = "unknown"
    reason = "over_steps_in_macro"
  elif sim.op_state == Turing_Machine.EXPRESSION_TOO_COMPLEX:
    status = "unknown"
    reason = "over_expression_too_complex"
  else:
    status = "unknown"
    reason = str(sim.op_state)

  try:
    max_span_encoded = encode_knuth10_interval(sim.get_max_span(), use_big_interval=config.feature("big_interval"))
  except Exception:
    max_span_encoded = {"exact": None, "bi": None, "str": "error"}

  eval_time_us = int((time.perf_counter() - eval_start) * 1e6)

  rules_by_level: dict[int, int] = {}
  if sim.prover and sim.prover.num_rules_by_level:
    rules_by_level = {int(k): int(v) for k, v in sim.prover.num_rules_by_level.items() if v > 0}
  max_level = max(rules_by_level.keys(), default=0)

  return {
    "tm": tm_str,
    "name": entry.get("name", tm_str),
    "category": entry.get("category", "unknown"),
    "block_size": block_size,
    "config": config.name,
    "status": status,
    "reason": reason,
    "sim_time_us": sim_time_us,
    "eval_time_us": eval_time_us,
    "total_time_us": sim_time_us + eval_time_us,
    "outer_loops": sim.num_loops,
    "prover_loops": sim.prover.num_loops if sim.prover else 0,
    "total_loops": sim.total_loops,
    "num_macro_moves": sim.num_macro_moves,
    "num_chain_moves": sim.num_chain_moves,
    "num_rule_moves": sim.num_rule_moves,
    "num_rules_proven": sim.prover.num_rules if sim.prover else 0,
    "num_meta_diff_rules": sim.prover.num_meta_diff_rules if sim.prover else 0,
    "num_linear_rules": sim.prover.num_linear_rules if sim.prover else 0,
    "num_collatz_rules": sim.prover.num_collatz_rules if sim.prover else 0,
    "num_failed_proofs": sim.prover.num_failed_proofs if sim.prover else 0,
    "rules_by_level": rules_by_level,
    "max_rule_level": max_level,
    "halt_score": score_encoded,
    "max_span": max_span_encoded,
    "max_tape_compressed": max_tape_compressed,
    "milestone_reached": milestone_reached,
    "milestone_loops": milestone_loops,
    "milestone_time_us": milestone_time_us,
    "threw_exception": threw_exception,
    "exception_str": exception_str,
  }


def _worker_run_tm(args_tuple):
  return run_single_tm(*args_tuple)


def load_truth(truth_path: Path = TRUTH_FILE) -> dict[str, dict[str, Any]]:
  """Load canonical TM truth records from benchmarks/truth.jsonl keyed by TM string."""
  if not truth_path.exists():
    return {}
  truth_by_tm: dict[str, dict[str, Any]] = {}
  open_fn = gzip.open if truth_path.suffix == ".gz" else open
  with open_fn(truth_path, "rt", encoding="utf-8") as f:
    for line in f:
      line = line.strip()
      if line:
        rec = json.loads(line)
        truth_by_tm[rec["tm"]] = rec
  return truth_by_tm


def load_dataset(
  dataset_arg: str | Path,
  truth_path: Path = TRUTH_FILE,
) -> tuple[Path, list[dict[str, Any]]]:
  """Load a JSONL suite dataset by preset name ('fast', 'full') or file path, merged with truth.jsonl."""
  p = Path(dataset_arg)
  if not p.exists():
    candidate = DATASETS_DIR / f"{dataset_arg}.jsonl"
    if candidate.exists():
      p = candidate
    else:
      raise FileNotFoundError(f"Dataset not found: {dataset_arg} (checked {p} and {candidate})")

  truth_by_tm = load_truth(truth_path)
  entries = []
  open_fn = gzip.open if p.suffix == ".gz" else open
  with open_fn(p, "rt", encoding="utf-8") as f:
    for line in f:
      line = line.strip()
      if line:
        suite_entry = json.loads(line)
        truth_rec = truth_by_tm.get(suite_entry["tm"])
        if truth_rec:
          merged = {**truth_rec, **suite_entry}
        else:
          merged = suite_entry
        entries.append(merged)
  return p, entries


def save_run_results(
  out_path: Path,
  metadata: dict[str, Any],
  results: list[dict[str, Any]],
) -> None:
  out_path.parent.mkdir(parents=True, exist_ok=True)
  open_fn = gzip.open if out_path.suffix == ".gz" else open
  with open_fn(out_path, "wt", encoding="utf-8") as f:
    f.write(json.dumps({"_meta": metadata}) + "\n")
    for r in results:
      f.write(json.dumps(r) + "\n")


def load_run_results(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
  open_fn = gzip.open if path.suffix == ".gz" else open
  meta: dict[str, Any] = {}
  results: list[dict[str, Any]] = []
  with open_fn(path, "rt", encoding="utf-8") as f:
    for line in f:
      line = line.strip()
      if not line:
        continue
      obj = json.loads(line)
      if "_meta" in obj:
        meta = obj["_meta"]
      else:
        results.append(obj)
  return meta, results


def get_git_sha(repo_dir: Path = ROOT_DIR) -> str:
  try:
    res = subprocess.run(
      ["git", "rev-parse", "--short", "HEAD"],
      cwd=repo_dir,
      capture_output=True,
      text=True,
      check=True,
    )
    return res.stdout.strip()
  except Exception:
    return "unknown"


def run_benchmark_config(
  entries: list[dict[str, Any]],
  config: BenchConfig,
  dataset_name: str,
  undecided_mode: str = "both",
  max_loops_override: int | None = None,
  time_limit_sec: float = 15.0,
  jobs: int = 1,
  out_path: Path | None = None,
  quiet: bool = False,
  loop_multiplier: float = 1.0,
  config_label: str | None = None,
) -> tuple[Path, dict[str, Any], list[dict[str, Any]]]:
  """Run a benchmark configuration across all dataset entries."""
  start_wall = time.time()
  display_name = config_label or config.name
  config_dict = config.to_dict()
  tasks = [
    (entry, config_dict, undecided_mode, max_loops_override, time_limit_sec, loop_multiplier) for entry in entries
  ]

  results_by_idx: dict[int, dict[str, Any]] = {}
  if jobs <= 1:
    for i, task in enumerate(tasks):
      results_by_idx[i] = _worker_run_tm(task)
      if not quiet and (i + 1) % max(1, len(tasks) // 10) == 0:
        print(f"  [{display_name}] {i + 1}/{len(tasks)} TMs completed ({time.time() - start_wall:.1f}s)")
  else:
    with ProcessPoolExecutor(max_workers=jobs) as pool:
      fut_to_idx = {pool.submit(_worker_run_tm, task): i for i, task in enumerate(tasks)}
      done_count = 0
      for fut in as_completed(fut_to_idx):
        idx = fut_to_idx[fut]
        results_by_idx[idx] = fut.result()
        done_count += 1
        if not quiet and done_count % max(1, len(tasks) // 10) == 0:
          print(f"  [{display_name}] {done_count}/{len(tasks)} TMs completed ({time.time() - start_wall:.1f}s)")

  ordered_results = [results_by_idx[i] for i in range(len(tasks))]
  wall_sec = time.time() - start_wall

  git_sha = get_git_sha()
  timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
  if out_path is None:
    out_path = RESULTS_DIR / f"{timestamp}_{git_sha}_{dataset_name}_{_safe_slug(display_name)}.jsonl.gz"

  metadata = {
    "config": config_dict,
    "config_name": display_name,
    "dataset": dataset_name,
    "num_tms": len(ordered_results),
    "git_sha": git_sha,
    "undecided_mode": undecided_mode,
    "time_limit_sec": time_limit_sec,
    "wall_time_sec": wall_sec,
    "timestamp": timestamp,
  }
  save_run_results(out_path, metadata, ordered_results)
  if not quiet:
    print(f"Saved {len(ordered_results)} results to {out_path} ({wall_sec:.2f}s wall)")
  return out_path, metadata, ordered_results


# Standalone adapter script executed inside temporary git worktrees so older commits
# (even those predating Benchmark.py or Simulator.get_max_span) can run the dataset.
_SNAPSHOT_WORKER_SCRIPT = """
import gzip
import json
import optparse
import os
from pathlib import Path
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

code_dir = sys.argv[1]
dataset_path = sys.argv[2]
config_json = sys.argv[3]
out_path = sys.argv[4]
undecided_mode = sys.argv[5]
time_limit_sec = float(sys.argv[6])
jobs = int(sys.argv[7])
git_ref = sys.argv[8]
max_loops_override = int(sys.argv[9]) if sys.argv[9] != "None" else None
loop_multiplier = float(sys.argv[10])
dataset_name = sys.argv[11]
config_label = sys.argv[12]

sys.path.insert(0, code_dir)

import IO
import io_pb2
from Macro import Proof_System, Simulator, Turing_Machine
from Macro.Proof_System import ProverLevel
from Time_Limit import TimeLimit

try:
  from Big_Interval import BigInterval, Knuth10
  from NatExpr import approx_str, big_interval_str, to_BigInterval
  HAS_BIG_INTERVAL = True
except ImportError:
  HAS_BIG_INTERVAL = False

import Exp_Int

config = json.loads(config_json)

def encode_val(val, use_bi):
  if val is None:
    return {"exact": None, "bi": None, "str": "N/A"}
  exact = Exp_Int.try_eval(val) if hasattr(Exp_Int, "try_eval") else (val if isinstance(val, int) else None)
  if exact is not None and abs(int(exact)) < 10**300:
    exact = int(exact)
    if HAS_BIG_INTERVAL and use_bi:
      bi = BigInterval(exact)
      return {"exact": exact, "bi": [list(bi.lower.args), list(bi.upper.args)], "str": str(exact)}
    return {"exact": exact, "bi": [[exact], [exact]], "str": str(exact)}
  if HAS_BIG_INTERVAL and use_bi:
    try:
      bi = to_BigInterval(val)
      return {"exact": None, "bi": [list(bi.lower.args), list(bi.upper.args)], "str": big_interval_str(val)}
    except Exception:
      pass
  s = val.approx_str() if hasattr(val, "approx_str") else str(val)
  return {"exact": None, "bi": None, "str": s}

def get_sim_span(sim, block_size):
  if hasattr(sim, "get_max_span"):
    return sim.get_max_span()
  if hasattr(sim, "get_span"):
    return sim.get_span()
  return block_size * sum(
    b.num for b in (sim.tape.tape[0] + sim.tape.tape[1]) if b.num != Turing_Machine.INF
  )

def check_milestone(span_val, target_args):
  if not target_args:
    return False
  if len(target_args) == 1:
    if hasattr(Exp_Int, "try_eval"):
      ex = Exp_Int.try_eval(span_val)
    else:
      ex = span_val if isinstance(span_val, int) else None
    if ex is not None:
      return int(ex) >= target_args[0]
    return True
  if HAS_BIG_INTERVAL:
    try:
      bi = to_BigInterval(span_val)
      return bi.lower >= Knuth10(*target_args)
    except Exception:
      return False
  return False

def run_one(entry):
  prover_level = Proof_System.ProverLevel(config.get("prover_level", Proof_System.ProverLevel.ITERATED))
  flag_args = list(config.get("flag_args") or [])
  if flag_args:
    parser = optparse.OptionParser(add_help_option=False)
    try:
      Simulator.add_option_group(parser, default_prover_level=prover_level)
    except TypeError:
      Simulator.add_option_group(parser)
    options, _ = parser.parse_args(flag_args)
  else:
    options = Simulator.create_default_options()
  options.backsymbol = bool(config.get("backsymbol", True))
  options.prover_level = prover_level
  use_prover = prover_level >= Proof_System.ProverLevel.BASE
  raw_features = config.get("features") or {}
  try:
    import Features as _Features
    for _spec in _Features.FEATURES:
      _val = bool(raw_features.get(_spec.name, _spec.default))
      _eff = _val if (not _spec.requires_prover or use_prover) else False
      setattr(options, _spec.name, _eff)
      if _spec.legacy_attr:
        setattr(options, _spec.legacy_attr, _eff)
  except ImportError:
    _legacy_map = {
      "limited_rules": ("limited_rules", True, True),
      "const_blocks": ("exp_const_blocks", True, True),
      "only_record_configs": ("only_record_configs", False, True),
      "zero_exponents_start": ("exp_zero_exponents_start", False, True),
      "zero_exponents_end": ("exp_zero_exponents_end", True, True),
      "mod_iterated": ("exp_mod_iterated", False, True),
      "expint_add": ("expint_add", True, False),
      "expint_mul": ("expint_mul", True, False),
      "big_interval": ("use_big_interval", True, False),
    }
    for _name, (_legacy_attr, _default, _req_prover) in _legacy_map.items():
      _val = bool(raw_features.get(_name, config.get(_legacy_attr, _default)))
      _eff = _val if (not _req_prover or use_prover) else False
      setattr(options, _name, _eff)
      setattr(options, _legacy_attr, _eff)
  options.debug_reprove = bool(config.get("debug_reprove", False)) if use_prover else False
  options.compute_steps = False
  options.verbose_simulator = False
  options.verbose_prover = False
  options.html_format = False
  options.full_reps = False

  tm_str = entry["tm"]
  block_size = int(entry.get("block_size", 1))
  base_max_loops = int(max_loops_override if max_loops_override is not None else entry.get("max_loops", 10000))
  max_loops = max(1, int(round(base_max_loops * loop_multiplier))) if base_max_loops > 0 else 0
  tape_limit = int(entry.get("tape_limit", 50))
  max_steps_in_block = int(entry.get("max_steps_in_block", 100000))
  max_steps_in_backsymbol = int(entry.get("max_steps_in_backsymbol", 1000))
  target_span_args = entry.get("target_max_span_bi")

  base_tm = IO.parse_tm(tm_str)
  time_limit = TimeLimit()
  base_tm.time_limit = time_limit

  machine = base_tm
  if block_size != 1:
    machine = Turing_Machine.Block_Macro_Machine(machine, block_size, max_sim_steps_per_symbol=max_steps_in_block)
  if options.backsymbol:
    machine = Turing_Machine.Backsymbol_Macro_Machine(machine, max_sim_steps_per_symbol=max_steps_in_backsymbol)

  sim = Simulator.Simulator(machine, options)
  has_native_max_span = hasattr(sim, "get_max_span")
  tracked_max_span = 0

  milestone_reached = False
  milestone_loops = None
  milestone_time_us = None
  stop_at_milestone = False
  start_sim = time.perf_counter()

  if target_span_args is not None:
    init_span = sim.get_max_span() if has_native_max_span else get_sim_span(sim, block_size)
    if check_milestone(init_span, target_span_args):
      milestone_reached = True
      milestone_loops = 0
      milestone_time_us = 0

  threw_exception = False
  exception_str = ""
  timed_out = False
  max_tape_compressed = sim.tape.compressed_size()

  def get_total_loops(s):
    if hasattr(s, "total_loops"):
      return s.total_loops
    return s.num_loops + (s.prover.num_loops if getattr(s, "prover", None) else 0)

  time_limit.start(time_limit_sec)
  try:
    while (
      (max_loops == 0 or get_total_loops(sim) < max_loops)
      and sim.op_state == Turing_Machine.RUNNING
      and sim.tape.compressed_size() <= tape_limit
      and not stop_at_milestone
    ):
      try:
        sim.step(max_loops=max_loops)
      except TypeError:
        sim.step()
      cur_tape_comp = sim.tape.compressed_size()
      if cur_tape_comp > max_tape_compressed:
        max_tape_compressed = cur_tape_comp
      if not has_native_max_span:
        cur_sp = get_sim_span(sim, block_size)
        if cur_sp > tracked_max_span:
          tracked_max_span = cur_sp
      else:
        tracked_max_span = sim.get_max_span()

      if target_span_args and not milestone_reached:
        if check_milestone(tracked_max_span, target_span_args):
          milestone_reached = True
          milestone_loops = get_total_loops(sim)
          milestone_time_us = int((time.perf_counter() - start_sim) * 1e6)
          if undecided_mode == "milestone" and (
            entry.get("baseline_status") == "unknown" or entry.get("category") in ("holdout", "unknown")
          ):
            stop_at_milestone = True
      if machine.time_limit.timed_out:
        timed_out = True
        break
  except Exception as e:
    threw_exception = True
    exception_str = f"{type(e).__name__}: {e}"
  finally:
    time_limit.cancel()

  sim_time_us = int((time.perf_counter() - start_sim) * 1e6)
  eval_start = time.perf_counter()

  status = "unknown"
  reason = ""
  score_encoded = {"exact": None, "bi": None, "str": "N/A"}
  if threw_exception:
    status = "unknown"
    reason = "threw_exception"
  elif sim.op_state in (Turing_Machine.HALT, Turing_Machine.UNDEFINED):
    status = "halt"
    reason = "HALT" if sim.op_state == Turing_Machine.HALT else "UNDEFINED"
    try:
      score_encoded = encode_val(
        sim.get_nonzeros(), bool(getattr(options, "big_interval", getattr(options, "use_big_interval", True)))
      )
    except Exception:
      status = "unknown"
      reason = "threw_exception"
  elif sim.op_state == Turing_Machine.INF_REPEAT:
    status = "inf"
    reason = io_pb2.InfReason.Name(sim.inf_reason)
  elif timed_out:
    status = "unknown"
    reason = "over_time"
  elif stop_at_milestone:
    status = "unknown"
    reason = "reached_milestone"
  elif sim.tape.compressed_size() > tape_limit:
    status = "unknown"
    reason = "over_tape"
  else:
    status = "unknown"
    reason = "over_loops"

  final_span_val = sim.get_max_span() if has_native_max_span else tracked_max_span
  max_span_encoded = encode_val(
    final_span_val, bool(getattr(options, "big_interval", getattr(options, "use_big_interval", True)))
  )
  eval_time_us = int((time.perf_counter() - eval_start) * 1e6)

  rules_by_level = {}
  if getattr(sim, "prover", None) and hasattr(sim.prover, "num_rules_by_level"):
    rules_by_level = {int(k): int(v) for k, v in sim.prover.num_rules_by_level.items() if v > 0}

  return {
    "tm": tm_str,
    "name": entry.get("name", tm_str),
    "category": entry.get("category", "unknown"),
    "block_size": block_size,
    "config": f"{config['name']}@{git_ref}",
    "status": status,
    "reason": reason,
    "sim_time_us": sim_time_us,
    "eval_time_us": eval_time_us,
    "total_time_us": sim_time_us + eval_time_us,
    "outer_loops": sim.num_loops,
    "prover_loops": sim.prover.num_loops if getattr(sim, "prover", None) else 0,
    "total_loops": get_total_loops(sim),
    "num_macro_moves": sim.num_macro_moves,
    "num_chain_moves": sim.num_chain_moves,
    "num_rule_moves": sim.num_rule_moves,
    "num_rules_proven": sim.prover.num_rules if getattr(sim, "prover", None) else 0,
    "num_failed_proofs": getattr(sim.prover, "num_failed_proofs", 0) if getattr(sim, "prover", None) else 0,
    "rules_by_level": rules_by_level,
    "max_rule_level": max(rules_by_level.keys(), default=0),
    "halt_score": score_encoded,
    "max_span": max_span_encoded,
    "max_tape_compressed": max_tape_compressed,
    "milestone_reached": milestone_reached,
    "milestone_loops": milestone_loops,
    "milestone_time_us": milestone_time_us,
    "threw_exception": threw_exception,
    "exception_str": exception_str,
  }

if __name__ == "__main__":
  open_fn = gzip.open if dataset_path.endswith(".gz") else open
  with open_fn(dataset_path, "rt", encoding="utf-8") as f:
    entries = [json.loads(line) for line in f if line.strip()]
  t0 = time.time()
  results = [None] * len(entries)
  if jobs <= 1:
    for i, e in enumerate(entries):
      results[i] = run_one(e)
  else:
    with ProcessPoolExecutor(max_workers=jobs) as pool:
      futs = {pool.submit(run_one, e): i for i, e in enumerate(entries)}
      for fut in as_completed(futs):
        results[futs[fut]] = fut.result()
  meta = {
    "config": config,
    "config_name": config_label,
    "dataset": dataset_name,
    "git_sha": git_ref,
    "num_tms": len(results),
    "wall_time_sec": time.time() - t0,
  }
  out_open = gzip.open if out_path.endswith(".gz") else open
  with out_open(out_path, "wt", encoding="utf-8") as f:
    f.write(json.dumps({"_meta": meta}) + "\\n")
    for r in results:
      f.write(json.dumps(r) + "\\n")
"""


def run_git_snapshot(
  git_ref: str,
  dataset_path: Path,
  config: BenchConfig,
  undecided_mode: str = "both",
  max_loops_override: int | None = None,
  time_limit_sec: float = 15.0,
  jobs: int = 1,
  out_path: Path | None = None,
  loop_multiplier: float = 1.0,
  config_label: str | None = None,
) -> tuple[Path, dict[str, Any], list[dict[str, Any]]]:
  """Run a benchmark configuration against an older git commit/tag via a temporary git worktree."""
  rev_proc = subprocess.run(
    ["git", "rev-parse", "--short", git_ref],
    cwd=ROOT_DIR,
    capture_output=True,
    text=True,
    check=True,
  )
  short_sha = rev_proc.stdout.strip()
  timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
  dataset_name = dataset_path.stem.removesuffix(".jsonl")
  display_label = config_label or f"{config.name}@{short_sha}"
  if out_path is None:
    out_path = RESULTS_DIR / f"{timestamp}_{short_sha}_{dataset_name}_{_safe_slug(config.name)}.jsonl.gz"
  out_path.parent.mkdir(parents=True, exist_ok=True)

  tmpdir = Path(tempfile.mkdtemp(prefix=f"bb_bench_{short_sha}_", dir="/tmp"))
  worktree_dir = tmpdir / "worktree"
  worktree_dir.mkdir(parents=True, exist_ok=True)
  worker_file = tmpdir / "snapshot_worker.py"
  tar_file = tmpdir / "snapshot.tar"
  resolved_dataset_file = tmpdir / "resolved_dataset.jsonl"
  try:
    _, merged_entries = load_dataset(dataset_path)
    with open(resolved_dataset_file, "wt", encoding="utf-8") as df:
      for e in merged_entries:
        df.write(json.dumps(e) + "\n")
    with open(tar_file, "wb") as tf:
      subprocess.run(
        ["git", "archive", "--format=tar", short_sha, "Code"],
        cwd=ROOT_DIR,
        check=True,
        stdout=tf,
      )
    with tarfile.open(tar_file, "r") as tar:
      tar.extractall(path=worktree_dir, filter="data")
    worker_file.write_text(_SNAPSHOT_WORKER_SCRIPT, encoding="utf-8")
    cmd = [
      sys.executable,
      str(worker_file),
      str(worktree_dir / "Code"),
      str(resolved_dataset_file),
      json.dumps(config.to_dict()),
      str(out_path.resolve()),
      undecided_mode,
      str(time_limit_sec),
      str(jobs),
      short_sha,
      str(max_loops_override) if max_loops_override is not None else "None",
      str(loop_multiplier),
      dataset_name,
      display_label,
    ]
    subprocess.run(cmd, check=True)
  finally:
    shutil.rmtree(tmpdir, ignore_errors=True)

  meta, results = load_run_results(out_path)
  return out_path, meta, results


def _geomean(values: list[float]) -> float:
  if not values:
    return 0.0
  log_sum = sum(math.log(max(v, 1.0)) for v in values)
  return math.exp(log_sum / len(values))


def compare_runs(
  baseline_meta: dict[str, Any],
  baseline_results: list[dict[str, Any]],
  candidates: list[tuple[dict[str, Any], list[dict[str, Any]]]],
) -> tuple[dict[str, Any], str]:
  """Compare one or more candidate runs against a baseline run across all 3 pillars.

  Returns (structured_summary_dict, markdown_report).
  """
  base_name = baseline_meta.get("config_name", "baseline")
  base_by_tm = {r["tm"]: r for r in baseline_results}

  all_runs = [(base_name, baseline_meta, base_by_tm)]
  for c_meta, c_res in candidates:
    c_name = c_meta.get("config_name", "candidate")
    all_runs.append((c_name, c_meta, {r["tm"]: r for r in c_res}))

  lines: list[str] = []
  lines.append("# Macro Simulator Benchmark & Regression Report\n")
  lines.append(f"- **Baseline**: `{base_name}` (git: `{baseline_meta.get('git_sha', 'unknown')}`)")
  lines.append(f"- **Total TMs**: `{len(baseline_results):_}`\n")

  # =========================================================================
  # PILLAR 1: CORRECTNESS
  # =========================================================================
  lines.append("## 1. Correctness Checks\n")
  correctness_errors: list[str] = []
  correctness_errors_by_run: dict[str, list[str]] = {run_name: [] for run_name, _, _ in all_runs}

  for run_name, _, run_map in all_runs:
    for tm_str, res in run_map.items():
      base_res = base_by_tm.get(tm_str)
      cat = res.get("category", "unknown")
      status = res["status"]

      # 1a. Ground-truth category contradiction
      if cat == "halt" and status == "inf":
        err = f"[{run_name}] Ground-truth HALT machine {res['name']} ({tm_str}) proved INF ({res['reason']})!"
        correctness_errors.append(err)
        correctness_errors_by_run[run_name].append(err)
      elif cat == "inf" and status == "halt":
        err = f"[{run_name}] Ground-truth INF machine {res['name']} ({tm_str}) decided HALT!"
        correctness_errors.append(err)
        correctness_errors_by_run[run_name].append(err)

      # 1b. Cross-run contradiction against baseline (Halt <-> Inf or halt_score mismatch)
      if base_res and run_name != base_name:
        b_status = base_res["status"]
        if (b_status == "halt" and status == "inf") or (b_status == "inf" and status == "halt"):
          err = (
            f"[{run_name} vs {base_name}] Decision flip on {res['name']} ({tm_str}): "
            f"{base_name}={b_status} vs {run_name}={status} ({res['reason']})"
          )
          correctness_errors.append(err)
          correctness_errors_by_run[run_name].append(err)
        elif b_status == "halt" and status == "halt":
          if not scores_consistent(base_res["halt_score"], res["halt_score"]):
            err = (
              f"[{run_name} vs {base_name}] Halt score mismatch on {res['name']} ({tm_str}): "
              f"{base_name}={base_res['halt_score'].get('str')} vs {run_name}={res['halt_score'].get('str')}"
            )
            correctness_errors.append(err)
            correctness_errors_by_run[run_name].append(err)

  if not correctness_errors:
    lines.append(
      "PASS: **0 correctness errors** (no `Halt <-> Inf` flips, ground-truth contradictions, or score mismatches).\n"
    )
  else:
    lines.append(f"FAIL: **{len(correctness_errors)} correctness errors detected!**\n")
    for err in correctness_errors[:50]:
      lines.append(f"- {err}")
    if len(correctness_errors) > 50:
      lines.append(f"- ... and {len(correctness_errors) - 50} more errors.")
    lines.append("")

  # =========================================================================
  # PILLAR 2: COVERAGE (DECIDABILITY & RULE LEVELS)
  # =========================================================================
  lines.append("## 2. Coverage (Decidability)\n")
  lines.append(
    "| Configuration | Decided Total | Halt | Inf Total | Inf: Proof | "
    "Inf: Chain | Inf: Macro | Undecided | Exceptions | +New vs Base | -Lost vs Base | Max Rule Lvl |"
  )
  lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")

  coverage_summary: dict[str, Any] = {}
  newly_decided_details: list[str] = []
  lost_decision_details: list[str] = []
  exception_details: list[str] = []
  for run_name, _, run_map in all_runs:
    n_halt = sum(1 for r in run_map.values() if r["status"] == "halt")
    n_inf = sum(1 for r in run_map.values() if r["status"] == "inf")
    n_inf_proof = sum(1 for r in run_map.values() if r["status"] == "inf" and r["reason"] == "INF_PROOF_SYSTEM")
    n_inf_chain = sum(1 for r in run_map.values() if r["status"] == "inf" and r["reason"] == "INF_CHAIN_STEP")
    n_inf_macro = sum(1 for r in run_map.values() if r["status"] == "inf" and r["reason"] == "INF_MACRO_STEP")
    n_unk = sum(1 for r in run_map.values() if r["status"] == "unknown")
    n_exc = sum(1 for r in run_map.values() if r.get("threw_exception"))
    max_lvl = max((r.get("max_rule_level", 0) for r in run_map.values()), default=0)

    newly_decided = []
    lost_decisions = []
    for tm_str, r in run_map.items():
      if r.get("threw_exception"):
        exception_details.append(f"- **[{run_name}]** `{r['name']}` (`{tm_str}`): {r.get('exception_str')}")
      br = base_by_tm.get(tm_str)
      if not br:
        continue
      b_dec = br["status"] in ("halt", "inf")
      c_dec = r["status"] in ("halt", "inf")
      if c_dec and not b_dec:
        newly_decided.append(r["name"])
        newly_decided_details.append(
          f"- **[{run_name}]** `{r['name']}` (`{tm_str}`, category=`{r.get('category')}`) -> "
          f"**{r['status'].upper()}** (`{r['reason']}`, loops={r['total_loops']:_}, L{r.get('max_rule_level', 0)})"
        )
      elif b_dec and not c_dec:
        lost_decisions.append(r["name"])
        exc_info = f", exception: {r.get('exception_str')}" if r.get("threw_exception") else ""
        lost_decision_details.append(
          f"- **[{run_name}]** `{r['name']}` (`{tm_str}`, category=`{r.get('category')}`): "
          f"**{br['status'].upper()}** (`{br['reason']}`, loops={br['total_loops']:_}, "
          f"L{br.get('max_rule_level', 0)}) -> "
          f"**{r['status'].upper()}** (`{r['reason']}`, loops={r['total_loops']:_}, "
          f"L{r.get('max_rule_level', 0)}{exc_info})"
        )

    coverage_summary[run_name] = {
      "decided": n_halt + n_inf,
      "halt": n_halt,
      "inf": n_inf,
      "unknown": n_unk,
      "exceptions": n_exc,
      "newly_decided": newly_decided,
      "lost_decisions": lost_decisions,
    }

    lines.append(
      f"| `{run_name}` | **{n_halt + n_inf:_}** | {n_halt:_} | {n_inf:_} | "
      f"{n_inf_proof:_} | {n_inf_chain:_} | {n_inf_macro:_} | {n_unk:_} | {n_exc:_} | "
      f"+{len(newly_decided):_} | -{len(lost_decisions):_} | L{max_lvl} |"
    )
  lines.append("")
  if newly_decided_details:
    lines.append("### Newly Decided TMs (vs Baseline)\n")
    for detail in newly_decided_details[:30]:
      lines.append(detail)
    if len(newly_decided_details) > 30:
      lines.append(f"- ... and {len(newly_decided_details) - 30} more newly decided TMs.")
    lines.append("")
  if lost_decision_details:
    lines.append("### Lost Decisions (vs Baseline)\n")
    for detail in lost_decision_details[:30]:
      lines.append(detail)
    if len(lost_decision_details) > 30:
      lines.append(f"- ... and {len(lost_decision_details) - 30} more lost decisions.")
    lines.append("")
  if exception_details:
    lines.append("### Coverage Exceptions / Unimplemented Paths\n")
    for detail in exception_details[:30]:
      lines.append(detail)
    if len(exception_details) > 30:
      lines.append(f"- ... and {len(exception_details) - 30} more exceptions.")
    lines.append("")

  # =========================================================================
  # PILLAR 3: RUNTIME & UNDECIDED PROGRESS
  # =========================================================================
  lines.append("## 3. Runtime & Progress\n")
  lines.append("### 3a. Decided TMs Runtime (vs Baseline Common Decided)\n")
  lines.append(
    "| Configuration | Common Decided | Sim Time (s) | Eval Time (s) | "
    "Geomean Sim (ms) | Speedup vs Base | Total Loops (`sim+prover`) |"
  )
  lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: |")

  runtime_summary: dict[str, Any] = {}
  for run_name, _, run_map in all_runs:
    common_tms = [
      tm_str
      for tm_str, br in base_by_tm.items()
      if br["status"] in ("halt", "inf") and run_map.get(tm_str, {}).get("status") in ("halt", "inf")
    ]
    if not common_tms:
      runtime_summary[run_name] = {
        "common_decided": 0,
        "base_sim_us": 0,
        "cand_sim_us": 0,
        "cand_eval_us": 0,
        "base_loops": 0,
        "cand_loops": 0,
        "speedup": 1.0,
      }
      lines.append(f"| `{run_name}` | 0 | N/A | N/A | N/A | N/A | N/A |")
      continue

    base_sim_us = sum(base_by_tm[t]["sim_time_us"] for t in common_tms)
    cand_sim_us = sum(run_map[t]["sim_time_us"] for t in common_tms)
    cand_eval_us = sum(run_map[t]["eval_time_us"] for t in common_tms)
    cand_geomean_ms = _geomean([run_map[t]["sim_time_us"] for t in common_tms]) / 1000.0
    base_loops = sum(base_by_tm[t]["total_loops"] for t in common_tms)
    cand_loops = sum(run_map[t]["total_loops"] for t in common_tms)
    speedup = (base_sim_us / cand_sim_us) if cand_sim_us > 0 else 1.0

    runtime_summary[run_name] = {
      "common_decided": len(common_tms),
      "base_sim_us": base_sim_us,
      "cand_sim_us": cand_sim_us,
      "cand_eval_us": cand_eval_us,
      "base_loops": base_loops,
      "cand_loops": cand_loops,
      "speedup": speedup,
    }

    lines.append(
      f"| `{run_name}` | {len(common_tms):_} | {cand_sim_us / 1e6:.2f}s | {cand_eval_us / 1e6:.2f}s | "
      f"{cand_geomean_ms:.2f}ms | {speedup:.2f}x | {cand_loops:_} |"
    )
  lines.append("")

  lines.append("### 3b. Undecided TMs Progress & Milestone Runtime\n")
  lines.append(
    "| Configuration | Undecided Count | Reached Target Span | "
    "Common Milestone Time (s) | Common Milestone Loops | Final Max-Span vs Base (`> / = / <`) |"
  )
  lines.append("| :--- | ---: | ---: | ---: | ---: | :---: |")

  undecided_summary: dict[str, Any] = {}
  for run_name, _, run_map in all_runs:
    unk_tms = [
      tm_str
      for tm_str, br in base_by_tm.items()
      if br["status"] == "unknown" and run_map.get(tm_str, {}).get("status") == "unknown"
    ]
    if not unk_tms:
      undecided_summary[run_name] = {
        "undecided_count": 0,
        "reached_count": 0,
        "common_milestones": 0,
        "base_ms_time_us": 0,
        "cand_ms_time_us": 0,
        "base_ms_loops": 0,
        "cand_ms_loops": 0,
        "span_gt": 0,
        "span_eq": 0,
        "span_lt": 0,
      }
      lines.append(f"| `{run_name}` | 0 | N/A | N/A | N/A | N/A |")
      continue

    reached = [t for t in unk_tms if run_map[t].get("milestone_reached")]
    common_ms = [t for t in unk_tms if base_by_tm[t].get("milestone_reached") and run_map[t].get("milestone_reached")]
    base_ms_time_us = sum(base_by_tm[t]["milestone_time_us"] or 0 for t in common_ms)
    cand_ms_time_us = sum(run_map[t]["milestone_time_us"] or 0 for t in common_ms)
    base_ms_loops = sum(base_by_tm[t]["milestone_loops"] or 0 for t in common_ms)
    cand_ms_loops = sum(run_map[t]["milestone_loops"] or 0 for t in common_ms)
    ms_time_s = cand_ms_time_us / 1e6
    ms_loops = cand_ms_loops

    span_gt = 0
    span_eq = 0
    span_lt = 0
    for t in unk_tms:
      cmp_val = compare_encoded_values(run_map[t]["max_span"], base_by_tm[t]["max_span"])
      if cmp_val is not None:
        if cmp_val > 0:
          span_gt += 1
        elif cmp_val < 0:
          span_lt += 1
        else:
          span_eq += 1

    undecided_summary[run_name] = {
      "undecided_count": len(unk_tms),
      "reached_count": len(reached),
      "common_milestones": len(common_ms),
      "base_ms_time_us": base_ms_time_us,
      "cand_ms_time_us": cand_ms_time_us,
      "base_ms_loops": base_ms_loops,
      "cand_ms_loops": cand_ms_loops,
      "span_gt": span_gt,
      "span_eq": span_eq,
      "span_lt": span_lt,
    }

    pct = (100.0 * len(reached) / len(unk_tms)) if unk_tms else 0.0
    lines.append(
      f"| `{run_name}` | {len(unk_tms):_} | {len(reached):_}/{len(unk_tms):_} ({pct:.1f}%) | "
      f"{ms_time_s:.2f}s (n={len(common_ms)}) | {ms_loops:_} | "
      f"+{span_gt} / ={span_eq} / -{span_lt} |"
    )
  lines.append("")

  # =========================================================================
  # PILLAR 4: BIGINTERVAL QUALITY (WIDE INTERVAL WARNINGS)
  # =========================================================================
  lines.append("## 4. BigInterval Quality (Wide Interval Warnings)\n")
  lines.append(
    "| Configuration | Wide TMs | Medium TMs | Wide Halt Score | Wide Max Span | "
    "Zero Lower Bound | Wide (-Fix/+New) | Medium (-Fix/+New) |"
  )
  lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")

  wide_summary: dict[str, Any] = {}
  new_wide_details: list[str] = []
  fixed_wide_details: list[str] = []

  def _width_info(rec: dict[str, Any] | None) -> tuple[IntervalWidth, IntervalWidth, bool]:
    if not rec:
      return IntervalWidth.NARROW, IntervalWidth.NARROW, False
    halt_bi = decode_encoded_big_interval(rec.get("halt_score"))
    span_bi = decode_encoded_big_interval(rec.get("max_span"))
    halt_w = halt_bi.width() if halt_bi is not None else IntervalWidth.NARROW
    span_w = span_bi.width() if span_bi is not None else IntervalWidth.NARROW
    zero_lo = (halt_w > IntervalWidth.NARROW and halt_bi is not None and halt_bi.lower == Knuth10(0)) or (
      span_w > IntervalWidth.NARROW and span_bi is not None and span_bi.lower == Knuth10(0)
    )
    return halt_w, span_w, zero_lo

  for run_idx, (run_name, _, run_map) in enumerate(all_runs):
    n_wide_tms = 0
    n_medium_tms = 0
    n_wide_halt = 0
    n_wide_span = 0
    n_zero_lower = 0
    fixed_wide: list[str] = []
    new_wide: list[str] = []
    fixed_medium: list[str] = []
    new_medium: list[str] = []

    for tm_str, r in run_map.items():
      c_halt_w, c_span_w, c_zero_lo = _width_info(r)
      c_w = max(c_halt_w, c_span_w)
      if c_w == IntervalWidth.WIDE:
        n_wide_tms += 1
      elif c_w == IntervalWidth.MEDIUM:
        n_medium_tms += 1
      if c_halt_w == IntervalWidth.WIDE:
        n_wide_halt += 1
      if c_span_w == IntervalWidth.WIDE:
        n_wide_span += 1
      if c_zero_lo:
        n_zero_lower += 1

      if run_idx == 0:
        continue
      br = base_by_tm.get(tm_str)
      if not br:
        continue
      b_halt_w, b_span_w, _ = _width_info(br)
      b_w = max(b_halt_w, b_span_w)
      if c_w == IntervalWidth.WIDE and b_w < IntervalWidth.WIDE:
        new_wide.append(r["name"])
        field = "halt_score" if c_halt_w == IntervalWidth.WIDE else "max_span"
        b_str = (br.get(field) or {}).get("str", "N/A")
        c_str = (r.get(field) or {}).get("str", "N/A")
        status_note = f", {br['status']}->{r['status']}" if br["status"] != r["status"] else ""
        new_wide_details.append(
          f"- **[{run_name}]** `{r['name']}` (`{tm_str}`, {field}, {b_w.name.lower()}->wide{status_note}): "
          f"`{b_str}` -> `{c_str}`"
        )
      elif b_w == IntervalWidth.WIDE and c_w < IntervalWidth.WIDE:
        fixed_wide.append(r["name"])
        field = (
          "halt_score"
          if (b_halt_w == IntervalWidth.WIDE and r["status"] == "halt")
          else ("max_span" if b_span_w == IntervalWidth.WIDE else "halt_score")
        )
        b_str = (br.get(field) or {}).get("str", "N/A")
        c_str = (r.get(field) or {}).get("str", "N/A")
        status_note = f", {br['status']}->{r['status']}" if br["status"] != r["status"] else ""
        fixed_wide_details.append(
          f"- **[{run_name}]** `{r['name']}` (`{tm_str}`, {field}, wide->{c_w.name.lower()}{status_note}): "
          f"`{b_str}` -> `{c_str}`"
        )
      elif c_w == IntervalWidth.MEDIUM and b_w == IntervalWidth.NARROW:
        new_medium.append(r["name"])
        field = "halt_score" if c_halt_w == IntervalWidth.MEDIUM else "max_span"
        b_str = (br.get(field) or {}).get("str", "N/A")
        c_str = (r.get(field) or {}).get("str", "N/A")
        status_note = f", {br['status']}->{r['status']}" if br["status"] != r["status"] else ""
        new_wide_details.append(
          f"- **[{run_name}]** `{r['name']}` (`{tm_str}`, {field}, narrow->medium{status_note}): `{b_str}` -> `{c_str}`"
        )
      elif b_w == IntervalWidth.MEDIUM and c_w == IntervalWidth.NARROW:
        fixed_medium.append(r["name"])
        field = (
          "halt_score"
          if (b_halt_w == IntervalWidth.MEDIUM and r["status"] == "halt")
          else ("max_span" if b_span_w == IntervalWidth.MEDIUM else "halt_score")
        )
        b_str = (br.get(field) or {}).get("str", "N/A")
        c_str = (r.get(field) or {}).get("str", "N/A")
        status_note = f", {br['status']}->{r['status']}" if br["status"] != r["status"] else ""
        fixed_wide_details.append(
          f"- **[{run_name}]** `{r['name']}` (`{tm_str}`, {field}, medium->narrow{status_note}): `{b_str}` -> `{c_str}`"
        )

    wide_summary[run_name] = {
      "wide_tms": n_wide_tms,
      "medium_tms": n_medium_tms,
      "wide_halt_score": n_wide_halt,
      "wide_max_span": n_wide_span,
      "zero_lower": n_zero_lower,
      "fixed_wide": fixed_wide,
      "new_wide": new_wide,
      "fixed_medium": fixed_medium,
      "new_medium": new_medium,
    }

    lines.append(
      f"| `{run_name}` | {n_wide_tms:_} | {n_medium_tms:_} | {n_wide_halt:_} | {n_wide_span:_} | "
      f"{n_zero_lower:_} | -{len(fixed_wide):_}/+{len(new_wide):_} | -{len(fixed_medium):_}/+{len(new_medium):_} |"
    )
  lines.append("")
  if fixed_wide_details:
    lines.append("### Fixed Wide Intervals (Improvements vs Baseline)\n")
    for detail in fixed_wide_details[:30]:
      lines.append(detail)
    if len(fixed_wide_details) > 30:
      lines.append(f"- ... and {len(fixed_wide_details) - 30} more fixed wide intervals.")
    lines.append("")
  if new_wide_details:
    lines.append("### Newly Wide Intervals (Regressions vs Baseline)\n")
    for detail in new_wide_details[:30]:
      lines.append(detail)
    if len(new_wide_details) > 30:
      lines.append(f"- ... and {len(new_wide_details) - 30} more newly wide intervals.")
    lines.append("")

  # =========================================================================
  # PILLAR 5: FAILED PROOFS
  # =========================================================================
  lines.append("## 5. Failed Proofs\n")
  lines.append(
    "| Configuration | Total Failed | Delta vs Base | TMs w/ Failures | "
    "Max Failed (1 TM) | Rules Proven | Fail Rate | TMs Improved / Regressed |"
  )
  lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: |")

  failed_proofs_summary: dict[str, Any] = {}
  fewer_failed_details: list[tuple[int, str]] = []
  more_failed_details: list[tuple[int, str]] = []

  base_total_failed = sum(int(r.get("num_failed_proofs", 0) or 0) for r in base_by_tm.values())

  for run_idx, (run_name, _, run_map) in enumerate(all_runs):
    total_failed = 0
    tms_with_failed = 0
    max_failed = 0
    total_proven = 0
    fewer_failed_tms: list[tuple[int, str]] = []
    more_failed_tms: list[tuple[int, str]] = []

    for tm_str, r in run_map.items():
      c_failed = int(r.get("num_failed_proofs", 0) or 0)
      c_proven = int(r.get("num_rules_proven", 0) or 0)
      total_failed += c_failed
      total_proven += c_proven
      if c_failed > 0:
        tms_with_failed += 1
      if c_failed > max_failed:
        max_failed = c_failed

      if run_idx == 0:
        continue
      br = base_by_tm.get(tm_str)
      if not br:
        continue
      b_failed = int(br.get("num_failed_proofs", 0) or 0)
      diff = c_failed - b_failed
      if diff < 0:
        fewer_failed_tms.append((-diff, r["name"]))
        status_note = f", {br['status']}->{r['status']}" if br["status"] != r["status"] else ""
        fewer_failed_details.append(
          (
            -diff,
            f"- **[{run_name}]** `{r['name']}` (`{tm_str}`{status_note}): "
            f"`{b_failed:_}` -> `{c_failed:_}` (`{diff:+_}`)",
          )
        )
      elif diff > 0:
        more_failed_tms.append((diff, r["name"]))
        status_note = f", {br['status']}->{r['status']}" if br["status"] != r["status"] else ""
        more_failed_details.append(
          (
            diff,
            f"- **[{run_name}]** `{r['name']}` (`{tm_str}`{status_note}): "
            f"`{b_failed:_}` -> `{c_failed:_}` (`{diff:+_}`)",
          )
        )

    fewer_failed_tms.sort(key=lambda x: (-x[0], x[1]))
    more_failed_tms.sort(key=lambda x: (-x[0], x[1]))

    delta_failed = 0 if run_idx == 0 else (total_failed - base_total_failed)
    total_attempts = total_failed + total_proven
    fail_rate_str = f"{100.0 * total_failed / total_attempts:.1f}%" if total_attempts > 0 else "N/A"

    failed_proofs_summary[run_name] = {
      "total_failed_proofs": total_failed,
      "delta_failed_proofs": delta_failed,
      "tms_with_failed_proofs": tms_with_failed,
      "max_failed_proofs": max_failed,
      "total_rules_proven": total_proven,
      "fewer_failed": [name for _, name in fewer_failed_tms],
      "more_failed": [name for _, name in more_failed_tms],
    }

    lines.append(
      f"| `{run_name}` | {total_failed:_} | {delta_failed:+_} | {tms_with_failed:_} | "
      f"{max_failed:_} | {total_proven:_} | {fail_rate_str} | "
      f"-{len(fewer_failed_tms):_} / +{len(more_failed_tms):_} |"
    )
  lines.append("")

  if fewer_failed_details:
    fewer_failed_details.sort(key=lambda x: -x[0])
    lines.append("### Largest Failed-Proof Reductions (Improvements vs Baseline)\n")
    for _, detail in fewer_failed_details[:30]:
      lines.append(detail)
    if len(fewer_failed_details) > 30:
      lines.append(f"- ... and {len(fewer_failed_details) - 30} more TMs with fewer failed proofs.")
    lines.append("")
  if more_failed_details:
    more_failed_details.sort(key=lambda x: -x[0])
    lines.append("### Largest Failed-Proof Increases (Regressions vs Baseline)\n")
    for _, detail in more_failed_details[:30]:
      lines.append(detail)
    if len(more_failed_details) > 30:
      lines.append(f"- ... and {len(more_failed_details) - 30} more TMs with more failed proofs.")
    lines.append("")

  # Build per-candidate comparison metrics and verdicts
  base_cov = coverage_summary[base_name]
  base_wide = wide_summary[base_name]
  base_fp = failed_proofs_summary[base_name]

  comparisons: dict[str, dict[str, Any]] = {}
  for run_name, _, _ in all_runs[1:]:
    cov = coverage_summary[run_name]
    rt = runtime_summary[run_name]
    unk = undecided_summary[run_name]
    wd = wide_summary[run_name]
    fp = failed_proofs_summary[run_name]
    metrics = {
      "candidate": run_name,
      "baseline": base_name,
      "correctness_errors": len(correctness_errors_by_run[run_name]),
      "exceptions": cov["exceptions"],
      "base_exceptions": base_cov["exceptions"],
      "decided": cov["decided"],
      "base_decided": base_cov["decided"],
      "newly_decided": len(cov["newly_decided"]),
      "lost_decisions": len(cov["lost_decisions"]),
      "common_decided": rt["common_decided"],
      "base_sim_us": rt["base_sim_us"],
      "cand_sim_us": rt["cand_sim_us"],
      "speedup": rt["speedup"],
      "base_loops": rt["base_loops"],
      "cand_loops": rt["cand_loops"],
      "undecided_count": unk["undecided_count"],
      "common_milestones": unk["common_milestones"],
      "base_ms_time_us": unk["base_ms_time_us"],
      "cand_ms_time_us": unk["cand_ms_time_us"],
      "base_ms_loops": unk["base_ms_loops"],
      "cand_ms_loops": unk["cand_ms_loops"],
      "span_gt": unk["span_gt"],
      "span_eq": unk["span_eq"],
      "span_lt": unk["span_lt"],
      "wide_tms": wd["wide_tms"],
      "base_wide_tms": base_wide["wide_tms"],
      "fixed_wide": len(wd["fixed_wide"]),
      "new_wide": len(wd["new_wide"]),
      "medium_tms": wd["medium_tms"],
      "base_medium_tms": base_wide["medium_tms"],
      "fixed_medium": len(wd["fixed_medium"]),
      "new_medium": len(wd["new_medium"]),
      "failed_proofs_tms": fp["tms_with_failed_proofs"],
      "base_failed_proofs_tms": base_fp["tms_with_failed_proofs"],
    }
    metrics["verdict_info"] = evaluate_verdict(metrics)
    comparisons[run_name] = metrics

  if comparisons:
    verdict_lines = ["## Summary & Verdict\n"]
    for run_name, m in comparisons.items():
      vi = m["verdict_info"]
      verdict_lines.append(f"- **`{run_name}` vs `{base_name}`**: **{vi['verdict']}** — {vi['reason']}")
    verdict_lines.append("")
    # Insert right after the report header metadata (first 3 lines)
    lines = lines[:3] + verdict_lines + lines[3:]

  report_md = "\n".join(lines)
  summary = {
    "baseline": base_name,
    "dataset": baseline_meta.get("dataset", "unknown"),
    "num_tms": len(baseline_results),
    "correctness_passed": len(correctness_errors) == 0,
    "correctness_errors": correctness_errors,
    "coverage": coverage_summary,
    "runtime": runtime_summary,
    "undecided": undecided_summary,
    "wide_intervals": wide_summary,
    "failed_proofs": failed_proofs_summary,
    "comparisons": comparisons,
  }
  return summary, report_md


def _pct_change(cand: float, base: float) -> float:
  if base <= 0:
    return 0.0
  return 100.0 * (cand - base) / base


def evaluate_verdict(
  metrics: dict[str, Any],
  noise_tol: float = NOISE_TOLERANCE,
) -> dict[str, Any]:
  """Evaluate a candidate vs baseline comparison into a 4-state verdict.

  States:
    - REGRESSION: Any hard gate failed (correctness errors, new exceptions, lost decisions,
      >5% runtime regression, >5% milestone loops/time regression, or net negative max-span).
    - MIXED: No hard failures, but at least one soft warning (more wide BigIntervals or
      more TMs with failed proofs).
    - IMPROVED: No hard failures, no soft warnings, and at least one improvement.
    - NEUTRAL: No hard failures, no soft warnings, and no significant improvement.
  """
  hard_failures: list[str] = []
  soft_warnings: list[str] = []
  improvements: list[str] = []

  if metrics["correctness_errors"] > 0:
    hard_failures.append(f"{metrics['correctness_errors']} correctness error(s)")

  exc_delta = metrics["exceptions"] - metrics["base_exceptions"]
  if exc_delta > 0:
    hard_failures.append(f"+{exc_delta} exception(s)")
  elif exc_delta < 0:
    improvements.append(f"exceptions {exc_delta:+d}")

  if metrics["lost_decisions"] > 0:
    hard_failures.append(f"-{metrics['lost_decisions']} lost decision(s)")
  if metrics["newly_decided"] > 0:
    improvements.append(f"decided +{metrics['newly_decided']}")

  if metrics["common_decided"] > 0 and metrics["base_sim_us"] > 0:
    ratio = metrics["cand_sim_us"] / metrics["base_sim_us"]
    if ratio > 1.0 + noise_tol:
      hard_failures.append(
        f"runtime {metrics['speedup']:.2f}x ({_pct_change(metrics['cand_sim_us'], metrics['base_sim_us']):+.1f}%)"
      )
    elif ratio < 1.0 - noise_tol:
      improvements.append(f"runtime {metrics['speedup']:.2f}x")

  if metrics["common_decided"] > 0 and metrics["base_loops"] > 0:
    loops_ratio = metrics["cand_loops"] / metrics["base_loops"]
    if loops_ratio < 1.0 - noise_tol:
      improvements.append(f"loops {_pct_change(metrics['cand_loops'], metrics['base_loops']):+.1f}%")

  if metrics["common_milestones"] > 0:
    ms_loops_improved = False
    if metrics["base_ms_loops"] > 0:
      ms_loops_ratio = metrics["cand_ms_loops"] / metrics["base_ms_loops"]
      if ms_loops_ratio > 1.0 + noise_tol:
        hard_failures.append(f"milestone loops {_pct_change(metrics['cand_ms_loops'], metrics['base_ms_loops']):+.1f}%")
      elif ms_loops_ratio < 1.0 - noise_tol:
        improvements.append(f"milestones {_pct_change(metrics['cand_ms_loops'], metrics['base_ms_loops']):+.1f}% loops")
        ms_loops_improved = True
    if metrics["base_ms_time_us"] > 0:
      ms_time_ratio = metrics["cand_ms_time_us"] / metrics["base_ms_time_us"]
      if ms_time_ratio > 1.0 + noise_tol:
        hard_failures.append(
          f"milestone time {_pct_change(metrics['cand_ms_time_us'], metrics['base_ms_time_us']):+.1f}%"
        )
      elif ms_time_ratio < 1.0 - noise_tol and not ms_loops_improved:
        improvements.append(
          f"milestones {_pct_change(metrics['cand_ms_time_us'], metrics['base_ms_time_us']):+.1f}% time"
        )

  if metrics["span_lt"] > metrics["span_gt"]:
    hard_failures.append(f"max-span +{metrics['span_gt']}/-{metrics['span_lt']}")
  elif metrics["span_gt"] > metrics["span_lt"]:
    improvements.append(f"max-span +{metrics['span_gt']}/-{metrics['span_lt']}")

  wide_delta = metrics["wide_tms"] - metrics["base_wide_tms"]
  if wide_delta > 0:
    soft_warnings.append(f"wide intervals +{wide_delta}")
  elif wide_delta < 0:
    improvements.append(f"wide intervals {wide_delta:+d}")

  medium_delta = metrics.get("medium_tms", 0) - metrics.get("base_medium_tms", 0)
  if medium_delta > 0:
    soft_warnings.append(f"medium intervals +{medium_delta}")
  elif medium_delta < 0:
    improvements.append(f"medium intervals {medium_delta:+d}")

  fp_delta = metrics["failed_proofs_tms"] - metrics["base_failed_proofs_tms"]
  if fp_delta > 0:
    soft_warnings.append(f"failed-proof TMs +{fp_delta}")
  elif fp_delta < 0:
    improvements.append(f"failed-proof TMs {fp_delta:+d}")

  if hard_failures:
    verdict = "REGRESSION"
    reason = "; ".join(hard_failures)
  elif soft_warnings:
    verdict = "MIXED"
    parts = [f"warnings: {', '.join(soft_warnings)}"]
    if improvements:
      parts.append(f"improvements: {', '.join(improvements)}")
    reason = "; ".join(parts)
  elif improvements:
    verdict = "IMPROVED"
    reason = ", ".join(improvements)
  else:
    verdict = "NEUTRAL"
    reason = "no significant change"

  return {
    "verdict": verdict,
    "reason": reason,
    "hard_failures": hard_failures,
    "soft_warnings": soft_warnings,
    "improvements": improvements,
  }


def _should_use_color(color_mode: str = "auto") -> bool:
  if color_mode == "always":
    return True
  if color_mode == "never" or os.environ.get("NO_COLOR") is not None:
    return False
  return sys.stdout.isatty()


def _colorize(text: str, status: str, use_color: bool) -> str:
  if not use_color:
    return text
  codes = {
    "green": "\033[32m",
    "yellow": "\033[33m",
    "red": "\033[31m",
    "bold_green": "\033[1;32m",
    "bold_yellow": "\033[1;33m",
    "bold_red": "\033[1;31m",
  }
  code = codes.get(status, "")
  return f"{code}{text}\033[0m" if code else text


def format_cli_summary(
  summary: dict[str, Any],
  report_path: Path | None = None,
  use_color: bool = False,
  noise_tol: float = NOISE_TOLERANCE,
) -> str:
  """Render a concise, colored command-line summary of key metrics and verdict."""
  base_name = summary.get("baseline", "baseline")
  dataset = summary.get("dataset", "unknown")
  num_tms = summary.get("num_tms", 0)
  comparisons = summary.get("comparisons", {})

  out: list[str] = []

  def _fmt_line(status: str, label: str, value: str) -> str:
    tag = {"green": "[+]", "yellow": "[=]", "red": "[-]", "": "   "}[status]
    line = f"  {tag} {label:<22} {value}"
    return _colorize(line, status, use_color)

  if not comparisons:
    cov = summary.get("coverage", {}).get(base_name, {})
    rt = summary.get("runtime", {}).get(base_name, {})
    unk = summary.get("undecided", {}).get(base_name, {})
    wd = summary.get("wide_intervals", {}).get(base_name, {})
    fp = summary.get("failed_proofs", {}).get(base_name, {})
    c_err = len(summary.get("correctness_errors", []))

    out.append(f"=== Benchmark Status: {base_name} ({dataset}, {num_tms:_} TMs) ===")
    out.append(_fmt_line("green" if c_err == 0 else "red", "Correctness:", f"{c_err} errors"))

    n_exc = cov.get("exceptions", 0)
    out.append(_fmt_line("green" if n_exc == 0 else "red", "Exceptions:", f"{n_exc:_}"))

    decided = cov.get("decided", 0)
    out.append(
      _fmt_line(
        "",
        "Decided TMs:",
        f"{decided:_} / {num_tms:_} ({cov.get('halt', 0):_} halt, {cov.get('inf', 0):_} inf, "
        f"{cov.get('unknown', 0):_} unknown)",
      )
    )

    if rt.get("common_decided", 0) > 0:
      rt_val = f"{rt['cand_sim_us'] / 1e6:.2f}s sim ({rt['cand_eval_us'] / 1e6:.2f}s eval, {rt['cand_loops']:_} loops)"
    else:
      rt_val = "N/A"
    out.append(_fmt_line("", "Decided Runtime:", rt_val))

    if unk.get("undecided_count", 0) > 0:
      ms_val = (
        f"{unk.get('reached_count', 0):_} / {unk['undecided_count']:_} "
        f"({unk.get('cand_ms_time_us', 0) / 1e6:.2f}s, {unk.get('cand_ms_loops', 0):_} loops)"
      )
    else:
      ms_val = "N/A"
    out.append(_fmt_line("", "Milestones Reached:", ms_val))

    n_wide = wd.get("wide_tms", 0)
    n_med = wd.get("medium_tms", 0)
    n_zero = wd.get("zero_lower", 0)
    out.append(
      _fmt_line(
        "",
        "BigInterval Width:",
        f"wide {n_wide:_}, medium {n_med:_} (zero-lower: {n_zero:_})",
      )
    )

    fp_tms = fp.get("tms_with_failed_proofs", 0)
    fp_total = fp.get("total_failed_proofs", 0)
    fp_proven = fp.get("total_rules_proven", 0)
    out.append(
      _fmt_line(
        "",
        "Failed Proofs:",
        f"{fp_tms:_} TMs ({fp_total:_} failed, {fp_proven:_} proven)",
      )
    )

    if report_path is not None:
      out.append(f"  Full report: {report_path}")
    return "\n".join(out)

  for cand_name, m in comparisons.items():
    out.append(f"=== Benchmark Summary: {base_name} vs {cand_name} ({dataset}, {num_tms:_} TMs) ===")

    # 1. Correctness
    c_err = m["correctness_errors"]
    c_status = "green" if c_err == 0 else "red"
    out.append(_fmt_line(c_status, "Correctness:", f"{c_err} errors"))

    # 2. Exceptions
    exc_delta = m["exceptions"] - m["base_exceptions"]
    exc_status = "green" if exc_delta < 0 else ("red" if exc_delta > 0 else "yellow")
    out.append(_fmt_line(exc_status, "Exceptions:", f"{m['exceptions']} (base: {m['base_exceptions']})"))

    # 3. Decided TMs
    if m["lost_decisions"] > 0:
      dec_status = "red"
    elif m["newly_decided"] > 0:
      dec_status = "green"
    else:
      dec_status = "yellow"
    out.append(
      _fmt_line(
        dec_status,
        "Decided TMs:",
        f"{m['decided']:_} (+{m['newly_decided']:_} / -{m['lost_decisions']:_})",
      )
    )

    # 4. Decided Runtime
    if m["common_decided"] > 0 and m["base_sim_us"] > 0:
      rt_ratio = m["cand_sim_us"] / m["base_sim_us"]
      rt_status = "green" if rt_ratio < 1.0 - noise_tol else ("red" if rt_ratio > 1.0 + noise_tol else "yellow")
      rt_val = f"{m['cand_sim_us'] / 1e6:.2f}s vs {m['base_sim_us'] / 1e6:.2f}s ({m['speedup']:.2f}x)"
    else:
      rt_status = "yellow"
      rt_val = "N/A"
    out.append(_fmt_line(rt_status, "Decided Runtime:", rt_val))

    # 5. Decided Loops
    if m["common_decided"] > 0 and m["base_loops"] > 0:
      lp_ratio = m["cand_loops"] / m["base_loops"]
      lp_pct = _pct_change(m["cand_loops"], m["base_loops"])
      lp_status = "green" if lp_ratio < 1.0 - noise_tol else ("red" if lp_ratio > 1.0 + noise_tol else "yellow")
      lp_val = f"{m['cand_loops']:_} vs {m['base_loops']:_} ({lp_pct:+.1f}%)"
    else:
      lp_status = "yellow"
      lp_val = "N/A"
    out.append(_fmt_line(lp_status, "Decided Loops:", lp_val))

    # 6. Undecided Milestones
    if m["common_milestones"] > 0:
      ms_l_ratio = (m["cand_ms_loops"] / m["base_ms_loops"]) if m["base_ms_loops"] > 0 else 1.0
      ms_t_ratio = (m["cand_ms_time_us"] / m["base_ms_time_us"]) if m["base_ms_time_us"] > 0 else 1.0
      ms_l_pct = _pct_change(m["cand_ms_loops"], m["base_ms_loops"])
      if ms_l_ratio > 1.0 + noise_tol or ms_t_ratio > 1.0 + noise_tol:
        ms_status = "red"
      elif ms_l_ratio < 1.0 - noise_tol or ms_t_ratio < 1.0 - noise_tol:
        ms_status = "green"
      else:
        ms_status = "yellow"
      ms_val = (
        f"{m['cand_ms_loops']:_} vs {m['base_ms_loops']:_} loops ({ms_l_pct:+.1f}%), "
        f"{m['cand_ms_time_us'] / 1e6:.2f}s vs {m['base_ms_time_us'] / 1e6:.2f}s (n={m['common_milestones']})"
      )
    else:
      ms_status = "yellow"
      ms_val = "N/A"
    out.append(_fmt_line(ms_status, "Undecided Milestones:", ms_val))

    # 7. Undecided Max-Span
    if m["undecided_count"] > 0:
      sp_status = "green" if m["span_gt"] > m["span_lt"] else ("red" if m["span_lt"] > m["span_gt"] else "yellow")
      sp_val = f"+{m['span_gt']} / ={m['span_eq']} / -{m['span_lt']}"
    else:
      sp_status = "yellow"
      sp_val = "N/A"
    out.append(_fmt_line(sp_status, "Undecided Max-Span:", sp_val))

    # 8. BigInterval Width (wide & medium; warning if worse)
    wd_delta = m["wide_tms"] - m["base_wide_tms"]
    md_delta = m.get("medium_tms", 0) - m.get("base_medium_tms", 0)
    if wd_delta > 0 or md_delta > 0:
      wd_status = "red"
    elif wd_delta < 0 or md_delta < 0:
      wd_status = "green"
    else:
      wd_status = "yellow"
    wd_val = (
      f"wide {m['wide_tms']} vs {m['base_wide_tms']} (-{m['fixed_wide']}/+{m['new_wide']}), "
      f"medium {m.get('medium_tms', 0)} vs {m.get('base_medium_tms', 0)} "
      f"(-{m.get('fixed_medium', 0)}/+{m.get('new_medium', 0)})"
    )
    if wd_delta > 0 or md_delta > 0:
      wd_val += " [warning]"
    out.append(_fmt_line(wd_status, "BigInterval Width:", wd_val))

    # 9. Failed Proofs (TMs only)
    fp_delta = m["failed_proofs_tms"] - m["base_failed_proofs_tms"]
    fp_status = "green" if fp_delta < 0 else ("red" if fp_delta > 0 else "yellow")
    fp_val = f"{m['failed_proofs_tms']} vs {m['base_failed_proofs_tms']} TMs ({fp_delta:+d})"
    if fp_delta > 0:
      fp_val += " [warning]"
    out.append(_fmt_line(fp_status, "Failed Proofs (TMs):", fp_val))

    # Verdict
    vi = m["verdict_info"]
    v_color = {
      "IMPROVED": "bold_green",
      "NEUTRAL": "bold_yellow",
      "MIXED": "bold_yellow",
      "REGRESSION": "bold_red",
    }[vi["verdict"]]
    out.append("")
    out.append(_colorize(f"Verdict: {vi['verdict']}", v_color, use_color) + f" ({vi['reason']})")
    out.append("")

  if report_path is not None:
    out.append(f"Full report: {report_path}")

  return "\n".join(out)


def _default_report_path(prefix: str, label: str) -> Path:
  timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
  return RESULTS_DIR / f"{timestamp}_{prefix}_{_safe_slug(label)}.md"


def _save_and_print_report(
  summary: dict[str, Any],
  report_md: str,
  report_path: Path,
  color_mode: str = "auto",
) -> None:
  report_path.parent.mkdir(parents=True, exist_ok=True)
  report_path.write_text(report_md, encoding="utf-8")
  use_color = _should_use_color(color_mode)
  print("\n" + format_cli_summary(summary, report_path=report_path, use_color=use_color))


def _resolve_config_names(configs_arg: str | None, group_arg: str | None) -> list[BenchConfig]:
  names: list[str] = []
  if group_arg:
    for g in group_arg.split(","):
      g = g.strip()
      if g not in PRESET_GROUPS:
        raise ValueError(f"Unknown preset group '{g}'. Choices: {list(PRESET_GROUPS.keys())}")
      for n in PRESET_GROUPS[g]:
        if n not in names:
          names.append(n)
  if configs_arg:
    for n in configs_arg.split(","):
      n = n.strip()
      if n not in CONFIG_PRESETS:
        raise ValueError(f"Unknown config preset '{n}'. Choices: {list(CONFIG_PRESETS.keys())}")
      if n not in names:
        names.append(n)
  if not names:
    names = ["default", "all_on"]
  return [CONFIG_PRESETS[n] for n in names]


def _add_common_run_args(p: argparse.ArgumentParser, default_jobs: int) -> None:
  p.add_argument("--dataset", default="fast", help="Dataset name ('fast', 'full') or path to .jsonl [default: fast]")
  p.add_argument("--full", action="store_true", help="Shorthand for --dataset full")
  p.add_argument("--undecided-mode", choices=["both", "milestone", "full"], default="both")
  p.add_argument("--max-loops", type=int, default=None, help="Override per-TM max_loops")
  p.add_argument(
    "--loop-multiplier",
    type=float,
    default=1.0,
    help="Multiply per-TM max_loops budget by this factor [default: 1.0]",
  )
  p.add_argument("--time-limit", type=float, default=15.0, help="Per-TM timeout in seconds [default: 15.0]")
  p.add_argument("-j", "--jobs", type=int, default=default_jobs, help="Parallel worker processes")


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description="Macro Simulator Regression & Benchmark System")
  subparsers = parser.add_subparsers(dest="subcommand", required=True)

  default_jobs = max(1, (os.cpu_count() or 2) - 1)

  # Subcommand: status (run working tree and print summary + report)
  p_status = subparsers.add_parser(
    "status",
    help="Run benchmark on working tree and print status summary (optional feature names / simulator flags)",
    description=(
      "Run benchmark on the current working tree and print a concise status summary + full Markdown report.\n"
      "Examples:\n"
      "  Benchmark.py status\n"
      "  Benchmark.py status --full\n"
      "  Benchmark.py status mod-iterated\n"
      "  Benchmark.py status -b\n"
    ),
    formatter_class=argparse.RawDescriptionHelpFormatter,
  )
  _add_common_run_args(p_status, default_jobs)
  p_status.add_argument("--debug-reprove", action="store_true", default=False, help="Enable --debug-reprove in prover")
  p_status.add_argument("--markdown", type=Path, help="Optional path to save full Markdown report")
  p_status.add_argument("--color", choices=["auto", "always", "never"], default="auto")

  # Subcommand: feature (default vs default + toggled feature(s) / simulator flags)
  feat_names = ", ".join(f.cli_name for f in Features.FEATURES)
  p_feat = subparsers.add_parser(
    "feature",
    help="Compare default vs toggling feature(s) or simulator flags (e.g. feature mod-iterated, feature -b)",
    description=(
      "Compare default config vs enabling/disabling feature(s) or simulator flags.\n"
      "Examples:\n"
      "  Benchmark.py feature mod-iterated\n"
      "  Benchmark.py feature no-expint-add\n"
      "  Benchmark.py feature -b\n"
      "  Benchmark.py feature -l 2 mod-iterated\n\n"
      f"Available features: {feat_names} (or all, none)."
    ),
    formatter_class=argparse.RawDescriptionHelpFormatter,
  )
  _add_common_run_args(p_feat, default_jobs)
  p_feat.add_argument("--markdown", type=Path, help="Optional path to save full Markdown report")
  p_feat.add_argument("--color", choices=["auto", "always", "never"], default="auto")

  # Subcommand: diff (compare two code revisions, default: HEAD vs working tree)
  p_diff = subparsers.add_parser(
    "diff",
    help="Compare two code revisions using default config (default: HEAD vs unsubmitted working tree)",
  )
  p_diff.add_argument(
    "refs",
    nargs="*",
    help="0 refs: HEAD vs working tree; 1 ref: <base> vs working tree; 2 refs: <base> vs <cand>",
  )
  _add_common_run_args(p_diff, default_jobs)
  p_diff.add_argument("--markdown", type=Path, help="Optional path to save full Markdown report")
  p_diff.add_argument("--color", choices=["auto", "always", "never"], default="auto")

  # Subcommand: run
  p_run = subparsers.add_parser("run", help="Run benchmark configurations or git snapshots on a dataset")
  _add_common_run_args(p_run, default_jobs)
  p_run.add_argument("--config", help=f"Comma-separated config names: {list(CONFIG_PRESETS.keys())}")
  p_run.add_argument("--preset-group", help=f"Preset group: {list(PRESET_GROUPS.keys())}")
  p_run.add_argument("--git-ref", help="Optional git commit/tag/branch to benchmark via git worktree")
  p_run.add_argument("--debug-reprove", action="store_true", default=False, help="Enable --debug-reprove in prover")
  p_run.add_argument("--out", type=Path, help="Explicit output .jsonl.gz path (when running a single config)")

  # Subcommand: compare
  p_cmp = subparsers.add_parser("compare", help="Compare saved benchmark result files")
  p_cmp.add_argument("baseline", type=Path, help="Baseline result .jsonl[.gz] file")
  p_cmp.add_argument("candidates", nargs="+", type=Path, help="Candidate result .jsonl[.gz] file(s)")
  p_cmp.add_argument("--markdown", type=Path, help="Optional path to save full Markdown report")
  p_cmp.add_argument("--color", choices=["auto", "always", "never"], default="auto")

  # Subcommand: matrix
  p_mat = subparsers.add_parser("matrix", help="Run multiple configs/snapshots and compare side-by-side")
  _add_common_run_args(p_mat, default_jobs)
  p_mat.add_argument("--config", help="Comma-separated config names")
  p_mat.add_argument(
    "--preset-group",
    default=None,
    help=f"Preset group [default: core if --config omitted]: {list(PRESET_GROUPS.keys())}",
  )
  p_mat.add_argument("--git-refs", help="Optional comma-separated git refs to include in comparison")
  p_mat.add_argument("--baseline-config", default=None, help="Which config to use as baseline (defaults to first)")
  p_mat.add_argument("--debug-reprove", action="store_true", default=False, help="Enable --debug-reprove in prover")
  p_mat.add_argument("--markdown", type=Path, help="Optional path to save full Markdown report")
  p_mat.add_argument("--color", choices=["auto", "always", "never"], default="auto")

  args, unknown_args = parser.parse_known_args(argv)
  if args.subcommand not in ("status", "feature", "diff") and unknown_args:
    parser.error(f"unrecognized arguments: {' '.join(unknown_args)}")

  if args.subcommand == "status":
    sim_flags = list(unknown_args)
    if sim_flags and sim_flags[0] == "--":
      sim_flags = sim_flags[1:]
    try:
      cfg = BenchConfig.from_flags(sim_flags) if sim_flags else CONFIG_PRESETS["default"]
    except ValueError as e:
      parser.error(str(e))
    if args.debug_reprove:
      cfg = dataclasses.replace(cfg, debug_reprove=True)
    dataset_arg = "full" if args.full else args.dataset
    dataset_path, entries = load_dataset(dataset_arg)
    dataset_name = dataset_path.stem.removesuffix(".jsonl")

    print(f"Running '{cfg.name}' on {len(entries)} TMs ({dataset_name}, jobs={args.jobs})...")
    _, meta, res = run_benchmark_config(
      entries=entries,
      config=cfg,
      dataset_name=dataset_name,
      undecided_mode=args.undecided_mode,
      max_loops_override=args.max_loops,
      time_limit_sec=args.time_limit,
      jobs=args.jobs,
      loop_multiplier=args.loop_multiplier,
    )
    summary, report_md = compare_runs(meta, res, [])
    report_path = args.markdown or _default_report_path("status", f"{dataset_name}_{cfg.name}")
    _save_and_print_report(summary, report_md, report_path, color_mode=args.color)
    return 0 if summary["correctness_passed"] else 1

  elif args.subcommand == "feature":
    sim_flags = list(unknown_args)
    if sim_flags and sim_flags[0] == "--":
      sim_flags = sim_flags[1:]
    if not sim_flags:
      parser.error("feature requires at least one feature name or simulator flag (e.g. mod-iterated, -b)")
    try:
      cand_cfg = BenchConfig.from_flags(sim_flags)
    except ValueError as e:
      parser.error(str(e))
    base_cfg = CONFIG_PRESETS["default"]
    dataset_arg = "full" if args.full else args.dataset
    dataset_path, entries = load_dataset(dataset_arg)
    dataset_name = dataset_path.stem.removesuffix(".jsonl")

    print(f"Running baseline '{base_cfg.name}' on {len(entries)} TMs ({dataset_name}, jobs={args.jobs})...")
    _, base_meta, base_res = run_benchmark_config(
      entries=entries,
      config=base_cfg,
      dataset_name=dataset_name,
      undecided_mode=args.undecided_mode,
      max_loops_override=args.max_loops,
      time_limit_sec=args.time_limit,
      jobs=args.jobs,
      loop_multiplier=args.loop_multiplier,
    )
    print(f"Running candidate '{cand_cfg.name}' on {len(entries)} TMs ({dataset_name}, jobs={args.jobs})...")
    _, cand_meta, cand_res = run_benchmark_config(
      entries=entries,
      config=cand_cfg,
      dataset_name=dataset_name,
      undecided_mode=args.undecided_mode,
      max_loops_override=args.max_loops,
      time_limit_sec=args.time_limit,
      jobs=args.jobs,
      loop_multiplier=args.loop_multiplier,
    )
    summary, report_md = compare_runs(base_meta, base_res, [(cand_meta, cand_res)])
    report_path = args.markdown or _default_report_path("feature", f"{dataset_name}_{cand_cfg.name}")
    _save_and_print_report(summary, report_md, report_path, color_mode=args.color)
    return 0 if summary["correctness_passed"] else 1

  elif args.subcommand == "diff":
    if len(args.refs) > 2:
      parser.error("diff accepts at most 2 git refs: [base_ref] [cand_ref]")
    sim_flags = list(unknown_args)
    if sim_flags and sim_flags[0] == "--":
      sim_flags = sim_flags[1:]
    cfg = BenchConfig.from_flags(sim_flags) if sim_flags else CONFIG_PRESETS["default"]
    dataset_arg = "full" if args.full else args.dataset
    dataset_path, entries = load_dataset(dataset_arg)
    dataset_name = dataset_path.stem.removesuffix(".jsonl")

    base_ref = args.refs[0] if len(args.refs) >= 1 else "HEAD"
    cand_ref = args.refs[1] if len(args.refs) == 2 else None

    base_label = f"{cfg.name}@{base_ref}"
    print(f"Running baseline '{base_label}' on {len(entries)} TMs ({dataset_name}, jobs={args.jobs})...")
    _, base_meta, base_res = run_git_snapshot(
      git_ref=base_ref,
      dataset_path=dataset_path,
      config=cfg,
      undecided_mode=args.undecided_mode,
      max_loops_override=args.max_loops,
      time_limit_sec=args.time_limit,
      jobs=args.jobs,
      loop_multiplier=args.loop_multiplier,
      config_label=base_label,
    )

    if cand_ref is None:
      cand_label = f"{cfg.name}@working"
      print(f"Running candidate '{cand_label}' on {len(entries)} TMs ({dataset_name}, jobs={args.jobs})...")
      _, cand_meta, cand_res = run_benchmark_config(
        entries=entries,
        config=cfg,
        dataset_name=dataset_name,
        undecided_mode=args.undecided_mode,
        max_loops_override=args.max_loops,
        time_limit_sec=args.time_limit,
        jobs=args.jobs,
        loop_multiplier=args.loop_multiplier,
        config_label=cand_label,
      )
    else:
      cand_label = f"{cfg.name}@{cand_ref}"
      print(f"Running candidate '{cand_label}' on {len(entries)} TMs ({dataset_name}, jobs={args.jobs})...")
      _, cand_meta, cand_res = run_git_snapshot(
        git_ref=cand_ref,
        dataset_path=dataset_path,
        config=cfg,
        undecided_mode=args.undecided_mode,
        max_loops_override=args.max_loops,
        time_limit_sec=args.time_limit,
        jobs=args.jobs,
        loop_multiplier=args.loop_multiplier,
        config_label=cand_label,
      )

    summary, report_md = compare_runs(base_meta, base_res, [(cand_meta, cand_res)])
    cand_tag = cand_ref or "working"
    report_path = args.markdown or _default_report_path("diff", f"{dataset_name}_{base_ref}_vs_{cand_tag}")
    _save_and_print_report(summary, report_md, report_path, color_mode=args.color)
    return 0 if summary["correctness_passed"] else 1

  elif args.subcommand == "run":
    dataset_arg = "full" if args.full else args.dataset
    dataset_path, entries = load_dataset(dataset_arg)
    dataset_name = dataset_path.stem.removesuffix(".jsonl")
    configs = _resolve_config_names(args.config, args.preset_group)
    if args.debug_reprove:
      configs = [dataclasses.replace(cfg, debug_reprove=True) for cfg in configs]
    for cfg in configs:
      if args.git_ref:
        run_git_snapshot(
          git_ref=args.git_ref,
          dataset_path=dataset_path,
          config=cfg,
          undecided_mode=args.undecided_mode,
          max_loops_override=args.max_loops,
          time_limit_sec=args.time_limit,
          jobs=args.jobs,
          out_path=args.out if len(configs) == 1 else None,
          loop_multiplier=args.loop_multiplier,
        )
      else:
        run_benchmark_config(
          entries=entries,
          config=cfg,
          dataset_name=dataset_name,
          undecided_mode=args.undecided_mode,
          max_loops_override=args.max_loops,
          time_limit_sec=args.time_limit,
          jobs=args.jobs,
          out_path=args.out if len(configs) == 1 else None,
          loop_multiplier=args.loop_multiplier,
        )
    return 0

  elif args.subcommand == "compare":
    base_meta, base_res = load_run_results(args.baseline)
    cands = [load_run_results(p) for p in args.candidates]
    summary, report_md = compare_runs(base_meta, base_res, cands)
    report_path = args.markdown or _default_report_path("compare", base_meta.get("config_name", "baseline"))
    _save_and_print_report(summary, report_md, report_path, color_mode=args.color)
    return 0 if summary["correctness_passed"] else 1

  elif args.subcommand == "matrix":
    dataset_arg = "full" if args.full else args.dataset
    dataset_path, entries = load_dataset(dataset_arg)
    dataset_name = dataset_path.stem.removesuffix(".jsonl")
    preset_group = args.preset_group if (args.preset_group is not None or args.config is not None) else "core"
    configs = _resolve_config_names(args.config, preset_group)
    if args.debug_reprove:
      configs = [dataclasses.replace(cfg, debug_reprove=True) for cfg in configs]

    if args.baseline_config:
      valid_baselines = [cfg.name for cfg in configs]
      if args.git_refs:
        snap_cfg = configs[-1]
        for ref in args.git_refs.split(","):
          ref = ref.strip()
          if ref:
            valid_baselines.extend([ref, f"{snap_cfg.name}@{ref}"])
      if args.baseline_config not in valid_baselines:
        raise ValueError(f"Invalid --baseline-config '{args.baseline_config}'. Choices: {valid_baselines}")

    runs: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    for cfg in configs:
      print(f"Running config '{cfg.name}' on {len(entries)} TMs (jobs={args.jobs})...")
      _, meta, res = run_benchmark_config(
        entries=entries,
        config=cfg,
        dataset_name=dataset_name,
        undecided_mode=args.undecided_mode,
        max_loops_override=args.max_loops,
        time_limit_sec=args.time_limit,
        jobs=args.jobs,
        loop_multiplier=args.loop_multiplier,
      )
      runs.append((meta, res))

    if args.git_refs:
      snap_cfg = configs[-1]
      for ref in args.git_refs.split(","):
        ref = ref.strip()
        if ref:
          print(f"Running git snapshot '{ref}' with config '{snap_cfg.name}'...")
          _, meta, res = run_git_snapshot(
            git_ref=ref,
            dataset_path=dataset_path,
            config=snap_cfg,
            undecided_mode=args.undecided_mode,
            max_loops_override=args.max_loops,
            time_limit_sec=args.time_limit,
            jobs=args.jobs,
            loop_multiplier=args.loop_multiplier,
          )
          meta["git_ref"] = ref
          runs.append((meta, res))

    base_idx = 0
    if args.baseline_config:
      for i, (m, _) in enumerate(runs):
        cfg_name = m.get("config_name", "")
        base_cfg = m.get("config", {}).get("name", "")
        git_ref = m.get("git_ref", "")
        if args.baseline_config in (cfg_name, f"{base_cfg}@{git_ref}", git_ref):
          base_idx = i
          break
      else:
        raise ValueError(f"Invalid --baseline-config '{args.baseline_config}': no matching run")

    base_meta, base_res = runs[base_idx]
    cand_runs = [r for i, r in enumerate(runs) if i != base_idx]
    summary, report_md = compare_runs(base_meta, base_res, cand_runs)
    report_path = args.markdown or _default_report_path("matrix", dataset_name)
    _save_and_print_report(summary, report_md, report_path, color_mode=args.color)
    return 0 if summary["correctness_passed"] else 1

  return 0


if __name__ == "__main__":
  sys.exit(main())
