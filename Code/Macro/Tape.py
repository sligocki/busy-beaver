"""
Turing Machine tape which compresses repeating symbols.

Combined with the k-block macro machine, this is very powerful compression.
Combined with an automated prover, this can prove Xmas Trees.
"""

import sys

sys.path.append("..")
from Big_Interval import BigInterval
from Exp_Int import ExpIntGaveUp, sum_exp_ints
from NatExpr import (
  ConstInt,
  InfNat,
  NatExpr,
  const_int,
  short_approx_or_full_str,
  to_BigInterval,
)
from Macro.Turing_Machine import block_size


# Useful Tool
def reverse(in_list):
  reversed_in_list = list(in_list)
  reversed_in_list.reverse()
  return reversed_in_list


def _is_parenthesized(s: str) -> bool:
  if not (s.startswith("(") and s.endswith(")")):
    return False
  depth = 0
  for i, ch in enumerate(s):
    if ch == "(":
      depth += 1
    elif ch == ")":
      depth -= 1
      if depth == 0:
        return i == len(s) - 1
  return False


class Repeated_Symbol:
  """Slice of tape with repetitions."""

  __slots__ = ("symbol", "_num", "_stripped")

  def __init__(self, symbol, number_of_repetitions):
    self.symbol = symbol
    self.num = number_of_repetitions

  @property
  def num(self):
    return self._num

  @num.setter
  def num(self, number_of_repetitions):
    if type(number_of_repetitions) is int:
      self._num = const_int(number_of_repetitions)
      self._stripped = (self.symbol, 1) if number_of_repetitions == 1 else self.symbol
      return
    num = NatExpr.wrap(number_of_repetitions)
    self._num = num
    if type(num) is ConstInt:
      self._stripped = (self.symbol, 1) if num.val == 1 else self.symbol
    elif num.is_inf:
      self._stripped = (self.symbol, -1)
    elif num == 1:
      self._stripped = (self.symbol, 1)
    else:
      self._stripped = self.symbol

  def __eq__(self, other):
    return isinstance(other, self.__class__) and other.symbol == self.symbol and other.num == self.num

  def __hash__(self):
    return hash((self.symbol, self.num))

  def to_string(self, html_format, full_reps, use_big_interval=True):
    if hasattr(self.symbol, "is_embedded"):
      return str(self.symbol)

    num_str = short_approx_or_full_str(
      self.num,
      max_chars=0 if full_reps else 100,
    )
    if (num_str.startswith("~") or " " in num_str) and not _is_parenthesized(num_str):
      num_str = f"({num_str})"

    if html_format:
      return "%s<sup>%s</sup>" % (str(self.symbol), num_str)
    else:
      return "%s^%s" % (str(self.symbol), num_str)

  def __repr__(self):
    return self.to_string(html_format=False, full_reps=False)

  def copy(self):
    new = Repeated_Symbol.__new__(Repeated_Symbol)
    new.symbol = self.symbol
    new._num = self._num
    new._stripped = self._stripped
    return new


def format_state_dir(state, dir, html_format=False):
  if state is None:
    state_str = "-"
  else:
    state_str = state.print_with_dir(dir)

  if getattr(state, "is_embedded_in_tape", False):
    dir_str = state_str
  else:
    if dir:
      dir_str = "%s>" % state_str
    else:
      dir_str = "<%s" % state_str

  if html_format:
    dir_str = "<b>%s</b>" % dir_str

  return dir_str


class Chain_Tape:
  """Stores the turing machine tape with repetition compression."""

  # Total number of times tapes are copied. Copies are expensive.
  num_copies = 0

  def init(self, init_symbol, init_dir, options):
    self.dir = init_dir
    self.tape = [[], []]
    self.tape[0].append(Repeated_Symbol(init_symbol, InfNat()))
    self.tape[1].append(Repeated_Symbol(init_symbol, InfNat()))
    self.options = options

  def compressed_size(self):
    """Get compressed length of tape."""
    return len(self.tape[0]) + len(self.tape[1])

  def get_macro_size(self):
    """Get total number of finite macro cells on the tape."""
    blocks = [block._num for block in self.tape[0][1:]] + [block._num for block in self.tape[1][1:]]
    try:
      return sum_exp_ints(blocks)
    except ExpIntGaveUp:
      return max(blocks, default=0)

  def get_base_size(self):
    """Get total number of finite base cells on the tape."""
    terms = []
    for half in self.tape:
      for block in half[1:]:
        bs = block_size(block.symbol)
        terms.append(block._num if bs == 1 else bs * block._num)
    try:
      return sum_exp_ints(terms)
    except ExpIntGaveUp:
      return max(terms, default=0)

  def __eq__(self, other):
    return isinstance(other, self.__class__) and other.dir == self.dir and other.tape == self.tape

  def __repr__(self):
    return self.print_with_state(None)

  def print_with_state(self, state, use_big_interval=None):
    if use_big_interval is None:
      use_big_interval = getattr(self.options, "big_interval", True)
    left_tape = " ".join(
      sym.to_string(self.options.html_format, self.options.full_reps, use_big_interval=use_big_interval)
      for sym in self.tape[0]
    )
    right_tape = " ".join(
      sym.to_string(self.options.html_format, self.options.full_reps, use_big_interval=use_big_interval)
      for sym in reverse(self.tape[1])
    )

    dir_str = format_state_dir(state, self.dir, self.options.html_format)

    return left_tape + " " + dir_str + " " + right_tape

  def copy(self):
    Chain_Tape.num_copies += 1
    new = Chain_Tape()
    new.dir = self.dir
    s0 = [x.copy() for x in self.tape[0]]
    s1 = [x.copy() for x in self.tape[1]]
    new.tape = [s0, s1]
    new.options = self.options
    return new

  def get_nonzeros(self, eval_symbol, state_value):
    """Return number of nonzero symbols on the tape."""
    terms = [state_value]
    for dir in range(2):
      for block in self.tape[dir]:
        if val := eval_symbol(block.symbol):
          terms.append(val * block.num)
    try:
      return sum(terms, 0)
    except ExpIntGaveUp:
      return sum((to_BigInterval(t) for t in terms), BigInterval(0))

  def get_span(self, machine, state):
    """Return the number of base symbols from the first non-zero to the last."""
    # TODO: Tweak this by not counting leading 0s or trailing 0s
    terms = [block_size(block.symbol) * block.num for block in self.tape[0][1:]]
    terms.extend(block_size(block.symbol) * block.num for block in self.tape[1][1:])
    if state and hasattr(state, "back_symbol"):
      terms.append(block_size(state.back_symbol))
    try:
      return sum(terms, 0)
    except ExpIntGaveUp:
      return sum((to_BigInterval(t) for t in terms), BigInterval(0))

  def get_top_block(self):
    return self.tape[self.dir][-1]

  def get_top_symbol(self):
    """Simply returns the current symbol"""
    return self.tape[self.dir][-1].symbol

  def apply_single_move(self, new_symbol, new_dir):
    """Apply a single macro step. Delete old symbol, push new one."""
    ## Delete old symbol
    half_tape = self.tape[self.dir]
    top = half_tape[-1]
    top_num = top._num
    if type(top_num) is ConstInt:
      new_val = top_num.val - 1
      if new_val == 0:
        half_tape.pop()
      else:
        top.num = new_val
    else:
      # If not infinity, decrement (delete one symbol)
      top.num = top_num - 1
      # If there are none left, remove from the tape
      if top._num == 0:
        half_tape.pop()
    ## Push new symbol
    half_tape = self.tape[not new_dir]
    top = half_tape[-1]
    # If it is identical to the top symbol, combine them.
    if top.symbol == new_symbol:
      top_num = top._num
      if type(top_num) is ConstInt:
        top.num = top_num.val + 1
      else:
        top.num = top_num + 1
    # Otherwise, just add it separately.
    else:
      half_tape.append(Repeated_Symbol(new_symbol, 1))
    # Update direction
    self.dir = new_dir

  def apply_chain_move(self, new_symbol):
    """Apply a chain step which replaces an entire string of symbols.
    Returns the number of symbols replaced."""
    # Pop off old sequence
    num = self.tape[self.dir][-1].num
    # Can't pop off infinite symbols, TM will never halt
    if num.is_inf:
      return num
    self.tape[self.dir].pop()
    # Push on new one behind us
    half_tape = self.tape[not self.dir]
    top = half_tape[-1]
    if top.symbol == new_symbol:
      top.num += num
    else:
      half_tape.append(Repeated_Symbol(new_symbol, num))
    return num
