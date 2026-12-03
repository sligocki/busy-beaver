#
# Simulator.py
#
"""
Turing Machine Simulator with considerable acceleration due to tape
compression, chain moves and a proof system.
"""

import optparse
import time
from optparse import OptionGroup, OptionParser

import io_pb2
from Algebraic_Expression import Algebraic_Expression
import Exp_Int
from Exp_Int import ExpIntGaveUp
import Features
import Iterated_Expression
from Iterated_Expression import IteratedExprGaveUp
from NatExpr import approx_and_full_str, approx_str, big_interval_str
from Macro import Proof_System, Tape, Turing_Machine
from Macro.Turing_Machine import LEFT, RIGHT


def add_option_group(parser: OptionParser, default_prover_level=None):
  """Add Simulator options group to an OptParser parser object."""
  assert isinstance(parser, OptionParser)

  Turing_Machine.add_option_group(parser)
  if default_prover_level is None:
    default_prover_level = Proof_System.DEFAULT_PROVER_LEVEL
  Proof_System.add_option_group(parser, default_prover_level=default_prover_level)

  group = OptionGroup(parser, "Simulator options")

  group.add_option("--verbose-simulator", action="store_true")
  group.add_option(
    "--no-steps",
    dest="compute_steps",
    action="store_false",
    default=True,
    help="Don't keep track of base step count (can be expensive to calculate especially with recursive proofs).",
  )
  group.add_option("--html-format", action="store_true", help="Print tape in an HTML format.")
  group.add_option(
    "--full-reps",
    action="store_true",
    help="Print full rep counts on tape even for very large reps.",
  )

  parser.add_option_group(group)

  Features.add_option_group(parser)


def create_default_options() -> OptionParser:
  """Returns a set of default options."""
  parser = OptionParser()
  add_option_group(parser)
  options, args = parser.parse_args([])
  return options


class Simulator:
  """Turing machine simulator using chain-tape optimization."""

  def __init__(
    self,
    machine: Turing_Machine.Turing_Machine,
    options: optparse.Values,
    verbose_prefix: str = "",
    init_tape: bool = True,
    is_base_simulator: bool = True,
  ):
    assert isinstance(options, optparse.Values)

    self.machine = machine
    self.options = options
    self.verbose = options.verbose_simulator
    self.verbose_prefix = verbose_prefix
    # True for normal Simulators. False for those run inside of a Proof_System.
    self.is_base_simulator = is_base_simulator
    if is_base_simulator:
      Iterated_Expression.ALLOW_MOD_ITERATED = bool(getattr(options, "mod_iterated", False))
      Exp_Int.ALLOW_ADD = bool(getattr(options, "expint_add", True))
      Exp_Int.ALLOW_MUL = bool(getattr(options, "expint_mul", True))
    self.compute_steps = options.compute_steps
    self.use_big_interval = getattr(options, "big_interval", True)

    self.state = machine.init_state
    self.dir = machine.init_dir

    # Init tape and prover (if needed).
    if init_tape:
      self.tape = Tape.Chain_Tape()
      self.tape.init(self.machine.init_symbol, self.machine.init_dir, options)
    if options.prover_level >= Proof_System.ProverLevel.BASE:
      self.prover = Proof_System.Proof_System(
        machine=self.machine,
        options=options,
        verbose_prefix=self.verbose_prefix + "  ",
      )
    else:
      self.prover = None  # We will run the simulation without a proof system.

    # Operation state (e.g. running, halted, proven-infinite, ...)
    self.op_state = Turing_Machine.RUNNING
    self.op_details = ()

    # Optional tracking of untouched prefix lengths on each side of the tape
    # (used by Proof_System.prove_rule).
    self.min_untouched_prefix = None
    self.only_record_configs = (
      is_base_simulator and bool(self.prover) and getattr(options, "only_record_configs", False)
    )
    self.on_record_span = None
    self._cur_tape_size = self.tape.get_macro_size() if init_tape else 0
    self._max_tape_size = self._cur_tape_size
    self._max_effective_tape_size = (self._cur_tape_size + self._backsymbol_extra()) if init_tape else 0
    self._last_step_was_record = False

    # Stats
    self.start_time = time.time()
    self.num_loops = 0
    self.num_macro_moves = 0
    self.num_chain_moves = 0
    self.num_rule_moves = 0
    if self.compute_steps:
      self.step_num = 0
      self.old_step_num = 0
      self.steps_from_macro = 0
      self.steps_from_chain = 0
      self.steps_from_rule = 0
      # Last step that we visited each state.
      self.states_last_seen = {}
    else:
      self.cancel_step_counting()

  def cancel_step_counting(self):
    self.compute_steps = False
    self.options.compute_steps = False
    self.step_num = None
    self.old_step_num = None
    self.steps_from_macro = None
    self.steps_from_chain = None
    self.steps_from_rule = None
    self.states_last_seen = None
    if self.prover:
      self.prover.compute_steps = False

  def run(self, steps):
    self.seek(self.step_num + steps)

  def seek(self, cutoff):
    """Run until we've reached (exceeded) step n."""
    assert self.compute_steps, "Cannot seek by steps if compute_steps is False"
    while self.step_num < cutoff and self.op_state == Turing_Machine.RUNNING:
      self.step()

  @property
  def total_loops(self) -> int:
    """Total simulation loops including proof-system and macro-table evaluation loops."""
    return self.num_loops + (self.prover.num_loops if self.prover else 0) + self.machine.total_eval_loops

  def loop_run(self, loops, max_loops=None):
    """Loop through the step algorithm until total_loops advances by `loops`."""
    self.loop_seek(self.total_loops + loops, max_loops=max_loops or 0)

  def loop_seek(self, cutoff, max_loops=None):
    effective_max = cutoff if max_loops is None else max_loops
    while self.total_loops < cutoff and self.op_state == Turing_Machine.RUNNING:
      self.step(max_loops=effective_max)

  def init_touch_tracking(self):
    """Initialize tracking of the untouched tape prefix on each side."""
    self.min_untouched_prefix = {
      LEFT: len(self.tape.tape[LEFT]),
      RIGHT: len(self.tape.tape[RIGHT]),
    }

  def step(self, max_loops=None):
    """Perform an atomic transition or chain step."""
    if self.op_state != Turing_Machine.RUNNING:
      return

    try:
      self._step(max_loops=max_loops)
    except (ExpIntGaveUp, IteratedExprGaveUp) as e:
      self.op_state = Turing_Machine.EXPRESSION_TOO_COMPLEX
      self.op_details = (str(e),)
      self.verbose_print()

  def _backsymbol_extra(self) -> int:
    if not hasattr(self.state, "back_symbol"):
      return 0
    back_half = self.tape.tape[not self.dir]
    if len(back_half) == 1 and self.state.back_symbol == back_half[0].symbol:
      return 0
    return 1

  def _update_tape_size_record(self, delta=None, recompute=False):
    """Update tracked finite macro cell count and flag new record-breaking sizes."""
    if not self.is_base_simulator:
      return
    if recompute:
      new_size = self.tape.get_macro_size()
      grew = new_size > self._cur_tape_size
      self._cur_tape_size = new_size
    elif delta is not None:
      if delta:
        try:
          self._cur_tape_size += delta
        except ExpIntGaveUp:
          self._cur_tape_size = self.tape.get_macro_size()
      grew = delta > 0
    else:
      return
    if grew and self._cur_tape_size > self._max_tape_size:
      self._max_tape_size = self._cur_tape_size
      if self.only_record_configs:
        self._last_step_was_record = True
    if grew or self._max_effective_tape_size == 0:
      eff_size = self._cur_tape_size + self._backsymbol_extra()
      if eff_size > self._max_effective_tape_size:
        self._max_effective_tape_size = eff_size
        if self.on_record_span is not None:
          self.on_record_span(self)

  def _step(self, max_loops=None):
    if self.compute_steps:
      self.old_step_num = self.step_num
    # Note: We increment the number of loops early to take care of all the
    # places step() could early-return.
    self.num_loops += 1
    if self.prover:
      allow_log = self._last_step_was_record if self.only_record_configs else True
      self._last_step_was_record = False
      remaining_loops = max(0, max_loops - self.total_loops) if max_loops else None
      # Log the configuration in the prover and apply rule if possible.
      prover_result = self.prover.log_and_apply(
        self.tape, self.state, self.num_loops - 1, remaining_loops=remaining_loops, allow_log=allow_log
      )

      # Proof system says that machine will repeat forever
      if prover_result.condition == Proof_System.INF_REPEAT:
        self.op_state = Turing_Machine.INF_REPEAT
        self.inf_reason = io_pb2.INF_PROOF_SYSTEM
        if prover_result.states_last_seen:
          self.inf_recur_states = list(prover_result.states_last_seen.keys())
        else:
          self.inf_recur_states = None
        self.verbose_print()
        return
      elif prover_result.condition == Proof_System.OVER_LOOPS:
        self.op_state = Turing_Machine.OVER_LOOPS
        self.op_details = (prover_result.delta_loop, prover_result.remaining_loops)
        self.verbose_print()
        return
      # Proof system says that we can apply a rule
      elif prover_result.condition == Proof_System.APPLY_RULE:
        if self.is_base_simulator and prover_result.states_last_seen:
          assert not isinstance(
            list(prover_result.states_last_seen.values())[0],
            Algebraic_Expression,
          ), prover_result.states_last_seen

        if self.min_untouched_prefix is not None:
          if prover_result.left_dist is None or prover_result.right_dist is None:
            self.min_untouched_prefix[LEFT] = 0
            self.min_untouched_prefix[RIGHT] = 0
          else:
            self.min_untouched_prefix[LEFT] = min(
              self.min_untouched_prefix[LEFT],
              len(self.tape.tape[LEFT]) - prover_result.left_dist,
            )
            self.min_untouched_prefix[RIGHT] = min(
              self.min_untouched_prefix[RIGHT],
              len(self.tape.tape[RIGHT]) - prover_result.right_dist,
            )

        self.tape = prover_result.new_tape
        self._update_tape_size_record(recompute=True)
        self.num_rule_moves += 1
        if prover_result.num_base_steps is None:
          self.cancel_step_counting()
        if self.compute_steps:
          if self.states_last_seen is not None and prover_result.states_last_seen:
            for (
              state,
              prover_last_seen,
            ) in prover_result.states_last_seen.items():
              self.states_last_seen[state] = self.step_num + prover_last_seen
          else:
            # Cancel self.states_last_seen if we hit a rule that doesn't support it.
            self.states_last_seen = None
          self.step_num += prover_result.num_base_steps
          self.steps_from_rule += prover_result.num_base_steps
        self.verbose_print()
        return
    # Get current symbol
    cur_symbol = self.tape.get_top_symbol()
    # Lookup TM transition rule (sharing remaining loop budget with macro-table evaluation)
    loop_budget = max(0, max_loops - self.total_loops) if max_loops else None
    trans = self.machine.get_trans_object(cur_symbol, self.state, self.dir, loop_budget=loop_budget)
    self.op_state = trans.condition
    self.op_details = trans.condition_details
    # Apply transition
    if self.op_state == Turing_Machine.INF_REPEAT:
      self.inf_reason = io_pb2.INF_MACRO_STEP
      # TODO(shawn): This is not 100% accurate. We should only ignore states involved\
      # in the repeat-in-place, but trans.states_last_seen could include some states before the repeat.
      self.inf_recur_states = list(trans.states_last_seen.keys())
    # Chain move
    elif trans.state_out == self.state and trans.dir_out == self.dir and self.op_state == Turing_Machine.RUNNING:
      if self.min_untouched_prefix is not None:
        self.min_untouched_prefix[self.dir] = min(
          self.min_untouched_prefix[self.dir],
          len(self.tape.tape[self.dir]) - 1,
        )
      if self.is_base_simulator:
        dest_top = self.tape.tape[not self.dir][-1]
        absorbed_to_inf = dest_top.num.is_inf and trans.symbol_out == dest_top.symbol
      num_reps = self.tape.apply_chain_move(trans.symbol_out)
      if num_reps.is_inf:
        self.op_state = Turing_Machine.INF_REPEAT
        self.inf_reason = io_pb2.INF_CHAIN_STEP
        self.inf_recur_states = list(trans.states_last_seen.keys())
        return
      if self.is_base_simulator and absorbed_to_inf:
        self._update_tape_size_record(delta=-num_reps)
      if self.min_untouched_prefix is not None:
        back_dir = Turing_Machine.other_dir(self.dir)
        self.min_untouched_prefix[back_dir] = min(
          self.min_untouched_prefix[back_dir],
          len(self.tape.tape[back_dir]) - 1,
        )
      # Don't need to change state or direction
      self.num_chain_moves += 1
      if self.compute_steps:
        if self.states_last_seen is not None:
          for state, trans_last_seen in trans.states_last_seen.items():
            self.states_last_seen[state] = (
              # Within the last iteration of the chain step.
              self.step_num + trans.num_base_steps * (num_reps - 1) + trans_last_seen
            )
        self.step_num += trans.num_base_steps * num_reps
        self.steps_from_chain += trans.num_base_steps * num_reps
    # Simple move
    elif self.op_state in (Turing_Machine.RUNNING, Turing_Machine.HALT, Turing_Machine.UNDEFINED):
      if self.min_untouched_prefix is not None:
        self.min_untouched_prefix[self.dir] = min(
          self.min_untouched_prefix[self.dir],
          len(self.tape.tape[self.dir]) - 1,
        )
      if self.is_base_simulator:
        pop_inf = self.tape.tape[self.dir][-1].num.is_inf
        dest_top = self.tape.tape[not trans.dir_out][-1]
        push_inf = dest_top.num.is_inf and trans.symbol_out == dest_top.symbol
        size_delta = int(pop_inf) - int(push_inf)
      self.tape.apply_single_move(trans.symbol_out, trans.dir_out)
      self.state = trans.state_out
      self.dir = trans.dir_out
      if self.is_base_simulator and (size_delta or self._max_effective_tape_size == 0):
        self._update_tape_size_record(delta=size_delta)
      if self.min_untouched_prefix is not None:
        back_dir = Turing_Machine.other_dir(self.dir)
        self.min_untouched_prefix[back_dir] = min(
          self.min_untouched_prefix[back_dir],
          len(self.tape.tape[back_dir]) - 1,
        )
      self.num_macro_moves += 1
      if self.compute_steps:
        if self.states_last_seen is not None:
          for state, trans_last_seen in trans.states_last_seen.items():
            self.states_last_seen[state] = self.step_num + trans_last_seen
        self.step_num += trans.num_base_steps
        self.steps_from_macro += trans.num_base_steps
    if self.op_state != Turing_Machine.UNDEFINED:
      self.verbose_print()

  def get_nonzeros(self):
    """Get Busy Beaver score, number of non-zero symbols on tape."""
    return self.tape.get_nonzeros(self.machine.eval_symbol, self.machine.eval_state(self.state))

  def get_span(self):
    """Get number of symbols from the first non-zero to the last."""
    return self.tape.get_span(self.machine, self.state)

  def get_max_span(self):
    """Get maximum base-symbol tape span reached during simulation."""
    return Turing_Machine.block_size(self.machine.init_symbol) * self._max_effective_tape_size

  def print_self(self):
    self.print_steps()
    print("Elapsed time:", time.time() - self.start_time)
    print(self.tape.print_with_state(self.state, use_big_interval=self.use_big_interval))
    print("Num Nonzeros:", approx_and_full_str(self.get_nonzeros(), use_big_interval=self.use_big_interval))
    print("Span:", approx_and_full_str(self.get_span(), use_big_interval=self.use_big_interval))

  def print_steps(self):
    print()
    print("         Steps:                     Times Applied:")
    print(template("Total:", self.step_num, self.total_loops, use_big_interval=self.use_big_interval))
    if self.prover:
      print(template("Outer:", None, self.num_loops, use_big_interval=self.use_big_interval))
      print(template("Prover:", None, self.prover.num_loops, use_big_interval=self.use_big_interval))
    print(template("Base:", None, self.machine.total_eval_loops, use_big_interval=self.use_big_interval))
    print(template("Macro:", self.steps_from_macro, self.num_macro_moves, use_big_interval=self.use_big_interval))
    print(template("Chain:", self.steps_from_chain, self.num_chain_moves, use_big_interval=self.use_big_interval))
    if self.prover:
      print(template("Rule:", self.steps_from_rule, self.num_rule_moves, use_big_interval=self.use_big_interval))
      print("Rules proven:", self.prover.num_rules)
      for level in sorted(self.prover.num_rules_by_level):
        print(f"  Level {level} rules:", self.prover.num_rules_by_level[level])
      if self.prover.num_meta_diff_rules:
        print("  Meta diff rules (depth > 1):", self.prover.num_meta_diff_rules)
      print("Iterated rules proven:", self.prover.num_linear_rules)
      print("Collatz rules:", self.prover.num_collatz_rules)
      if self.prover.num_duplicate_rules:
        print("Duplicate rules:", self.prover.num_duplicate_rules)
      print("Failed proofs:", self.prover.num_failed_proofs)
      print(f"Prover num past configs: {len(self.prover.past_configs):_}")
    print("Tape copies:", Tape.Chain_Tape.num_copies)

  def verbose_print(self):
    if self.verbose:
      if self.options.html_format:
        print(
          "%s %10s: %s<br>"
          % (
            self.verbose_prefix,
            self.step_num,
            self.tape.print_with_state(self.state, use_big_interval=self.use_big_interval),
          )
        )
      else:
        print(
          "%s %6d  %s"
          % (
            self.verbose_prefix,
            self.num_loops,
            self.tape.print_with_state(self.state, use_big_interval=self.use_big_interval),
          ),
          end=" ",
        )
        if self.compute_steps:
          print("(%s, %s)" % (self.step_num - self.old_step_num, self.step_num))
        else:
          print()


def template(title, steps, loops, use_big_interval=True):
  """Pretty print row of the steps table."""
  if steps is not None:
    steps_str = big_interval_str(steps) if use_big_interval else approx_str(steps)
  else:
    steps_str = "N/A"
  return "%-8s %-20s %20d" % (title, steps_str, loops)
