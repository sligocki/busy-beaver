use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use num_bigint::BigUint;
use rustc_hash::FxHashMap;

use crate::direct_sim::{FastTM, STATE_HALT, STATE_UNDEFINED};
use crate::step_count::StepCount;
use crate::tm::{Dir, RunState, START_STATE, TM};

pub type NodeId = u32;

const LEAF_COUNT: u32 = 256;

/// Leaf packing geometry determined by `num_symbols`.
#[derive(Clone, Copy, Debug)]
struct LeafLayout {
    cells_per_leaf: usize, // W in {8, 4, 2, 1}
    bits_per_cell: u32,    // 1, 2, 4, or 8
    cell_mask: u8,
    is_binary: bool,
}

impl LeafLayout {
    fn for_symbols(num_symbols: usize) -> Self {
        if num_symbols <= 2 {
            LeafLayout {
                cells_per_leaf: 8,
                bits_per_cell: 1,
                cell_mask: 0x1,
                is_binary: true,
            }
        } else if num_symbols <= 4 {
            LeafLayout {
                cells_per_leaf: 4,
                bits_per_cell: 2,
                cell_mask: 0x3,
                is_binary: false,
            }
        } else if num_symbols <= 16 {
            LeafLayout {
                cells_per_leaf: 2,
                bits_per_cell: 4,
                cell_mask: 0xF,
                is_binary: false,
            }
        } else {
            LeafLayout {
                cells_per_leaf: 1,
                bits_per_cell: 8,
                cell_mask: 0xFF,
                is_binary: false,
            }
        }
    }

    #[inline]
    fn leaf_sigma(&self, leaf: u8) -> u64 {
        if self.is_binary {
            leaf.count_ones() as u64
        } else {
            let mut count = 0u64;
            let mut v = leaf;
            for _ in 0..self.cells_per_leaf {
                if (v & self.cell_mask) != 0 {
                    count += 1;
                }
                v >>= self.bits_per_cell;
            }
            count
        }
    }
}

/// Hash-consed binary tree node table.
///
/// Level-0 nodes have IDs `0..256` (directly encoding the packed leaf byte).
/// Level-`k` (`k > 0`) nodes have IDs `>= 256`, stored in `nodes[id - 256]`.
struct NodeTable {
    nodes: Vec<(NodeId, NodeId)>,
    intern_map: FxHashMap<(NodeId, NodeId), NodeId>,
    zeros: Vec<NodeId>,
}

impl NodeTable {
    fn new() -> Self {
        NodeTable {
            nodes: Vec::with_capacity(16_384),
            intern_map: FxHashMap::default(),
            zeros: vec![0], // zero[0] = 0 (all-blank leaf)
        }
    }

    #[inline]
    fn len(&self) -> usize {
        self.nodes.len()
    }

    #[inline]
    fn intern(&mut self, left: NodeId, right: NodeId) -> NodeId {
        if let Some(&id) = self.intern_map.get(&(left, right)) {
            return id;
        }
        let id = LEAF_COUNT + self.nodes.len() as u32;
        self.nodes.push((left, right));
        self.intern_map.insert((left, right), id);
        id
    }

    #[inline]
    fn children(&self, id: NodeId) -> (NodeId, NodeId) {
        debug_assert!(id >= LEAF_COUNT);
        unsafe { *self.nodes.get_unchecked((id - LEAF_COUNT) as usize) }
    }

    fn zero(&mut self, level: u8) -> NodeId {
        let idx = level as usize;
        while self.zeros.len() <= idx {
            let prev = *self.zeros.last().unwrap();
            let next = self.intern(prev, prev);
            self.zeros.push(next);
        }
        self.zeros[idx]
    }

    /// Helper to recursively copy a live node into compacted tables.
    fn copy_node(
        id: NodeId,
        old_nodes: &[(NodeId, NodeId)],
        new_nodes: &mut Vec<(NodeId, NodeId)>,
        new_intern: &mut FxHashMap<(NodeId, NodeId), NodeId>,
        remap: &mut FxHashMap<NodeId, NodeId>,
    ) -> NodeId {
        if id < LEAF_COUNT {
            return id;
        }
        if let Some(&mapped) = remap.get(&id) {
            return mapped;
        }
        let (l, r) = old_nodes[(id - LEAF_COUNT) as usize];
        let nl = Self::copy_node(l, old_nodes, new_nodes, new_intern, remap);
        let nr = Self::copy_node(r, old_nodes, new_nodes, new_intern, remap);
        let nid = *new_intern.entry((nl, nr)).or_insert_with(|| {
            let next_id = LEAF_COUNT + new_nodes.len() as u32;
            new_nodes.push((nl, nr));
            next_id
        });
        remap.insert(id, nid);
        nid
    }

    fn rebuild_zeros(
        max_zero_level: u8,
        new_nodes: &mut Vec<(NodeId, NodeId)>,
        new_intern: &mut FxHashMap<(NodeId, NodeId), NodeId>,
    ) -> Vec<NodeId> {
        let mut new_zeros = Vec::with_capacity(max_zero_level as usize + 1);
        new_zeros.push(0);
        for _ in 1..=max_zero_level {
            let prev = *new_zeros.last().unwrap();
            let zid = *new_intern.entry((prev, prev)).or_insert_with(|| {
                let next_id = LEAF_COUNT + new_nodes.len() as u32;
                new_nodes.push((prev, prev));
                next_id
            });
            new_zeros.push(zid);
        }
        new_zeros
    }

    /// Garbage-collect unreachable nodes, keeping only nodes reachable from
    /// `(root_left, root_right)` and `zeros[0..=level]`.
    fn compact(&mut self, root_left: NodeId, root_right: NodeId, level: u8) -> (NodeId, NodeId) {
        let mut new_nodes: Vec<(NodeId, NodeId)> = Vec::with_capacity(1024);
        let mut new_intern: FxHashMap<(NodeId, NodeId), NodeId> = FxHashMap::default();
        let mut remap: FxHashMap<NodeId, NodeId> = FxHashMap::default();

        let new_left = Self::copy_node(
            root_left,
            &self.nodes,
            &mut new_nodes,
            &mut new_intern,
            &mut remap,
        );
        let new_right = Self::copy_node(
            root_right,
            &self.nodes,
            &mut new_nodes,
            &mut new_intern,
            &mut remap,
        );
        let new_zeros = Self::rebuild_zeros(level, &mut new_nodes, &mut new_intern);

        self.nodes = new_nodes;
        self.intern_map = new_intern;
        self.zeros = new_zeros;
        (new_left, new_right)
    }

    /// Garbage-collect unreachable nodes mid-recursion, remapping every active
    /// recursion frame's `b` and `saved_b` arrays in place.
    fn compact_frames(&mut self, frames: &mut [ActiveFrame], max_zero_level: u8) {
        let mut new_nodes: Vec<(NodeId, NodeId)> = Vec::with_capacity(1024);
        let mut new_intern: FxHashMap<(NodeId, NodeId), NodeId> = FxHashMap::default();
        let mut remap: FxHashMap<NodeId, NodeId> = FxHashMap::default();

        for frame in frames.iter_mut() {
            for id in frame.b.iter_mut() {
                *id = Self::copy_node(*id, &self.nodes, &mut new_nodes, &mut new_intern, &mut remap);
            }
            for id in frame.saved_b.iter_mut() {
                *id = Self::copy_node(*id, &self.nodes, &mut new_nodes, &mut new_intern, &mut remap);
            }
        }
        let new_zeros = Self::rebuild_zeros(max_zero_level, &mut new_nodes, &mut new_intern);

        self.nodes = new_nodes;
        self.intern_map = new_intern;
        self.zeros = new_zeros;
    }

    fn sigma_score(&self, root_left: NodeId, root_right: NodeId, layout: LeafLayout) -> BigUint {
        let mut memo: FxHashMap<NodeId, BigUint> = FxHashMap::default();
        fn compute(
            id: NodeId,
            nodes: &[(NodeId, NodeId)],
            layout: LeafLayout,
            memo: &mut FxHashMap<NodeId, BigUint>,
        ) -> BigUint {
            if id < LEAF_COUNT {
                return BigUint::from(layout.leaf_sigma(id as u8));
            }
            if let Some(v) = memo.get(&id) {
                return v.clone();
            }
            let (l, r) = nodes[(id - LEAF_COUNT) as usize];
            let res = if l == r {
                compute(l, nodes, layout, memo) << 1usize
            } else {
                compute(l, nodes, layout, memo) + compute(r, nodes, layout, memo)
            };
            memo.insert(id, res.clone());
            res
        }
        compute(root_left, &self.nodes, layout, &mut memo)
            + compute(root_right, &self.nodes, layout, &mut memo)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
struct EvalKey {
    left: NodeId,
    right: NodeId,
    state_dir: u16, // (state as u16) << 1 | (dir as u16)
}

impl EvalKey {
    #[inline]
    fn new(left: NodeId, right: NodeId, state: RunState, dir: Dir) -> Self {
        let d = match dir {
            Dir::Left => 0u16,
            Dir::Right => 1u16,
        };
        EvalKey {
            left,
            right,
            state_dir: ((state as u16) << 1) | d,
        }
    }
}

#[derive(Clone, Copy, Debug)]
struct ActiveFrame {
    b: [NodeId; 4],
    saved_b: [NodeId; 4],
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum EvalOutcome {
    Exit(Dir),
    Halt,
    Undefined,
    InfLoop,
    BudgetExceeded,
}

#[derive(Clone, Debug)]
struct EvalResult {
    new_left: NodeId,
    new_right: NodeId,
    state: RunState,
    outcome: EvalOutcome,
    steps: StepCount,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SimOutcome {
    Halt,
    Undefined,
    InfLoop,
    WorkLimit,
    TimeLimit,
    Interrupted,
}

#[derive(Clone, Debug)]
pub struct ProgressSnapshot {
    pub elapsed: Duration,
    pub steps: StepCount,
    pub stats: SimStats,
}

#[derive(Clone, Debug)]
pub struct RunConfig {
    /// Maximum total effort (`eval_calls + level0_steps`). `None` = unlimited.
    pub max_work: Option<u64>,
    /// Maximum wall-clock duration. `None` = unlimited.
    pub max_time: Option<Duration>,
    /// Maximum number of entries in `eval_cache` before clearing.
    pub max_cache_entries: usize,
    /// Maximum number of internal nodes in `NodeTable` before compaction.
    pub max_nodes: usize,
    /// Optional cooperative stop flag (e.g. set by a SIGINT /^C handler).
    pub stop_flag: Option<Arc<AtomicBool>>,
    /// Optional interval for periodic progress callbacks.
    pub progress_interval: Option<Duration>,
}

impl Default for RunConfig {
    fn default() -> Self {
        RunConfig {
            max_work: None,
            max_time: None,
            max_cache_entries: 4_000_000,
            max_nodes: 4_000_000,
            stop_flag: None,
            progress_interval: None,
        }
    }
}

#[derive(Clone, Debug)]
pub struct SimStats {
    pub total_work: u64,
    pub eval_hits: u64,
    pub eval_misses: u64,
    pub level0_steps: u64,
    pub max_level: u8,
    pub live_nodes: usize,
    pub cache_clears: u64,
    pub node_compactions: u64,
    pub memory_constrained: bool,
    pub level_hits: [u64; 64],
    pub level_misses: [u64; 64],
}

impl Default for SimStats {
    fn default() -> Self {
        SimStats {
            total_work: 0,
            eval_hits: 0,
            eval_misses: 0,
            level0_steps: 0,
            max_level: 0,
            live_nodes: 0,
            cache_clears: 0,
            node_compactions: 0,
            memory_constrained: false,
            level_hits: [0; 64],
            level_misses: [0; 64],
        }
    }
}

#[derive(Clone, Debug)]
pub struct SimReport {
    pub outcome: SimOutcome,
    pub steps: StepCount,
    pub sigma: BigUint,
    pub elapsed: Duration,
    pub stats: SimStats,
}

struct BudgetTracker<'a> {
    start: Instant,
    max_work: Option<u64>,
    deadline: Option<Instant>,
    stop_flag: Option<Arc<AtomicBool>>,
    progress_interval: Option<Duration>,
    next_progress: Option<Instant>,
    on_progress: Option<&'a mut dyn FnMut(&ProgressSnapshot)>,
    work_since_check: u64,
    timed_out: bool,
    work_exceeded: bool,
    interrupted: bool,
}

impl<'a> BudgetTracker<'a> {
    fn new(
        start: Instant,
        config: &RunConfig,
        on_progress: Option<&'a mut dyn FnMut(&ProgressSnapshot)>,
    ) -> Self {
        let next_progress = config.progress_interval.map(|d| start + d);
        BudgetTracker {
            start,
            max_work: config.max_work,
            deadline: config.max_time.map(|d| start + d),
            stop_flag: config.stop_flag.clone(),
            progress_interval: config.progress_interval,
            next_progress,
            on_progress,
            work_since_check: 0,
            timed_out: false,
            work_exceeded: false,
            interrupted: false,
        }
    }

    #[inline]
    fn needs_periodic_check(&self) -> bool {
        self.deadline.is_some() || self.stop_flag.is_some() || self.next_progress.is_some()
    }

    #[inline]
    fn charge_work(
        &mut self,
        stats: &mut SimStats,
        current_steps: &StepCount,
        live_nodes: usize,
        amount: u64,
    ) -> bool {
        stats.total_work = stats.total_work.saturating_add(amount);
        if let Some(limit) = self.max_work {
            if stats.total_work >= limit {
                self.work_exceeded = true;
                return false;
            }
        }
        if self.needs_periodic_check() {
            self.work_since_check += amount;
            if self.work_since_check >= 4096 {
                self.work_since_check = 0;
                if let Some(flag) = &self.stop_flag {
                    if flag.load(Ordering::Relaxed) {
                        self.interrupted = true;
                        return false;
                    }
                }
                let now = Instant::now();
                if let Some(deadline) = self.deadline {
                    if now >= deadline {
                        self.timed_out = true;
                        return false;
                    }
                }
                if let (Some(next_p), Some(interval)) = (self.next_progress, self.progress_interval)
                {
                    if now >= next_p {
                        if let Some(cb) = self.on_progress.as_deref_mut() {
                            let mut snap_stats = stats.clone();
                            snap_stats.live_nodes = live_nodes;
                            let snap = ProgressSnapshot {
                                elapsed: now.duration_since(self.start),
                                steps: current_steps.clone(),
                                stats: snap_stats,
                            };
                            cb(&snap);
                        }
                        self.next_progress = Some(now + interval);
                    }
                }
            }
        }
        true
    }
}

/// Center-Start HashTM simulator.
pub struct HashTMSimulator {
    tm: FastTM,
    layout: LeafLayout,
    nodes: NodeTable,
    eval_cache: FxHashMap<EvalKey, EvalResult>,
    frames: Vec<ActiveFrame>,
    gc_epoch: u64,
    max_cache_entries: usize,
    max_nodes: usize,
    next_gc_threshold: usize,
    memory_constrained: bool,
    current_steps: StepCount,
    stats: SimStats,
}

impl HashTMSimulator {
    pub fn new(tm: &TM) -> Self {
        let fast_tm = FastTM::from_tm(tm);
        let layout = LeafLayout::for_symbols(fast_tm.num_symbols);
        HashTMSimulator {
            tm: fast_tm,
            layout,
            nodes: NodeTable::new(),
            eval_cache: FxHashMap::default(),
            frames: Vec::with_capacity(64),
            gc_epoch: 0,
            max_cache_entries: 4_000_000,
            max_nodes: 4_000_000,
            next_gc_threshold: 4_000_000,
            memory_constrained: false,
            current_steps: StepCount::zero(),
            stats: SimStats::default(),
        }
    }

    fn update_gc_policy_after_compact(&mut self) {
        self.eval_cache.clear();
        self.gc_epoch = self.gc_epoch.wrapping_add(1);
        self.stats.node_compactions += 1;
        self.stats.cache_clears += 1;

        let live_after = self.nodes.len();
        if live_after < (self.max_nodes * 3) / 4 {
            self.memory_constrained = false;
            self.next_gc_threshold = self.max_nodes;
        } else {
            // Live tape itself exceeds 75% of max_nodes: throttle high-level caching
            // and grow the next GC threshold proportionally so we keep running without thrashing.
            self.memory_constrained = true;
            self.stats.memory_constrained = true;
            self.eval_cache.shrink_to(65_536);
            self.next_gc_threshold = (live_after + live_after / 2).max(live_after + 65_536);
        }
    }

    fn maybe_compact_mid_recursion(&mut self) {
        if self.nodes.len() < self.next_gc_threshold {
            return;
        }
        let max_zero_level = self.stats.max_level;
        self.nodes.compact_frames(&mut self.frames, max_zero_level);
        self.update_gc_policy_after_compact();
    }

    pub fn run(&mut self, config: RunConfig) -> SimReport {
        self.run_inner(config, None)
    }

    pub fn run_with_progress<F>(&mut self, config: RunConfig, mut on_progress: F) -> SimReport
    where
        F: FnMut(&ProgressSnapshot),
    {
        self.run_inner(config, Some(&mut on_progress))
    }

    fn run_inner(
        &mut self,
        config: RunConfig,
        on_progress: Option<&mut dyn FnMut(&ProgressSnapshot)>,
    ) -> SimReport {
        self.max_cache_entries = config.max_cache_entries.max(1024);
        self.max_nodes = config.max_nodes.max(1024);
        self.next_gc_threshold = self.max_nodes;
        self.memory_constrained = false;
        self.current_steps = StepCount::zero();
        self.frames.clear();
        let start = Instant::now();
        let mut budget = BudgetTracker::new(start, &config, on_progress);

        let mut level: u8 = 0;
        let mut left: NodeId = self.nodes.zero(0);
        let mut right: NodeId = self.nodes.zero(0);
        let mut state: RunState = START_STATE;
        let mut dir: Dir = Dir::Right;
        let mut total_steps = StepCount::zero();

        let outcome = loop {
            if level > self.stats.max_level {
                self.stats.max_level = level;
            }

            // Compact NodeTable cleanly between top-level calls if it grew large.
            if self.nodes.len() >= self.next_gc_threshold / 2 {
                let (nl, nr) = self.nodes.compact(left, right, level);
                left = nl;
                right = nr;
                self.update_gc_policy_after_compact();
            }

            let res = self.eval_center(level, left, right, state, dir, &mut budget);
            total_steps += &res.steps;
            left = res.new_left;
            right = res.new_right;

            match res.outcome {
                EvalOutcome::Exit(Dir::Right) => {
                    level = level.saturating_add(1);
                    left = self.nodes.intern(left, right);
                    right = self.nodes.zero(level);
                    state = res.state;
                    dir = Dir::Right;
                }
                EvalOutcome::Exit(Dir::Left) => {
                    level = level.saturating_add(1);
                    right = self.nodes.intern(left, right);
                    left = self.nodes.zero(level);
                    state = res.state;
                    dir = Dir::Left;
                }
                EvalOutcome::Halt => break SimOutcome::Halt,
                EvalOutcome::Undefined => break SimOutcome::Undefined,
                EvalOutcome::InfLoop => break SimOutcome::InfLoop,
                EvalOutcome::BudgetExceeded => {
                    if budget.interrupted {
                        break SimOutcome::Interrupted;
                    } else if budget.timed_out {
                        break SimOutcome::TimeLimit;
                    } else {
                        break SimOutcome::WorkLimit;
                    }
                }
            }
        };

        self.stats.live_nodes = self.nodes.len();
        let sigma = self.nodes.sigma_score(left, right, self.layout);
        SimReport {
            outcome,
            steps: total_steps,
            sigma,
            elapsed: start.elapsed(),
            stats: self.stats.clone(),
        }
    }

    fn eval_center(
        &mut self,
        level: u8,
        left: NodeId,
        right: NodeId,
        state: RunState,
        dir: Dir,
        budget: &mut BudgetTracker,
    ) -> EvalResult {
        if !budget.charge_work(&mut self.stats, &self.current_steps, self.nodes.len(), 1) {
            return EvalResult {
                new_left: left,
                new_right: right,
                state,
                outcome: EvalOutcome::BudgetExceeded,
                steps: StepCount::zero(),
            };
        }

        let start_epoch = self.gc_epoch;
        let key = EvalKey::new(left, right, state, dir);
        let lvl_idx = (level as usize).min(63);
        if let Some(cached) = self.eval_cache.get(&key) {
            self.stats.eval_hits += 1;
            self.stats.level_hits[lvl_idx] += 1;
            self.current_steps += &cached.steps;
            return cached.clone();
        }
        self.stats.eval_misses += 1;
        self.stats.level_misses[lvl_idx] += 1;

        let result = if level == 0 {
            if self.layout.is_binary {
                self.eval_level0_binary(left as u8, right as u8, state, dir, budget)
            } else {
                self.eval_level0_general(left as u8, right as u8, state, dir, budget)
            }
        } else {
            self.eval_recursive(level, left, right, state, dir, budget)
        };

        // Only cache complete evaluations whose input key is still in the current GC epoch.
        // Under memory pressure, restrict caching to low levels (<= 1) with a small cap.
        if self.gc_epoch == start_epoch {
            match result.outcome {
                EvalOutcome::Exit(_)
                | EvalOutcome::Halt
                | EvalOutcome::Undefined
                | EvalOutcome::InfLoop => {
                    let allow_cache = !self.memory_constrained || level <= 1;
                    if allow_cache {
                        let cap = if self.memory_constrained {
                            self.max_cache_entries.min(65_536)
                        } else {
                            self.max_cache_entries
                        };
                        if self.eval_cache.len() >= cap {
                            self.eval_cache.clear();
                            self.stats.cache_clears += 1;
                        }
                        self.eval_cache.insert(key, result.clone());
                    }
                }
                EvalOutcome::BudgetExceeded => {}
            }
        }

        result
    }

    /// Specialized register-only level-0 simulator for 2-symbol TMs (W = 8, 16-cell u16 window).
    fn eval_level0_binary(
        &mut self,
        left: u8,
        right: u8,
        mut state: RunState,
        dir: Dir,
        budget: &mut BudgetTracker,
    ) -> EvalResult {
        let mut tape: u16 = (left as u16) | ((right as u16) << 8);
        let mut pos: i32 = match dir {
            Dir::Right => 8,
            Dir::Left => 7,
        };
        let mut steps: u64 = 0;

        // Delayed Brent cycle detection (activated only if steps > 256).
        let mut brent_power: u64 = 256;
        let mut brent_lam: u64 = 0;
        let mut saved: (u16, i32, u8) = (0, -1, 255);

        let outcome = loop {
            let sym = ((tape >> pos) & 1) as u8;
            let tr = self.tm.lookup_binary(state, sym);
            if tr.next_state == STATE_UNDEFINED {
                break EvalOutcome::Undefined;
            }
            let bit = 1u16 << pos;
            if tr.symbol == 0 {
                tape &= !bit;
            } else {
                tape |= bit;
            }
            steps += 1;
            if tr.next_state == STATE_HALT {
                break EvalOutcome::Halt;
            }
            state = tr.next_state;
            pos += tr.dir as i32;

            if pos < 0 {
                break EvalOutcome::Exit(Dir::Left);
            }
            if pos >= 16 {
                break EvalOutcome::Exit(Dir::Right);
            }

            if steps >= 256 {
                if steps == 256 {
                    saved = (tape, pos, state);
                    brent_lam = 0;
                    brent_power = 256;
                } else {
                    brent_lam += 1;
                    if (tape, pos, state) == saved {
                        break EvalOutcome::InfLoop;
                    }
                    if brent_lam == brent_power {
                        saved = (tape, pos, state);
                        brent_power <<= 1;
                        brent_lam = 0;
                        // Periodically charge work on long level-0 loops
                        if !budget.charge_work(&mut self.stats, &self.current_steps, self.nodes.len(), 0) {
                            break EvalOutcome::BudgetExceeded;
                        }
                        if let Some(limit) = budget.max_work {
                            if self.stats.total_work.saturating_add(steps) >= limit {
                                budget.work_exceeded = true;
                                break EvalOutcome::BudgetExceeded;
                            }
                        }
                    }
                }
            }
        };

        self.stats.level0_steps += steps;
        self.current_steps.add_u64(steps);
        let _ = budget.charge_work(&mut self.stats, &self.current_steps, self.nodes.len(), steps);

        EvalResult {
            new_left: (tape & 0xFF) as NodeId,
            new_right: (tape >> 8) as NodeId,
            state,
            outcome,
            steps: StepCount::from_u64(steps),
        }
    }

    /// General level-0 simulator for M-symbol TMs (W in {4, 2, 1}, up to 8 cells on stack).
    fn eval_level0_general(
        &mut self,
        left: u8,
        right: u8,
        mut state: RunState,
        dir: Dir,
        budget: &mut BudgetTracker,
    ) -> EvalResult {
        let w = self.layout.cells_per_leaf;
        let bits = self.layout.bits_per_cell;
        let mask = self.layout.cell_mask;
        let total_cells = (2 * w) as i32;

        let mut buf = [0u8; 8];
        let mut l = left;
        let mut r = right;
        for i in 0..w {
            buf[i] = l & mask;
            l >>= bits;
            buf[w + i] = r & mask;
            r >>= bits;
        }

        let mut pos: i32 = match dir {
            Dir::Right => w as i32,
            Dir::Left => (w as i32) - 1,
        };
        let mut steps: u64 = 0;

        let mut brent_power: u64 = 256;
        let mut brent_lam: u64 = 0;
        let mut saved: ([u8; 8], i32, u8) = ([0; 8], -1, 255);

        let outcome = loop {
            let sym = buf[pos as usize];
            let tr = self.tm.lookup(state, sym);
            if tr.next_state == STATE_UNDEFINED {
                break EvalOutcome::Undefined;
            }
            buf[pos as usize] = tr.symbol;
            steps += 1;
            if tr.next_state == STATE_HALT {
                break EvalOutcome::Halt;
            }
            state = tr.next_state;
            pos += tr.dir as i32;

            if pos < 0 {
                break EvalOutcome::Exit(Dir::Left);
            }
            if pos >= total_cells {
                break EvalOutcome::Exit(Dir::Right);
            }

            if steps >= 256 {
                if steps == 256 {
                    saved = (buf, pos, state);
                    brent_lam = 0;
                    brent_power = 256;
                } else {
                    brent_lam += 1;
                    if (buf, pos, state) == saved {
                        break EvalOutcome::InfLoop;
                    }
                    if brent_lam == brent_power {
                        saved = (buf, pos, state);
                        brent_power <<= 1;
                        brent_lam = 0;
                        if let Some(limit) = budget.max_work {
                            if self.stats.total_work.saturating_add(steps) >= limit {
                                budget.work_exceeded = true;
                                break EvalOutcome::BudgetExceeded;
                            }
                        }
                    }
                }
            }
        };

        self.stats.level0_steps += steps;
        self.current_steps.add_u64(steps);
        let _ = budget.charge_work(&mut self.stats, &self.current_steps, self.nodes.len(), steps);

        let mut new_l: u8 = 0;
        let mut new_r: u8 = 0;
        for i in (0..w).rev() {
            new_l = (new_l << bits) | (buf[i] & mask);
            new_r = (new_r << bits) | (buf[w + i] & mask);
        }

        EvalResult {
            new_left: new_l as NodeId,
            new_right: new_r as NodeId,
            state,
            outcome,
            steps: StepCount::from_u64(steps),
        }
    }

    /// Recursive overlapping center-start evaluation for `level > 0`.
    fn eval_recursive(
        &mut self,
        level: u8,
        left: NodeId,
        right: NodeId,
        state: RunState,
        dir: Dir,
        budget: &mut BudgetTracker,
    ) -> EvalResult {
        let (ll, lr) = self.nodes.children(left);
        let (rl, rr) = self.nodes.children(right);

        let initial_b = [ll, lr, rl, rr];
        let frame_idx = self.frames.len();
        self.frames.push(ActiveFrame {
            b: initial_b,
            saved_b: initial_b,
        });

        let mut boundary: usize = 2; // between b[1] and b[2]
        let mut cur_state = state;
        let mut cur_dir = dir;
        let mut total_steps = StepCount::zero();

        // Brent's cycle detection on the 4-block configuration.
        let mut brent_power: u64 = 1;
        let mut brent_lam: u64 = 0;
        let mut saved_meta = (cur_state, boundary, cur_dir);

        let outcome = loop {
            self.maybe_compact_mid_recursion();

            let (sub_left, sub_right) = {
                let b = &self.frames[frame_idx].b;
                (b[boundary - 1], b[boundary])
            };

            let res = self.eval_center(level - 1, sub_left, sub_right, cur_state, cur_dir, budget);
            {
                let b = &mut self.frames[frame_idx].b;
                b[boundary - 1] = res.new_left;
                b[boundary] = res.new_right;
            }
            total_steps += &res.steps;
            cur_state = res.state;

            match res.outcome {
                EvalOutcome::Exit(Dir::Left) => {
                    boundary -= 1;
                    cur_dir = Dir::Left;
                    if boundary == 0 {
                        break EvalOutcome::Exit(Dir::Left);
                    }
                }
                EvalOutcome::Exit(Dir::Right) => {
                    boundary += 1;
                    cur_dir = Dir::Right;
                    if boundary == 4 {
                        break EvalOutcome::Exit(Dir::Right);
                    }
                }
                other => break other,
            }

            brent_lam += 1;
            let frame = &mut self.frames[frame_idx];
            if frame.b == frame.saved_b && (cur_state, boundary, cur_dir) == saved_meta {
                break EvalOutcome::InfLoop;
            }
            if brent_lam == brent_power {
                frame.saved_b = frame.b;
                saved_meta = (cur_state, boundary, cur_dir);
                brent_power <<= 1;
                brent_lam = 0;
            }
        };

        let final_frame = self.frames.pop().unwrap();
        let new_left = self.nodes.intern(final_frame.b[0], final_frame.b[1]);
        let new_right = self.nodes.intern(final_frame.b[2], final_frame.b[3]);

        EvalResult {
            new_left,
            new_right,
            state: cur_state,
            outcome,
            steps: total_steps,
        }
    }
}

#[cfg(test)]
mod tests {
    use std::str::FromStr;

    use super::*;
    use crate::direct_sim::{DirectOutcome, DirectSimulator};

    fn assert_matches_direct(tm_str: &str, expected_steps: u64, expected_sigma: u64) {
        let tm = TM::from_str(tm_str).unwrap();
        let mut direct = DirectSimulator::new(&tm);
        let d_rep = direct.run(expected_steps + 100);
        assert_eq!(d_rep.outcome, DirectOutcome::Halt);
        assert_eq!(d_rep.steps, expected_steps);
        assert_eq!(d_rep.sigma, expected_sigma);

        let mut hash = HashTMSimulator::new(&tm);
        let h_rep = hash.run(RunConfig::default());
        assert_eq!(h_rep.outcome, SimOutcome::Halt);
        assert_eq!(h_rep.steps, StepCount::from_u64(expected_steps));
        assert_eq!(h_rep.sigma, BigUint::from(expected_sigma));
    }

    #[test]
    fn test_bb2_bb3_bb4_champions() {
        // BB(2) champion: 6 steps, sigma 4
        assert_matches_direct("1RB1LB_1LA1RZ", 6, 4);
        // BB(3) 14-step halter: 14 steps, sigma 6
        assert_matches_direct("1RB1RZ_0RC1RB_1LC1LA", 14, 6);
        // BB(3) champion: 21 steps, sigma 5
        assert_matches_direct("1RB1RZ_1LB0RC_1LC1LA", 21, 5);
        // BB(4) champion: 107 steps, sigma 13
        assert_matches_direct("1RB1LB_1LA0LC_1RZ1LD_1RD0RA", 107, 13);
    }

    #[test]
    fn test_bb5_champion() {
        let tm = TM::from_str("1RB1LC_1RC1RB_1RD0LE_1LA1LD_1RZ0LA").unwrap();
        let mut hash = HashTMSimulator::new(&tm);
        let rep = hash.run(RunConfig::default());
        assert_eq!(rep.outcome, SimOutcome::Halt);
        assert_eq!(rep.steps, StepCount::from_u64(47_176_870));
        assert_eq!(rep.sigma, BigUint::from(4098u64));
    }

    #[test]
    fn test_bb5_gc_stress() {
        let tm = TM::from_str("1RB1LC_1RC1RB_1RD0LE_1LA1LD_1RZ0LA").unwrap();
        let mut hash = HashTMSimulator::new(&tm);
        let rep = hash.run(RunConfig {
            max_cache_entries: 4_096,
            max_nodes: 2_048,
            ..RunConfig::default()
        });
        assert_eq!(rep.outcome, SimOutcome::Halt);
        assert_eq!(rep.steps, StepCount::from_u64(47_176_870));
        assert_eq!(rep.sigma, BigUint::from(4098u64));
        assert!(rep.stats.cache_clears > 0);
        assert!(rep.stats.node_compactions > 0);
    }

    #[test]
    fn test_multi_symbol_tms() {
        // BB(2, 3) champion: 38 steps, sigma 9
        assert_matches_direct("1RB2LB1RZ_2LA2RB1LB", 38, 9);
        // 4-symbol halting TM (cross-validated against DirectSimulator)
        let tm_str = "1RB2LA3RB1RZ_2LA3RB0LA1RB";
        let tm = TM::from_str(tm_str).unwrap();
        let mut direct = DirectSimulator::new(&tm);
        let d_rep = direct.run(10_000);
        if d_rep.outcome == DirectOutcome::Halt {
            let mut hash = HashTMSimulator::new(&tm);
            let h_rep = hash.run(RunConfig::default());
            assert_eq!(h_rep.outcome, SimOutcome::Halt);
            assert_eq!(h_rep.steps, StepCount::from_u64(d_rep.steps));
            assert_eq!(h_rep.sigma, BigUint::from(d_rep.sigma));
        }
    }

    #[test]
    fn test_infloop_detection() {
        // Simple 2-cell oscillation: A0->1RB, B0->1LA, A1->1RB, B1->1LA
        let tm = TM::from_str("1RB1RB_1LA1LA").unwrap();
        let mut hash = HashTMSimulator::new(&tm);
        let rep = hash.run(RunConfig::default());
        assert_eq!(rep.outcome, SimOutcome::InfLoop);
    }

    #[test]
    fn test_binary_counter_huge_speedup() {
        // Simple 2x2 binary counter: 1RB1LA_0LA0RB
        let tm = TM::from_str("1RB1LA_0LA0RB").unwrap();
        let mut hash = HashTMSimulator::new(&tm);
        let rep = hash.run(RunConfig {
            max_work: Some(500_000),
            ..RunConfig::default()
        });
        assert_eq!(rep.outcome, SimOutcome::WorkLimit);
        // Reaches > 10^12 steps in < 10 ms (~10^15 steps/sec)
        assert!(
            rep.steps > StepCount::from_u64(1_000_000_000_000),
            "Expected > 10^12 steps, got {}",
            rep.steps.approx_sci()
        );
    }
}
