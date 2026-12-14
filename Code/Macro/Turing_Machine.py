"""
Abstract Turing Machine model with basic NxM TM and Macro-Machine derivatives
"""

from __future__ import annotations

import dataclasses
import string
from dataclasses import dataclass
from functools import total_ordering
from optparse import OptionGroup, OptionParser
from typing import Any

from Time_Limit import TimeLimit


def add_option_group(parser):
  """Add Turing_Machine options group to an OptParser parser object."""
  assert isinstance(parser, OptionParser)

  group = OptionGroup(parser, "Macro Machine options")

  group.add_option(
    "-n",
    "--block-size",
    type=int,
    metavar="SIZE",
    help="Block size to use in macro machine simulator (default is to guess with the block_finder algorithm).",
  )
  group.add_option(
    "-b",
    "--no-backsymbol",
    dest="backsymbol",
    action="store_false",
    default=True,
    help="Turn OFF backsymbol macro machine.",
  )
  group.add_option(
    "--dynamic-max-block-size",
    type=int,
    default=8,
    metavar="SIZE",
    help="Maximum block length for dynamic block size tape encoding (-F dynamic-blocks). [Default: %default]",
  )

  parser.add_option_group(group)


# Some type aliases
Symbol = int
Dir = int
Run_Condition = str

LEFT: Dir = 0
RIGHT: Dir = 1
STAY: Dir = 2

# Return Conditions:
RUNNING = "Running"  # Machine still running normally
HALT = "Halt"  # Machine halts in or directly after move
INF_REPEAT = "Inf_Repeat"  # Machine proven not to halt within move
UNDEFINED = "Undefined"  # Machine encountered undefined transition
TIME_OUT = "Time_Out"  # Machine ran over time limit
OVER_LOOPS = "Over_Loops"  # Machine reached maximum allowed simulation loops
EXPRESSION_TOO_COMPLEX = "Expression_Too_Complex"  # Machine expression became too complex (e.g. ExpInt too deep)


def other_dir(dir: Dir) -> Dir:
  if dir == LEFT:
    return RIGHT
  else:
    assert dir == RIGHT, dir
    return LEFT


def state_to_str(state: int) -> str:
  """Convert 0-indexed state integer to bijective base-26 string (A..Z, AA..ZZ, etc.)."""
  assert state >= 0, state
  n = state + 1
  chars = []
  while n > 0:
    n -= 1
    chars.append(chr(ord("A") + (n % 26)))
    n //= 26
  return "".join(reversed(chars))


def str_to_state(s: str) -> int:
  """Convert bijective base-26 string (A..Z, AA..ZZ, etc.) to 0-indexed integer."""
  n = 0
  for ch in s:
    n = n * 26 + (ord(ch) - ord("A") + 1)
  return n - 1


def halt_state_str(num_states: int) -> str:
  """Shortest string of 'Z's representing a halt state (value >= num_states)."""
  k = 1
  while str_to_state("Z" * k) < num_states:
    k += 1
  return "Z" * k


def block_size(symbol) -> int:
  if isinstance(symbol, Symbol):
    return 1
  return symbol.block_size()


@dataclass(frozen=True)
class Transition:
  """Class representing the result of a transition."""

  condition: Run_Condition
  symbol_out: Any
  state_out: Any
  dir_out: Dir
  num_base_steps: int
  states_last_seen: dict
  condition_details: tuple = tuple()

  def replace(self, **kws) -> Transition:
    """Return copy of object with some fields updated."""
    return dataclasses.replace(self, **kws)

  # TODO: Deprecate
  def to_legacy_tuple(self) -> tuple[tuple, tuple, int]:
    """Return legacy tuple-form of transition."""
    return (
      (self.condition,) + self.condition_details,
      (self.symbol_out, self.state_out, self.dir_out),
      self.num_base_steps,
    )

  def to_ttable_str(self, num_states: int | None = None) -> str:
    if self.condition == UNDEFINED:
      return "---"
    else:
      symbol = str(self.symbol_out)
      dir = "LRS"[self.dir_out]
      if self.condition == HALT:
        state = halt_state_str(num_states if num_states is not None else 0)
      else:
        state = state_to_str(self.state_out)
      return f"{symbol}{dir}{state}"

  def equals(self, other):
    # Note: We ignore metadata fields (num_base_steps, etc). This probably only
    # makes sense for use with Simple_Machines where those are trivial.
    return (
      self.condition == other.condition
      and self.symbol_out == other.symbol_out
      and self.state_out == other.state_out
      and self.dir_out == other.dir_out
    )


def sim_limited(
  tm,
  state,
  start_tape,
  pos: int,
  dir: Dir,
  loop_budget: int | None = None,
) -> tuple[Transition, int]:
  """Simulate TM on a limited tape segment.
  Can detect HALT and INF_REPEAT. Used by Macro Machines.

  Returns `(transition, num_loops)` where `num_loops` is the number of steps
  simulated directly by this call (excluding any inner macro-machine eval loops).
  """
  # num_base_steps in the bottom level Simple_Machine.
  num_base_steps = 0
  # num_loops is the # steps simulated in this function.
  num_loops = 0
  start_inner_loops = tm.total_eval_loops
  tape = list(start_tape)
  states_last_seen = {}

  # Once we run long enough use this to detect repeat-in-place.
  # If `old_config` is ever repeated, we know it will repeat forever.
  # Format: (state, dir, pos, tape)
  old_config = None
  # Arbitrarily start looking for repeats after ~100 steps (~0.1ms).
  next_config_save = 128

  # Simulate Machine on macro symbol
  while True:
    if tm.time_limit.timed_out:
      condition = TIME_OUT
      condition_details = (pos,)
      break

    used_loops = num_loops + (tm.total_eval_loops - start_inner_loops)
    if loop_budget is not None and used_loops >= loop_budget:
      condition = OVER_LOOPS
      condition_details = (used_loops,)
      break

    child_budget = None if loop_budget is None else loop_budget - used_loops
    symbol = tape[pos]
    trans = tm.get_trans_object(symbol, state, dir, loop_budget=child_budget)
    for s, base_last_seen in trans.states_last_seen.items():
      states_last_seen[s] = num_base_steps + base_last_seen
    num_base_steps += trans.num_base_steps
    num_loops += 1

    if trans.condition in (OVER_LOOPS, TIME_OUT):
      # Inner macro machine hit a budget/timeout before producing a valid move.
      condition = trans.condition
      condition_details = trans.condition_details
      break

    tape[pos] = trans.symbol_out
    state = trans.state_out
    dir = trans.dir_out
    if dir == RIGHT:
      pos += 1
    elif dir == LEFT:
      pos -= 1

    if (state, dir, pos, tape) == old_config:
      # Found a repeated config.
      condition = INF_REPEAT
      condition_details = (pos,)
      break
    if num_loops >= next_config_save:
      # Brent's algorithm for loop detection:
      #   At various checkpoints we update old_config.
      #   With the exponential growth of next_config_save we guarantee that for
      #   any repeat which starts at `init_time` and has period `period`
      #   we'll detect the repeat by step `2 * max(init_time, period)`.
      old_config = (state, dir, pos, list(tape))
      next_config_save *= 2

    if trans.condition != RUNNING:
      # Base machine stopped running (HALT, INF_REPEAT, etc.)
      condition = trans.condition
      condition_details = tuple(trans.condition_details) + (pos,)
      break

    if not (0 <= pos < len(tape)):
      # We ran off one end of the macro symbol. We're done.
      condition = RUNNING
      condition_details = tuple()
      break

    used_loops = num_loops + (tm.total_eval_loops - start_inner_loops)
    if loop_budget is not None and used_loops >= loop_budget:
      condition = OVER_LOOPS
      condition_details = (used_loops,)
      break

  return (
    Transition(
      condition=condition,
      condition_details=condition_details,
      # NOTE: We return the tape as `symbol_out` which is roughly right for
      # Block_Macro_Machine, but Backsymbol_Macro_Machine will need to modify
      # this and state_out.
      symbol_out=tape,
      state_out=state,
      dir_out=dir,
      num_base_steps=num_base_steps,
      states_last_seen=states_last_seen,
    ),
    num_loops,
  )


class Turing_Machine:
  """
  Abstract base for all specific Turing Machines

  Derived classes should define:
    Function: get_trans_object, eval_symbol, eval_state
    Constants: init_symbol, init_state, and init_dir, num_states, num_symbols
  """

  @property
  def total_eval_loops(self) -> int:
    return 0

  # TODO: Deprecate
  def get_transition(self, symbol_in, state_in, dir_in):
    """Returns legacy tuple for now."""
    return self.get_trans_object(symbol_in, state_in, dir_in).to_legacy_tuple()

  def get_trans_object(self, symbol_in, state_in, dir_in, loop_budget=None) -> Transition:
    """Returns Transition object."""
    return NotImplemented

  def list_base_states(self):
    return NotImplemented


# Characters to use for states (end in "Z" so that halt is Z)
STATES = string.ascii_uppercase + string.ascii_lowercase + string.digits + "!@#$%^&*" + "Z"
SYMBOLS = string.digits + "-"
DIRS = "LRS-"


class Simple_Machine_State(int):
  """Wrapper provides a pretty-printer for a Turing machine's integer state."""

  def print_with_dir(self, dir):
    return self.__str__()

  def __str__(self):
    if self < 0:
      return "Z"
    return state_to_str(self)

  def __repr__(self):
    return self.__str__()


class Simple_Machine(Turing_Machine):
  """The most general Turing Machine based off of a transition table"""

  def __init__(self, ttable, states, symbols) -> None:
    self.trans_table = ttable
    self.states = states
    self.symbols = symbols

    self.num_states = len(self.states)
    self.num_symbols = len(self.symbols)

    self.init_symbol = 0
    self.init_dir = RIGHT
    self.init_state = Simple_Machine_State(0)
    self.time_limit = TimeLimit()

  def get_trans_object(self, symbol_in, state_in, dir_in=None, loop_budget=None) -> Transition:
    # Note: Simple_Machine ignores dir_in.
    return self.trans_table[state_in][symbol_in]

  def ttable_str(self) -> str:
    row_strs = []
    for row in self.trans_table:
      row_strs.append("".join(trans.to_ttable_str(self.num_states) for trans in row))
    return "_".join(row_strs)

  def eval_symbol(self, symbol):
    if symbol != self.init_symbol:
      return 1
    else:
      return 0

  def eval_state(self, state):
    return 0

  def list_base_states(self):
    return list(range(self.num_states))


def tm_from_quintuples(quints, states, symbols) -> Simple_Machine:
  # Set all defined transitions.
  ttable = [[None for _ in symbols] for _ in states]
  for state_in, symbol_in, symbol_out, dir_out, state_out in quints:
    if symbol_out is not None:
      # Convert all into integers
      state_in = states.index(state_in)
      symbol_in = symbols.index(symbol_in)
      symbol_out = symbols.index(symbol_out)

      if state_out == -1:
        condition = HALT
        condition_details = ((symbol_in, state_in),)
      else:
        condition = RUNNING
        condition_details = tuple()
        state_out = states.index(state_out)

      ttable[state_in][symbol_in] = Transition(
        condition=condition,
        condition_details=condition_details,
        symbol_out=symbol_out,
        state_out=Simple_Machine_State(state_out),
        dir_out=dir_out,
        # For base TMs, single trans is always 1 step and only uses one state.
        num_base_steps=1,
        states_last_seen={state_in: 0},
      )

  # Define "undefined" transitions (with metadata).
  for state_in in range(len(states)):
    for symbol_in in range(len(symbols)):
      if not ttable[state_in][symbol_in]:
        ttable[state_in][symbol_in] = Transition(
          condition=UNDEFINED,
          condition_details=((symbol_in, state_in),),
          # Make all undefined transitions act like the default halt trans: 1RH
          symbol_out=1,
          state_out=Simple_Machine_State(-1),
          dir_out=RIGHT,
          # For base TMs, single trans is always 1 step and only uses one state.
          num_base_steps=1,
          states_last_seen={state_in: 0},
        )

  return Simple_Machine(ttable, states, symbols)


class Macro_Machine(Turing_Machine):
  pass


class Block_Symbol(tuple):
  """Wrapper for block symbols that defines a concise-printer."""

  def block_size(self) -> int:
    return sum(block_size(x) for x in self)

  def __repr__(self):
    # TODO: this assumes single digit sub-symbols
    return "".join(str(x) for x in self)


class OffsetStartState:
  """
  Dummy initial state for running block size with an offset (starting in
  the middle of a symbol).
  """

  def __init__(self, state, offset):
    self.state = state
    self.offset = offset


class Tape_Head_Symbol:
  """Wrapper for block symbols where the head is embedded inside."""

  is_embedded = True

  def __init__(self, tup, state, dir, pos):
    self.tup = tup
    self.state = state
    self.dir = dir
    self.pos = pos

  def block_size(self) -> int:
    return sum(block_size(x) for x in self.tup)

  def __iter__(self):
    return iter(self.tup)

  def __len__(self):
    return len(self.tup)

  def __getitem__(self, i):
    return self.tup[i]

  def to_string(self):
    left = "".join(str(x) for x in self.tup[: self.pos])
    right = "".join(str(x) for x in self.tup[self.pos :])
    if hasattr(self.state, "print_with_dir"):
      state_str = self.state.print_with_dir(self.dir)
    else:
      state_str = str(self.state)
    if getattr(self.state, "is_embedded_in_tape", False):
      return " ".join(filter(None, [left, state_str, right]))
    elif self.dir == RIGHT:
      # Clean up extra spaces if left or right are empty
      return " ".join(filter(None, [left, "%s>" % state_str, right]))
    else:
      return " ".join(filter(None, [left, "<%s" % state_str, right]))

  def __repr__(self):
    return self.to_string()

  def __eq__(self, other):
    return (
      type(self) is type(other)
      and self.tup == other.tup
      and self.state == other.state
      and self.dir == other.dir
      and self.pos == other.pos
    )

  def __hash__(self):
    return hash((self.tup, self.state, self.dir, self.pos))


class Hidden_State:
  is_embedded_in_tape = True

  def print_with_dir(self, dir):
    return ""


class Block_Macro_Machine(Macro_Machine):
  """A derivative Turing Machine which simulates another machine clumping k-symbols together into a block-symbol"""

  MAX_TTABLE_CELLS = 100000

  def __init__(self, base_machine, block_size, offset=None):
    assert block_size > 0
    self.block_size = block_size
    self.base_machine = base_machine
    self.num_states = base_machine.num_states
    self.num_symbols = base_machine.num_symbols**block_size
    # A lazy evaluation hashed macro transition table
    self.trans_table = {}
    self.init_dir = base_machine.init_dir
    # initial symbol is (0, 0, 0, ..., 0) not just 0
    self.init_symbol = Block_Symbol((base_machine.init_symbol,) * block_size)

    if offset:
      assert 0 < offset < block_size, offset
      self.init_state = OffsetStartState(base_machine.init_state, offset)
    else:
      self.init_state = base_machine.init_state

    # Maximum number of base-steps per macro-step evaluation w/o repeat
    # #positions (within block) * #states * #macro_symbols (base symbols ** block_size)
    self.max_steps = block_size * self.num_states * self.num_symbols
    self.max_cells = Block_Macro_Machine.MAX_TTABLE_CELLS
    self.time_limit = base_machine.time_limit
    self.num_eval_loops = 0

  @property
  def total_eval_loops(self) -> int:
    return self.num_eval_loops + self.base_machine.total_eval_loops

  def eval_symbol(self, macro_symbol):
    return sum(map(self.base_machine.eval_symbol, macro_symbol))

  def eval_state(self, state):
    return self.base_machine.eval_state(state)

  def list_base_states(self):
    return self.base_machine.list_base_states()

  def get_trans_object(self, *args, loop_budget=None) -> Transition:
    if args not in self.trans_table:
      if len(self.trans_table) >= self.max_cells:
        self.trans_table.clear()
      trans = self.eval_trans(*args, loop_budget=loop_budget)
      if trans.condition not in (OVER_LOOPS, TIME_OUT):
        self.trans_table[args] = trans
      return trans
    return self.trans_table[args]

  def eval_trans(self, macro_symbol_in, macro_state_in, macro_dir_in, loop_budget=None):
    # One-off check for dealing with initial offset.
    if isinstance(macro_state_in, OffsetStartState):
      pos = macro_state_in.offset
      macro_state_in = macro_state_in.state

    elif macro_dir_in == RIGHT:
      pos = 0
    else:
      assert macro_dir_in == LEFT, macro_dir_in
      pos = self.block_size - 1

    trans, eval_loops = sim_limited(
      self.base_machine,
      state=macro_state_in,
      dir=macro_dir_in,
      start_tape=macro_symbol_in,
      pos=pos,
      loop_budget=loop_budget,
    )
    self.num_eval_loops += eval_loops

    # Convert symbol into the correct format.
    if trans.condition != RUNNING:
      pos = trans.condition_details[-1] if trans.condition_details else pos
      symbol_out = Tape_Head_Symbol(trans.symbol_out, trans.state_out, trans.dir_out, pos)
      state_out = Hidden_State()
      return trans.replace(symbol_out=symbol_out, state_out=state_out)
    else:
      return trans.replace(symbol_out=Block_Symbol(trans.symbol_out))


class Variable_Block_Macro_Machine(Macro_Machine):
  """A derivative Turing Machine that simulates variable-length Block_Symbol blocks."""

  MAX_TTABLE_CELLS = 100000

  def __init__(self, base_machine, max_block_size: int = 8):
    assert max_block_size > 0, max_block_size
    self.max_block_size = max_block_size
    self.base_machine = base_machine
    self.num_states = base_machine.num_states
    self.num_symbols = base_machine.num_symbols
    self.trans_table = {}
    self.init_dir = base_machine.init_dir
    self.init_symbol = Block_Symbol((base_machine.init_symbol,))
    self.init_state = base_machine.init_state
    self.max_cells = Variable_Block_Macro_Machine.MAX_TTABLE_CELLS
    self.time_limit = base_machine.time_limit
    self.num_eval_loops = 0

  @property
  def total_eval_loops(self) -> int:
    return self.num_eval_loops + self.base_machine.total_eval_loops

  def eval_symbol(self, macro_symbol):
    return sum(map(self.base_machine.eval_symbol, macro_symbol))

  def eval_state(self, state):
    return self.base_machine.eval_state(state)

  def list_base_states(self):
    return self.base_machine.list_base_states()

  def get_trans_object(self, *args, loop_budget=None) -> Transition:
    if args not in self.trans_table:
      if len(self.trans_table) >= self.max_cells:
        self.trans_table.clear()
      trans = self.eval_trans(*args, loop_budget=loop_budget)
      if trans.condition not in (OVER_LOOPS, TIME_OUT):
        self.trans_table[args] = trans
      return trans
    return self.trans_table[args]

  def eval_trans(self, macro_symbol_in, macro_state_in, macro_dir_in, loop_budget=None):
    if macro_dir_in == RIGHT:
      pos = 0
    else:
      assert macro_dir_in == LEFT, macro_dir_in
      pos = len(macro_symbol_in) - 1

    trans, eval_loops = sim_limited(
      self.base_machine,
      state=macro_state_in,
      dir=macro_dir_in,
      start_tape=macro_symbol_in,
      pos=pos,
      loop_budget=loop_budget,
    )
    self.num_eval_loops += eval_loops

    if trans.condition != RUNNING:
      pos = trans.condition_details[-1] if trans.condition_details else pos
      symbol_out = Tape_Head_Symbol(trans.symbol_out, trans.state_out, trans.dir_out, pos)
      state_out = Hidden_State()
      return trans.replace(symbol_out=symbol_out, state_out=state_out)
    else:
      return trans.replace(symbol_out=Block_Symbol(trans.symbol_out))


def variable_block_max_size(machine) -> int | None:
  """Return `max_block_size` if `machine` wraps a Variable_Block_Macro_Machine, else None."""
  cur = machine
  while cur is not None:
    if isinstance(cur, Variable_Block_Macro_Machine):
      return cur.max_block_size
    cur = getattr(cur, "base_machine", None)
  return None


@total_ordering
class Backsymbol_Macro_Machine_State:
  __slots__ = ("base_state", "back_symbol", "_hash")

  def __init__(self, base_state, back_symbol):
    assert isinstance(base_state, (Simple_Machine_State, OffsetStartState, Hidden_State)), base_state
    self.base_state = base_state
    self.back_symbol = back_symbol
    self._hash = None

  @property
  def is_embedded_in_tape(self):
    return hasattr(self.back_symbol, "is_embedded") or getattr(self.base_state, "is_embedded_in_tape", False)

  def print_with_dir(self, dir):
    if hasattr(self.back_symbol, "is_embedded"):
      return self.back_symbol.to_string()

    if getattr(self.base_state, "is_embedded_in_tape", False):
      return str(self.back_symbol)

    if dir == LEFT:
      return "%s (%s)" % (self.base_state.print_with_dir(dir), self.back_symbol)
    else:
      return "(%s) %s" % (self.back_symbol, self.base_state.print_with_dir(dir))

  def __repr__(self):
    return "(%s,%s)" % (self.base_state, self.back_symbol)

  # These must be defined so that we can check that two states are equal,
  # not equal, or use them as keys into a dictionary.
  def __eq__(self, other):
    return self.base_state == other.base_state and self.back_symbol == other.back_symbol

  # Define __lt__ so that we can sort backstates.
  def __lt__(self, other):
    return (self.base_state, self.back_symbol) < (
      other.base_state,
      other.back_symbol,
    )

  def __hash__(self):
    h = self._hash
    if h is None:
      h = hash((self.base_state, self.back_symbol))
      self._hash = h
    return h


class Backsymbol_Macro_Machine(Macro_Machine):
  MAX_TTABLE_CELLS = 100000

  def __init__(self, base_machine):
    self.base_machine = base_machine
    self.num_states = base_machine.num_states
    self.num_symbols = base_machine.num_symbols
    # A lazy evaluation hashed macro transition table
    self.trans_table = {}
    # States of macro machine are old states and symbol behind state
    self.init_state = Backsymbol_Macro_Machine_State(base_machine.init_state, base_machine.init_symbol)
    self.init_dir = base_machine.init_dir
    self.init_symbol = base_machine.init_symbol
    # Maximum number of base-steps per macro-step evaluation w/o repeat
    # #positions (2) * #states * #symbols_in_front * #symbols_behind
    self.max_steps = 2 * self.num_states * self.num_symbols**2
    self.max_cells = Backsymbol_Macro_Machine.MAX_TTABLE_CELLS
    self.time_limit = base_machine.time_limit
    self.num_eval_loops = 0

  @property
  def total_eval_loops(self) -> int:
    return self.num_eval_loops + self.base_machine.total_eval_loops

  def eval_symbol(self, symbol):
    return self.base_machine.eval_symbol(symbol)

  def eval_state(self, backsymbol_macro_machine_state):
    return self.base_machine.eval_state(backsymbol_macro_machine_state.base_state) + self.base_machine.eval_symbol(
      backsymbol_macro_machine_state.back_symbol
    )

  def list_base_states(self):
    return self.base_machine.list_base_states()

  def get_trans_object(self, *args, loop_budget=None) -> Transition:
    if args not in self.trans_table:
      if len(self.trans_table) >= self.max_cells:
        self.trans_table.clear()
      trans = self.eval_trans(*args, loop_budget=loop_budget)
      if trans.condition not in (OVER_LOOPS, TIME_OUT):
        self.trans_table[args] = trans
      return trans
    return self.trans_table[args]

  def eval_trans(self, macro_symbol_in, macro_state_in, macro_dir_in, loop_budget=None):
    if macro_dir_in == RIGHT:
      tape = [macro_state_in.back_symbol, macro_symbol_in]
      pos = 1
    else:
      assert macro_dir_in == LEFT, macro_dir_in
      tape = [macro_symbol_in, macro_state_in.back_symbol]
      pos = 0

    trans, eval_loops = sim_limited(
      self.base_machine,
      state=macro_state_in.base_state,
      dir=macro_dir_in,
      start_tape=tape,
      pos=pos,
      loop_budget=loop_budget,
    )
    self.num_eval_loops += eval_loops

    # sim_limited just leaves the final tape in `trans.symbol_out`, we
    # need to split out the backsymbol and printed_symbol ourselves.
    final_tape = trans.symbol_out

    if trans.dir_out == RIGHT:
      # [0, 1], A, RIGHT -> 0 (1)A>
      symbol_out, backsymbol = final_tape
    else:
      # [0, 1], A, LEFT -> <A(0) 1
      assert trans.dir_out == LEFT, trans.dir_out
      backsymbol, symbol_out = final_tape

    # Update symbol_out and state_out to be backsymbol-style.
    state_out = Backsymbol_Macro_Machine_State(trans.state_out, backsymbol)
    return trans.replace(symbol_out=symbol_out, state_out=state_out)


@dataclass(frozen=True, order=True)
class History_Symbol:
  """Symbol with history (previous transitions)."""

  base_symbol: Any  # Symbol
  history: tuple  # frozen list of transition (State, Symbol) pairs

  def __post_init__(self):
    assert not isinstance(self.base_symbol, History_Symbol), self.base_symbol

  def __repr__(self) -> str:
    hist_str = ",".join(str(trans) for trans in self.history)
    return f"{self.base_symbol}[{hist_str}]"

  def block_size(self) -> int:
    return block_size(self.base_symbol)


# Two strategies for keeping track of history:
def update_history_fixed(hs: History_Symbol, new_symb, trans, max_hist: int) -> History_Symbol:
  """Keep track of last `max_size` transitions allowing duplicates."""
  new_hist = (trans,) + hs.history[: max_hist - 1]
  return History_Symbol(base_symbol=new_symb, history=new_hist)


def update_history_lru(hs: History_Symbol, new_symb, trans) -> History_Symbol:
  """Keep track of all previous transitions, ordered by last use. No max size."""
  new_hist = (trans,) + tuple(tr for tr in hs.history if tr != trans)
  return History_Symbol(base_symbol=new_symb, history=new_hist)


class Fixed_History_MM(Macro_Machine):
  """
  Macro machine which augments the tape alphabet with a history of which transitions
  were used on that cell the last K times it was visited.

  This history does not affect behavior, but can be useful for distinguishing written
  in different ways for deciders like CTL and CPS.
  """

  def __init__(self, base_tm: Turing_Machine, max_hist: int) -> None:
    self.base_tm = base_tm
    self.max_hist = max_hist

    self.init_symbol = History_Symbol(base_tm.init_symbol, tuple())  # Empty history
    self.init_state = base_tm.init_state
    self.init_dir = base_tm.init_dir
    # This is functionally true, but not literally true.
    self.num_symbols = base_tm.num_symbols
    self.num_states = base_tm.num_states
    self.time_limit = base_tm.time_limit

  def get_trans_object(self, hist_symbol_in: History_Symbol, state_in, dir_in) -> Transition:
    trans = self.base_tm.get_trans_object(hist_symbol_in.base_symbol, state_in, dir_in)
    trans_pair = (trans.state_out, trans.symbol_out)
    # Update to a History_Symbol
    hist_symbol_out = update_history_lru(hist_symbol_in, trans.symbol_out, trans_pair)
    return trans.replace(symbol_out=hist_symbol_out)

  def eval_symbol(self, hist_symbol: History_Symbol) -> int:
    return self.base_tm.eval_symbol(hist_symbol.base_symbol)

  def eval_state(self, state) -> int:
    return self.base_tm.eval_state(state)


class LRU_History_MM(Macro_Machine):
  """
  Macro machine which augments the tape alphabet with a history of all transitions used
  on that cell ordered by last use.

  This history does not affect behavior, but can be useful for distinguishing written
  in different ways for deciders like CTL and CPS.
  """

  def __init__(self, base_tm: Turing_Machine) -> None:
    self.base_tm = base_tm

    self.init_symbol = History_Symbol(base_tm.init_symbol, tuple())  # Empty history
    self.init_state = base_tm.init_state
    self.init_dir = base_tm.init_dir
    # This is functionally true, but not literally true.
    self.num_symbols = base_tm.num_symbols
    self.num_states = base_tm.num_states
    self.time_limit = base_tm.time_limit

  def get_trans_object(self, hist_symbol_in: History_Symbol, state_in, dir_in) -> Transition:
    base_symbol = hist_symbol_in.base_symbol
    assert not isinstance(base_symbol, History_Symbol), hist_symbol_in
    trans = self.base_tm.get_trans_object(base_symbol, state_in, dir_in)
    trans_pair = (trans.state_out, trans.symbol_out)
    # Update to a History_Symbol
    hist_symbol_out = update_history_lru(hist_symbol_in, trans.symbol_out, trans_pair)
    return trans.replace(symbol_out=hist_symbol_out)

  def eval_symbol(self, hist_symbol: History_Symbol) -> int:
    return self.base_tm.eval_symbol(hist_symbol.base_symbol)

  def eval_state(self, state) -> int:
    return self.base_tm.eval_state(state)
