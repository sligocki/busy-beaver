"""
Dynamic variable-length block size tape encoding for Macro Turing Machines.

Extends `Chain_Tape` using Unbounded-Level Greedy Block-Square Collapse:
- Never splits existing blocks and never backtracks into older committed blocks
  (preventing cascading phase transitions across the tape).
- On push/unpack, greedily merges/extends top blocks and collapses any repeated
  suffix of whole stack blocks `[B_1..B_k, B_1..B_k]` with base length <= max_block_size.
- Supports O(1) fast paths and algebraic boundary merges (prefix absorption,
  cyclic-shift phase bridges, edge-alignment shifts) for large/symbolic exponents.
"""

from functools import lru_cache

from Macro.Tape import Chain_Tape, Repeated_Symbol
from Macro.Turing_Machine import Block_Symbol
from NatExpr import ConstInt, InfNat


@lru_cache(maxsize=4096)
def primitive_root(block: Block_Symbol) -> tuple[Block_Symbol, int]:
  """Factor a Block_Symbol into `(u, r)` where `u` is primitive and `u * r == block`."""
  n = len(block)
  if n <= 1:
    return (block, 1)
  for p in range(1, n // 2 + 1):
    if n % p == 0 and block[:p] * (n // p) == block:
      return (Block_Symbol(block[:p]), n // p)
  return (block, 1)


def _block_to_stack(sym: Block_Symbol, dir: int) -> tuple:
  """Convert physical left-to-right Block_Symbol to edge->head stack order."""
  return sym if dir == 0 else sym[::-1]


def _stack_to_block(tup: tuple, dir: int) -> Block_Symbol:
  """Convert edge->head stack tuple to physical left-to-right Block_Symbol."""
  return Block_Symbol(tup) if dir == 0 else Block_Symbol(tup[::-1])


def is_packed_multi_block(tape, symbol) -> bool:
  """True if `tape` is a Dynamic_Tape and `symbol` is a multi-symbol Block_Symbol."""
  return isinstance(tape, Dynamic_Tape) and isinstance(symbol, Block_Symbol) and len(symbol) > 1


class Dynamic_Tape(Chain_Tape):
  """Chain_Tape that dynamically compresses repeated variable-length blocks greedily."""

  def init(self, init_symbol, init_dir, options, max_block_size: int = 8):
    super().init(init_symbol, init_dir, options)
    self.max_block_size = max_block_size
    self.last_touched = [1, 1]

  def copy(self):
    Chain_Tape.num_copies += 1
    new = Dynamic_Tape()
    new.dir = self.dir
    new.tape = [[x.copy() for x in self.tape[0]], [x.copy() for x in self.tape[1]]]
    new.options = self.options
    new.max_block_size = self.max_block_size
    new.last_touched = list(self.last_touched)
    return new

  def _try_prefix_absorb(self, half_tape: list[Repeated_Symbol], dir: int) -> int | None:
    """Absorb whole concrete blocks matching `w` into an existing `w^e` (|w| >= 2) below."""
    top_len = len(half_tape)
    scan_lo = max(1, top_len - self.max_block_size - 2)
    for k in range(scan_lo, top_len - 1):
      blk = half_tape[k]
      if not isinstance(blk.symbol, Block_Symbol) or len(blk.symbol) < 2:
        continue
      w_stack = _block_to_stack(blk.symbol, dir)
      p = len(w_stack)
      collected = []
      end_idx = k + 1
      while end_idx < top_len and len(collected) < p:
        nxt = half_tape[end_idx]
        if not isinstance(nxt.symbol, Block_Symbol) or type(nxt._num) is not ConstInt:
          break
        st = _block_to_stack(nxt.symbol, dir)
        if len(collected) + nxt._num.val * len(st) > p:
          break
        collected.extend(st * nxt._num.val)
        end_idx += 1
      if len(collected) == p and tuple(collected) == w_stack:
        blk.num = blk._num + 1
        del half_tape[k + 1 : end_idx]
        return k
    return None

  def _try_cyclic_bridge(self, half_tape: list[Repeated_Symbol], dir: int) -> int | None:
    """Merge `[..., w^a, <bridge s>, v^b]` -> `[..., w^(a+b), <bridge s>]` when `v` is a cyclic shift of `w`."""
    top_blk = half_tape[-1]
    if not isinstance(top_blk.symbol, Block_Symbol) or len(top_blk.symbol) < 2:
      return None
    top_len = len(half_tape)
    v_stack = _block_to_stack(top_blk.symbol, dir)
    p = len(v_stack)
    bridge_syms = []
    for k in range(top_len - 2, 0, -1):
      blk = half_tape[k]
      if not isinstance(blk.symbol, Block_Symbol):
        break
      if k < top_len - 2 and len(blk.symbol) == p and 0 < len(bridge_syms) < p:
        w_stack = _block_to_stack(blk.symbol, dir)
        r = len(bridge_syms)
        if tuple(bridge_syms) == w_stack[:r] and v_stack == w_stack[r:] + w_stack[:r]:
          blk.num = blk._num + top_blk._num
          half_tape.pop()
          return k
      if type(blk._num) is not ConstInt or blk._num.val * len(blk.symbol) >= p:
        break
      st = _block_to_stack(blk.symbol, dir)
      bridge_syms = list(st) * blk._num.val + bridge_syms
      if len(bridge_syms) >= p:
        break
    return None

  def _try_edge_align(self, half_tape: list[Repeated_Symbol], dir: int) -> int | None:
    """Shift `[..., c^r, v^b]` -> `[..., (c^r u)^b, c^r]` when `v == u c^r` (preserves block count)."""
    top_len = len(half_tape)
    top_blk = half_tape[-1]
    if top_len < 3 or not isinstance(top_blk.symbol, Block_Symbol) or len(top_blk.symbol) < 2:
      return None
    prev_blk = half_tape[-2]
    p = len(top_blk.symbol)
    if not (
      isinstance(prev_blk.symbol, Block_Symbol)
      and len(prev_blk.symbol) == 1
      and type(prev_blk._num) is ConstInt
      and prev_blk._num.val < p
    ):
      return None
    v_stack = _block_to_stack(top_blk.symbol, dir)
    r = prev_blk._num.val
    if v_stack[-r:] != prev_blk.symbol * r:
      return None
    rot_sym = _stack_to_block(v_stack[-r:] + v_stack[:-r], dir)
    half_tape[-2] = Repeated_Symbol(rot_sym, top_blk._num)
    half_tape[-1] = prev_blk
    return top_len - 2

  def _try_block_square(self, half_tape: list[Repeated_Symbol], dir: int) -> int | None:
    """Collapse top `2k` blocks `[B_1..B_k, B_1..B_k]` (k >= 2, base_len <= max_block_size) into `W^2`."""
    top_len = len(half_tape)
    base_len = 0
    max_k = (top_len - 1) // 2
    for k in range(1, max_k + 1):
      blk = half_tape[top_len - k]
      if not isinstance(blk.symbol, Block_Symbol) or type(blk._num) is not ConstInt:
        break
      base_len += blk._num.val * len(blk.symbol)
      if base_len > self.max_block_size:
        break
      if k < 2:
        continue
      mid = top_len - k
      start = mid - k
      if all(
        half_tape[start + j].symbol == half_tape[mid + j].symbol
        and half_tape[start + j]._num == half_tape[mid + j]._num
        for j in range(k)
      ):
        syms = []
        for j in range(k):
          b = half_tape[mid + j]
          syms.extend(_block_to_stack(b.symbol, dir) * b._num.val)
        root, mult = primitive_root(_stack_to_block(tuple(syms), dir))
        half_tape[start:top_len] = [Repeated_Symbol(root, 2 * mult)]
        return start
    return None

  def _recompress_top(self, half_tape: list[Repeated_Symbol], dir: int, touched: int) -> int:
    """Apply greedy local merges, algebraic bridges, and whole-block square collapses."""
    while len(half_tape) >= 2:
      if half_tape[-2].symbol == half_tape[-1].symbol:
        half_tape[-2].num = half_tape[-2]._num + half_tape[-1]._num
        half_tape.pop()
        touched = min(touched, len(half_tape) - 1)
        continue
      t = (
        self._try_prefix_absorb(half_tape, dir)
        or self._try_cyclic_bridge(half_tape, dir)
        or self._try_edge_align(half_tape, dir)
        or self._try_block_square(half_tape, dir)
      )
      if t is None:
        break
      touched = min(touched, t)
    return touched

  def _push_block(self, half_tape: list[Repeated_Symbol], dir: int, symbol, count) -> int:
    """Push `count` copies of `symbol` onto `half_tape` and canonicalize. Returns lowest touched idx."""
    touched = len(half_tape) - 1
    if not isinstance(symbol, Block_Symbol):
      # Opaque symbol (e.g. Tape_Head_Symbol on HALT/INF_REPEAT).
      if half_tape[-1].symbol == symbol:
        half_tape[-1].num = half_tape[-1]._num + count
      else:
        half_tape.append(Repeated_Symbol(symbol, count))
      return touched

    root, mult = primitive_root(symbol)
    eff_count = count * mult if mult > 1 else count

    # O(1) fast path: matches top block directly.
    top = half_tape[-1]
    if top.symbol == root:
      top_num = top._num
      if type(top_num) is ConstInt and type(eff_count) is int:
        new_val = top_num.val + eff_count
        top.num = new_val
        if len(half_tape) >= 3 and new_val * len(root) <= self.max_block_size:
          return self._recompress_top(half_tape, dir, touched)
      else:
        top.num = top_num + eff_count
      return touched

    # Non-repeated multi-symbol block (eff_count == 1): replay base symbols one-by-one
    # in edge->head order so unpacking matches incremental greedy construction exactly.
    if len(root) > 1 and eff_count == 1:
      for base_sym in _block_to_stack(root, dir):
        t = self._push_block(half_tape, dir, Block_Symbol((base_sym,)), 1)
        if t < touched:
          touched = t
      return touched

    # Otherwise append block and run local greedy canonicalization.
    half_tape.append(Repeated_Symbol(root, eff_count))
    return self._recompress_top(half_tape, dir, touched)

  def apply_single_move(self, new_symbol, new_dir):
    """Apply a single macro step with dynamic re-compression."""
    pop_dir = self.dir
    push_dir = int(not new_dir)

    # 1. Pop one macro symbol from pop_dir.
    pop_half = self.tape[pop_dir]
    pop_touched = len(pop_half) - 1
    top = pop_half[-1]
    top_num = top._num
    unpacked_sym = None
    if type(top_num) is ConstInt:
      new_val = top_num.val - 1
      if new_val == 0:
        pop_half.pop()
      elif new_val == 1 and isinstance(top.symbol, Block_Symbol) and len(top.symbol) > 1:
        # Multi-symbol block dropped to 1: unpack into base symbols so canonical form holds.
        unpacked_sym = top.symbol
        pop_half.pop()
      else:
        top.num = new_val
    else:
      top.num = top_num - 1
      if top._num == 0:
        pop_half.pop()
      elif top._num == 1 and isinstance(top.symbol, Block_Symbol) and len(top.symbol) > 1:
        unpacked_sym = top.symbol
        pop_half.pop()

    if unpacked_sym is not None:
      pop_touched = min(pop_touched, self._push_block(pop_half, pop_dir, unpacked_sym, 1))

    # 2. Push new_symbol onto push_dir.
    push_half = self.tape[push_dir]
    push_touched = self._push_block(push_half, push_dir, new_symbol, 1)

    if pop_dir == push_dir:
      self.last_touched[pop_dir] = min(pop_touched, push_touched)
      self.last_touched[1 - pop_dir] = len(self.tape[1 - pop_dir])
    else:
      self.last_touched[pop_dir] = pop_touched
      self.last_touched[push_dir] = push_touched

    self.dir = new_dir

  def apply_chain_move(self, new_symbol):
    """Apply a chain step with primitive-root reduction and bridge canonicalization."""
    pop_dir = self.dir
    push_dir = int(not self.dir)
    pop_half = self.tape[pop_dir]
    num = pop_half[-1].num
    if num.is_inf:
      return num
    pop_touched = len(pop_half) - 1
    pop_half.pop()
    push_touched = self._push_block(self.tape[push_dir], push_dir, new_symbol, num)
    self.last_touched[pop_dir] = pop_touched
    self.last_touched[push_dir] = push_touched
    return num

  def normalize_half_tape(self, half_tape: list[Repeated_Symbol], dir: int) -> list[Repeated_Symbol]:
    """Normalize a half-tape after rule application (drop 0s, unpack multi-sym 1s, re-compress)."""
    if not half_tape:
      return []
    if half_tape[0]._num.is_inf:
      result = [half_tape[0]]
      for blk in half_tape[1:]:
        if blk.num == 0:
          continue
        self._push_block(result, dir, blk.symbol, blk._num)
      return result
    # Limited-rule tail (no leading Inf block): use a temporary sentinel at index 0.
    result = [Repeated_Symbol(None, InfNat())]
    for blk in half_tape:
      if blk.num == 0:
        continue
      self._push_block(result, dir, blk.symbol, blk._num)
    return result[1:]

  def splice_limited_half_tape(
    self, save_prefix: list[Repeated_Symbol], rule_tail: list[Repeated_Symbol], dist: int, dir: int
  ) -> tuple[list[Repeated_Symbol], int]:
    """Splice untouched `save_prefix` and modified `rule_tail`, canonicalizing across the boundary."""
    if not save_prefix:
      return self.normalize_half_tape(rule_tail, dir), dist
    result = [x.copy() for x in save_prefix]
    orig_prefix_len = len(save_prefix)
    min_touched = orig_prefix_len
    for blk in rule_tail:
      if blk.num == 0:
        continue
      t = self._push_block(result, dir, blk.symbol, blk._num)
      if t < min_touched:
        min_touched = t
    extra_dist = orig_prefix_len - min_touched
    return result, dist + extra_dist
