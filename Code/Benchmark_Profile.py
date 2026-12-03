"""cProfile-based profiling and before/after comparison helpers for Benchmark.py."""

from __future__ import annotations

import cProfile
from concurrent.futures import ProcessPoolExecutor, as_completed
import io
import json
import os
from pathlib import Path
import pstats
import tempfile
import time
from typing import Any

from Benchmark_Worker import _ensure_sim_imports, run_single_tm

PROFILE_BUCKETS = ("all", "decided", "undecided", "slow", "fast")


def _profile_chunk(
  args: tuple[
    int,
    list[dict[str, Any]],
    dict[str, Any],
    str,
    str,
    int | None,
    float,
    float,
  ],
) -> list[dict[str, Any]]:
  """Worker function: profile a slice of dataset entries with cProfile."""
  worker_id, entries, config_dict, tmp_dir, undecided_mode, max_loops_override, time_limit_sec, loop_multiplier = args
  _ensure_sim_imports()
  results: list[dict[str, Any]] = []
  for idx, entry in enumerate(entries):
    prof_path = os.path.join(tmp_dir, f"w{worker_id}_{idx}.prof")
    pr = cProfile.Profile()
    t0 = time.perf_counter()
    pr.enable()
    res = run_single_tm(
      entry,
      config_dict,
      undecided_mode=undecided_mode,
      max_loops_override=max_loops_override,
      time_limit_sec=time_limit_sec,
      loop_multiplier=loop_multiplier,
    )
    pr.disable()
    elapsed = time.perf_counter() - t0
    pr.dump_stats(prof_path)
    results.append(
      {
        "prof_path": prof_path,
        "tm": entry["tm"],
        "name": entry.get("name", ""),
        "block_size": entry.get("block_size", 1),
        "status": res.get("status", "unknown"),
        "sim_time_s": res.get("sim_time_us", 0) / 1e6,
        "eval_time_s": res.get("eval_time_us", 0) / 1e6,
        "total_loops": res.get("total_loops", 0),
        "elapsed_s": elapsed,
        "timed_out": res.get("timed_out", False),
      }
    )
  return results


def _merge_prof_files(prof_files: list[str]) -> pstats.Stats | None:
  if not prof_files:
    return None
  stats = pstats.Stats(prof_files[0])
  for path in prof_files[1:]:
    stats.add(path)
  return stats


def _format_pstats_table(stats: pstats.Stats, sort_key: str, top_n: int) -> str:
  buf = io.StringIO()
  s = pstats.Stats(stream=buf)
  s.stats = stats.stats
  s.total_calls = stats.total_calls
  s.prim_calls = stats.prim_calls
  s.total_tt = stats.total_tt
  s.strip_dirs()
  s.sort_stats(sort_key)
  s.print_stats(top_n)
  # Drop the leading timestamp/filename lines that pstats emits when files are set.
  lines = buf.getvalue().splitlines()
  start = 0
  for i, line in enumerate(lines):
    if "function calls" in line:
      start = i
      break
  return "\n".join(lines[start:]).strip()


def _format_func_label(func_key: tuple[str, int, str], include_lineno: bool = True) -> str:
  filename, lineno, funcname = func_key
  base = os.path.basename(filename) if filename and filename != "~" else filename
  if base == "~":
    return funcname
  if include_lineno:
    return f"{base}:{lineno}({funcname})"
  return f"{base}:{funcname}"


def _stats_by_label(stats: pstats.Stats) -> tuple[float, dict[str, tuple[int, int, float, float]]]:
  """Aggregate pstats entries by basename:funcname for stable cross-run comparison across edits."""
  by_label: dict[str, tuple[int, int, float, float]] = {}
  for func_key, (cc, nc, tt, ct, _callers) in stats.stats.items():
    label = _format_func_label(func_key, include_lineno=False)
    if label in by_label:
      occ, onc, ott, oct_ = by_label[label]
      by_label[label] = (occ + cc, onc + nc, ott + tt, oct_ + ct)
    else:
      by_label[label] = (cc, nc, tt, ct)
  return stats.total_tt, by_label


def run_profile(
  entries: list[dict[str, Any]],
  config_dict: dict[str, Any],
  dataset_name: str,
  undecided_mode: str = "both",
  max_loops_override: int | None = None,
  time_limit_sec: float = 15.0,
  loop_multiplier: float = 1.0,
  jobs: int = 1,
  slow_threshold_sec: float = 1.0,
  top_n: int = 25,
  sort_mode: str = "both",
  out_dir: Path | None = None,
) -> tuple[dict[str, Any], str]:
  """Run cProfile across `entries`, merge stats by bucket, optionally save to `out_dir`, and return (meta, md)."""
  num_workers = max(1, min(jobs, len(entries)))
  chunks: list[list[dict[str, Any]]] = [[] for _ in range(num_workers)]
  for i, entry in enumerate(entries):
    chunks[i % num_workers].append(entry)

  t_start = time.perf_counter()
  all_results: list[dict[str, Any]] = []
  merged_stats: dict[str, pstats.Stats] = {}
  bucket_counts: dict[str, int] = {}

  with tempfile.TemporaryDirectory(prefix="bb_prof_") as tmp_dir:
    if num_workers == 1:
      all_results = _profile_chunk(
        (
          0,
          chunks[0],
          config_dict,
          tmp_dir,
          undecided_mode,
          max_loops_override,
          time_limit_sec,
          loop_multiplier,
        )
      )
    else:
      tasks = [
        (
          w,
          chunks[w],
          config_dict,
          tmp_dir,
          undecided_mode,
          max_loops_override,
          time_limit_sec,
          loop_multiplier,
        )
        for w in range(num_workers)
      ]
      with ProcessPoolExecutor(max_workers=num_workers) as ex:
        futs = [ex.submit(_profile_chunk, t) for t in tasks]
        for fut in as_completed(futs):
          all_results.extend(fut.result())

    wall_sec = time.perf_counter() - t_start

    bucket_files: dict[str, list[str]] = {
      "all": [r["prof_path"] for r in all_results],
      "decided": [r["prof_path"] for r in all_results if r["status"] in ("halt", "infinite")],
      "undecided": [r["prof_path"] for r in all_results if r["status"] not in ("halt", "infinite")],
      "slow": [r["prof_path"] for r in all_results if r["sim_time_s"] >= slow_threshold_sec],
      "fast": [r["prof_path"] for r in all_results if r["sim_time_s"] < slow_threshold_sec],
    }

    if out_dir is not None:
      out_dir.mkdir(parents=True, exist_ok=True)

    for bucket in PROFILE_BUCKETS:
      files = bucket_files[bucket]
      bucket_counts[bucket] = len(files)
      st = _merge_prof_files(files)
      if st is not None:
        merged_stats[bucket] = st
        if out_dir is not None:
          st.dump_stats(str(out_dir / f"{bucket}.prof"))

  total_sim_s = sum(r["sim_time_s"] for r in all_results)
  total_eval_s = sum(r["eval_time_s"] for r in all_results)
  total_cpu_s = merged_stats["all"].total_tt if "all" in merged_stats else 0.0
  slowest = sorted(all_results, key=lambda r: r["sim_time_s"], reverse=True)

  meta: dict[str, Any] = {
    "dataset": dataset_name,
    "config_name": config_dict.get("name", "default"),
    "num_tms": len(all_results),
    "wall_sec": round(wall_sec, 3),
    "total_cpu_sec": round(total_cpu_s, 3),
    "total_sim_sec": round(total_sim_s, 3),
    "total_eval_sec": round(total_eval_s, 3),
    "slow_threshold_sec": slow_threshold_sec,
    "bucket_counts": bucket_counts,
    "bucket_cpu_sec": {b: round(st.total_tt, 3) for b, st in merged_stats.items()},
  }

  lines: list[str] = [
    f"# Macro Simulator Profile Report ({dataset_name} / `{meta['config_name']}`)",
    "",
    (
      f"- **TMs profiled:** `{len(all_results)}` (`{bucket_counts['decided']}` decided, "
      f"`{bucket_counts['undecided']}` undecided; `{bucket_counts['slow']}` slow >= {slow_threshold_sec:.2f}s, "
      f"`{bucket_counts['fast']}` fast)"
    ),
    f"- **Wall time:** `{wall_sec:.2f}s` (`jobs={num_workers}`)",
    f"- **Total cProfile CPU time:** `{total_cpu_s:.2f}s` (sim `{total_sim_s:.2f}s`, eval `{total_eval_s:.2f}s`)",
  ]
  if out_dir is not None:
    lines.append(f"- **Saved profiles:** `{out_dir}`")
  lines.append("")

  # Top slowest TMs table
  lines.append("## Top Slowest TMs")
  lines.append("")
  lines.append("| # | Sim (s) | % Sim | Eval (s) | Loops | ms/loop | Status | BS | TM |")
  lines.append("| ---: | ---: | ---: | ---: | ---: | ---: | :--- | ---: | :--- |")
  for i, r in enumerate(slowest[:15], 1):
    pct = (r["sim_time_s"] / total_sim_s * 100.0) if total_sim_s > 0 else 0.0
    ms_per_loop = (r["sim_time_s"] * 1000.0 / r["total_loops"]) if r["total_loops"] > 0 else 0.0
    tm_disp = r["tm"] if len(r["tm"]) <= 44 else r["tm"][:41] + "..."
    lines.append(
      f"| {i} | {r['sim_time_s']:.2f} | {pct:.1f}% | {r['eval_time_s']:.2f} "
      f"| {r['total_loops']:,} | {ms_per_loop:.3f} | {r['status']} | {r['block_size']} | `{tm_disp}` |"
    )
  lines.append("")

  # Hotspots by bucket
  sort_keys = ["tottime", "cumtime"] if sort_mode == "both" else [sort_mode]
  display_buckets = ["all", "decided", "fast", "slow"] if len(all_results) > 1 else ["all"]
  for bucket in display_buckets:
    st = merged_stats.get(bucket)
    if st is None:
      continue
    lines.append(f"## Bucket: `{bucket}` ({bucket_counts[bucket]} TMs, {st.total_tt:.2f}s CPU)")
    lines.append("")
    for sk in sort_keys:
      lines.append(f"### Sorted by `{sk}` (top {top_n})")
      lines.append("")
      lines.append("```text")
      lines.append(_format_pstats_table(st, sk, top_n))
      lines.append("```")
      lines.append("")

  report_md = "\n".join(lines).rstrip() + "\n"

  if out_dir is not None:
    (out_dir / "summary.md").write_text(report_md)
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")

  return meta, report_md


def _resolve_prof_path(path: Path, bucket: str) -> Path:
  if path.is_dir():
    cand = path / f"{bucket}.prof"
    if not cand.exists():
      raise FileNotFoundError(f"Profile bucket '{bucket}.prof' not found in {path}")
    return cand
  if not path.exists():
    raise FileNotFoundError(f"Profile file not found: {path}")
  return path


def compare_profiles(
  base_path: Path,
  cand_path: Path,
  bucket: str = "all",
  top_n: int = 30,
  sort_by: str = "delta",
) -> str:
  """Compare two saved `.prof` files (or profile directories) and return a Markdown diff report."""
  base_file = _resolve_prof_path(base_path, bucket)
  cand_file = _resolve_prof_path(cand_path, bucket)

  base_stats = pstats.Stats(str(base_file))
  cand_stats = pstats.Stats(str(cand_file))

  base_total, base_map = _stats_by_label(base_stats)
  cand_total, cand_map = _stats_by_label(cand_stats)
  total_delta = cand_total - base_total
  total_pct = (total_delta / base_total * 100.0) if base_total > 0 else 0.0
  speedup = (base_total / cand_total) if cand_total > 0 else float("inf")

  all_labels = set(base_map.keys()) | set(cand_map.keys())
  rows: list[dict[str, Any]] = []
  for label in all_labels:
    _, b_nc, b_tt, b_ct = base_map.get(label, (0, 0, 0.0, 0.0))
    _, c_nc, c_tt, c_ct = cand_map.get(label, (0, 0, 0.0, 0.0))
    rows.append(
      {
        "label": label,
        "b_nc": b_nc,
        "c_nc": c_nc,
        "b_tt": b_tt,
        "c_tt": c_tt,
        "d_tt": c_tt - b_tt,
        "b_ct": b_ct,
        "c_ct": c_ct,
        "d_ct": c_ct - b_ct,
      }
    )

  if sort_by == "tottime":
    rows.sort(key=lambda r: (max(r["b_tt"], r["c_tt"]), abs(r["d_tt"])), reverse=True)
  elif sort_by == "cumtime":
    rows.sort(key=lambda r: (max(r["b_ct"], r["c_ct"]), abs(r["d_ct"])), reverse=True)
  else:  # "delta"
    rows.sort(key=lambda r: (abs(r["d_tt"]), max(r["b_tt"], r["c_tt"])), reverse=True)

  lines: list[str] = [
    f"# Profile Comparison (`{bucket}`)",
    "",
    f"- **Baseline:** `{base_file}` (`{base_total:.2f}s` CPU)",
    f"- **Candidate:** `{cand_file}` (`{cand_total:.2f}s` CPU)",
    f"- **Total CPU delta:** `{total_delta:+.2f}s` (`{total_pct:+.1f}%`, **{speedup:.2f}x**)",
    "",
    f"## Top {top_n} Functions (sorted by `{sort_by}`)",
    "",
    (
      "| Function | Base Self (s) | Cand Self (s) | Delta (s) | % Chg "
      "| Base Cum (s) | Cand Cum (s) | Base Calls | Cand Calls |"
    ),
    "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
  ]
  for r in rows[:top_n]:
    if r["b_tt"] > 0:
      pct_str = f"{(r['d_tt'] / r['b_tt'] * 100.0):+.1f}%"
    elif r["c_tt"] > 0:
      pct_str = "new"
    else:
      pct_str = "0.0%"
    lines.append(
      f"| `{r['label']}` | {r['b_tt']:.3f} | {r['c_tt']:.3f} | {r['d_tt']:+.3f} | {pct_str} "
      f"| {r['b_ct']:.3f} | {r['c_ct']:.3f} | {r['b_nc']:,} | {r['c_nc']:,} |"
    )

  return "\n".join(lines) + "\n"
