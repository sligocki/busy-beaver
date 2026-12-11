use std::env;
use std::fs;
use std::path::Path;
use std::str::FromStr;
use std::time::{Duration, Instant};

use busy_beaver::direct_sim::DirectSimulator;
use busy_beaver::hash_tm::{HashTMSimulator, RunConfig, SimOutcome};
use busy_beaver::tm::TM;

fn print_usage() {
    eprintln!(
        "Usage: hash_sim <TM_STR_OR_FILE> [OPTIONS]\n\
         Options:\n\
         \t--max-work N       Maximum effort (eval_calls + level0_steps)\n\
         \t--max-time-ms MS   Maximum wall-clock time in milliseconds\n\
         \t--max-cache N      Max eval_cache entries before clear (default: 4000000)\n\
         \t--max-nodes N      Max NodeTable entries (default: 4000000)\n\
         \t--compare-direct   Also run Rust DirectSimulator (if halted within u64 steps)"
    );
}

fn load_tm_str(arg: &str) -> String {
    let path = Path::new(arg);
    if path.is_file() {
        let content = fs::read_to_string(path).expect("Failed to read TM file");
        content
            .lines()
            .map(str::trim)
            .find(|l| !l.is_empty() && !l.starts_with('#'))
            .expect("TM file is empty")
            .split_whitespace()
            .next()
            .unwrap()
            .to_string()
    } else {
        arg.to_string()
    }
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 {
        print_usage();
        std::process::exit(1);
    }

    let tm_str = load_tm_str(&args[1]);
    let mut config = RunConfig::default();
    let mut compare_direct = false;

    let mut i = 2;
    while i < args.len() {
        match args[i].as_str() {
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

    let tm = TM::from_str(&tm_str).unwrap_or_else(|e| {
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
    let rep = sim.run(config);

    let secs = rep.elapsed.as_secs_f64();
    let steps_f = rep.steps.to_f64();
    let steps_per_sec = if secs > 0.0 && steps_f.is_finite() {
        format!("{:.3e}", steps_f / secs)
    } else if !steps_f.is_finite() {
        format!(">1e308 (total: {})", rep.steps.approx_sci())
    } else {
        "inf".to_string()
    };

    let hit_rate = {
        let total = rep.stats.eval_hits + rep.stats.eval_misses;
        if total > 0 {
            100.0 * (rep.stats.eval_hits as f64) / (total as f64)
        } else {
            0.0
        }
    };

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
        hit_rate,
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
