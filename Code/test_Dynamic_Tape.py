#! /usr/bin/env python3
"""Unit tests for Dynamic_Tape and Variable_Block_Macro_Machine."""

import os
import unittest
from optparse import OptionParser

import Algebraic_Expression
import IO
import io_pb2
from Macro import Dynamic_Tape, Proof_System, Simulator, Turing_Machine
from Macro.Turing_Machine import Block_Symbol, LEFT, RIGHT


def _make_options(*, prover_level=Proof_System.ProverLevel.EXP, mod_blocks=False, debug_reprove=True):
  parser = OptionParser()
  Simulator.add_option_group(parser)
  opts, _ = parser.parse_args([])
  opts.prover_level = prover_level
  opts.mod_blocks = mod_blocks
  opts.dynamic_blocks = True
  opts.debug_reprove = debug_reprove
  opts.compute_steps = True
  opts.verbose_simulator = False
  opts.verbose_prover = False
  opts.html_format = False
  opts.full_reps = False
  return opts


def _expand_half_tape(half_tape, dir):
  """Expand finite blocks (skipping index 0 = 0^Inf) into physical left-to-right base symbols."""
  syms = []
  for blk in half_tape[1:]:
    st = Dynamic_Tape._block_to_stack(blk.symbol, dir)
    syms.extend(st * int(blk.num))
  return tuple(syms) if dir == LEFT else tuple(reversed(syms))


class DynamicTapeCanonicalizationTest(unittest.TestCase):
  def test_primitive_root(self):
    self.assertEqual(Dynamic_Tape.primitive_root(Block_Symbol((0,))), (Block_Symbol((0,)), 1))
    self.assertEqual(Dynamic_Tape.primitive_root(Block_Symbol((1, 1))), (Block_Symbol((1,)), 2))
    self.assertEqual(Dynamic_Tape.primitive_root(Block_Symbol((0, 1, 0, 1))), (Block_Symbol((0, 1)), 2))
    self.assertEqual(Dynamic_Tape.primitive_root(Block_Symbol((0, 0, 1))), (Block_Symbol((0, 0, 1)), 1))

  def test_greedy_canonical_examples(self):
    opts = _make_options()
    cases = [
      # (raw_symbols_on_LEFT, expected_blocks)
      ((1, 0, 1, 0, 1), [((1, 0), 2), ((1,), 1)]),
      ((1, 0, 1, 0, 1, 0), [((1, 0), 3)]),
      ((1, 0, 0, 1, 0, 0), [((1, 0, 0), 2)]),
      ((1, 1, 0, 1, 1, 0), [((1, 1, 0), 2)]),
      # No splitting of 1^3: stays uncompressed until two full (0^1, 1^2) blocks appear.
      ((1, 1, 1, 0, 1, 1, 0), [((1,), 3), ((0,), 1), ((1,), 2), ((0,), 1)]),
      ((1, 1, 1, 0, 1, 1, 0, 1, 1, 0), [((1,), 3), ((0, 1, 1), 2), ((0,), 1)]),
      # Multi-run period (011001)^2 compresses cleanly at Level 2:
      ((1, 0, 0, 1, 1, 0, 1, 0, 0, 1, 1, 0), [((1, 0, 0, 1, 1, 0), 2)]),
      # Nested square with non-merging boundary: ((10)^2, 0^2) repeated twice -> (101000)^2:
      ((1, 0, 1, 0, 0, 0, 1, 0, 1, 0, 0, 0), [((1, 0, 1, 0, 0, 0), 2)]),
      ((1, 0, 1, 0, 1, 0, 1, 0), [((1, 0), 4)]),
    ]
    for raw, expected in cases:
      with self.subTest(raw=raw):
        t = Dynamic_Tape.Dynamic_Tape()
        t.init(Block_Symbol((0,)), RIGHT, opts, max_block_size=8)
        for s in raw:
          t._push_block(t.tape[LEFT], LEFT, Block_Symbol((s,)), 1)
        got = [(b.symbol, int(b.num)) for b in t.tape[LEFT][1:]]
        self.assertEqual(got, [(Block_Symbol(sym), cnt) for sym, cnt in expected])
        self.assertEqual(_expand_half_tape(t.tape[LEFT], LEFT), raw)

  def test_incremental_push_and_right_orientation(self):
    opts = _make_options()
    # Left half-tape: pushing 0, 1, 0, 1, 0 -> (01)^2 0^1
    t_left = Dynamic_Tape.Dynamic_Tape()
    t_left.init(Block_Symbol((0,)), RIGHT, opts, max_block_size=8)
    for s in (1, 0, 1, 0, 1):
      t_left._push_block(t_left.tape[LEFT], LEFT, Block_Symbol((s,)), 1)
    self.assertEqual(
      [(b.symbol, int(b.num)) for b in t_left.tape[LEFT][1:]], [(Block_Symbol((1, 0)), 2), (Block_Symbol((1,)), 1)]
    )
    self.assertEqual(_expand_half_tape(t_left.tape[LEFT], LEFT), (1, 0, 1, 0, 1))

    # Right half-tape: physical right tape 1 0 1 0 0^Inf -> pushed from edge to head as 0, 1, 0, 1
    # Physical Block_Symbol must be (1, 0) so entering from LEFT (pos=0) reads 1 then 0!
    t_right = Dynamic_Tape.Dynamic_Tape()
    t_right.init(Block_Symbol((0,)), LEFT, opts, max_block_size=8)
    for s in (0, 1, 0, 1):
      # Note: first 0 merges into 0^Inf; use 1, 0, 1, 0 so it doesn't absorb into 0^Inf.
      pass
    for s in (1, 0, 1, 0):
      t_right._push_block(t_right.tape[RIGHT], RIGHT, Block_Symbol((s,)), 1)
    # Stack order (edge->head): 1, 0, 1, 0 -> physical order (head->edge): 0, 1, 0, 1 -> Block_Symbol((0, 1))^2
    self.assertEqual([(b.symbol, int(b.num)) for b in t_right.tape[RIGHT][1:]], [(Block_Symbol((0, 1)), 2)])
    self.assertEqual(_expand_half_tape(t_right.tape[RIGHT], RIGHT), (0, 1, 0, 1))

  def test_cyclic_shift_bridge_and_symbolic_extension(self):
    opts = _make_options()
    t = Dynamic_Tape.Dynamic_Tape()
    t.init(Block_Symbol((0,)), RIGHT, opts, max_block_size=8)
    x = Algebraic_Expression.VariableToExpression(Algebraic_Expression.Variable())
    y = Algebraic_Expression.VariableToExpression(Algebraic_Expression.Variable())

    # (01)^(x+5), 0^1, (10)^(y+3) -> (01)^(x+y+8), 0^1
    t._push_block(t.tape[LEFT], LEFT, Block_Symbol((0, 1)), x + 5)
    t._push_block(t.tape[LEFT], LEFT, Block_Symbol((0,)), 1)
    t._push_block(t.tape[LEFT], LEFT, Block_Symbol((1, 0)), y + 3)
    self.assertEqual(len(t.tape[LEFT]), 3)
    self.assertEqual(t.tape[LEFT][1].symbol, Block_Symbol((0, 1)))
    self.assertEqual(t.tape[LEFT][1].num, x + y + 8)
    self.assertEqual(t.tape[LEFT][2].symbol, Block_Symbol((0,)))
    self.assertEqual(int(t.tape[LEFT][2].num), 1)

    # Suffix extension: pushing 1 onto [(01)^(x+y+8), 0^1] -> [(01)^(x+y+9)]!
    t._push_block(t.tape[LEFT], LEFT, Block_Symbol((1,)), 1)
    self.assertEqual(len(t.tape[LEFT]), 2)
    self.assertEqual(t.tape[LEFT][1].symbol, Block_Symbol((0, 1)))
    self.assertEqual(t.tape[LEFT][1].num, x + y + 9)

  def test_unpack_on_pop_to_one(self):
    opts = _make_options()
    t = Dynamic_Tape.Dynamic_Tape()
    t.init(Block_Symbol((0,)), LEFT, opts, max_block_size=8)
    # Build [0^Inf, 1^3, (10)^2] on LEFT, then pop (10) once -> (10)^1 unpacks to 1^1 0^1 -> [0^Inf, 1^4, 0^1]
    t._push_block(t.tape[LEFT], LEFT, Block_Symbol((1,)), 3)
    t._push_block(t.tape[LEFT], LEFT, Block_Symbol((1, 0)), 2)
    t.apply_single_move(Block_Symbol((1,)), LEFT)
    self.assertEqual(
      [(b.symbol, int(b.num)) for b in t.tape[LEFT][1:]], [(Block_Symbol((1,)), 4), (Block_Symbol((0,)), 1)]
    )
    # last_touched[LEFT] must be <= 1 because index 1 (1^3 -> 1^4) was modified!
    self.assertLessEqual(t.last_touched[LEFT], 1)


class DynamicSimulatorEquivalenceTest(unittest.TestCase):
  def setUp(self):
    self.root_dir = os.path.normpath(os.path.join(os.path.dirname(__file__), os.pardir))

  def _run_dynamic(
    self, tm, *, backsymbol=True, prover_level=Proof_System.ProverLevel.EXP, mod_blocks=False, max_loops=50_000
  ):
    opts = _make_options(prover_level=prover_level, mod_blocks=mod_blocks, debug_reprove=True)
    m = Turing_Machine.Variable_Block_Macro_Machine(tm, max_block_size=8)
    if backsymbol:
      m = Turing_Machine.Backsymbol_Macro_Machine(m)
    sim = Simulator.Simulator(m, opts)
    sim.loop_run(max_loops)
    return sim

  def test_bb3_and_bb4_exact_halting(self):
    cases = [
      ("Machines/3x2-14-6", 14, 6),
      ("Machines/4x2-107-13", 107, 13),
    ]
    for rel_path, exp_steps, exp_nonzeros in cases:
      tm = IO.load_tm(os.path.join(self.root_dir, rel_path), 0)
      for backsymbol in (False, True):
        for level in (Proof_System.ProverLevel.NONE, Proof_System.ProverLevel.EXP):
          with self.subTest(tm=rel_path, backsymbol=backsymbol, level=level):
            sim = self._run_dynamic(tm, backsymbol=backsymbol, prover_level=level)
            self.assertEqual(sim.op_state, Turing_Machine.HALT)
            self.assertEqual(int(sim.step_num), exp_steps)
            self.assertEqual(int(sim.get_nonzeros()), exp_nonzeros)

  def test_bb5_champion_exact_halting_with_debug_reprove(self):
    tm = IO.load_tm(os.path.join(self.root_dir, "Machines/5x2-47176870-4098"), 0)
    for backsymbol in (False, True):
      with self.subTest(backsymbol=backsymbol):
        sim = self._run_dynamic(tm, backsymbol=backsymbol, prover_level=Proof_System.ProverLevel.EXP, max_loops=20_000)
        self.assertEqual(sim.op_state, Turing_Machine.HALT)
        self.assertEqual(int(sim.step_num), 47_176_870)
        self.assertEqual(int(sim.get_nonzeros()), 4098)

  def test_bb5_infinite_with_dynamic_and_mod_blocks(self):
    # BB5:127726 (mod 4) and BB5:78283 (mod 2) both prove INF with dynamic + mod_blocks + --debug-reprove!
    for tm_str in ("0RB1LC_1LA1RB_1LB0RD_---0LE_1LD0RA", "0RB0LC_1LA1RB_1RD1LE_1LB0RB_---1LC"):
      tm = IO.parse_tm(tm_str)
      with self.subTest(tm=tm_str):
        sim = self._run_dynamic(
          tm, backsymbol=True, prover_level=Proof_System.ProverLevel.EXP, mod_blocks=True, max_loops=5_000
        )
        self.assertEqual(sim.op_state, Turing_Machine.INF_REPEAT)
        self.assertEqual(sim.inf_reason, io_pb2.INF_PROOF_SYSTEM)


if __name__ == "__main__":
  unittest.main()
