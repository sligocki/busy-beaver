#!/usr/bin/env python3
"""Shared single-TM simulation worker for Benchmark.py (both working-tree and git-snapshot runs).

Keeping the simulation loop in one place ensures `Benchmark.py diff` runs the exact
same benchmark harness on both the baseline git snapshot and the working tree.
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
import gzip
import json
import optparse
from pathlib import Path
import sys
import time
from typing import Any

# Lazily populated simulator modules so snapshot workers can configure sys.path
# before importing IO / Macro / Exp_Int / Big_Interval.
_SIM_LOADED = False
IO: Any = None
io_pb2: Any = None
Exp_Int: Any = None
Proof_System: Any = None
Simulator: Any = None
Turing_Machine: Any = None
TimeLimit: Any = None
HAS_BIG_INTERVAL = False
BigInterval: Any = None
Knuth10: Any = None
approx_str: Any = None
big_interval_str: Any = None
to_BigInterval: Any = None


def _ensure_sim_imports() -> None:
  global _SIM_LOADED, IO, io_pb2, Exp_Int, Proof_System, Simulator, Turing_Machine, TimeLimit
  global HAS_BIG_INTERVAL, BigInterval, Knuth10, approx_str, big_interval_str, to_BigInterval
  if _SIM_LOADED:
    return
  import Exp_Int as _Exp_Int
  import IO as _IO
  import io_pb2 as _io_pb2
  from Macro import Proof_System as _Proof_System
  from Macro import Simulator as _Simulator
  from Macro import Turing_Machine as _Turing_Machine
  from Time_Limit import TimeLimit as _TimeLimit

  IO = _IO
  io_pb2 = _io_pb2
  Exp_Int = _Exp_Int
  Proof_System = _Proof_System
  Simulator = _Simulator
  Turing_Machine = _Turing_Machine
  TimeLimit = _TimeLimit

  try:
    from Big_Interval import BigInterval as _BigInterval
    from Big_Interval import Knuth10 as _Knuth10
    from NatExpr import approx_str as _approx_str
    from NatExpr import big_interval_str as _big_interval_str
    from NatExpr import to_BigInterval as _to_BigInterval

    BigInterval = _BigInterval
    Knuth10 = _Knuth10
    approx_str = _approx_str
    big_interval_str = _big_interval_str
    to_BigInterval = _to_BigInterval
    HAS_BIG_INTERVAL = True
  except ImportError:
    HAS_BIG_INTERVAL = False

  _SIM_LOADED = True


def _init_snapshot_worker(code_dir: str) -> None:
  """Point sys.path at `code_dir` (and remove this script's own directory) before importing sim modules."""
  this_dir = str(Path(__file__).resolve().parent)
  resolved = str(Path(code_dir).resolve())
  sys.path[:] = [p for p in sys.path if str(Path(p).resolve()) != this_dir]
  if resolved not in sys.path:
    sys.path.insert(0, resolved)
  _ensure_sim_imports()


def encode_knuth10_interval(val, use_big_interval: bool = True) -> dict[str, Any]:
  """Serialize a numeric/NatExpr value into exact int (if small), Knuth10 bounds, and display string."""
  _ensure_sim_imports()
  if val is None:
    return {"exact": None, "bi": None, "str": "N/A"}

  exact_int = Exp_Int.try_eval(val) if hasattr(Exp_Int, "try_eval") else (val if isinstance(val, int) else None)
  if exact_int is not None and abs(int(exact_int)) < 10**300:
    exact_int = int(exact_int)
    if HAS_BIG_INTERVAL and use_big_interval:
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

  if HAS_BIG_INTERVAL and use_big_interval:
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
  if exact_int is not None and HAS_BIG_INTERVAL:
    k_low = Knuth10.lower_bound_from_int(int(exact_int))
    k_high = Knuth10.upper_bound_from_int(int(exact_int))
    return {
      "exact": None,
      "bi": [list(k_low.args), list(k_high.args)],
      "str": approx_str(val),
    }
  s = approx_str(val) if approx_str is not None else (val.approx_str() if hasattr(val, "approx_str") else str(val))
  return {
    "exact": None,
    "bi": None,
    "str": s,
  }


def knuth10_ge(val_expr, target_args: list[int]) -> bool:
  """Check if val_expr >= Knuth10(*target_args) quickly."""
  _ensure_sim_imports()
  if not target_args:
    return False
  if len(target_args) == 1:
    target_int = target_args[0]
    if hasattr(Exp_Int, "try_eval"):
      exact = Exp_Int.try_eval(val_expr)
    elif isinstance(val_expr, int):
      exact = val_expr
    else:
      exact = None
    if exact is not None:
      return int(exact) >= target_int
    # If try_eval is None, val_expr is >= 10^1000, while len(target_args) == 1 means < 10^1000.
    return True
  if not HAS_BIG_INTERVAL:
    return False
  # Fast-path O(1) pre-filter for large targets (len(target_args) >= 2 means >= 10^1000).
  exact = (
    Exp_Int.try_eval(val_expr) if hasattr(Exp_Int, "try_eval") else (val_expr if isinstance(val_expr, int) else None)
  )
  if exact is not None:
    if int(exact).bit_length() < 3322:  # < 10^1000
      return False
    return Knuth10.lower_bound_from_int(int(exact)) >= Knuth10(*target_args)
  if hasattr(Exp_Int, "uparrow_size_approx"):
    u = Exp_Int.uparrow_size_approx(val_expr)
    if u[0] == 2 and type(u[1]) is int:
      if len(target_args) >= 3 and u[1] < 1000:
        return False
      if len(target_args) == 2 and isinstance(u[2], (int, float)):
        t_a0, t_a1 = target_args[0], target_args[1]
        if u[1] < t_a1 and u[2] < 1e100 and t_a0 >= 1000:
          return False
        if u[1] == t_a1:
          if t_a1 == 1 and u[2] + 10 < t_a0:
            return False
          if t_a1 >= 2 and u[2] * 2 + 100 < t_a0:
            return False
  try:
    bi = to_BigInterval(val_expr)
    return bi.lower >= Knuth10(*target_args)
  except Exception:
    return False


def _build_options(config_dict: dict[str, Any]) -> tuple[optparse.Values, bool]:
  """Build Simulator options from a serialized BenchConfig dict (compatible with older git snapshots)."""
  prover_level = Proof_System.ProverLevel(config_dict.get("prover_level", Proof_System.ProverLevel.ITERATED))
  flag_args = list(config_dict.get("flag_args") or [])
  if flag_args:
    parser = optparse.OptionParser(add_help_option=False)
    try:
      Simulator.add_option_group(parser, default_prover_level=prover_level)
    except TypeError:
      Simulator.add_option_group(parser)
    options, _ = parser.parse_args(flag_args)
  else:
    options = Simulator.create_default_options()

  options.backsymbol = bool(config_dict.get("backsymbol", True))
  options.prover_level = prover_level
  use_prover = prover_level >= Proof_System.ProverLevel.BASE
  raw_features = config_dict.get("features") or {}
  try:
    import Features as _Features

    for spec in _Features.FEATURES:
      val = bool(raw_features.get(spec.name, spec.default))
      eff = val if (not spec.requires_prover or use_prover) else False
      setattr(options, spec.name, eff)
      if spec.legacy_attr:
        setattr(options, spec.legacy_attr, eff)
  except ImportError:
    legacy_map = {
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
    for name, (legacy_attr, default, req_prover) in legacy_map.items():
      val = bool(raw_features.get(name, config_dict.get(legacy_attr, default)))
      eff = val if (not req_prover or use_prover) else False
      setattr(options, name, eff)
      setattr(options, legacy_attr, eff)

  options.debug_reprove = bool(config_dict.get("debug_reprove", False)) if use_prover else False
  options.compute_steps = False
  options.verbose_simulator = False
  options.verbose_prover = False
  options.html_format = False
  options.full_reps = False
  use_big_interval = bool(getattr(options, "big_interval", getattr(options, "use_big_interval", True)))
  return options, use_big_interval


def _get_total_loops(sim) -> int:
  if hasattr(sim, "total_loops"):
    return sim.total_loops
  return sim.num_loops + (sim.prover.num_loops if getattr(sim, "prover", None) else 0)


def _get_sim_span(sim, block_size: int):
  if hasattr(sim, "get_max_span"):
    return sim.get_max_span()
  if hasattr(sim, "get_span"):
    return sim.get_span()
  return block_size * sum(b.num for b in (sim.tape.tape[0] + sim.tape.tape[1]) if b.num != Turing_Machine.INF)


def run_single_tm(
  entry: dict[str, Any],
  config_dict: dict[str, Any],
  undecided_mode: str = "both",
  max_loops_override: int | None = None,
  time_limit_sec: float = 15.0,
  loop_multiplier: float = 1.0,
  config_name_override: str | None = None,
) -> dict[str, Any]:
  """Simulate a single dataset TM entry under the given BenchConfig dict."""
  _ensure_sim_imports()
  options, use_big_interval = _build_options(config_dict)

  tm_str = entry["tm"]
  block_size = int(entry.get("block_size", 1))
  base_max_loops = int(max_loops_override if max_loops_override is not None else entry.get("max_loops", 10_000))
  max_loops = max(1, int(round(base_max_loops * loop_multiplier))) if base_max_loops > 0 else 0
  tape_limit = int(entry.get("tape_limit", 50))
  target_span_args = entry.get("target_max_span_bi")

  options.block_size = block_size
  options.max_loops = max_loops
  options.tape_limit = tape_limit

  base_tm = IO.parse_tm(tm_str)
  time_limit = TimeLimit()
  base_tm.time_limit = time_limit

  machine = base_tm
  if getattr(options, "dynamic_blocks", False):
    max_bs = getattr(options, "dynamic_max_block_size", 8)
    machine = Turing_Machine.Variable_Block_Macro_Machine(machine, max_block_size=max_bs)
  elif block_size != 1:
    machine = Turing_Machine.Block_Macro_Machine(machine, block_size)
  if options.backsymbol:
    machine = Turing_Machine.Backsymbol_Macro_Machine(machine)

  sim = Simulator.Simulator(machine, options)
  has_native_max_span = hasattr(sim, "get_max_span")
  has_record_callback = hasattr(sim, "on_record_span")
  tracked_max_span = 0

  milestone_reached = False
  milestone_loops: int | None = None
  milestone_time_us: int | None = None
  stop_at_milestone = False

  start_sim = time.perf_counter()

  if target_span_args is not None:
    init_span = sim.get_max_span() if has_native_max_span else _get_sim_span(sim, block_size)
    if knuth10_ge(init_span, target_span_args):
      milestone_reached = True
      milestone_loops = 0
      milestone_time_us = 0

    if has_record_callback:

      def _on_record(s):
        nonlocal milestone_reached, milestone_loops, milestone_time_us, stop_at_milestone
        if not milestone_reached and knuth10_ge(s.get_max_span(), target_span_args):
          milestone_reached = True
          milestone_loops = _get_total_loops(s)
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
      (max_loops == 0 or _get_total_loops(sim) < max_loops)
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

      # Fallback span/milestone polling only for older git snapshots lacking `on_record_span`.
      if not has_record_callback:
        if not has_native_max_span:
          cur_sp = _get_sim_span(sim, block_size)
          if cur_sp > tracked_max_span:
            tracked_max_span = cur_sp
        else:
          tracked_max_span = sim.get_max_span()
        if target_span_args and not milestone_reached:
          if knuth10_ge(tracked_max_span, target_span_args):
            milestone_reached = True
            milestone_loops = _get_total_loops(sim)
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

  # Post-simulation evaluation (halt_score & max_span)
  eval_start = time.perf_counter()
  status = "unknown"
  reason = ""
  score_encoded = {"exact": None, "bi": None, "str": "N/A"}

  over_loops_state = getattr(Turing_Machine, "OVER_LOOPS", None)
  over_steps_state = getattr(Turing_Machine, "OVER_STEPS_IN_MACRO", None)
  expr_complex_state = getattr(Turing_Machine, "EXPRESSION_TOO_COMPLEX", None)
  exp_gave_up = getattr(Exp_Int, "ExpIntGaveUp", None)

  if threw_exception:
    status = "unknown"
    reason = "threw_exception"
  elif sim.op_state in (Turing_Machine.HALT, Turing_Machine.UNDEFINED):
    status = "halt"
    reason = "HALT" if sim.op_state == Turing_Machine.HALT else "UNDEFINED"
    try:
      nonzeros = sim.get_nonzeros()
      score_encoded = encode_knuth10_interval(nonzeros, use_big_interval=use_big_interval)
    except Exception as e:
      if exp_gave_up is not None and isinstance(e, exp_gave_up):
        status = "unknown"
        reason = f"over_expression_too_complex:{e}"
      else:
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
  elif sim.op_state == Turing_Machine.RUNNING or (over_loops_state is not None and sim.op_state == over_loops_state):
    status = "unknown"
    reason = "over_loops"
  elif over_steps_state is not None and sim.op_state == over_steps_state:
    status = "unknown"
    reason = "over_steps_in_macro"
  elif expr_complex_state is not None and sim.op_state == expr_complex_state:
    status = "unknown"
    reason = "over_expression_too_complex"
  else:
    status = "unknown"
    reason = str(sim.op_state)

  try:
    final_span_val = sim.get_max_span() if has_native_max_span else tracked_max_span
    max_span_encoded = encode_knuth10_interval(final_span_val, use_big_interval=use_big_interval)
  except Exception:
    max_span_encoded = {"exact": None, "bi": None, "str": "error"}

  eval_time_us = int((time.perf_counter() - eval_start) * 1e6)

  rules_by_level: dict[int, int] = {}
  prover = getattr(sim, "prover", None)
  if prover and hasattr(prover, "num_rules_by_level") and prover.num_rules_by_level:
    rules_by_level = {int(k): int(v) for k, v in prover.num_rules_by_level.items() if v > 0}
  max_level = max(rules_by_level.keys(), default=0)

  return {
    "tm": tm_str,
    "name": entry.get("name", tm_str),
    "category": entry.get("category", "unknown"),
    "block_size": block_size,
    "config": config_name_override if config_name_override is not None else config_dict["name"],
    "status": status,
    "reason": reason,
    "sim_time_us": sim_time_us,
    "eval_time_us": eval_time_us,
    "total_time_us": sim_time_us + eval_time_us,
    "outer_loops": sim.num_loops,
    "prover_loops": prover.num_loops if prover else 0,
    "total_loops": _get_total_loops(sim),
    "num_macro_moves": sim.num_macro_moves,
    "num_chain_moves": sim.num_chain_moves,
    "num_rule_moves": sim.num_rule_moves,
    "num_rules_proven": prover.num_rules if prover else 0,
    "num_meta_diff_rules": getattr(prover, "num_meta_diff_rules", 0) if prover else 0,
    "num_linear_rules": getattr(prover, "num_linear_rules", 0) if prover else 0,
    "num_collatz_rules": getattr(prover, "num_collatz_rules", 0) if prover else 0,
    "num_failed_proofs": getattr(prover, "num_failed_proofs", 0) if prover else 0,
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


def _snapshot_run_task(args_tuple):
  return run_single_tm(*args_tuple)


def _snapshot_main() -> None:
  code_dir = sys.argv[1]
  dataset_path = sys.argv[2]
  config_dict = json.loads(sys.argv[3])
  out_path = sys.argv[4]
  undecided_mode = sys.argv[5]
  time_limit_sec = float(sys.argv[6])
  jobs = int(sys.argv[7])
  git_ref = sys.argv[8]
  max_loops_override = None if sys.argv[9] == "None" else int(sys.argv[9])
  loop_multiplier = float(sys.argv[10])
  dataset_name = sys.argv[11]
  config_label = sys.argv[12]

  _init_snapshot_worker(code_dir)

  open_fn = gzip.open if dataset_path.endswith(".gz") else open
  with open_fn(dataset_path, "rt", encoding="utf-8") as f:
    entries = [json.loads(line) for line in f if line.strip()]

  config_name_override = f"{config_dict['name']}@{git_ref}"
  tasks = [
    (e, config_dict, undecided_mode, max_loops_override, time_limit_sec, loop_multiplier, config_name_override)
    for e in entries
  ]

  t0 = time.time()
  results: list[dict[str, Any] | None] = [None] * len(entries)
  if jobs <= 1:
    for i, task in enumerate(tasks):
      results[i] = run_single_tm(*task)
  else:
    with ProcessPoolExecutor(max_workers=jobs, initializer=_init_snapshot_worker, initargs=(code_dir,)) as pool:
      futs = {pool.submit(_snapshot_run_task, task): i for i, task in enumerate(tasks)}
      for fut in as_completed(futs):
        results[futs[fut]] = fut.result()

  meta = {
    "config": config_dict,
    "config_name": config_label,
    "dataset": dataset_name,
    "git_sha": git_ref,
    "num_tms": len(results),
    "wall_time_sec": time.time() - t0,
  }
  out_open = gzip.open if out_path.endswith(".gz") else open
  with out_open(out_path, "wt", encoding="utf-8") as f:
    f.write(json.dumps({"_meta": meta}) + "\n")
    for r in results:
      f.write(json.dumps(r) + "\n")


if __name__ == "__main__":
  _snapshot_main()
