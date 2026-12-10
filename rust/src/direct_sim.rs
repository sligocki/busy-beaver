use crate::tm::{Dir, RunState, State, Symbol, Transition, BLANK_SYMBOL, START_STATE, TM};

pub const STATE_HALT: u8 = 255;
pub const STATE_UNDEFINED: u8 = 254;

/// Compact 4-byte transition entry for cache-friendly inner loops.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PackedTrans {
    pub symbol: u8,
    pub dir: i8,        // -1 = Left, +1 = Right
    pub next_state: u8, // 0..253 = RunState, 255 = Halt, 254 = Undefined
}

/// Flattened TM transition table indexed by `state * num_symbols + symbol`.
#[derive(Clone, Debug)]
pub struct FastTM {
    pub num_states: usize,
    pub num_symbols: usize,
    pub table: Vec<PackedTrans>,
}

impl FastTM {
    pub fn from_tm(tm: &TM) -> Self {
        let num_states = tm.num_states();
        let num_symbols = tm.num_symbols();
        assert!(num_states <= 253, "FastTM supports up to 253 states");
        assert!(num_symbols <= 256, "FastTM supports up to 256 symbols");

        let mut table = Vec::with_capacity(num_states * num_symbols);
        for s in 0..num_states {
            for sym in 0..num_symbols {
                let packed = match tm.trans(s as RunState, sym as Symbol) {
                    Transition::UndefinedTrans => PackedTrans {
                        symbol: 0,
                        dir: 0,
                        next_state: STATE_UNDEFINED,
                    },
                    Transition::Transition { symbol, dir, state } => PackedTrans {
                        symbol,
                        dir: match dir {
                            Dir::Left => -1,
                            Dir::Right => 1,
                        },
                        next_state: match state {
                            State::Halt => STATE_HALT,
                            State::Run(ns) => ns,
                        },
                    },
                };
                table.push(packed);
            }
        }
        FastTM {
            num_states,
            num_symbols,
            table,
        }
    }

    #[inline(always)]
    pub fn lookup(&self, state: u8, sym: u8) -> PackedTrans {
        // Safety: state < num_states and sym < num_symbols by construction.
        unsafe { *self.table.get_unchecked(state as usize * self.num_symbols + sym as usize) }
    }

    #[inline(always)]
    pub fn lookup_binary(&self, state: u8, sym: u8) -> PackedTrans {
        unsafe { *self.table.get_unchecked(((state as usize) << 1) | (sym as usize)) }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum DirectOutcome {
    Halt,
    Undefined,
    StepLimit,
}

#[derive(Clone, Debug)]
pub struct DirectReport {
    pub outcome: DirectOutcome,
    pub steps: u64,
    pub sigma: u64,
    pub space: u64,
}

/// Fast direct Turing machine simulator (used as oracle and benchmark baseline).
pub struct DirectSimulator {
    tm: FastTM,
    tape: Vec<u8>,
    pos: usize,
    min_pos: usize,
    max_pos: usize,
    state: u8,
    steps: u64,
}

impl DirectSimulator {
    pub fn new(tm: &TM) -> Self {
        let initial_len = 1024;
        let mid = initial_len / 2;
        DirectSimulator {
            tm: FastTM::from_tm(tm),
            tape: vec![BLANK_SYMBOL; initial_len],
            pos: mid,
            min_pos: mid,
            max_pos: mid,
            state: START_STATE,
            steps: 0,
        }
    }

    fn grow_left(&mut self) {
        let extra = self.tape.len();
        let mut new_tape = vec![BLANK_SYMBOL; extra * 2];
        new_tape[extra..].copy_from_slice(&self.tape);
        self.tape = new_tape;
        self.pos += extra;
        self.min_pos += extra;
        self.max_pos += extra;
    }

    fn grow_right(&mut self) {
        let extra = self.tape.len();
        self.tape.resize(extra * 2, BLANK_SYMBOL);
    }

    pub fn run(&mut self, max_steps: u64) -> DirectReport {
        while self.steps < max_steps {
            let sym = unsafe { *self.tape.get_unchecked(self.pos) };
            let tr = self.tm.lookup(self.state, sym);
            if tr.next_state == STATE_UNDEFINED {
                return self.report(DirectOutcome::Undefined);
            }
            unsafe {
                *self.tape.get_unchecked_mut(self.pos) = tr.symbol;
            }
            if self.pos < self.min_pos {
                self.min_pos = self.pos;
            }
            if self.pos > self.max_pos {
                self.max_pos = self.pos;
            }
            self.steps += 1;
            if tr.next_state == STATE_HALT {
                return self.report(DirectOutcome::Halt);
            }
            self.state = tr.next_state;
            if tr.dir < 0 {
                if self.pos == 0 {
                    self.grow_left();
                }
                self.pos -= 1;
            } else {
                self.pos += 1;
                if self.pos == self.tape.len() {
                    self.grow_right();
                }
            }
        }
        self.report(DirectOutcome::StepLimit)
    }

    fn report(&self, outcome: DirectOutcome) -> DirectReport {
        let sigma = self.tape[self.min_pos..=self.max_pos]
            .iter()
            .filter(|&&s| s != BLANK_SYMBOL)
            .count() as u64;
        let space = (self.max_pos - self.min_pos + 1) as u64;
        DirectReport {
            outcome,
            steps: self.steps,
            sigma,
            space,
        }
    }
}
