use std::env;
use std::fs::{self, File};
use std::io::{self, BufWriter, Write};
use std::path::Path;
use std::str::FromStr;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant};

use busy_beaver::direct_sim::DirectSimulator;
use busy_beaver::hash_tm::{HashTMSimulator, ProgressSnapshot, RunConfig, SimOutcome, SimReport};
use busy_beaver::step_count::StepCount;
use busy_beaver::tm::TM;

static STOP_FLAG: OnceLock<Arc<AtomicBool>> = OnceLock::new();

#[cfg(unix)]
extern "C" {
    fn signal(sig: i32, handler: extern "C" fn(i32)) -> usize;
}

#[cfg(unix)]
extern "C" fn handle_sigint(_sig: i32) {
    if let Some(flag) = STOP_FLAG.get() {
        if flag.swap(true, Ordering::SeqCst) {
            // Second ^C: exit immediately.
            std::process::exit(130);
        }
    }
}

fn install_sigint_handler() -> Arc<AtomicBool> {
    let flag = STOP_FLAG
        .get_or_init(|| Arc::new(AtomicBool::new(false)))
        .clone();
    #[cfg(unix)]
    unsafe {
        const SIGINT: i32 = 2;
        signal(SIGINT, handle_sigint);
    }
    flag
}

fn print_usage() {
    eprintln!(
        "Usage: hash_sim <TM_STR_OR_FILE> [OPTIONS]\n\
         \n\
         If <TM_STR_OR_FILE> is a multi-line file (or --out/-o is given), runs in batch mode\n\
         on all TMs in the file, showing live progress and a final summary.\n\
         Press Ctrl-C at any time to stop cleanly and print final stats.\n\
         \n\
         Options:\n\
         \t-o, --out FILE       Write batch TSV results to FILE (default: stdout in batch mode)\n\
         \t-j, --threads N      Number of worker threads in batch mode (default: 1)\n\
         \t--max-work N         Maximum effort per TM (eval_calls + level0_steps)\n\
         \t--max-time-ms MS     Maximum wall-clock time per TM in milliseconds\n\
         \t--max-cache N        Max eval_cache entries before clear (default: 4000000)\n\
         \t--max-nodes N        Max NodeTable entries before compaction (default: 4000000)\n\
         \t--progress-ms MS     Single-TM progress interval in ms (default: 1000; 0 to disable)\n\
         \t-q, --quiet          Disable periodic progress output in single-TM mode\n\
         \t--compare-direct     (Single-TM mode) Also run Rust DirectSimulator"
    );
}

fn load_tms(arg: &str) -> (Vec<String>, bool) {
    let path = Path::new(arg);
    if path.is_file() {
        let content = fs::read_to_string(path).expect("Failed to read TM file");
        let tms: Vec<String> = content
            .lines()
            .map(str::trim)
            .filter(|l| !l.is_empty() && !l.starts_with('#'))
            .filter_map(|l| l.split_whitespace().next().map(str::to_string))
            .collect();
        if tms.is_empty() {
            eprintln!("TM file '{}' contains no TMs", arg);
            std::process::exit(1);
        }
        (tms, true)
    } else {
        (vec![arg.to_string()], false)
    }
}

fn hit_rate_pct(hits: u64, misses: u64) -> f64 {
    let total = hits + misses;
    if total > 0 {
        100.0 * (hits as f64) / (total as f64)
    } else {
        0.0
    }
}

fn format_steps_per_sec(steps: &StepCount, secs: f64) -> String {
    let steps_f = steps.to_f64();
    if secs > 0.0 && steps_f.is_finite() {
        format!("{:.3e}", steps_f / secs)
    } else if !steps_f.is_finite() {
        format!(">1e308 (total: {})", steps.approx_sci())
    } else {
        "inf".to_string()
    }
}

fn print_single_progress(snap: &ProgressSnapshot) {
    let secs = snap.elapsed.as_secs_f64();
    let rate = format_steps_per_sec(&snap.steps, secs);
    let hr = hit_rate_pct(snap.stats.eval_hits, snap.stats.eval_misses);
    eprintln!(
        "[{:6.2}s] steps={} ({}/s) | work={} | level={} | nodes={} | hit={:.1}% | gc={}",
        secs,
        snap.steps.approx_sci(),
        rate,
        snap.stats.total_work,
        snap.stats.max_level,
        snap.stats.live_nodes,
        hr,
        snap.stats.node_compactions,
    );
}

fn run_single(tm_str: &str, config: RunConfig, compare_direct: bool) {
    let tm = TM::from_str(tm_str).unwrap_or_else(|e| {
        eprintln!("Failed to parse TM '{}': {}", tm_str, e);
        std::process::exit(1);
    });

    println!(
        "TM: {} ({}x{})",
        tm_str,
        tm.num_states(),
        tm.num_symbols()
    );

    let mut sim = HashTMSimulator::new(&tm);
    let rep = if config.progress_interval.is_some() {
        sim.run_with_progress(config, print_single_progress)
    } else {
        sim.run(config)
    };

    let secs = rep.elapsed.as_secs_f64();
    let steps_per_sec = format_steps_per_sec(&rep.steps, secs);

    if rep.outcome == SimOutcome::Interrupted {
        eprintln!("\nInterrupted (^C) — final state:");
    }
    println!("Outcome:        {:?}", rep.outcome);
    if rep.steps.to_string().len() <= 40 {
        println!("Steps:          {}", rep.steps);
    } else {
        println!(
            "Steps:          {} ({} digits)",
            rep.steps.approx_sci(),
            rep.steps.to_string().len()
        );
    }
    println!("Sigma:          {}", rep.sigma);
    println!("Elapsed:        {:.3} ms", secs * 1000.0);
    println!("Eff. steps/sec: {}", steps_per_sec);
    println!(
        "Work:           {} (eval_hits={}, eval_misses={}, hit_rate={:.1}%, level0_steps={})",
        rep.stats.total_work,
        rep.stats.eval_hits,
        rep.stats.eval_misses,
        hit_rate_pct(rep.stats.eval_hits, rep.stats.eval_misses),
        rep.stats.level0_steps
    );
    println!(
        "Tree stats:     max_level={}, live_nodes={}, cache_clears={}, node_compactions={}, mem_constrained={}",
        rep.stats.max_level,
        rep.stats.live_nodes,
        rep.stats.cache_clears,
        rep.stats.node_compactions,
        rep.stats.memory_constrained
    );
    let mut lvl_parts = Vec::new();
    for l in 0..=(rep.stats.max_level as usize).min(63) {
        let h = rep.stats.level_hits[l];
        let m = rep.stats.level_misses[l];
        if h > 0 || m > 0 {
            lvl_parts.push(format!("L{}(h={},m={})", l, h, m));
        }
    }
    if !lvl_parts.is_empty() {
        println!("By level:       {}", lvl_parts.join(" "));
    }

    if compare_direct && rep.outcome == SimOutcome::Halt {
        if let Ok(target_steps) = rep.steps.to_string().parse::<u64>() {
            let t0 = Instant::now();
            let mut direct = DirectSimulator::new(&tm);
            let d_rep = direct.run(target_steps.saturating_add(10));
            let d_secs = t0.elapsed().as_secs_f64();
            let speedup = d_secs / secs.max(1e-9);
            println!("--- DirectSimulator comparison ---");
            println!(
                "Direct:         {:?}, steps={}, sigma={}, elapsed={:.3} ms ({:.2}M steps/s)",
                d_rep.outcome,
                d_rep.steps,
                d_rep.sigma,
                d_secs * 1000.0,
                (d_rep.steps as f64) / d_secs / 1e6
            );
            println!("HashTM speedup: {:.2}x over DirectSimulator", speedup);
        }
    }
}

#[derive(Default)]
struct BatchTotals {
    done: usize,
    halt: usize,
    undefined: usize,
    infloop: usize,
    work_limit: usize,
    time_limit: usize,
    interrupted: usize,
    parse_errors: usize,
    best_halt: Option<(StepCount, String, SimOutcome)>,
    last_progress: Option<Instant>,
}

fn format_progress(totals: &BatchTotals, total: usize, start: Instant) -> String {
    let elapsed = start.elapsed().as_secs_f64();
    let pct = 100.0 * (totals.done as f64) / (total.max(1) as f64);
    let rate = if elapsed > 0.0 {
        (totals.done as f64) / elapsed
    } else {
        0.0
    };
    let eta = if rate > 0.0 && totals.done < total {
        format!("{:.1}s", ((total - totals.done) as f64) / rate)
    } else {
        "0.0s".to_string()
    };
    let stopped = totals.work_limit + totals.time_limit + totals.interrupted;
    format!(
        "[{:>width$}/{} {:5.1}%] Halt: {} | Undef: {} | InfLoop: {} | Limit: {} | {:.1} TMs/s | ETA {}",
        totals.done,
        total,
        pct,
        totals.halt,
        totals.undefined,
        totals.infloop,
        stopped,
        rate,
        eta,
        width = total.to_string().len()
    )
}

fn run_batch(
    tms: &[String],
    config: RunConfig,
    out_path: Option<&str>,
    threads: usize,
    stop_flag: Arc<AtomicBool>,
) {
    let total = tms.len();
    let num_threads = threads.max(1).min(total.max(1));
    let start = Instant::now();

    let writer: Box<dyn Write + Send> = match out_path {
        Some(path) => {
            let f = File::create(path).unwrap_or_else(|e| {
                eprintln!("Failed to create output file '{}': {}", path, e);
                std::process::exit(1);
            });
            Box::new(BufWriter::new(f))
        }
        None => Box::new(BufWriter::new(io::stdout())),
    };

    let shared_writer = Mutex::new(writer);
    {
        let mut w = shared_writer.lock().unwrap();
        writeln!(
            w,
            "tm\toutcome\tsteps\tsigma\twork\telapsed_ms\tmax_level\thit_rate"
        )
        .expect("Failed to write header");
    }

    let next_idx = AtomicUsize::new(0);
    let totals = Mutex::new(BatchTotals::default());

    thread::scope(|s| {
        for _ in 0..num_threads {
            let stop_flag = &stop_flag;
            let config = &config;
            let next_idx = &next_idx;
            let shared_writer = &shared_writer;
            let totals = &totals;
            s.spawn(move || {
                loop {
                    if stop_flag.load(Ordering::Relaxed) {
                        break;
                    }
                    let idx = next_idx.fetch_add(1, Ordering::Relaxed);
                    if idx >= total {
                        break;
                    }
                    let tm_str = &tms[idx];
                    let parsed = TM::from_str(tm_str);

                    match parsed {
                        Ok(tm) => {
                            let mut sim = HashTMSimulator::new(&tm);
                            let rep: SimReport = sim.run(config.clone());

                            let line = format!(
                                "{}\t{:?}\t{}\t{}\t{}\t{:.3}\t{}\t{:.1}\n",
                                tm_str,
                                rep.outcome,
                                rep.steps,
                                rep.sigma,
                                rep.stats.total_work,
                                rep.elapsed.as_secs_f64() * 1000.0,
                                rep.stats.max_level,
                                hit_rate_pct(rep.stats.eval_hits, rep.stats.eval_misses),
                            );
                            {
                                let mut w = shared_writer.lock().unwrap();
                                w.write_all(line.as_bytes()).expect("Failed to write output");
                            }

                            let mut t = totals.lock().unwrap();
                            t.done += 1;
                            match rep.outcome {
                                SimOutcome::Halt => {
                                    t.halt += 1;
                                    let is_better = match &t.best_halt {
                                        None => true,
                                        Some((best_steps, _, _)) => rep.steps > *best_steps,
                                    };
                                    if is_better {
                                        t.best_halt =
                                            Some((rep.steps, tm_str.clone(), SimOutcome::Halt));
                                    }
                                }
                                SimOutcome::Undefined => {
                                    t.undefined += 1;
                                    let is_better = match &t.best_halt {
                                        None => true,
                                        Some((best_steps, _, _)) => rep.steps > *best_steps,
                                    };
                                    if is_better {
                                        t.best_halt = Some((
                                            rep.steps,
                                            tm_str.clone(),
                                            SimOutcome::Undefined,
                                        ));
                                    }
                                }
                                SimOutcome::InfLoop => t.infloop += 1,
                                SimOutcome::WorkLimit => t.work_limit += 1,
                                SimOutcome::TimeLimit => t.time_limit += 1,
                                SimOutcome::Interrupted => t.interrupted += 1,
                            }

                            let now = Instant::now();
                            let should_print = match t.last_progress {
                                None => true,
                                Some(prev) => {
                                    now.duration_since(prev) >= Duration::from_millis(200)
                                        || t.done == total
                                }
                            };
                            if should_print {
                                t.last_progress = Some(now);
                                eprint!("\r\x1b[2K{}", format_progress(&t, total, start));
                                let _ = io::stderr().flush();
                            }
                        }
                        Err(e) => {
                            let line =
                                format!("{}\tParseError({})\t0\t0\t0\t0.000\t0\t0.0\n", tm_str, e);
                            {
                                let mut w = shared_writer.lock().unwrap();
                                w.write_all(line.as_bytes()).expect("Failed to write output");
                            }
                            let mut t = totals.lock().unwrap();
                            t.done += 1;
                            t.parse_errors += 1;
                        }
                    }
                }
            });
        }
    });

    {
        let mut w = shared_writer.lock().unwrap();
        w.flush().expect("Failed to flush output");
    }

    let elapsed = start.elapsed().as_secs_f64();
    let t = totals.lock().unwrap();
    let denom = t.done.max(1);
    let pct = |n: usize| 100.0 * (n as f64) / (denom as f64);

    eprintln!();
    if stop_flag.load(Ordering::Relaxed) {
        eprintln!("=== Batch Summary (Interrupted ^C) ===");
    } else {
        eprintln!("=== Batch Summary ===");
    }
    eprintln!(
        "Completed:    {}/{} TMs (elapsed: {:.3} s, {:.1} TMs/s, threads: {})",
        t.done,
        total,
        elapsed,
        (t.done as f64) / elapsed.max(1e-9),
        num_threads
    );
    eprintln!("Halt:         {:>8} ({:5.2}%)", t.halt, pct(t.halt));
    eprintln!(
        "Undefined:    {:>8} ({:5.2}%)",
        t.undefined,
        pct(t.undefined)
    );
    eprintln!(
        "Halt+Undef:   {:>8} ({:5.2}%)",
        t.halt + t.undefined,
        pct(t.halt + t.undefined)
    );
    eprintln!("InfLoop:      {:>8} ({:5.2}%)", t.infloop, pct(t.infloop));
    eprintln!(
        "WorkLimit:    {:>8} ({:5.2}%)",
        t.work_limit,
        pct(t.work_limit)
    );
    eprintln!(
        "TimeLimit:    {:>8} ({:5.2}%)",
        t.time_limit,
        pct(t.time_limit)
    );
    if t.interrupted > 0 {
        eprintln!(
            "Interrupted:  {:>8} ({:5.2}%)",
            t.interrupted,
            pct(t.interrupted)
        );
    }
    if t.parse_errors > 0 {
        eprintln!(
            "ParseErrors:  {:>8} ({:5.2}%)",
            t.parse_errors,
            pct(t.parse_errors)
        );
    }
    if let Some((steps, tm_str, outcome)) = &t.best_halt {
        eprintln!(
            "Max {:?}:   {} steps ({})",
            outcome,
            steps.approx_sci(),
            tm_str
        );
    }
    if let Some(path) = out_path {
        eprintln!("Results written to: {}", path);
    }
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 {
        print_usage();
        std::process::exit(1);
    }

    let stop_flag = install_sigint_handler();
    let (tms, _from_file) = load_tms(&args[1]);
    let mut config = RunConfig {
        stop_flag: Some(stop_flag.clone()),
        ..RunConfig::default()
    };
    let mut compare_direct = false;
    let mut out_path: Option<String> = None;
    let mut threads: usize = 1;
    let mut progress_ms: u64 = 10000;

    let mut i = 2;
    while i < args.len() {
        match args[i].as_str() {
            "-o" | "--out" => {
                i += 1;
                out_path = Some(args[i].clone());
            }
            "-j" | "--threads" => {
                i += 1;
                threads = args[i].parse().expect("Invalid --threads");
            }
            "--max-work" => {
                i += 1;
                config.max_work = Some(args[i].parse().expect("Invalid --max-work"));
            }
            "--max-time-ms" => {
                i += 1;
                let ms: u64 = args[i].parse().expect("Invalid --max-time-ms");
                config.max_time = Some(Duration::from_millis(ms));
            }
            "--max-cache" => {
                i += 1;
                config.max_cache_entries = args[i].parse().expect("Invalid --max-cache");
            }
            "--max-nodes" => {
                i += 1;
                config.max_nodes = args[i].parse().expect("Invalid --max-nodes");
            }
            "--progress-ms" => {
                i += 1;
                progress_ms = args[i].parse().expect("Invalid --progress-ms");
            }
            "-q" | "--quiet" => {
                progress_ms = 0;
            }
            "--compare-direct" => {
                compare_direct = true;
            }
            "-h" | "--help" => {
                print_usage();
                return;
            }
            other => {
                eprintln!("Unknown option: {}", other);
                print_usage();
                std::process::exit(1);
            }
        }
        i += 1;
    }

    if tms.len() > 1 || out_path.is_some() {
        run_batch(&tms, config, out_path.as_deref(), threads, stop_flag);
    } else {
        if progress_ms > 0 {
            config.progress_interval = Some(Duration::from_millis(progress_ms));
        }
        run_single(&tms[0], config, compare_direct);
    }
}
