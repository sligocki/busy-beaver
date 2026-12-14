#! /usr/bin/env python3
"""
Unit test for "Macro/Proof_System.py".
"""

import contextlib
import io
import os
import unittest
from optparse import OptionParser
from unittest import mock

import Algebraic_Expression
import IO
import io_pb2
from Iterated_Expression import Iterated_Expression, IteratedExprGaveUp
from Macro import Proof_System, Simulator, Tape, Turing_Machine
from Macro.Turing_Machine import Block_Symbol
from NatExpr import InfNat


def factor_expr(expr, var):
  """Helper method to simplify tests for factor_var()."""
  assert len(expr.terms) == 1, expr
  assert expr.const == 0, expr
  return Proof_System.factor_var(expr.terms[0], var)


class ProofSystemTest(unittest.TestCase):
  def setUp(self):
    # Get busy-beaver root directory.
    test_dir = os.path.dirname(__file__)
    self.root_dir = os.path.join(test_dir, os.pardir)
    self.root_dir = os.path.normpath(self.root_dir)

    # Setup default options.
    parser = OptionParser()
    Simulator.add_option_group(parser)
    self.options, _ = parser.parse_args([])

    self.options.compute_steps = True
    self.options.verbose_prover = False
    self.options.html_format = False
    self.options.full_reps = False

  def test_factor_var(self):
    k = Algebraic_Expression.Expression_from_string("k")
    k_var = k.variable()

    self.assertEqual(factor_expr(k, k_var), (1, 1))
    self.assertEqual(factor_expr(13 * k, k_var), (1, 13))
    self.assertEqual(factor_expr(k**2, k_var), (2, 1))
    self.assertEqual(factor_expr(-2 * k**2, k_var), (2, -2))
    self.assertEqual(factor_expr(81 * k**13, k_var), (13, 81))

    n = Algebraic_Expression.Expression_from_string("n")
    self.assertEqual(factor_expr(n, k_var), (0, n))
    self.assertEqual(factor_expr(13 * n, k_var), (0, 13 * n))
    self.assertEqual(factor_expr(-3 * n * k, k_var), (1, -3 * n))
    self.assertEqual(factor_expr(138 * k * n * k, k_var), (2, 138 * n))

  def test_series_sum(self):
    k = Algebraic_Expression.Expression_from_string("k")
    k_var = k.variable()

    # Constant
    self.assertEqual(Proof_System.series_sum(13, k_var, 10), 130)

    # Linear
    self.assertEqual(Proof_System.series_sum(k + 1, k_var, 10), 10 * 9 / 2 + 10)
    self.assertEqual(Proof_System.series_sum(2 * k + 3, k_var, 10), 10 * 9 + 30)

    # Quadratic
    self.assertEqual(Proof_System.series_sum(k**2 + 1, k_var, 10), 10 * 9 * 19 / 6 + 10)
    self.assertEqual(
      Proof_System.series_sum(5 * k**2 - 2 * k + 13, k_var, 10),
      5 * 10 * 9 * 19 / 6 - 10 * 9 + 130,
    )

    # With other variables
    n = Algebraic_Expression.Expression_from_string("n")
    self.assertEqual(Proof_System.series_sum(k * n, k_var, 10), n * 10 * 9 / 2)
    self.assertEqual(
      Proof_System.series_sum(3 * k * n + 5 * k + 7 * n + 13, k_var, 10),
      (3 * n + 5) * 10 * 9 / 2 + (7 * n + 13) * 10,
    )

    # Cubic: sum_{k=0}^{N-1}(k^3) = (N(N-1)/2)^2
    self.assertEqual(Proof_System.series_sum(k**3, k_var, 10), (10 * 9 // 2) ** 2)
    self.assertEqual(Proof_System.series_sum(2 * k**3, k_var, 5), 2 * (5 * 4 // 2) ** 2)

    # k^4 is not implemented
    with self.assertRaises(NotImplementedError):
      Proof_System.series_sum(k**4, k_var, 5)

  def test_bug_limited_diff_rule(self):
    # See: https://github.com/sligocki/busy-beaver/issues/2
    tm = IO.parse_tm("1RB3RB3LB0RB0LA_2LB3RA3RB4RA2LA")
    self.options.prover_level = Proof_System.ProverLevel.EXP
    prover = Proof_System.Proof_System(tm, self.options, "")

    # Rule should be:
    #   34 A> 2 -> 034 A>   or   0^m 3^1 4^1 A> 2^n+1 -> 0^m+1 3^1 4^1 A> 2^n
    # but the bug led to a rule:
    #   3^1 4^1 A> 2^b+2 -> 3^1 4^1 A> 2^b+1
    # which is clearly wrong since it is deleting a 2 without adding anything in exchange.
    tape = Tape.Chain_Tape()
    tape.init(0, 0, self.options)
    tape.dir = Turing_Machine.RIGHT
    tape.tape[0] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(3, 1),
      Tape.Repeated_Symbol(4, 1),
    ]
    tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 10),
    ]

    state_A = Turing_Machine.Simple_Machine_State(0)
    full_config = (state_A, tape, None)
    stripped_config = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, tape.tape)

    rule = prover.prove_rule(stripped_config, full_config, delta_loop=5)
    self.assertIsNotNone(rule)
    prover.add_rule(rule, stripped_config)
    self.assertGreaterEqual(len(prover.rules), 1)

    # Try to apply the rule to a situation it certainly should not apply in.
    bad_tape = Tape.Chain_Tape()
    bad_tape.init(0, 0, self.options)
    bad_tape.dir = Turing_Machine.RIGHT
    bad_tape.tape[0] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 10),  # Note: This 1 is the key to the bug.
      Tape.Repeated_Symbol(3, 1),
      Tape.Repeated_Symbol(4, 1),
    ]
    bad_tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 10),
    ]
    bad_full_config = (state_A, bad_tape, None)
    bad_stripped_config = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, bad_tape.tape)

    result = prover.try_apply_a_limited_rule(bad_stripped_config, bad_full_config)
    self.assertIsNone(result)

    # Also test with the original (good) config — rule should apply.
    result_good = prover.try_apply_a_limited_rule(stripped_config, full_config)
    self.assertIsNotNone(result_good)
    self.assertEqual(result_good.condition, Proof_System.APPLY_RULE)

  def test_apply_rule_limited_diff_rule(self):
    tm_filename = os.path.join(self.root_dir, "Machines/2x5-e704")
    tm = IO.load_tm(tm_filename, 0)

    proof = Proof_System.Proof_System(tm, self.options, "")

    # To call "apply_rule", a "rule" and a "start_config" are needed.

    # Build the "start_config". It is a tuple containing a "state", "tape", and "loop_num".
    current_state = Turing_Machine.Simple_Machine_State(0)

    current_tape = Tape.Chain_Tape()
    current_tape.init(0, 0, self.options)
    current_tape.tape[0] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 10),
      Tape.Repeated_Symbol(2, 10),
      Tape.Repeated_Symbol(0, 10),
    ]
    current_tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 10),
      Tape.Repeated_Symbol(1, 15),
      Tape.Repeated_Symbol(0, 15),
    ]

    loop_num = 3

    current_config = (current_state, current_tape, loop_num)

    # Build the "Limited_Diff_Rule" which is constructed with an
    # "initial_tape", "left_dist", "right_dist", "diff_tape", "initial_state",
    # "num_steps", "num_loops", and "rule_num"
    expr_a = Algebraic_Expression.Expression_from_string("(a+3)")
    expr_b = Algebraic_Expression.Expression_from_string("(b+3)")
    expr_c = Algebraic_Expression.Expression_from_string("(c+2)")

    initial_tape = Tape.Chain_Tape()
    initial_tape.init(0, 0, self.options)
    initial_tape.tape[0] = [
      Tape.Repeated_Symbol(0, expr_a),
    ]
    initial_tape.tape[1] = [
      Tape.Repeated_Symbol(1, expr_c),
      Tape.Repeated_Symbol(0, expr_b),
    ]

    left_dist = 1
    right_dist = 2

    diff_tape = Tape.Chain_Tape()
    diff_tape.init(0, 0, self.options)
    diff_tape.tape[0] = [
      Tape.Repeated_Symbol(0, -2),
    ]
    diff_tape.tape[1] = [
      Tape.Repeated_Symbol(1, -1),
      Tape.Repeated_Symbol(0, 1),
    ]

    initial_state = Turing_Machine.Simple_Machine_State(0)

    num_steps = Algebraic_Expression.Expression_from_string("(2 a + 3)")
    num_loops = 2

    rule_num = 1

    rule = Proof_System.Diff_Rule(
      initial_tape,
      diff_tape,
      initial_state,
      num_steps,
      num_loops,
      rule_num,
      depth=1,
      states_last_seen={},
      left_dist=left_dist,
      right_dist=right_dist,
    )
    self.assertIn("Diff Rule", repr(rule))
    self.assertIn("Level: 1", repr(rule))

    success, (prover_result, _) = proof.apply_rule(rule, current_config)

    expected_tape = Tape.Chain_Tape()
    expected_tape.init(0, 0, self.options)
    expected_tape.tape[0] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 10),
      Tape.Repeated_Symbol(2, 10),
      Tape.Repeated_Symbol(0, 2),
    ]
    expected_tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 10),
      Tape.Repeated_Symbol(1, 11),
      Tape.Repeated_Symbol(0, 19),
    ]

    self.assertEqual(success, True)
    self.assertEqual(prover_result.condition, Proof_System.APPLY_RULE)
    self.assertEqual(prover_result.new_tape, expected_tape)
    self.assertEqual(prover_result.num_base_steps, 44)

  def test_complex_meta(self):
    """
    Test evaluation for a complex meta diff rule where # steps is non-linear.
    """
    # Hand-built TM to demonstrate this situation simply.
    tm = IO.parse_tm("1RB------_0RB0LC1LD_0LC1RA---_1LD0LE---_1RA0LE---")
    self.options.prover_level = Proof_System.ProverLevel.EXP
    prover = Proof_System.Proof_System(tm, self.options, "")

    # Base rule:
    #   1^a A> 0^b 1^c -> 1^a+1 A> 0^b 1^c-1   in 2b + 1 steps
    tape = Tape.Chain_Tape()
    tape.init(0, 0, self.options)
    tape.dir = Turing_Machine.RIGHT
    tape.tape[0] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 10),
    ]
    tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 40),
      Tape.Repeated_Symbol(1, 30),
      Tape.Repeated_Symbol(0, 20),
    ]

    state_A = Turing_Machine.Simple_Machine_State(0)
    full_config = (state_A, tape, None)
    stripped_config = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, tape.tape)
    base_rule = prover.prove_rule(stripped_config, full_config, delta_loop=5)
    self.assertIsNotNone(base_rule)
    prover.add_rule(base_rule, stripped_config)
    self.assertGreaterEqual(len(prover.rules), 1)

    # Test rule on an example
    #   1^10 A> 0^20 1^30 -> 1^39 A> 0^20 1^1
    success, rest = prover.apply_rule(base_rule, full_config)
    self.assertTrue(success)
    result, _ = rest
    self.assertEqual(result.condition, Proof_System.APPLY_RULE)
    self.assertEqual(str(result.new_tape), "0^inf 1^40 -> 0^20 2^40 0^inf")
    # Each application should take 2b+1 (2 * 20 + 1) steps and we apply 30 times.
    self.assertEqual(result.num_base_steps, 30 * (2 * 20 + 1))

    # Second-level (meta) rule:
    #   0^inf 1^a A> 0^b 2^d
    #     -> 0^inf 1^1 A> 0^a+1 1^b 2^d-1  (Steps: 2b+a+2)
    #     -> 0^inf 1^b+1 A> 0^a+1 2^d-1    (Steps: b * (2(a+1) + 1) / Cumulative: 2ab + 5b + a + 2
    #     -> 0^inf 1^a+2 A> 0^b+2 2^d-2    (Steps: 2(b+1)(a+1) + 5(a+1) + (b+1) + 2)
    #   Total steps: 4ab + 8a + 8b + 12
    tape = Tape.Chain_Tape()
    tape.init(0, 0, self.options)
    tape.dir = Turing_Machine.RIGHT
    tape.tape[0] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 10),
    ]
    tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 4),
      Tape.Repeated_Symbol(0, 20),
    ]

    state_A = Turing_Machine.Simple_Machine_State(0)
    full_config = (state_A, tape, None)
    stripped_config = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, tape.tape)
    meta_rule = prover.prove_rule(stripped_config, full_config, delta_loop=26)

    # Check repr for base Diff_Rule
    r = repr(base_rule)
    self.assertIn("Diff Rule", r)
    self.assertIn("Level: 1", r)

    # Check that rule was proven successfully
    self.assertTrue(meta_rule)
    self.assertEqual(meta_rule.level, 1)
    self.assertEqual(meta_rule.depth, 2)

    # Check repr for depth-2 meta Diff_Rule
    r = repr(meta_rule)
    self.assertIn("Diff Rule", r)
    self.assertIn("Level: 1 (depth 2)", r)

    # Test rule on an example:
    #   1^10 A> 0^20 2^40 -> 1^48 A> 0^58 2^2
    tape = Tape.Chain_Tape()
    tape.init(0, 0, self.options)
    tape.dir = Turing_Machine.RIGHT
    tape.tape[0] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 10),
    ]
    tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 40),
      Tape.Repeated_Symbol(0, 20),
    ]

    full_config = (state_A, tape, None)

    success, rest = prover.apply_rule(meta_rule, full_config)
    self.assertTrue(success)
    result, _ = rest
    self.assertEqual(result.condition, Proof_System.APPLY_RULE)
    self.assertEqual(str(result.new_tape), "0^inf 1^50 -> 0^inf")
    # a = 10 + 2k ; b = 20 + 2k
    # Total steps = sum_{k=0}^{N-1} (4ab + 8a + 8b + 12)
    #   = sum_k (4 (10+2k) (20+2k) + 8 (10+2k + 20+2k) + 12)
    #   = 16 sum_k k^2  +  (240+32) sum_k k  +  (800+240+12) sum_k 1
    #   = 8/3 N(N-1)(2N-1) + 136 N(N-1) + 1052 N
    N = 20
    self.assertEqual(
      result.num_base_steps,
      N * (N - 1) * (2 * N - 1) * 8 / 3 + 136 * N * (N - 1) + 1052 * N,
    )

  def test_meta_linear_rule(self):
    """
    Test evaluation for a meta linear rule where substitution must happen within an ExpInt.
    """
    # TM I found this bug in.
    tm = IO.parse_tm("1RB1RA_0LC1RF_1LE1LD_0LB1LC_0RA---_0RD0LF")
    tm = Turing_Machine.Block_Macro_Machine(tm, 2)
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    self.options.compute_steps = False
    prover = Proof_System.Proof_System(tm, self.options, "")

    # Diff Rule 0:
    #   00^inf <E 11^b 10^1 00^a -> 00^inf <E 11^(b+2) 10^1 00^(a-1)
    tape = Tape.Chain_Tape()
    tape.init(0, 0, self.options)
    tape.dir = Turing_Machine.LEFT
    tape.tape[0] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
    ]
    tape.tape[1] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((1, 0)), 1),
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), 30),
      Tape.Repeated_Symbol(Block_Symbol((1, 0)), 1),
      Tape.Repeated_Symbol(Block_Symbol((1, 1)), 20),
    ]

    state_E = Turing_Machine.Simple_Machine_State(4)
    state_B = Turing_Machine.Simple_Machine_State(1)
    full_config = (state_E, tape, None)
    stripped_config = Proof_System.strip_config(state_E, Turing_Machine.LEFT, tape.tape)
    rule_d1 = prover.prove_rule(stripped_config, full_config, delta_loop=10)
    self.assertIsNotNone(rule_d1)
    self.assertIn("Diff Rule", repr(rule_d1))
    prover.add_rule(rule_d1, stripped_config)
    self.assertEqual(prover.num_rules, 1)
    # Test rule on an example: 00^30 depletes to 0, merging 10^1 10^1 -> 10^2
    success, rest = prover.apply_rule(rule_d1, full_config)
    self.assertTrue(success)
    result, _ = rest
    self.assertEqual(result.condition, Proof_System.APPLY_RULE)
    self.assertEqual(str(result.new_tape), "00^inf <- 11^80 10^2 00^inf")

    # Linear Rule (Level 2):
    #   00^inf 11^f B> 11^g -> 00^inf 11^(2f + 3) B> 11^(g - 1)
    tape = Tape.Chain_Tape()
    tape.init(0, 0, self.options)
    tape.dir = Turing_Machine.RIGHT
    tape.tape[0] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((1, 1)), 20),
    ]
    tape.tape[1] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((1, 0)), 1),
      Tape.Repeated_Symbol(Block_Symbol((1, 1)), 5),
    ]

    full_config = (state_B, tape, None)
    stripped_config = Proof_System.strip_config(state_B, Turing_Machine.RIGHT, tape.tape)
    rule_linear = prover.prove_rule(stripped_config, full_config, delta_loop=18)
    self.assertIsNotNone(rule_linear)
    self.assertTrue(isinstance(rule_linear, Proof_System.Iterated_Rule))
    self.assertEqual(rule_linear.level, 2)
    self.assertIn("Iterated Rule", repr(rule_linear))
    self.assertIn("Level:", repr(rule_linear))
    prover.add_rule(rule_linear, stripped_config)
    self.assertEqual(prover.num_rules, 2)
    # Test rule on an example: f=20, g=5 -> f = 23*2^5 - 3 = 733, g = 0
    success, rest = prover.apply_rule(rule_linear, full_config)
    self.assertTrue(success)
    result, _ = rest
    self.assertEqual(result.condition, Proof_System.APPLY_RULE)
    self.assertEqual(
      str(result.new_tape),
      "00^inf 11^(-3 + 23 * 2^5) -> 10^1 00^inf",
    )

    # Meta Rule (Level 3, infinite):
    #   00^inf 11^i B> 10^1 00^inf -> 00^inf 11^(-3 + 5 * 2^i) B> 10^1 00^inf
    tape = Tape.Chain_Tape()
    tape.init(0, 0, self.options)
    tape.dir = Turing_Machine.RIGHT
    tape.tape[0] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((1, 1)), 10),
    ]
    tape.tape[1] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((1, 0)), 1),
    ]

    full_config = (state_B, tape, None)
    stripped_config = Proof_System.strip_config(state_B, Turing_Machine.RIGHT, tape.tape)
    rule_meta = prover.prove_rule(stripped_config, full_config, delta_loop=12)
    # Check that rule was proven successfully
    self.assertIsNotNone(rule_meta)
    self.assertTrue(isinstance(rule_meta, Proof_System.Iterated_Rule))
    self.assertEqual(rule_meta.level, 3)
    self.assertTrue(rule_meta.infinite)
    self.assertIn("Iterated Rule", repr(rule_meta))
    self.assertIn("Level:", repr(rule_meta))

    # Test that applying the infinite rule returns INF_REPEAT
    success_inf, rest_inf = prover.apply_rule(rule_meta, full_config)
    self.assertTrue(success_inf)
    result_inf, _ = rest_inf
    self.assertEqual(result_inf.condition, Proof_System.INF_REPEAT)

  def test_apply_linear_rule_modes(self):
    """Test apply_linear_rule with prover_level=EXP and below-min configs."""
    # Setup same TM as test_meta_linear_rule
    tm = IO.parse_tm("1RB1RA_0LC1RF_1LE1LD_0LB1LC_0RA---_0RD0LF")
    tm = Turing_Machine.Block_Macro_Machine(tm, 2)
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    prover = Proof_System.Proof_System(tm, self.options, "")

    state_E = Turing_Machine.Simple_Machine_State(4)
    state_B = Turing_Machine.Simple_Machine_State(1)

    # Prove Diff Rule 0
    tape = Tape.Chain_Tape()
    tape.init(0, 0, self.options)
    tape.dir = Turing_Machine.LEFT
    tape.tape[0] = [Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat())]
    tape.tape[1] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((1, 0)), 1),
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), 30),
      Tape.Repeated_Symbol(Block_Symbol((1, 0)), 1),
      Tape.Repeated_Symbol(Block_Symbol((1, 1)), 20),
    ]
    full_config = (state_E, tape, None)
    stripped_config = Proof_System.strip_config(state_E, Turing_Machine.LEFT, tape.tape)
    rule_d1 = prover.prove_rule(stripped_config, full_config, delta_loop=10)
    self.assertIsNotNone(rule_d1)
    prover.add_rule(rule_d1, stripped_config)

    # Prove Linear Rule: 00^inf 11^f B> 11^g
    tape = Tape.Chain_Tape()
    tape.init(0, 0, self.options)
    tape.dir = Turing_Machine.RIGHT
    tape.tape[0] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((1, 1)), 20),
    ]
    tape.tape[1] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((1, 0)), 1),
      Tape.Repeated_Symbol(Block_Symbol((1, 1)), 5),
    ]
    full_config = (state_B, tape, None)
    stripped_config = Proof_System.strip_config(state_B, Turing_Machine.RIGHT, tape.tape)
    rule_linear = prover.prove_rule(stripped_config, full_config, delta_loop=18)
    self.assertIsNotNone(rule_linear)
    self.assertIsInstance(rule_linear, Proof_System.Iterated_Rule)
    self.assertFalse(rule_linear.infinite)

    # Test prover_level < ITERATED path in apply_linear_rule.
    prover3 = Proof_System.Proof_System(tm, self.options, "")
    prover3.prover_level = Proof_System.ProverLevel.EXP
    success_nml, rest_nml = prover3.apply_rule(rule_linear, full_config)
    self.assertTrue(success_nml)
    result_nml, _ = rest_nml
    self.assertEqual(result_nml.condition, Proof_System.APPLY_RULE)

    # Test below-min config in apply_linear_rule (g=0 < min=1).
    bad_tape = Tape.Chain_Tape()
    bad_tape.init(0, 0, self.options)
    bad_tape.dir = Turing_Machine.RIGHT
    bad_tape.tape[0] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((1, 1)), 20),
    ]
    bad_tape.tape[1] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((1, 0)), 1),
      Tape.Repeated_Symbol(Block_Symbol((1, 1)), 0),
    ]
    bad_config = (state_B, bad_tape, None)
    success_bad, _ = prover.apply_rule(rule_linear, bad_config)
    self.assertFalse(success_bad)

  def test_print_rules_mode(self):
    """Test --print-rules/--rules prints only newly proven rules without verbose prover steps."""
    for flag in ("--print-rules", "--rules"):
      parser = OptionParser()
      Simulator.add_option_group(parser)
      opts, _ = parser.parse_args([flag])
      self.assertTrue(opts.print_rules)
      self.assertFalse(opts.verbose_prover)

    tm = IO.parse_tm("1RB------_0RB0LC1LD_0LC1RA---_1LD0LE---_1RA0LE---")
    self.options.print_rules = True
    prover = Proof_System.Proof_System(tm, self.options, "")

    tape = Tape.Chain_Tape()
    tape.init(0, 0, self.options)
    tape.dir = Turing_Machine.RIGHT
    tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, 10)]
    tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 40),
      Tape.Repeated_Symbol(1, 30),
      Tape.Repeated_Symbol(0, 20),
    ]
    state_A = Turing_Machine.Simple_Machine_State(0)
    base_config = (state_A, tape, 42)
    base_stripped = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, tape.tape)

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
      base_rule = prover.prove_rule(base_stripped, base_config, delta_loop=5)
      self.assertIsNotNone(base_rule)
      prover.add_rule(base_rule, base_stripped)
      success, _ = prover.apply_rule(base_rule, base_config)
      self.assertTrue(success)

    output = buf.getvalue()
    self.assertIn("\nNew Rule:\n  Diff Rule 0\n  Level: 1\n", output)
    self.assertIn("  Start Config: ", output)
    self.assertIn("  Single Iter:\n    ", output)
    self.assertIn(" -> ", output)
    self.assertIn(" ≥ ", output)
    self.assertIn("  Loops: ", output)
    self.assertIn("  Steps: ", output)
    expected_total_loops = 42 + 1 + prover.num_loops + tm.total_eval_loops
    self.assertIn(f"  Proven at: {expected_total_loops}\n", output)
    self.assertNotIn("  Steps: (", output)
    self.assertNotIn("** Testing new rule **", output)
    self.assertNotIn("++ Applying Rule ++", output)

    # Verify unknown steps print as N/A and Iterated_Rule prints actual state instead of <>.
    self.options.compute_steps = False
    prover_no_steps = Proof_System.Proof_System(tm, self.options, "")
    buf_no_steps = io.StringIO()
    with contextlib.redirect_stdout(buf_no_steps):
      no_steps_rule = prover_no_steps.prove_rule(base_stripped, base_config, delta_loop=5)
      self.assertIsNotNone(no_steps_rule)
    self.assertIn("  Steps: N/A", buf_no_steps.getvalue())

    # Ensure prover.print_rules() method is not shadowed by the flag attribute.
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
      prover.print_rules()
    self.assertIn("Diff Rule 0", buf2.getvalue())

  def test_verbose_mode(self):
    """Test that verbose_prover=True doesn't crash and covers verbose print paths."""
    tm = IO.parse_tm("1RB------_0RB0LC1LD_0LC1RA---_1LD0LE---_1RA0LE---")
    self.options.prover_level = Proof_System.ProverLevel.EXP
    self.options.verbose_prover = True
    prover = Proof_System.Proof_System(tm, self.options, "")

    # Suppress the verbose output so test logs stay clean.
    dev_null = io.StringIO()

    # Prove a base Diff_Rule in verbose mode.
    tape = Tape.Chain_Tape()
    tape.init(0, 0, self.options)
    tape.dir = Turing_Machine.RIGHT
    tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, 10)]
    tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 40),
      Tape.Repeated_Symbol(1, 30),
      Tape.Repeated_Symbol(0, 20),
    ]
    state_A = Turing_Machine.Simple_Machine_State(0)
    base_config = (state_A, tape, None)
    base_stripped = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, tape.tape)

    with contextlib.redirect_stdout(dev_null):
      base_rule = prover.prove_rule(base_stripped, base_config, delta_loop=5)
    self.assertIsNotNone(base_rule)
    prover.add_rule(base_rule, base_stripped)

    # Apply the rule in verbose mode (covers apply_rule and apply_diff_rule verbose paths).
    with contextlib.redirect_stdout(dev_null):
      success, rest = prover.apply_rule(base_rule, base_config)
    self.assertTrue(success)
    result, _ = rest
    # Base rule applies finitely (steps printed in verbose).
    self.assertEqual(result.condition, Proof_System.APPLY_RULE)

    # Prove a meta Diff_Rule in verbose mode.
    tape2 = Tape.Chain_Tape()
    tape2.init(0, 0, self.options)
    tape2.dir = Turing_Machine.RIGHT
    tape2.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, 10)]
    tape2.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 4),
      Tape.Repeated_Symbol(0, 20),
    ]
    meta_config = (state_A, tape2, None)
    meta_stripped = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, tape2.tape)

    with contextlib.redirect_stdout(dev_null):
      meta_rule = prover.prove_rule(meta_stripped, meta_config, delta_loop=26)
    self.assertIsNotNone(meta_rule)
    prover.add_rule(meta_rule, meta_stripped)

    # Apply meta rule in verbose mode (covers apply_diff_rule verbose paths).
    with contextlib.redirect_stdout(dev_null):
      success2, rest2 = prover.apply_rule(meta_rule, meta_config)
    self.assertTrue(success2)
    result2, _ = rest2
    self.assertEqual(result2.condition, Proof_System.APPLY_RULE)

    # Apply a hand-crafted Diff_Rule with all non-negative diffs to get INF_REPEAT
    # (covers the INF_REPEAT verbose path in apply_diff_rule).
    a_expr = Algebraic_Expression.Expression_from_string("(a+1)")
    inf_init = Tape.Chain_Tape()
    inf_init.init(0, 0, self.options)
    inf_init.dir = Turing_Machine.RIGHT
    inf_init.tape[0] = [Tape.Repeated_Symbol(0, InfNat())]
    inf_init.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, a_expr),
    ]
    inf_diff = Tape.Chain_Tape()
    inf_diff.init(0, 0, self.options)
    inf_diff.dir = Turing_Machine.RIGHT
    inf_diff.tape[0] = [Tape.Repeated_Symbol(0, InfNat())]  # 0^inf unchanged
    inf_diff.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 1),
    ]  # diff = +1 (always grows)
    inf_rule = Proof_System.Diff_Rule(
      inf_init,
      inf_diff,
      state_A,
      Algebraic_Expression.ConstantToExpression(1),
      1,
      99,
      1,
      states_last_seen={},
    )
    inf_tape = Tape.Chain_Tape()
    inf_tape.init(0, 0, self.options)
    inf_tape.dir = Turing_Machine.RIGHT
    inf_tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat())]
    inf_tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 5),
    ]
    inf_config = (state_A, inf_tape, None)
    with contextlib.redirect_stdout(dev_null):
      success3, rest3 = prover.apply_rule(inf_rule, inf_config)
    self.assertTrue(success3)
    result3, _ = rest3
    self.assertEqual(result3.condition, Proof_System.INF_REPEAT)

  def test_apply_diff_rule_non_const_exp_int(self):
    """Test apply_diff_rule with multiple negative diffs where one block is a non-const ExpInt."""
    from Exp_Int import exp_int

    tm = IO.parse_tm("1RB1RA_0LC1RF_1LE1LD_0LB1LC_0RA---_0RD0LF")
    prover = Proof_System.Proof_System(tm, self.options, "")
    state_A = Turing_Machine.Simple_Machine_State(0)

    a_expr = Algebraic_Expression.Expression_from_string("(a+1)")
    b_expr = Algebraic_Expression.Expression_from_string("(b+1)")
    init_tape = Tape.Chain_Tape()
    init_tape.init(0, 0, self.options)
    init_tape.dir = Turing_Machine.RIGHT
    init_tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat())]
    init_tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, a_expr),
      Tape.Repeated_Symbol(2, b_expr),
    ]
    diff_tape = Tape.Chain_Tape()
    diff_tape.init(0, 0, self.options)
    diff_tape.dir = Turing_Machine.RIGHT
    diff_tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat())]
    diff_tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, -1),
      Tape.Repeated_Symbol(2, -1),
    ]
    rule = Proof_System.Diff_Rule(
      init_tape,
      diff_tape,
      state_A,
      Algebraic_Expression.ConstantToExpression(1),
      1,
      100,
      1,
      states_last_seen={},
    )

    x_expr = Algebraic_Expression.Expression_from_string("(x+5)")
    symbolic_exp = exp_int(3, x_expr)  # >= 3^5 = 243 >= 5

    # Case 1: Const limiting block first, provably larger symbolic ExpInt second -> succeeds.
    cur_tape = Tape.Chain_Tape()
    cur_tape.init(0, 0, self.options)
    cur_tape.dir = Turing_Machine.RIGHT
    cur_tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat())]
    cur_tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 5),
      Tape.Repeated_Symbol(2, symbolic_exp),
    ]
    success, res = prover.apply_rule(rule, (state_A, cur_tape, None))
    self.assertTrue(success)
    new_tape = res[0].new_tape
    # Block 1 depleted to 0 (removed); Block 2 reduced by 5.
    self.assertEqual(len(new_tape.tape[1]), 2)
    self.assertEqual(new_tape.tape[1][1].symbol, 2)
    self.assertTrue(Proof_System._nums_equal(new_tape.tape[1][1].num, symbolic_exp - 5))

    # Case 2: Provably larger symbolic ExpInt first, const limiting block second -> succeeds.
    cur_tape_rev = Tape.Chain_Tape()
    cur_tape_rev.init(0, 0, self.options)
    cur_tape_rev.dir = Turing_Machine.RIGHT
    cur_tape_rev.tape[0] = [Tape.Repeated_Symbol(0, InfNat())]
    cur_tape_rev.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, symbolic_exp),
      Tape.Repeated_Symbol(2, 5),
    ]
    success_rev, res_rev = prover.apply_rule(rule, (state_A, cur_tape_rev, None))
    self.assertTrue(success_rev)
    new_tape_rev = res_rev[0].new_tape
    self.assertEqual(len(new_tape_rev.tape[1]), 2)
    self.assertEqual(new_tape_rev.tape[1][1].symbol, 1)
    self.assertTrue(Proof_System._nums_equal(new_tape_rev.tape[1][1].num, symbolic_exp - 5))

    # Case 3: Incomparable symbolic ExpInt (3^(x+1) has min 3 < 5, unbounded above) -> fails.
    small_symbolic_exp = exp_int(3, Algebraic_Expression.Expression_from_string("(x+1)"))
    cur_tape_incomp = Tape.Chain_Tape()
    cur_tape_incomp.init(0, 0, self.options)
    cur_tape_incomp.dir = Turing_Machine.RIGHT
    cur_tape_incomp.tape[0] = [Tape.Repeated_Symbol(0, InfNat())]
    cur_tape_incomp.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 5),
      Tape.Repeated_Symbol(2, small_symbolic_exp),
    ]
    success_incomp, _ = prover.apply_rule(rule, (state_A, cur_tape_incomp, None))
    self.assertFalse(success_incomp)

    # Case 4: Non-limiting decreasing Algebraic_Expression records last_start in last_rule_var_info.
    ae_x = Algebraic_Expression.Expression_from_string("(x+6)")
    x_var = ae_x.variable_restricted()
    cur_tape_ae = Tape.Chain_Tape()
    cur_tape_ae.init(0, 0, self.options)
    cur_tape_ae.dir = Turing_Machine.RIGHT
    cur_tape_ae.tape[0] = [Tape.Repeated_Symbol(0, InfNat())]
    cur_tape_ae.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 3),
      Tape.Repeated_Symbol(2, ae_x),
    ]
    success_ae, _ = prover.apply_rule(rule, (state_A, cur_tape_ae, None))
    self.assertTrue(success_ae)
    # Start of last (3rd) iteration has x+4; min required is 1, so req_cur_min = 4 - 1 = 3.
    self.assertIn(x_var, prover.last_rule_var_info)
    req_cur_min, is_lim, req_min = prover.last_rule_var_info[x_var]
    self.assertEqual(req_cur_min, 3)
    self.assertFalse(is_lim)
    self.assertEqual(req_min, 1)

  def test_apply_linear_rule_multiple_decreasing_always_ge(self):
    """Test apply_linear_rule with multiple decreasing exponents where one is provably >= the other."""
    from Exp_Int import exp_int
    from Macro import Rule_Func

    tm = IO.parse_tm("1RB1RA_0LC1RF_1LE1LD_0LB1LC_0RA---_0RD0LF")
    prover = Proof_System.Proof_System(tm, self.options, "")
    state_A = Turing_Machine.Simple_Machine_State(0)

    a_var = Algebraic_Expression.Variable()
    b_var = Algebraic_Expression.Variable()
    var_list = [None, None, a_var, b_var]
    min_list = [InfNat(), InfNat(), 1, 1]
    func_list = [
      None,
      None,
      Rule_Func.Subtract_Func(var=a_var, min=1, const=1),
      Rule_Func.Subtract_Func(var=b_var, min=1, const=1),
    ]

    def make_tape(n1, n2):
      t = Tape.Chain_Tape()
      t.init(0, 0, self.options)
      t.dir = Turing_Machine.RIGHT
      t.tape[0] = [Tape.Repeated_Symbol(0, InfNat())]
      t.tape[1] = [
        Tape.Repeated_Symbol(0, InfNat()),
        Tape.Repeated_Symbol(1, n1),
        Tape.Repeated_Symbol(2, n2),
      ]
      return t

    iter_rule = Proof_System.Iterated_Rule(
      var_list=var_list,
      min_list=min_list,
      func_list=func_list,
      result_tape=make_tape(1, 1),
      num_steps=None,
      num_loops=5,
      rule_num=1,
      states_last_seen={},
      depth=2,
      initial_state=state_A,
    )

    symbolic_exp = exp_int(3, Algebraic_Expression.Expression_from_string("(x+5)"))
    small_symbolic_exp = exp_int(3, Algebraic_Expression.Expression_from_string("(x+1)"))

    # Provably larger symbolic ExpInt first, const second -> succeeds.
    ok, res = prover.apply_rule(iter_rule, (state_A, make_tape(symbolic_exp, 5), None))
    self.assertTrue(ok)
    self.assertTrue(Proof_System._nums_equal(res[0].new_tape.tape[1][1].num, symbolic_exp - 5))

    # Const first, provably larger symbolic ExpInt second -> succeeds.
    ok2, res2 = prover.apply_rule(iter_rule, (state_A, make_tape(5, symbolic_exp), None))
    self.assertTrue(ok2)
    self.assertTrue(Proof_System._nums_equal(res2[0].new_tape.tape[1][1].num, symbolic_exp - 5))

    # Incomparable -> fails.
    ok3, _ = prover.apply_rule(iter_rule, (state_A, make_tape(5, small_symbolic_exp), None))
    self.assertFalse(ok3)

  def test_7x2_a19_block2_proves_past_level4(self):
    """Regression test: Machines/7x2-a19 -n2 applies multi-decreasing Diff Rule via always_ge and proves Level >= 6."""
    import copy

    tm = IO.parse_tm("1RB0RG_1RC1RB_0RD1RZ_0LE0LD_0LF1LE_1RA1LF_1LC0RB")
    macro_tm = Turing_Machine.Backsymbol_Macro_Machine(Turing_Machine.Block_Macro_Machine(tm, 2))
    options = copy.copy(self.options)
    options.prover_level = Proof_System.ProverLevel.ITERATED
    options.compute_steps = False
    options.debug_reprove = True
    sim = Simulator.Simulator(macro_tm, options)
    sim.loop_run(10_000)
    self.assertEqual(sim.prover.num_failed_proofs, 0)
    self.assertGreaterEqual(max(sim.prover.num_rules_by_level), 6)

  def test_limited_rules_zero_dist_slicing(self):
    """Test that Limited_Diff_Rule with left_dist=0 or right_dist=0 slices and restores the tape properly."""
    tm = IO.parse_tm("1RB1RA_0LC1RF_1LE1LD_0LB1LC_0RA---_0RD0LF")
    prover = Proof_System.Proof_System(tm, self.options, "")
    state_A = Turing_Machine.Simple_Machine_State(0)

    expr_a = Algebraic_Expression.Expression_from_string("(a+2)")
    expr_b = Algebraic_Expression.Expression_from_string("(b+1)")

    # Construct a Limited_Diff_Rule with left_dist = 0, right_dist = 2
    initial_tape = Tape.Chain_Tape()
    initial_tape.init(0, 0, self.options)
    initial_tape.tape[0] = []
    initial_tape.tape[1] = [
      Tape.Repeated_Symbol(1, expr_a),
      Tape.Repeated_Symbol(0, expr_b),
    ]

    diff_tape = Tape.Chain_Tape()
    diff_tape.init(0, 0, self.options)
    diff_tape.tape[0] = []
    diff_tape.tape[1] = [
      Tape.Repeated_Symbol(1, -1),
      Tape.Repeated_Symbol(0, 2),
    ]

    rule = Proof_System.Diff_Rule(
      initial_tape,
      diff_tape=diff_tape,
      initial_state=state_A,
      num_steps=Algebraic_Expression.ConstantToExpression(3),
      num_loops=2,
      rule_num=0,
      depth=1,
      states_last_seen={},
      left_dist=0,
      right_dist=2,
    )

    # Full tape has untouched blocks on the left (and extra untouched blocks on the right).
    full_tape = Tape.Chain_Tape()
    full_tape.init(0, 0, self.options)
    full_tape.dir = Turing_Machine.RIGHT
    full_tape.tape[0] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 7),
      Tape.Repeated_Symbol(2, 9),
    ]
    full_tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 11),
      Tape.Repeated_Symbol(1, 5),
      Tape.Repeated_Symbol(0, 4),
    ]

    stripped_config = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, full_tape.tape)
    prover.add_rule(rule, stripped_config)

    # Now apply via try_apply_a_rule on a tape with completely different left-hand blocks.
    other_tape = Tape.Chain_Tape()
    other_tape.init(0, 0, self.options)
    other_tape.dir = Turing_Machine.RIGHT
    other_tape.tape[0] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(3, 42),
    ]
    other_tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 6),
      Tape.Repeated_Symbol(0, 3),
    ]
    other_stripped = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, other_tape.tape)
    res = prover.try_apply_a_rule(other_stripped, (state_A, other_tape, 10))
    self.assertIsNotNone(res)
    self.assertEqual(res.condition, Proof_System.APPLY_RULE)
    # 1^6 -> 1^1 (5 reps), 0^3 -> 0^(3 + 5*2) = 0^13, and left side 0^inf 3^42 is preserved!
    self.assertEqual(str(res.new_tape), "0^inf 3^42 -> 0^13 1^1 0^inf")

  def test_limited_rules_iterated_and_print_rules(self):
    """Test that Iterated_Rule is proven as a limited rule when limited_rules=True,
    can be applied to tapes with different untouched outer blocks, and prints cleanly.
    """
    tm = IO.parse_tm("1RB1RA_0LC1RF_1LE1LD_0LB1LC_0RA---_0RD0LF")
    tm = Turing_Machine.Block_Macro_Machine(tm, 2)
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    self.options.compute_steps = False
    prover = Proof_System.Proof_System(tm, self.options, "")

    state_E = Turing_Machine.Simple_Machine_State(4)
    state_B = Turing_Machine.Simple_Machine_State(1)

    # Prove Level 1 limited Diff_Rule:
    #   00^inf <E 11^b 10^1 00^a -> 00^inf <E 11^(b+2) 10^1 00^(a-1)
    tape = Tape.Chain_Tape()
    tape.init(0, 0, self.options)
    tape.dir = Turing_Machine.LEFT
    tape.tape[0] = [Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat())]
    tape.tape[1] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((1, 0)), 1),
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), 30),
      Tape.Repeated_Symbol(Block_Symbol((1, 0)), 1),
      Tape.Repeated_Symbol(Block_Symbol((1, 1)), 20),
    ]
    full_config = (state_E, tape, 0)
    stripped_config = Proof_System.strip_config(state_E, Turing_Machine.LEFT, tape.tape)
    rule_d1 = prover.prove_rule(stripped_config, full_config, delta_loop=10)
    self.assertIsNotNone(rule_d1)
    self.assertTrue(rule_d1.is_limited)
    self.assertEqual(rule_d1.left_dist, 1)
    self.assertEqual(rule_d1.right_dist, 3)
    prover.add_rule(rule_d1, stripped_config)

    # Prove Level 2 limited Iterated_Rule (which uses rule_d1 even when extra blocks are on the right!):
    tape_lin = Tape.Chain_Tape()
    tape_lin.init(0, 0, self.options)
    tape_lin.dir = Turing_Machine.RIGHT
    tape_lin.tape[0] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((1, 1)), 20),
    ]
    tape_lin.tape[1] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((1, 0)), 1),
      Tape.Repeated_Symbol(Block_Symbol((1, 1)), 5),
    ]
    full_config_lin = (state_B, tape_lin, 100)
    stripped_config_lin = Proof_System.strip_config(state_B, Turing_Machine.RIGHT, tape_lin.tape)
    rule_linear = prover.prove_rule(stripped_config_lin, full_config_lin, delta_loop=18)
    self.assertIsNotNone(rule_linear)
    self.assertIsInstance(rule_linear, Proof_System.Iterated_Rule)
    self.assertEqual(rule_linear.level, 2)
    self.assertTrue(rule_linear.is_limited)
    self.assertEqual(rule_linear.left_dist, 2)
    self.assertEqual(rule_linear.right_dist, 1)
    self.assertIn("Iterated Rule", repr(rule_linear))
    prover.add_rule(rule_linear, stripped_config_lin)

    # Verify that try_apply_a_rule finds and applies the Level 2 limited Iterated_Rule
    # even on a tape with extra untouched blocks on the right!
    tape_lin_extra = Tape.Chain_Tape()
    tape_lin_extra.init(0, 0, self.options)
    tape_lin_extra.dir = Turing_Machine.RIGHT
    tape_lin_extra.tape[0] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((1, 1)), 20),
    ]
    tape_lin_extra.tape[1] = [
      Tape.Repeated_Symbol(Block_Symbol((0, 0)), InfNat()),
      Tape.Repeated_Symbol(Block_Symbol((0, 1)), 42),
      Tape.Repeated_Symbol(Block_Symbol((1, 0)), 7),
      Tape.Repeated_Symbol(Block_Symbol((1, 1)), 5),
    ]
    stripped_lin_extra = Proof_System.strip_config(state_B, Turing_Machine.RIGHT, tape_lin_extra.tape)
    res = prover.try_apply_a_rule(stripped_lin_extra, (state_B, tape_lin_extra, 200))
    self.assertIsNotNone(res)
    self.assertEqual(res.condition, Proof_System.APPLY_RULE)
    self.assertEqual(res.left_dist, 2)
    self.assertEqual(res.right_dist, 1)
    self.assertEqual(
      str(res.new_tape),
      "00^inf 11^(-3 + 23 * 2^5) -> 10^7 01^42 00^inf",
    )

    # Verify that print_rules outputs both limited rules cleanly.
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
      prover.print_rules()
    output = buf.getvalue()
    self.assertIn("Rule 0", output)
    self.assertIn("Iterated Rule 1", output)

  def test_compositional_context_tracking_meta_limited_diff_rule(self):
    """Test that proving a Level 2 meta Diff_Rule with limited_rules=True accurately tracks
    the context (left_dist, right_dist) touched by both its direct steps and its Level 1 sub-rule,
    leaving untouched outer blocks out of the limited rule.
    """
    tm = IO.parse_tm("1RB------_0RB0LC1LD_0LC1RA---_1LD0LE---_1RA0LE---")
    self.options.prover_level = Proof_System.ProverLevel.EXP
    prover = Proof_System.Proof_System(tm, self.options, "")

    state_A = Turing_Machine.Simple_Machine_State(0)

    # Prove Level 1 base rule with extra untouched blocks on both sides:
    #   [0^inf 2^50] 1^a A> 0^b 1^c [2^40 0^inf] -> [0^inf 2^50] 1^(a+1) A> 0^b 1^(c-1) [2^40 0^inf]
    tape = Tape.Chain_Tape()
    tape.init(0, 0, self.options)
    tape.dir = Turing_Machine.RIGHT
    tape.tape[0] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 50),
      Tape.Repeated_Symbol(1, 10),
    ]
    tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 40),
      Tape.Repeated_Symbol(1, 30),
      Tape.Repeated_Symbol(0, 20),
    ]
    full_config = (state_A, tape, 0)
    stripped_config = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, tape.tape)
    base_rule = prover.prove_rule(stripped_config, full_config, delta_loop=5)
    self.assertIsNotNone(base_rule)
    self.assertEqual(base_rule.level, 1)
    self.assertEqual(base_rule.left_dist, 1)
    self.assertEqual(base_rule.right_dist, 2)
    prover.add_rule(base_rule, stripped_config)

    # Now prove Level 2 meta Diff_Rule with extra untouched blocks on the right:
    #   0^inf 1^a A> 0^b 2^d [1^88 0^inf]
    # Note: the meta rule touches `0^inf` and `1^a` on the left (left_dist=2) and `0^b` and `2^d`
    # on the right (right_dist=2), while applying `base_rule` inside `gen_sim`, leaving `1^88 0^inf`
    # on the right completely untouched!
    tape2 = Tape.Chain_Tape()
    tape2.init(0, 0, self.options)
    tape2.dir = Turing_Machine.RIGHT
    tape2.tape[0] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 10),
    ]
    tape2.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 88),
      Tape.Repeated_Symbol(2, 4),
      Tape.Repeated_Symbol(0, 20),
    ]
    full_config2 = (state_A, tape2, 10)
    stripped_config2 = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, tape2.tape)
    meta_rule = prover.prove_rule(stripped_config2, full_config2, delta_loop=26)
    self.assertIsNotNone(meta_rule)
    self.assertEqual(meta_rule.level, 1)
    self.assertEqual(meta_rule.depth, 2)
    self.assertEqual(meta_rule.left_dist, 2)
    self.assertEqual(meta_rule.right_dist, 2)
    prover.add_rule(meta_rule, stripped_config2)
    self.assertEqual(prover.num_meta_diff_rules, 1)

    # Apply the Level 2 Limited_Diff_Rule to a tape with completely different right-hand outer blocks!
    tape3 = Tape.Chain_Tape()
    tape3.init(0, 0, self.options)
    tape3.dir = Turing_Machine.RIGHT
    tape3.tape[0] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(1, 10),
    ]
    tape3.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 99),
      Tape.Repeated_Symbol(1, 77),
      Tape.Repeated_Symbol(2, 40),
      Tape.Repeated_Symbol(0, 20),
    ]
    stripped_config3 = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, tape3.tape)
    res3 = prover.try_apply_a_rule(stripped_config3, (state_A, tape3, 20))
    self.assertIsNotNone(res3)
    self.assertEqual(res3.condition, Proof_System.APPLY_RULE)
    self.assertEqual(str(res3.new_tape), "0^inf 1^50 -> 0^60 1^77 2^99 0^inf")

  def test_10x2_green_limited_rules_no_rule_inflation(self):
    """Test that 10x2-Green with limited_rules=True proves only 1 rule per level (3 total)
    and halts with the exact expected tape.
    """
    tm = IO.parse_tm("1LB1RZ_0LC1LC_0LD0LC_1LE1RA_0LF0LE_1LG1RD_0LH0LG_1LI1RF_0LJ0LI_1RJ1RH")
    tm = Turing_Machine.Block_Macro_Machine(tm, 2)
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    self.options.compute_steps = False

    sim = Simulator.Simulator(tm, self.options)
    while sim.op_state == Turing_Machine.RUNNING:
      sim.step()

    self.assertEqual(sim.op_state, Turing_Machine.HALT)
    self.assertEqual(sim.prover.num_rules, 3)
    self.assertEqual(dict(sim.prover.num_rules_by_level), {1: 1, 2: 1, 3: 1})
    self.assertEqual(sim.get_nonzeros().approx_str(), "~ 10^^~ 10^^3.1")

  def test_limited_rules_priority(self):
    """Test that try_apply_a_limited_rule prioritizes higher level rules first,
    and among same level, later proven rules first.
    """
    tm = IO.parse_tm("1RB3RB3LB0RB0LA_2LB3RA3RB4RA2LA")
    self.options.prover_level = Proof_System.ProverLevel.EXP
    prover = Proof_System.Proof_System(tm, self.options, "")

    state_A = Turing_Machine.Simple_Machine_State(0)
    tape = Tape.Chain_Tape()
    tape.init(0, 0, self.options)
    tape.dir = Turing_Machine.RIGHT
    tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, 10)]
    tape.tape[1] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(2, 10)]
    full_config = (state_A, tape, 0)
    stripped_config = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, tape.tape)

    # Create dummy diff tapes for testing
    diff_tape1 = tape.copy()
    diff_tape1.tape[0] = [Tape.Repeated_Symbol(1, 1)]
    diff_tape1.tape[1] = [Tape.Repeated_Symbol(2, -1)]

    diff_tape2 = tape.copy()
    diff_tape2.tape[0] = [Tape.Repeated_Symbol(1, 2)]
    diff_tape2.tape[1] = [Tape.Repeated_Symbol(2, -2)]

    diff_tape3 = tape.copy()
    diff_tape3.tape[0] = [Tape.Repeated_Symbol(1, 3)]
    diff_tape3.tape[1] = [Tape.Repeated_Symbol(2, -3)]

    # Rule 1: Depth 1, rule_num 1
    init_tape = tape.copy()
    init_tape.tape[0] = [Tape.Repeated_Symbol(1, Algebraic_Expression.Expression_from_string("(a+1)"))]
    init_tape.tape[1] = [Tape.Repeated_Symbol(2, Algebraic_Expression.Expression_from_string("(b+1)"))]
    r1 = Proof_System.Diff_Rule(
      init_tape.copy(),
      diff_tape1,
      state_A,
      num_steps=1,
      num_loops=1,
      rule_num=1,
      depth=1,
      states_last_seen={},
      left_dist=1,
      right_dist=1,
    )
    # Rule 2: Depth 1, rule_num 2 (later proven)
    r2 = Proof_System.Diff_Rule(
      init_tape.copy(),
      diff_tape2,
      state_A,
      num_steps=2,
      num_loops=2,
      rule_num=2,
      depth=1,
      states_last_seen={},
      left_dist=1,
      right_dist=1,
    )
    # Rule 3: Depth 2, rule_num 0 (lower rule_num, but higher depth)
    r3 = Proof_System.Diff_Rule(
      init_tape.copy(),
      diff_tape3,
      state_A,
      num_steps=3,
      num_loops=3,
      rule_num=0,
      depth=2,
      states_last_seen={},
      left_dist=1,
      right_dist=1,
    )

    # 1. Add r1 and r2 (both Level 1). r2 (later proven) should have priority over r1.
    prover.add_rule(r1, stripped_config)
    prover.add_rule(r2, stripped_config)

    res = prover.try_apply_a_limited_rule(stripped_config, full_config)
    self.assertIsNotNone(res)
    self.assertEqual(r2.num_uses, 1)
    self.assertEqual(r1.num_uses, 0)

    # 2. Add r3 (Level 2). r3 should now have priority over both r1 and r2 even though its rule_num is 0.
    prover.add_rule(r3, stripped_config)
    res = prover.try_apply_a_limited_rule(stripped_config, full_config)
    self.assertIsNotNone(res)
    self.assertEqual(r3.num_uses, 1)
    self.assertEqual(r2.num_uses, 1)
    self.assertEqual(r1.num_uses, 0)

  def test_const_non_one_block_diff_rule_and_coexistence(self):
    # Machine reads two 1s one-by-one (via A->B->C) before incrementing 2s counter on left:
    # 0^inf 2^5 1^2 <A 0^inf -> ... -> 0^inf 2^4 1^2 <A 0^inf
    tm = IO.parse_tm("0LA0LB1RC_---0LA---_1RD------_1RE------_0LF------_---0LA---")
    state_A = Turing_Machine.Simple_Machine_State(0)

    for limited_rules in (False, True):
      with self.subTest(limited_rules=limited_rules):
        self.options.limited_rules = limited_rules
        self.options.const_blocks = False
        prover = Proof_System.Proof_System(tm, self.options, "")

        tape2 = Tape.Chain_Tape()
        tape2.init(0, Turing_Machine.LEFT, self.options)
        tape2.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(2, 5), Tape.Repeated_Symbol(1, 2)]
        tape2.tape[1] = [Tape.Repeated_Symbol(0, InfNat())]

        stripped_config = Proof_System.strip_config(state_A, Turing_Machine.LEFT, tape2.tape)
        full_config2 = (state_A, tape2, 0)

        # Without const_blocks, 1^(x+2) depletes to x and fails with Exponent below min.
        self.assertIsNone(prover.prove_rule(stripped_config, full_config2, delta_loop=7))

        # Pinning (0, 2) keeps 1^2 constant and proves a valid Diff_Rule.
        rule_const2 = prover.prove_rule(stripped_config, full_config2, delta_loop=7, const_blocks={(0, 2)})
        self.assertIsInstance(rule_const2, Proof_System.Diff_Rule)
        prover.add_rule(rule_const2, stripped_config)

        # Same stripped_config with 1^3 must NOT match rule_const2, and returns None (not NOTHING_TO_DO).
        tape3 = tape2.copy()
        tape3.tape[0][2].num = 3
        full_config3 = (state_A, tape3, 10)
        self.assertEqual(prover.apply_rule(rule_const2, full_config3), (False, Proof_System.CONST_MISMATCH))
        if limited_rules:
          self.assertIsNone(prover.try_apply_a_limited_rule(stripped_config, full_config3))
        self.assertIsNone(prover.try_apply_a_rule(stripped_config, full_config3))

        # A second rule (e.g., for 1^3) coexists without overwriting rule_const2.
        tape3_alt = tape3.copy()
        init3 = Tape.Chain_Tape()
        init3.init(0, Turing_Machine.LEFT, self.options)
        init3.tape[0] = [
          Tape.Repeated_Symbol(0, InfNat()),
          Tape.Repeated_Symbol(2, Algebraic_Expression.Expression_from_string("(a+2)")),
          Tape.Repeated_Symbol(1, 3),
        ]
        init3.tape[1] = [Tape.Repeated_Symbol(0, InfNat())]
        diff3 = Tape.Chain_Tape()
        diff3.init(0, Turing_Machine.LEFT, self.options)
        diff3.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(2, -1), Tape.Repeated_Symbol(1, 0)]
        diff3.tape[1] = [Tape.Repeated_Symbol(0, InfNat())]
        if limited_rules:
          for d, dist in ((0, rule_const2.left_dist), (1, rule_const2.right_dist)):
            init3.tape[d] = Proof_System._slice_tape_tail(init3.tape[d], dist)
            diff3.tape[d] = Proof_System._slice_tape_tail(diff3.tape[d], dist)
        rule_const3 = Proof_System.Diff_Rule(
          init3,
          diff3,
          state_A,
          Algebraic_Expression.ConstantToExpression(7),
          num_loops=7,
          rule_num=1,
          depth=1,
          states_last_seen={},
          left_dist=rule_const2.left_dist if limited_rules else None,
          right_dist=rule_const2.right_dist if limited_rules else None,
        )
        prover.add_rule(rule_const3, stripped_config)
        if not limited_rules:
          self.assertEqual(len(prover.rules[stripped_config]), 2)

        res2 = prover.try_apply_a_rule(stripped_config, (state_A, tape2.copy(), 20))
        self.assertEqual(res2.condition, Proof_System.APPLY_RULE)
        # 2^5 depletes to 0 under default exp_zero_exponents_end=True, leaving [0^inf, 1^2].
        self.assertEqual(len(res2.new_tape.tape[0]), 2)
        self.assertEqual(res2.new_tape.tape[0][1].symbol, 1)
        self.assertEqual(res2.new_tape.tape[0][1].num, 2)

        res3 = prover.try_apply_a_rule(stripped_config, (state_A, tape3_alt, 30))
        self.assertEqual(res3.condition, Proof_System.APPLY_RULE)
        self.assertEqual(res3.new_tape.tape[0][1].num, 1)
        self.assertEqual(res3.new_tape.tape[0][2].num, 3)

  def test_const_non_one_block_iterated_rules(self):
    tm = IO.parse_tm("1RB---_---0LA")
    prover = Proof_System.Proof_System(tm, self.options, "")
    state_A = Turing_Machine.Simple_Machine_State(0)

    def make_tape(a_val, c_val):
      t = Tape.Chain_Tape()
      t.init(0, Turing_Machine.RIGHT, self.options)
      t.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, c_val)]
      t.tape[1] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, a_val)]
      return t

    # Unchanged constant c=2 -> Iterated_Rule accepts and enforces == 2.
    a_expr = Algebraic_Expression.Expression_from_string("(a+2)")
    var_a = a_expr.variable_restricted()
    var_list = [None, None, None, var_a]
    min_list = [InfNat(), 2, InfNat(), 1]

    lin_result_tape = make_tape(2 * Algebraic_Expression.VariableToExpression(var_a) + 1, 2)
    iter_rule, err = Proof_System.Iterated_Rule.try_gen(
      var_list, min_list, lin_result_tape, Algebraic_Expression.ConstantToExpression(1), 1, 0, {}, 1
    )
    self.assertIsNone(err)
    self.assertIsNotNone(iter_rule)
    self.assertEqual(prover.apply_rule(iter_rule, (state_A, make_tape(3, 4), 0)), (False, Proof_System.CONST_MISMATCH))
    ok, _ = prover.apply_rule(iter_rule, (state_A, make_tape(3, 2), 0))
    self.assertTrue(ok)

    # Changed constant 2 -> 3: Iterated_Rule and prove_rule reject.
    changed_tape = make_tape(Algebraic_Expression.VariableToExpression(var_a) + 1, 3)
    bad_lin, lin_err = Proof_System.Iterated_Rule.try_gen(
      var_list, min_list, changed_tape, Algebraic_Expression.ConstantToExpression(1), 1, 2, {}, 1
    )
    self.assertIsNone(bad_lin)
    self.assertIn("Constant mismatch", lin_err)

    # prove_rule returns None if a pinned constant block changes value (1^2 -> 1^4 over 2 steps).
    inc_tm = IO.parse_tm("---1RB_---1RA")
    inc_prover = Proof_System.Proof_System(inc_tm, self.options, "")
    inc_tape = Tape.Chain_Tape()
    inc_tape.init(0, Turing_Machine.RIGHT, self.options)
    inc_tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, 2)]
    inc_tape.tape[1] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, 6)]
    inc_stripped = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, inc_tape.tape)
    self.assertIsNone(inc_prover.prove_rule(inc_stripped, (state_A, inc_tape, 0), delta_loop=2, const_blocks={(0, 1)}))
    self.assertEqual(inc_prover.last_prove_fail_reason, Proof_System.CONST_MISMATCH)

  def test_exp_const_blocks_dynamic_specialization(self):
    # Without --exp-const-blocks, proving fails on depleted 1^(x+2); with it, x=0 is discovered mid-proof.
    tm = IO.parse_tm("0LA0LB1RC_---0LA---_1RD------_1RE------_0LF------_---0LA---")
    state_A = Turing_Machine.Simple_Machine_State(0)

    for limited_rules in (False, True):
      with self.subTest(limited_rules=limited_rules):
        self.options.limited_rules = limited_rules
        self.options.const_blocks = False
        prover_off = Proof_System.Proof_System(tm, self.options, "")

        tape2 = Tape.Chain_Tape()
        tape2.init(0, Turing_Machine.LEFT, self.options)
        tape2.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(2, 5), Tape.Repeated_Symbol(1, 2)]
        tape2.tape[1] = [Tape.Repeated_Symbol(0, InfNat())]
        stripped_config = Proof_System.strip_config(state_A, Turing_Machine.LEFT, tape2.tape)
        full_config2 = (state_A, tape2, 0)

        self.assertIsNone(prover_off.prove_rule(stripped_config, full_config2, delta_loop=7))

        self.options.const_blocks = True
        prover_on = Proof_System.Proof_System(tm, self.options, "")
        rule = prover_on.prove_rule(stripped_config, full_config2, delta_loop=7)
        self.assertIsInstance(rule, Proof_System.Diff_Rule)
        const_block = rule.initial_tape.tape[0][-1]
        self.assertEqual(const_block.symbol, 1)
        self.assertEqual(const_block.num, 2)
        self.assertEqual(rule.num_steps, 7)
        prover_on.add_rule(rule, stripped_config)

        res_ok = prover_on.try_apply_a_rule(stripped_config, (state_A, tape2.copy(), 0))
        self.assertEqual(res_ok.condition, Proof_System.APPLY_RULE)
        # 2^5 depletes to 0 under default exp_zero_exponents_end=True, leaving [0^inf, 1^2].
        self.assertEqual(len(res_ok.new_tape.tape[0]), 2)
        self.assertEqual(res_ok.new_tape.tape[0][1].symbol, 1)
        self.assertEqual(res_ok.new_tape.tape[0][1].num, 2)

        tape3 = tape2.copy()
        tape3.tape[0][2].num = 3
        self.assertIsNone(prover_on.try_apply_a_rule(stripped_config, (state_A, tape3, 0)))

  def test_specialize_var_zero_merges_and_updates_state(self):
    # Verify _specialize_var_zero collapses zeroed interior blocks, merges adjacent identical symbols,
    # updates min_untouched_prefix, and substitutes x=0 into step_num and states_last_seen.
    tm = IO.parse_tm("1RB---_---0LA")
    prover = Proof_System.Proof_System(tm, self.options, "")
    sim = Simulator.Simulator(tm, self.options, init_tape=False, is_base_simulator=False)
    x = Algebraic_Expression.Variable()
    y = Algebraic_Expression.Variable()
    x_expr = Algebraic_Expression.VariableToExpression(x)
    y_expr = Algebraic_Expression.VariableToExpression(y)

    init_tape = Tape.Chain_Tape()
    init_tape.init(0, Turing_Machine.LEFT, self.options)
    init_tape.tape[0] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 4),
      Tape.Repeated_Symbol(1, Algebraic_Expression.VarPlusConstExpression(x, 2)),
    ]
    init_tape.tape[1] = [Tape.Repeated_Symbol(0, InfNat())]

    sim.tape = Tape.Chain_Tape()
    sim.tape.init(0, Turing_Machine.LEFT, self.options)
    sim.tape.tape[0] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 4),
      Tape.Repeated_Symbol(1, x_expr),
      Tape.Repeated_Symbol(2, y_expr + 3),
    ]
    sim.tape.tape[1] = [Tape.Repeated_Symbol(0, InfNat())]
    sim.min_untouched_prefix = {Turing_Machine.LEFT: 2, Turing_Machine.RIGHT: 1}
    sim.step_num = 3 * x_expr + y_expr + 5
    state_A = Turing_Machine.Simple_Machine_State(0)
    sim.states_last_seen = {state_A: 2 * x_expr + 1}
    min_val = {x: 0, y: 1}

    Proof_System._specialize_var_zero(x, init_tape, sim, min_val)

    self.assertEqual(init_tape.tape[0][2].num, 2)
    self.assertNotIsInstance(init_tape.tape[0][2].num, Algebraic_Expression.Expression)
    self.assertEqual(len(sim.tape.tape[0]), 2)
    self.assertEqual(sim.tape.tape[0][1].symbol, 2)
    self.assertEqual(sim.tape.tape[0][1].num, y_expr + 7)
    self.assertEqual(sim.min_untouched_prefix[Turing_Machine.LEFT], 1)
    self.assertEqual(sim.step_num, y_expr + 5)
    self.assertEqual(sim.states_last_seen[state_A], 1)
    self.assertNotIn(x, min_val)
    self.assertIn(y, min_val)
    _ = prover

  def test_only_record_configs(self):
    # Default must be False.
    self.assertFalse(Simulator.create_default_options().only_record_configs)

    # With --only-record-configs, Simulator tracks finite macro tape size accurately,
    # skips saving non-record configs, still applies proven rules, and proves 10x2-Green cleanly.
    tm = IO.parse_tm("1LB1RZ_0LC1LC_0LD0LC_1LE1RA_0LF0LE_1LG1RD_0LH0LG_1LI1RF_0LJ0LI_1RJ1RH")
    tm = Turing_Machine.Block_Macro_Machine(tm, 2)
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    self.options.compute_steps = False
    self.options.only_record_configs = True

    sim = Simulator.Simulator(tm, self.options)
    self.assertTrue(sim.only_record_configs)
    max_past = 0
    while sim.op_state == Turing_Machine.RUNNING:
      was_rec = sim._last_step_was_record
      prev_len = len(sim.prover.past_configs)
      sim.step()
      base_size = sim.tape.get_base_size()
      self.assertFalse(sim._cur_span > base_size or base_size > sim._cur_span)
      # A non-record step must never grow past_configs (can only stay equal or clear if a rule applied).
      if not was_rec:
        self.assertLessEqual(len(sim.prover.past_configs), prev_len)
      max_past = max(max_past, len(sim.prover.past_configs))

    self.assertEqual(sim.op_state, Turing_Machine.HALT)
    self.assertEqual(sim.prover.num_rules, 3)
    self.assertEqual(sim.prover.num_failed_proofs, 0)
    self.assertLess(max_past, 200)

  def test_green20_zero_min_and_deplete_to_zero(self):
    # Verify that on Green(20), Level 1 Diff_Rule 0 is proven with d>=0 (omitted block allowed)
    # and c>=1 (depletes to 0 and merges surrounding 1s), allowing Level 2 Iterated_Rule 1
    # to be proven in 10 loops (instead of 21) with l|0 and j|1.
    import Green

    tm = Green.green_machine(20)
    tm = Turing_Machine.Block_Macro_Machine(tm, 1)
    tm = Turing_Machine.Backsymbol_Macro_Machine(tm)
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    self.options.only_record_configs = True
    self.options.zero_exponents_start = True

    sim = Simulator.Simulator(tm, self.options)
    while sim.op_state == Turing_Machine.RUNNING and sim.total_loops < 300:
      sim.step()

    self.assertIn(0, sim.prover.rules)
    rule0 = sim.prover.rules[0]
    self.assertIsInstance(rule0, Proof_System.Diff_Rule)
    self.assertEqual(rule0.num_loops, 6)
    # Initial tape of Diff Rule 0 has 0^(d) (min 0) and 0^(c + 1) (min 1).
    self.assertEqual(rule0.initial_tape.tape[1][-1].num.const, 0)
    self.assertEqual(rule0.initial_tape.tape[1][-3].num.const, 1)

    self.assertIn(1, sim.prover.rules)
    rule1 = sim.prover.rules[1]
    self.assertIsInstance(rule1, Proof_System.Iterated_Rule)
    self.assertEqual(rule1.level, 2)
    self.assertEqual(rule1.num_loops, 10)
    self.assertEqual(rule1.min_list, [InfNat(), 1, 2, 0])
    var_l = Algebraic_Expression.VariableToExpression(rule1.var_list[3])
    self.assertEqual(rule1.num_steps, 3 * var_l**2 + 37 * var_l + 112)

    self.assertIn(2, sim.prover.rules)
    rule2 = sim.prover.rules[2]
    self.assertIsInstance(rule2, Proof_System.Iterated_Rule)
    self.assertEqual(rule2.level, 3)
    self.assertEqual(rule2.num_loops, 18)
    self.assertEqual(rule2.min_list, [InfNat(), 1, 3, 0])

  def test_exp_zero_exponents_start_and_end_split(self):
    import Green

    def run_green20(start=False, end=False):
      tm = Green.green_machine(20)
      tm = Turing_Machine.Block_Macro_Machine(tm, 1)
      tm = Turing_Machine.Backsymbol_Macro_Machine(tm)
      opts = Simulator.create_default_options()
      opts.prover_level = Proof_System.ProverLevel.ITERATED
      opts.limited_rules = True
      opts.const_blocks = True
      opts.only_record_configs = True
      opts.zero_exponents_start = start
      opts.zero_exponents_end = end
      opts.debug_reprove = True
      opts.compute_steps = False
      sim = Simulator.Simulator(tm, opts)
      while sim.op_state == Turing_Machine.RUNNING and sim.total_loops < 200:
        sim.step()
      return sim

    # Neither: Rule 0 has min 1 on growing block and min 2 on decreasing block (never 0).
    sim_none = run_green20()
    r0_none = sim_none.prover.rules[0]
    self.assertEqual(r0_none.initial_tape.tape[1][-1].num.const, 1)
    self.assertEqual(r0_none.initial_tape.tape[1][-3].num.const, 2)
    for r in sim_none.prover.rules.values():
      self.assertEqual(Proof_System._rule_zero_min_slots(r), ())

    # Start-only: Rule 0 starts at 0 on growing block, but decreasing block still stays >= 1 (min 2).
    sim_start = run_green20(start=True)
    r0_start = sim_start.prover.rules[0]
    self.assertEqual(r0_start.initial_tape.tape[1][-1].num.const, 0)
    self.assertEqual(r0_start.initial_tape.tape[1][-3].num.const, 2)

    # End-only: Rule 0 depletes decreasing block to 0 (min 1), but no rule has a 0-min starting slot.
    sim_end = run_green20(end=True)
    r0_end = sim_end.prover.rules[0]
    self.assertEqual(r0_end.initial_tape.tape[1][-1].num.const, 1)
    self.assertEqual(r0_end.initial_tape.tape[1][-3].num.const, 1)
    for r in sim_end.prover.rules.values():
      self.assertEqual(Proof_System._rule_zero_min_slots(r), ())

    # Both enabled: Rule 0 has min 0 on growing block and min 1 on decreasing block.
    sim_both = run_green20(start=True, end=True)
    r0_both = sim_both.prover.rules[0]
    self.assertEqual(r0_both.initial_tape.tape[1][-1].num.const, 0)
    self.assertEqual(r0_both.initial_tape.tape[1][-3].num.const, 1)

  def test_last_rule_var_info_non_limiting_req_min_ge_2(self):
    # Regression test: under exp_zero_exponents_end=True, a sub-rule with a non-limiting
    # block requiring req_min >= 2 must record req_cur_min = K - req_min (not K - req_min + 1),
    # so the outer rule's req_min_outer = C - min_val + 0 preserves req_min instead of req_min - 1.
    tm = IO.parse_tm("1RB---_---0LA")
    state_A = Turing_Machine.Simple_Machine_State(0)

    def make_tape(left_ones, right_ones):
      t = Tape.Chain_Tape()
      t.init(0, Turing_Machine.RIGHT, self.options)
      t.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, left_ones)]
      t.tape[1] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, right_ones)]
      return t

    a_expr = Algebraic_Expression.Expression_from_string("(a+2)")  # non-limiting, req_min = 2
    b_expr = Algebraic_Expression.Expression_from_string("(b+1)")  # limiting, req_min = 1
    diff_rule = Proof_System.Diff_Rule(
      make_tape(a_expr, b_expr),
      make_tape(1, -1),
      state_A,
      Algebraic_Expression.ConstantToExpression(1),
      num_loops=1,
      rule_num=0,
      depth=1,
      states_last_seen={},
    )
    var_a = a_expr.variable_restricted()
    var_b = b_expr.variable_restricted()
    lin_res_tape = make_tape(
      2 * Algebraic_Expression.VariableToExpression(var_a) + 1,
      Algebraic_Expression.VariableToExpression(var_b) - 1,
    )
    lin_rule, err = Proof_System.Iterated_Rule.try_gen(
      [None, var_a, None, var_b],
      [InfNat(), 2, InfNat(), 1],
      lin_res_tape,
      None,
      num_loops=1,
      rule_num=1,
      states_last_seen={},
      depth=2,
      initial_state=state_A,
    )
    self.assertIsNone(err)

    # Outer tape has x + 5 in the non-limiting slot (K = 5) and constant 3 in the limiting slot.
    x_var = Algebraic_Expression.Variable()
    x_expr = Algebraic_Expression.VariableToExpression(x_var) + 5

    for end_flag, expected_req_cur_min in ((False, 4), (True, 3)):
      with self.subTest(exp_zero_exponents_end=end_flag):
        opts = Simulator.create_default_options()
        opts.prover_level = Proof_System.ProverLevel.ITERATED
        opts.zero_exponents_end = end_flag
        opts.compute_steps = False
        prover = Proof_System.Proof_System(tm, opts, "")

        ok, _ = prover.apply_diff_rule(diff_rule, (state_A, make_tape(x_expr, 3), 0))
        self.assertTrue(ok)
        self.assertEqual(prover.last_rule_var_info[x_var], (expected_req_cur_min, False, 2))

        ok, _ = prover.apply_linear_rule(lin_rule, (state_A, make_tape(x_expr, 3), 0))
        self.assertTrue(ok)
        self.assertEqual(prover.last_rule_var_info[x_var], (expected_req_cur_min, False, 2))

  def test_not_implemented_error_in_apply_and_prove_rule(self):
    tm = IO.parse_tm("1RB1RC_1LC0RA_1RA1RD_---0RE_1RF1RE_1LG0LB_0LB0LF")
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    prover = Proof_System.Proof_System(tm, self.options, "")
    state_A = Turing_Machine.Simple_Machine_State(0)

    # 1. apply_rule lets IteratedExprGaveUp propagate when Iterated_Expression/Math divmod is unsupported.
    a_expr = Algebraic_Expression.Expression_from_string("(a+2)")
    var_a = a_expr.variable_restricted()
    var_list = [None, var_a]
    min_list = [InfNat(), 2]
    res_tape = Tape.Chain_Tape()
    res_tape.init(0, Turing_Machine.RIGHT, self.options)
    res_tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat())]
    res_tape.tape[1] = [Tape.Repeated_Symbol(1, Algebraic_Expression.VariableToExpression(var_a) - 2)]

    iter_rule, err = Proof_System.Iterated_Rule.try_gen(
      var_list, min_list, res_tape, Algebraic_Expression.ConstantToExpression(1), 1, 0, {}, 1
    )
    self.assertIsNone(err)
    self.assertIsNotNone(iter_rule)

    x_var = Algebraic_Expression.Variable()
    x_expr = Algebraic_Expression.VariableToExpression(x_var)
    it_val = Iterated_Expression(2 * x_expr + 1, x_var, 3, 5)
    apply_tape = Tape.Chain_Tape()
    apply_tape.init(0, Turing_Machine.RIGHT, self.options)
    apply_tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat())]
    apply_tape.tape[1] = [Tape.Repeated_Symbol(1, it_val)]
    with self.assertRaises(IteratedExprGaveUp):
      prover.apply_rule(iter_rule, (state_A, apply_tape, 0))

    # 2. apply_rule returns (False, None) and prove_rule returns None on NotImplementedError.
    with mock.patch.object(prover, "apply_linear_rule", side_effect=NotImplementedError("Cannot mod")):
      self.assertEqual(prover.apply_rule(iter_rule, (state_A, apply_tape, 0)), (False, None))
    stripped = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, apply_tape.tape)
    with mock.patch.object(prover, "_prove_rule", side_effect=NotImplementedError("Cannot mod")):
      self.assertIsNone(prover.prove_rule(stripped, (state_A, apply_tape, 0), delta_loop=1))
    self.assertEqual(prover.last_prove_fail_reason, "Cannot mod")

    # 3. Full simulation of the TM from errors.txt continues past symbolic NotImplementedError.
    macro_tm = Turing_Machine.Block_Macro_Machine(tm, 2)
    macro_tm = Turing_Machine.Backsymbol_Macro_Machine(macro_tm)
    sim = Simulator.Simulator(macro_tm, self.options)
    sim.loop_run(5000)
    self.assertEqual(sim.op_state, Turing_Machine.RUNNING)
    self.assertEqual(sim.total_loops, 5000)

    # 4. Concrete IteratedExprGaveUp during rule application ends simulation with EXPRESSION_TOO_COMPLEX.
    tm2 = IO.parse_tm("1RB0LC_0RC---_1LD0RG_0LE1LB_0LA0LF_1LE1LD_1RC1RF")
    macro_tm2 = Turing_Machine.Block_Macro_Machine(tm2, 12)
    macro_tm2 = Turing_Machine.Backsymbol_Macro_Machine(macro_tm2)
    self.options.zero_exponents_start = True
    sim2 = Simulator.Simulator(macro_tm2, self.options)
    sim2.loop_run(10_000)
    self.assertEqual(sim2.op_state, Turing_Machine.EXPRESSION_TOO_COMPLEX)
    self.assertEqual(sim2.prover.num_rules, 6)
    self.assertEqual(sim2.prover.num_linear_rules, 4)

  def test_prove_higher_level_rule_on_same_stripped_config(self):
    # Even when a lower-level rule already matches and applies to a stripped_config,
    # recursive proving should continue logging that stripped_config so higher-level
    # rules can be proven and prioritized over the lower-level rule.
    tm = IO.parse_tm("1RB1LC_1RC1RB_1RD0LE_1LA1LD_1RZ0LA")
    self.options.prover_level = Proof_System.ProverLevel.EXP
    self.options.limited_rules = False
    prover = Proof_System.Proof_System(tm, self.options, "")
    state_A = Turing_Machine.Simple_Machine_State(0)

    def make_tape(left_ones, right_ones):
      t = Tape.Chain_Tape()
      t.init(0, Turing_Machine.RIGHT, self.options)
      t.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, left_ones)]
      t.tape[1] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, right_ones)]
      return t

    a_expr = Algebraic_Expression.Expression_from_string("(a+1)")
    b_expr = Algebraic_Expression.Expression_from_string("(b+1)")
    rule_l1 = Proof_System.Diff_Rule(
      make_tape(a_expr, b_expr),
      make_tape(1, -1),
      state_A,
      Algebraic_Expression.ConstantToExpression(1),
      num_loops=1,
      rule_num=0,
      depth=1,
      states_last_seen={},
    )
    rule_l2 = Proof_System.Diff_Rule(
      make_tape(a_expr, b_expr),
      make_tape(2, -1),
      state_A,
      Algebraic_Expression.ConstantToExpression(2),
      num_loops=10,
      rule_num=1,
      depth=2,
      states_last_seen={},
    )

    sample_tape = make_tape(3, 4)
    stripped = Proof_System.strip_config(state_A, Turing_Machine.RIGHT, sample_tape.tape)
    prover.add_rule(rule_l1, stripped)

    with mock.patch.object(prover, "prove_rule", return_value=rule_l2) as mock_prove:
      res1 = prover.log_and_apply(make_tape(3, 4), state_A, 10)
      self.assertEqual(res1.condition, Proof_System.APPLY_RULE)
      self.assertEqual(res1.new_tape.tape[0][1].num, 7)  # +4 from rule_l1

      res2 = prover.log_and_apply(make_tape(3, 4), state_A, 20)
      self.assertEqual(res2.condition, Proof_System.APPLY_RULE)
      mock_prove.assert_not_called()

      res3 = prover.log_and_apply(make_tape(3, 4), state_A, 30)
      mock_prove.assert_called_once()
      self.assertEqual(res3.condition, Proof_System.APPLY_RULE)
      self.assertEqual(res3.new_tape.tape[0][1].num, 11)  # +8 from rule_l2

    # Subsequent calls prioritize rule_l2 over rule_l1.
    self.assertEqual(prover.rules[stripped][0], rule_l2)

  def test_multiple_vars_in_one_term_recovery(self):
    # Verify that when a subrule introduces a second variable into a block's exponent
    # and the second variable's block ends up constant, prove_rule pins that block
    # as constant and recovers to prove a repeatable rule.
    tm = IO.parse_tm("1RB0LG_1LC0RE_1LD1LB_1LA0RF_1RC1RB_1LB1RD_1LD---")
    macro_tm = Turing_Machine.Backsymbol_Macro_Machine(Turing_Machine.Block_Macro_Machine(tm, 4))
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    self.options.zero_exponents_start = True
    self.options.compute_steps = False
    sim = Simulator.Simulator(macro_tm, self.options)
    while sim.op_state == Turing_Machine.RUNNING and sim.total_loops < 10000:
      sim.step()
    self.assertEqual(sim.op_state, Turing_Machine.INF_REPEAT)
    self.assertEqual(sim.inf_reason, io_pb2.INF_PROOF_SYSTEM)
    self.assertGreaterEqual(sim.prover.num_rules_by_level[3], 1)

  def test_cross_variable_rule_rejected(self):
    # Non-bijective cross-variable rules fail both Iterated_Rule.try_gen and permutation composition.
    def make_tape(left_ones, right_ones):
      t = Tape.Chain_Tape()
      t.init(0, Turing_Machine.RIGHT, self.options)
      t.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, left_ones)]
      t.tape[1] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, right_ones)]
      return t

    x_var = Algebraic_Expression.Variable()
    y_var = Algebraic_Expression.Variable()
    x_e = Algebraic_Expression.VariableToExpression(x_var)
    y_e = Algebraic_Expression.VariableToExpression(y_var)
    # Non-bijective: both slots depend on y_var
    non_bij_tape = make_tape(y_e + 2, y_e + 4)
    rule, err = Proof_System.Iterated_Rule.try_gen(
      [None, x_var, None, y_var],
      [InfNat(), 1, InfNat(), 2],
      non_bij_tape,
      Algebraic_Expression.ConstantToExpression(1),
      num_loops=1,
      rule_num=0,
      states_last_seen={},
      depth=2,
    )
    self.assertIsNone(rule)
    self.assertIn("Variable mismatch", err)
    self.assertIsNone(
      Proof_System._try_compose_permutation_rule(
        [None, x_var, None, y_var],
        [InfNat(), 1, InfNat(), 2],
        non_bij_tape,
      )
    )

    # Bijective swap rule: (x, y) -> (y + 2, x + 4) with mins (1, 5)
    # Composed 2x: x -> x + 6, y -> y + 6.
    # Step 1 requires x' = y + 2 >= 1 (y >= 0) and y' = x + 4 >= 5 (x >= 1), so mins stay (1, 5).
    swap_tape = make_tape(y_e + 2, x_e + 4)
    composed = Proof_System._try_compose_permutation_rule(
      [None, x_var, None, y_var],
      [InfNat(), 1, InfNat(), 5],
      swap_tape,
    )
    self.assertIsNotNone(composed)
    comp_min, comp_tape, order = composed
    self.assertEqual(order, 2)
    self.assertEqual(comp_min, [InfNat(), 1, InfNat(), 5])
    comp_rule, comp_err = Proof_System.Iterated_Rule.try_gen(
      [None, x_var, None, y_var],
      comp_min,
      comp_tape,
      None,
      num_loops=2,
      rule_num=0,
      states_last_seen={},
      depth=2,
    )
    self.assertIsNone(comp_err)
    self.assertIsNotNone(comp_rule)
    self.assertTrue(comp_rule.infinite)

  def test_swap_rule_self_composition_end_to_end(self):
    # 1RB0LE_0RC0LA_1LD0RF_0LA0LB_0LB0RD_0RG0RD_1RC--- hits a Level 3 swap rule
    # (s -> -4 + 2^(v+3), v -> s+2, u -> u-1, t -> t-1) that composes 2x into a
    # valid Level 3 Iterated_Rule verified by --debug-reprove, without re-proving duplicates.
    tm = IO.parse_tm("1RB0LE_0RC0LA_1LD0RF_0LA0LB_0LB0RD_0RG0RD_1RC---")
    macro_tm = Turing_Machine.Backsymbol_Macro_Machine(Turing_Machine.Block_Macro_Machine(tm, 3))
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    self.options.mod_iterated = True
    self.options.debug_reprove = True
    self.options.compute_steps = False
    sim = Simulator.Simulator(macro_tm, self.options)
    sim.loop_seek(3000)
    self.assertEqual(sim.prover.num_rules_by_level[3], 1)
    self.assertEqual(sim.prover.num_duplicate_rules, 0)
    self.assertEqual(sim.prover.num_failed_proofs, 0)

  def test_duplicate_rule_rejected(self):
    tm = IO.parse_tm("1RB---_---0LA")
    prover = Proof_System.Proof_System(tm, self.options, "")
    state_A = Turing_Machine.Simple_Machine_State(0)

    def make_rule(rule_num):
      var_a = Algebraic_Expression.Variable()
      t = Tape.Chain_Tape()
      t.init(0, Turing_Machine.RIGHT, self.options)
      t.tape[0] = [Tape.Repeated_Symbol(0, InfNat())]
      t.tape[1] = [
        Tape.Repeated_Symbol(0, InfNat()),
        Tape.Repeated_Symbol(1, 2 * Algebraic_Expression.VariableToExpression(var_a) + 1),
      ]
      rule, err = Proof_System.Iterated_Rule.try_gen(
        [None, None, var_a],
        [InfNat(), InfNat(), 1],
        t,
        None,
        num_loops=5,
        rule_num=rule_num,
        states_last_seen={},
        depth=2,
        initial_state=state_A,
      )
      self.assertIsNone(err)
      return rule, Proof_System.strip_config(state_A, Turing_Machine.RIGHT, t.tape)

    r1, stripped = make_rule(0)
    r2, _ = make_rule(1)
    stored1 = prover.add_rule(r1, stripped)
    self.assertIs(stored1, r1)
    self.assertEqual(prover.num_rules, 1)
    self.assertEqual(prover.num_duplicate_rules, 0)

    stored2 = prover.add_rule(r2, stripped)
    self.assertIs(stored2, r1)
    self.assertEqual(prover.num_rules, 1)
    self.assertEqual(prover.num_duplicate_rules, 1)

  def test_exp_const_blocks_reproof_avoids_desync(self):
    # Reproving with const_blocks when --exp-const-blocks specializes a depleted block
    # prevents the 1-loop merge desync and avoids failed proofs on intermediate phases.
    tm = IO.parse_tm("1RB0LG_1LC0RE_1LD1LB_1LA0RF_1RC1RB_1LB1RD_1LD---")
    macro_tm = Turing_Machine.Backsymbol_Macro_Machine(Turing_Machine.Block_Macro_Machine(tm, 4))
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    self.options.compute_steps = False
    sim = Simulator.Simulator(macro_tm, self.options)
    while sim.op_state == Turing_Machine.RUNNING and sim.total_loops < 10000:
      sim.step()
    self.assertEqual(sim.op_state, Turing_Machine.INF_REPEAT)
    self.assertEqual(sim.inf_reason, io_pb2.INF_PROOF_SYSTEM)
    self.assertEqual(sim.prover.num_failed_proofs, 0)

  def test_green17_iterated_expr_does_not_lower_min_val(self):
    # Regression test: macro moves on an Iterated_Expression block must not use
    # ae.min_val(Iterated_Expression) to lower min_val, which previously inflated
    # Rule 8's min_list[2] from 1 to 2**20 - 3 and caused a ~3x slowdown.
    import Green

    tm = Green.green_machine(17)
    macro_tm = Turing_Machine.Backsymbol_Macro_Machine(Turing_Machine.Block_Macro_Machine(tm, 2))
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    self.options.zero_exponents_start = True
    self.options.compute_steps = False
    sim = Simulator.Simulator(macro_tm, self.options)
    while sim.op_state == Turing_Machine.RUNNING and sim.total_loops < 10000:
      sim.step()
    self.assertEqual(sim.op_state, Turing_Machine.HALT)
    self.assertIn(8, sim.prover.rules)
    self.assertEqual(sim.prover.rules[8].min_list[2], 1)

  def test_debug_reprove(self):
    # Verify --debug-reprove passes on Green-17 and raises AssertionError on a bad rule.
    import Green

    tm = Green.green_machine(17)
    macro_tm = Turing_Machine.Backsymbol_Macro_Machine(Turing_Machine.Block_Macro_Machine(tm, 2))
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    self.options.zero_exponents_start = True
    self.options.debug_reprove = True
    self.options.compute_steps = False
    sim = Simulator.Simulator(macro_tm, self.options)
    while sim.op_state == Turing_Machine.RUNNING and sim.total_loops < 10000:
      sim.step()
    self.assertEqual(sim.op_state, Turing_Machine.HALT)

    # Corrupt a proven rule's diff_tape and verify _debug_reprove_rule raises AssertionError.
    rule0 = sim.prover.rules[0]
    bad_diff = rule0.diff_tape.copy()
    bad_diff.tape[0][-1].num += 1
    bad_rule = Proof_System.Diff_Rule(
      rule0.initial_tape.copy(),
      bad_diff,
      rule0.initial_state,
      rule0.num_steps,
      rule0.num_loops,
      rule0.num,
      rule0.depth,
      rule0.states_last_seen,
      left_dist=rule0.left_dist,
      right_dist=rule0.right_dist,
    )
    bad_tape = rule0.initial_tape.copy()
    bad_tape.tape[1].insert(0, Tape.Repeated_Symbol(rule0.initial_tape.tape[0][0].symbol, InfNat()))
    with self.assertRaises(AssertionError):
      sim.prover._debug_reprove_rule(bad_rule, (rule0.initial_state, bad_tape, 0))

  def test_linear_coef_gt_1_min_val(self):
    # Regression test for _ae_min_for_var: 2x + c must divide by coef 2 when computing min_val.
    x = Algebraic_Expression.Variable()
    x_e = Algebraic_Expression.VariableToExpression(x)
    self.assertEqual(Proof_System._ae_min_for_var(2 * x_e + 5, x), 2)
    self.assertEqual(Proof_System._ae_min_for_var(2 * x_e + 5, x, delta=-1), 2)
    self.assertEqual(Proof_System._ae_min_for_var(2 * x_e + 4, x, delta=-1), 1)

    # On top_level:888, Rule 8 doubles x to 2x + c before decrementing; --debug-reprove
    # must pass (requires min >= 2 on 01^(...)).
    tm = IO.parse_tm("1RB0RE_1RC1RA_0LD1LA_1LE1LA_0RB0LF_1LC1LG_0LE---")
    macro_tm = Turing_Machine.Backsymbol_Macro_Machine(Turing_Machine.Block_Macro_Machine(tm, 2))
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    self.options.zero_exponents_start = True
    self.options.debug_reprove = True
    self.options.compute_steps = False
    sim = Simulator.Simulator(macro_tm, self.options)
    while sim.op_state == Turing_Machine.RUNNING and sim.prover.num_rules <= 8 and sim.total_loops < 10000:
      sim.step()
    self.assertIn(8, sim.prover.rules)

  def test_meta_diff_rule_tightening_and_debug_reprove(self):
    # Verify level-2+ Diff_Rules are tightened (1RB1RD_... proves Rule 2 with
    # mins (1, 1, 3) instead of (17, 8, 16)), and --debug-reprove ignores peer-level rules.
    tm = IO.parse_tm("1RB1RD_1LC1RA_1RB1LD_1RE0LC_0LC0RA")
    macro_tm = Turing_Machine.Backsymbol_Macro_Machine(Turing_Machine.Block_Macro_Machine(tm, 2))
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    self.options.zero_exponents_start = True
    self.options.debug_reprove = True
    self.options.compute_steps = False
    sim = Simulator.Simulator(macro_tm, self.options)
    while sim.op_state == Turing_Machine.RUNNING and sim.prover.num_rules <= 2 and sim.total_loops < 2000:
      sim.step()
    self.assertIn(2, sim.prover.rules)
    rule2 = sim.prover.rules[2]
    self.assertEqual(rule2.level, 1)
    self.assertEqual(rule2.depth, 2)
    self.assertEqual(rule2.initial_tape.tape[0][-3].num.const, 1)
    self.assertEqual(rule2.initial_tape.tape[0][-1].num.const, 1)
    self.assertEqual(rule2.initial_tape.tape[1][-1].num.const, 3)

    # Re-running _debug_reprove_rule when peer level-2 rule2 is already in sim.prover.rules
    # must still pass (verifying peer-level filtering in _debug_reprove_rule).
    full_tape = rule2.initial_tape.copy()
    for d in range(2):
      for b in full_tape.tape[d]:
        if isinstance(b.num, Algebraic_Expression.Algebraic_Expression):
          b.num = b.num.const + 10
    sim.prover._debug_reprove_rule(rule2, (rule2.initial_state, full_tape, 0))

  def test_func_power_levels(self):
    import Exp_Int
    from Macro import Rule_Func

    x = Algebraic_Expression.Variable()
    x_e = Algebraic_Expression.VariableToExpression(x)
    y = Algebraic_Expression.Variable()
    y_e = Algebraic_Expression.VariableToExpression(y)

    self.assertEqual(Rule_Func.Add_Func(x, 1, 2).level, 1)
    self.assertEqual(Rule_Func.Subtract_Func(x, 1, 1).level, 1)
    self.assertEqual(Rule_Func.Mult_Func(x, 1, 2, 1).level, 2)

    # Polynomial Iterated_Func -> level 2
    self.assertEqual(Rule_Func.Iterated_Func(x, 1, x_e * x_e).level, 2)

    # Exponential step (2^x) -> level 3 (tetration when iterated)
    exp_step = Exp_Int.exp_int(2, x_e)
    self.assertEqual(Rule_Func.Iterated_Func(x, 1, exp_step).level, 3)

    # Tetration step (2^^x) -> level 4 (pentation when iterated)
    tet_step = Iterated_Expression(Exp_Int.exp_int(2, y_e), y, 1, x_e)
    self.assertEqual(Rule_Func.Iterated_Func(x, 1, tet_step).level, 4)

    # Pentation step -> level 5
    z = Algebraic_Expression.Variable()
    z_e = Algebraic_Expression.VariableToExpression(z)
    pent_step = Iterated_Expression(Iterated_Expression(Exp_Int.exp_int(2, z_e), z, 1, y_e), y, 1, x_e)
    self.assertEqual(Rule_Func.Iterated_Func(x, 1, pent_step).level, 5)

    # Constant num_reps with var in start_val: (2^.)^3(x) is level 2 -> Iterated_Func is level 3
    const_reps_step = Iterated_Expression(Exp_Int.exp_int(2, y_e), y, x_e, 3)
    self.assertEqual(Rule_Func.Iterated_Func(x, 1, const_reps_step).level, 3)

    # Variable num_reps where start_val has higher level than step_lvl + 1:
    # (2^.)^x(pent_step(x)) has level max(3, 1, 4) = 4 -> Iterated_Func is level 5
    high_start_step = Iterated_Expression(Exp_Int.exp_int(2, y_e), y, pent_step, x_e)
    self.assertEqual(Rule_Func.Iterated_Func(x, 1, high_start_step).level, 5)

    # Stack safety: deeply nested ExpInt tower (exceeding Python recursion limit)
    orig_max_depth = Exp_Int.MAX_DEPTH
    try:
      Exp_Int.MAX_DEPTH = 2000
      deep = x_e
      for _ in range(1200):
        deep = Exp_Int.ExpInt([Exp_Int.ExpTerm(2, 1, deep)], 0, 1)
      self.assertEqual(deep.var_levels[x], 2)
    finally:
      Exp_Int.MAX_DEPTH = orig_max_depth

  def test_nested_diff_rules_stay_level_1_with_increasing_depth(self):
    # 1RB2RB---_1RC0LD1LB_2LA0LA0RA_1RD2LC2LB at block_size=1 proves a ladder of
    # nested Diff_Rules. All should have power level 1, increasing depth, and
    # count toward num_meta_diff_rules for depth > 1.
    tm = IO.parse_tm("1RB2RB---_1RC0LD1LB_2LA0LA0RA_1RD2LC2LB")
    macro_tm = Turing_Machine.Backsymbol_Macro_Machine(Turing_Machine.Block_Macro_Machine(tm, 1))
    self.options.prover_level = Proof_System.ProverLevel.ITERATED
    self.options.compute_steps = False
    sim = Simulator.Simulator(macro_tm, self.options)
    sim.loop_seek(500)

    self.assertGreaterEqual(sim.prover.num_rules, 4)
    self.assertEqual(dict(sim.prover.num_rules_by_level), {1: sim.prover.num_rules})
    self.assertEqual(sim.prover.num_meta_diff_rules, sim.prover.num_rules - 1)
    depths = sorted(r.depth for r in sim.prover.rules.values())
    self.assertEqual(depths, list(range(1, sim.prover.num_rules + 1)))

  def test_permutation_rule_composition_edge_cases(self):
    import Exp_Int

    def make_tape(left_vals, right_vals):
      t = Tape.Chain_Tape()
      t.init(0, Turing_Machine.RIGHT, self.options)
      t.tape[0] = [Tape.Repeated_Symbol(0, InfNat())] + [
        Tape.Repeated_Symbol(i + 1, v) for i, v in enumerate(left_vals)
      ]
      t.tape[1] = [Tape.Repeated_Symbol(0, InfNat())] + [
        Tape.Repeated_Symbol(i + 1, v) for i, v in enumerate(right_vals)
      ]
      return t

    x, y = Algebraic_Expression.Variable(), Algebraic_Expression.Variable()
    xe, ye = Algebraic_Expression.VariableToExpression(x), Algebraic_Expression.VariableToExpression(y)

    # 1. Identity permutation returns None
    self.assertIsNone(
      Proof_System._try_compose_permutation_rule(
        [None, x, None, y], [InfNat(), 1, InfNat(), 1], make_tape([xe + 1], [ye + 1])
      )
    )
    # 2. Constant slot mismatch returns None
    self.assertIsNone(
      Proof_System._try_compose_permutation_rule(
        [None, None, x, None, y], [InfNat(), 2, 1, InfNat(), 1], make_tape([3, ye + 1], [xe + 1])
      )
    )
    # 3. Linear swap with min-bumping: (x, y) -> (y - 2, x + 1) with mins (3, 5)
    #    Step 1 needs y - 2 >= 3 (y >= 5, ok) and x + 1 >= 5 (x >= 4, bumps x min from 3 to 4!).
    res = Proof_System._try_compose_permutation_rule(
      [None, x, None, y], [InfNat(), 3, InfNat(), 5], make_tape([ye - 2], [xe + 1])
    )
    self.assertIsNotNone(res)
    comp_min, _, order = res
    self.assertEqual(order, 2)
    self.assertEqual(comp_min[1], 4)
    self.assertEqual(comp_min[3], 5)

    # 4. Non-linear (ExpInt) swap with min-bumping: (x, y) -> (2^y, x + 1) with mins (10, 1)
    #    Step 1 needs 2^y >= 10 -> bumps y min from 1 to 4 (2^4 = 16 >= 10).
    res_exp = Proof_System._try_compose_permutation_rule(
      [None, x, None, y], [InfNat(), 10, InfNat(), 1], make_tape([Exp_Int.exp_int(2, ye)], [xe + 1])
    )
    self.assertIsNotNone(res_exp)
    exp_min, _, exp_order = res_exp
    self.assertEqual(exp_order, 2)
    self.assertEqual(exp_min[3], 4)

    # 5. Non-increasing non-linear swap returns None
    self.assertIsNone(
      Proof_System._try_compose_permutation_rule(
        [None, x, None, y], [InfNat(), 1, InfNat(), 1], make_tape([Exp_Int.exp_int(2, ye)], [-xe + 10])
      )
    )

  def test_prepare_tape_zero_min_slots_and_nums_equal(self):
    import Exp_Int

    # 1. _prepare_tape_for_rule inserting an omitted 0-min block (both full-tape and limited)
    state_A = Turing_Machine.Simple_Machine_State(0)
    a_expr = Algebraic_Expression.Expression_from_string("(a+0)")
    b_expr = Algebraic_Expression.Expression_from_string("(b+1)")

    init_tape = Tape.Chain_Tape()
    init_tape.init(0, Turing_Machine.RIGHT, self.options)
    init_tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, a_expr)]
    init_tape.tape[1] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(2, b_expr)]
    diff_tape = Tape.Chain_Tape()
    diff_tape.init(0, Turing_Machine.RIGHT, self.options)
    diff_tape.tape[0] = [Tape.Repeated_Symbol(0, 0), Tape.Repeated_Symbol(1, 1)]
    diff_tape.tape[1] = [Tape.Repeated_Symbol(0, 0), Tape.Repeated_Symbol(2, -1)]

    full_rule = Proof_System.Diff_Rule(init_tape, diff_tape, state_A, None, 1, 0, depth=1, states_last_seen={})
    # Tape missing the 0-min 1^0 block on the left:
    short_tape = Tape.Chain_Tape()
    short_tape.init(0, Turing_Machine.RIGHT, self.options)
    short_tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat())]
    short_tape.tape[1] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(2, 5)]
    prep, _, _, _, _ = Proof_System._prepare_tape_for_rule(full_rule, short_tape)
    self.assertEqual([(b.symbol, b.num) for b in prep.tape[0]], [(0, InfNat()), (1, 0)])

    # Limited rule with left_dist=1 (expects [1^(a>=0)]) applied to tape missing 1^0:
    lim_init = Tape.Chain_Tape()
    lim_init.init(0, Turing_Machine.RIGHT, self.options)
    lim_init.tape[0] = [Tape.Repeated_Symbol(1, a_expr)]
    lim_init.tape[1] = [Tape.Repeated_Symbol(2, b_expr)]
    lim_diff = Tape.Chain_Tape()
    lim_diff.init(0, Turing_Machine.RIGHT, self.options)
    lim_diff.tape[0] = [Tape.Repeated_Symbol(1, 1)]
    lim_diff.tape[1] = [Tape.Repeated_Symbol(2, -1)]
    lim_rule = Proof_System.Diff_Rule(
      lim_init, lim_diff, state_A, None, 1, 0, depth=1, states_last_seen={}, left_dist=1, right_dist=1
    )
    prep_lim, save_l, _, eff_l, _ = Proof_System._prepare_tape_for_rule(lim_rule, short_tape)
    self.assertEqual(eff_l, 0)
    self.assertEqual([(b.symbol, b.num) for b in save_l], [(0, InfNat())])
    self.assertEqual([(b.symbol, b.num) for b in prep_lim.tape[0]], [(1, 0)])

    # 2. _nums_equal edge cases: InfNat, Algebraic_Expression, ExpInt, large tower approx
    self.assertTrue(Proof_System._nums_equal(InfNat(), InfNat()))
    self.assertFalse(Proof_System._nums_equal(InfNat(), 5))
    x = Algebraic_Expression.Variable()
    xe = Algebraic_Expression.VariableToExpression(x)
    self.assertTrue(Proof_System._nums_equal(2 * xe + 3, 2 * xe + 3))
    self.assertFalse(Proof_System._nums_equal(2 * xe + 3, 2 * xe + 4))
    e1 = Exp_Int.exp_int(2, xe + 1)
    e2 = Exp_Int.exp_int(2, xe + 1)
    self.assertTrue(Proof_System._nums_equal(e1, e2))
    self.assertFalse(Proof_System._nums_equal(e1, Exp_Int.exp_int(2, xe + 2)))
    # Large tower (uparrow >= 2) float-tolerance equality
    t1 = Exp_Int.exp_int(2, Exp_Int.exp_int(2, Exp_Int.exp_int(2, 100)))
    t2 = Exp_Int.exp_int(2, Exp_Int.exp_int(2, Exp_Int.exp_int(2, 100)))
    self.assertTrue(Proof_System._nums_equal(t1, t2))

    # 3. series_sum with k^2, k^3, and unsupported k^4
    k = Algebraic_Expression.Variable()
    ke = Algebraic_Expression.VariableToExpression(k)
    self.assertEqual(Proof_System.series_sum(ke**2, k, 5), sum(i**2 for i in range(5)))
    self.assertEqual(Proof_System.series_sum(ke**3, k, 5), sum(i**3 for i in range(5)))
    with self.assertRaises(NotImplementedError):
      Proof_System.series_sum(ke**4, k, 5)

  def test_early_abort_and_structural_fail_cache_multi_neg_diff(self):
    import copy

    tm = IO.parse_tm("1RB3LA1LA1RA1RA_2LB2RA---4RB1LB")
    macro_tm = Turing_Machine.Backsymbol_Macro_Machine(tm)
    options = copy.copy(self.options)
    options.prover_level = Proof_System.MAX_PROVER_LEVEL
    options.limited_rules = True
    sim = Simulator.Simulator(macro_tm, options)
    sim.loop_run(2_000, max_loops=2_000)

    # Both Rule 0 (two decreasing vars) and Rule 1 (depth-2 meta rule using Rule 0)
    # should still be proven.
    self.assertEqual(sim.prover.num_rules, 2)
    self.assertEqual(sim.prover.num_meta_diff_rules, 1)
    # Structural failures on the 7-loop cycle should abort early and be cached
    # (at most 7 failures, one per stripped config in the 7-loop cycle).
    self.assertLessEqual(sim.prover.num_failed_proofs, 7)
    self.assertLess(sim.prover.num_loops, 100)
    self.assertEqual(sim.prover.last_prove_fail_reason, Proof_System.MULTI_NEG_DIFF)
    self.assertGreater(len(sim.prover._structural_fail_delta_loops), 0)

  def test_apply_diff_rule_checks_all_blocks_before_structural_fail(self):
    state_A = Turing_Machine.Simple_Machine_State(0)
    a_expr = Algebraic_Expression.Expression_from_string("(a+3)")
    b_expr = Algebraic_Expression.Expression_from_string("(b+5)")

    init_tape = Tape.Chain_Tape()
    init_tape.init(0, Turing_Machine.RIGHT, self.options)
    init_tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, a_expr)]
    init_tape.tape[1] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(2, b_expr), Tape.Repeated_Symbol(3, 2)]

    diff_tape = Tape.Chain_Tape()
    diff_tape.init(0, Turing_Machine.RIGHT, self.options)
    diff_tape.tape[0] = [Tape.Repeated_Symbol(0, 0), Tape.Repeated_Symbol(1, -3)]
    diff_tape.tape[1] = [Tape.Repeated_Symbol(0, 0), Tape.Repeated_Symbol(2, 1), Tape.Repeated_Symbol(3, 0)]

    rule = Proof_System.Diff_Rule(init_tape, diff_tape, state_A, None, 2, 0, depth=1, states_last_seen={})
    prover = Proof_System.Proof_System(IO.parse_tm("1RB---_---0LA"), self.options, "")
    prover.frozen = True

    x_expr = Algebraic_Expression.Expression_from_string("(x+10)")
    y_expr = Algebraic_Expression.Expression_from_string("(y+5)")

    # Later constant block mismatches (3^1 vs 3^2): must return CONST_MISMATCH, not COLLATZ_DIFF.
    bad_const_tape = Tape.Chain_Tape()
    bad_const_tape.init(0, Turing_Machine.RIGHT, self.options)
    bad_const_tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, x_expr)]
    bad_const_tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, y_expr),
      Tape.Repeated_Symbol(3, 1),
    ]
    ok, res = prover.apply_diff_rule(rule, (state_A, bad_const_tape, 0))
    self.assertFalse(ok)
    self.assertEqual(res, Proof_System.CONST_MISMATCH)

    # Later variable block is below min (2 < 5): must return None, not COLLATZ_DIFF.
    below_min_tape = Tape.Chain_Tape()
    below_min_tape.init(0, Turing_Machine.RIGHT, self.options)
    below_min_tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, x_expr)]
    below_min_tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, 2),
      Tape.Repeated_Symbol(3, 2),
    ]
    ok, res = prover.apply_diff_rule(rule, (state_A, below_min_tape, 0))
    self.assertFalse(ok)
    self.assertIsNone(res)

    # All blocks satisfy mins & consts: now it reports COLLATZ_DIFF.
    good_tape = Tape.Chain_Tape()
    good_tape.init(0, Turing_Machine.RIGHT, self.options)
    good_tape.tape[0] = [Tape.Repeated_Symbol(0, InfNat()), Tape.Repeated_Symbol(1, x_expr)]
    good_tape.tape[1] = [
      Tape.Repeated_Symbol(0, InfNat()),
      Tape.Repeated_Symbol(2, y_expr),
      Tape.Repeated_Symbol(3, 2),
    ]
    ok, res = prover.apply_diff_rule(rule, (state_A, good_tape, 0))
    self.assertFalse(ok)
    self.assertEqual(res, Proof_System.COLLATZ_DIFF)


class TestProverLevelOptions(unittest.TestCase):
  def _parse(self, args, default_prover_level=Proof_System.DEFAULT_PROVER_LEVEL):
    import contextlib
    import io

    parser = OptionParser()
    Simulator.add_option_group(parser, default_prover_level=default_prover_level)
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
      options, _ = parser.parse_args(args)
    return options, stderr.getvalue()

  def test_defaults_and_single_internal_option(self):
    opts, err = self._parse([])
    self.assertEqual(opts.prover_level, Proof_System.ProverLevel.BASE)
    self.assertEqual(err, "")
    for legacy in ("prover", "recursive", "exp_linear_rules", "exp_meta_linear_rules"):
      self.assertFalse(hasattr(opts, legacy), f"Unexpected legacy attribute: {legacy}")

    opts_max, err = self._parse([], default_prover_level=Proof_System.MAX_PROVER_LEVEL)
    self.assertEqual(opts_max.prover_level, Proof_System.ProverLevel.ITERATED)
    self.assertEqual(err, "")

  def test_prover_level_flag_values(self):
    cases = [
      (["-l", "0"], Proof_System.ProverLevel.NONE),
      (["-l", "1"], Proof_System.ProverLevel.BASE),
      (["--level", "2"], Proof_System.ProverLevel.EXP),
      (["--prover-level=3"], Proof_System.ProverLevel.ITERATED),
      (["-l", "max"], Proof_System.ProverLevel.ITERATED),
      (["--prover-level", "MAX"], Proof_System.ProverLevel.ITERATED),
    ]
    for args, expected in cases:
      with self.subTest(args=args):
        opts, err = self._parse(args)
        self.assertEqual(opts.prover_level, expected)
        self.assertEqual(err, "")

  def test_prover_level_invalid_values(self):
    for bad in ("-1", "4", "5", "all", "foo", ""):
      with self.subTest(bad=bad):
        with self.assertRaises(SystemExit):
          self._parse(["-l", bad])

  def test_deprecated_flags_and_max_semantics(self):
    cases = [
      (["-p"], Proof_System.ProverLevel.NONE),
      (["--no-prover"], Proof_System.ProverLevel.NONE),
      (["-r"], Proof_System.ProverLevel.EXP),
      (["--recursive"], Proof_System.ProverLevel.EXP),
      (["--exp-linear-rules"], Proof_System.ProverLevel.EXP),
      (["--exp-meta-linear-rules"], Proof_System.ProverLevel.ITERATED),
      (["-p", "-r"], Proof_System.ProverLevel.EXP),
      (["-r", "-p"], Proof_System.ProverLevel.EXP),
      (["-r", "--exp-linear-rules"], Proof_System.ProverLevel.EXP),
      (["--exp-linear-rules", "--exp-meta-linear-rules", "--recursive"], Proof_System.ProverLevel.ITERATED),
    ]
    for args, expected in cases:
      with self.subTest(args=args):
        opts, err = self._parse(args)
        self.assertEqual(opts.prover_level, expected)
        self.assertIn("deprecated", err.lower())

  def test_deprecated_flags_override_max_default(self):
    # Even when default is max (as in Quick_Sim), -p -> 0 and -r -> 2.
    opts_p, err_p = self._parse(["-p"], default_prover_level=Proof_System.MAX_PROVER_LEVEL)
    self.assertEqual(opts_p.prover_level, Proof_System.ProverLevel.NONE)
    self.assertIn("deprecated", err_p.lower())

    opts_r, err_r = self._parse(["-r"], default_prover_level=Proof_System.MAX_PROVER_LEVEL)
    self.assertEqual(opts_r.prover_level, Proof_System.ProverLevel.EXP)
    self.assertIn("deprecated", err_r.lower())

  def test_mixing_prover_level_and_deprecated_flags_fails(self):
    bad_combos = [
      ["-l", "2", "-r"],
      ["-r", "-l", "2"],
      ["--prover-level=0", "-p"],
      ["-p", "--prover-level=0"],
      ["--level", "max", "--exp-linear-rules"],
      ["--exp-meta-linear-rules", "-l", "3"],
    ]
    for args in bad_combos:
      with self.subTest(args=args):
        with self.assertRaises(SystemExit):
          self._parse(args)

  def test_zero_exponents_cli_options(self):
    tm = IO.parse_tm("1RB---_---0LA")
    new_cases = [
      ([], False, True),
      (["-F", "no-zero-exponents-end"], False, False),
      (["-F", "zero-exponents-start"], True, True),
      (["-F", "zero-exponents-start,no-zero-exponents-end"], True, False),
    ]
    for args, exp_start, exp_end in new_cases:
      with self.subTest(args=args):
        opts, err = self._parse(args)
        self.assertEqual(err, "")
        prover = Proof_System.Proof_System(tm, opts, "")
        self.assertEqual(prover.zero_exponents_start, exp_start)
        self.assertEqual(prover.zero_exponents_end, exp_end)

    deprecated_cases = [
      (["--no-zero-exponents-end"], False, False),
      (["--exp-zero-exponents"], True, True),
      (["--exp-zero-exponents-start"], True, True),
      (["--exp-zero-exponents", "--no-zero-exponents-end"], True, False),
      (["--exp-zero-exponents-start", "--no-zero-exponents-end"], True, False),
    ]
    for args, exp_start, exp_end in deprecated_cases:
      with self.subTest(args=args):
        opts, err = self._parse(args)
        self.assertIn("deprecated", err)
        prover = Proof_System.Proof_System(tm, opts, "")
        self.assertEqual(prover.zero_exponents_start, exp_start)
        self.assertEqual(prover.zero_exponents_end, exp_end)


class StructuralFailCooldownTest(unittest.TestCase):
  def test_cooldown_skips_same_delta_loop_shifted_phases(self):
    tm = IO.parse_tm("1RB---_---0LA")
    parser = OptionParser()
    Simulator.add_option_group(parser)
    opts, _ = parser.parse_args([])
    prover = Proof_System.Proof_System(tm, opts, "")

    def make_tape(sym):
      t = Tape.Chain_Tape()
      t.init(0, Turing_Machine.RIGHT, opts)
      t.tape[1].append(Tape.Repeated_Symbol(sym, 2))
      return t

    tape_a = make_tape(1)
    tape_b = make_tape(2)
    tape_c = make_tape(3)
    state = tm.init_state

    prove_calls = []

    def fake_prove(stripped_config, full_config, delta_loop, const_blocks=None):
      prove_calls.append((stripped_config, delta_loop, full_config[2]))
      prover.last_prove_fail_reason = Proof_System.MULTI_NEG_DIFF
      return None

    with mock.patch.object(prover, "prove_rule", side_effect=fake_prove):
      # Establish delta_loop=10 for tape_a (seen at 0, 10, 20) and tape_b (seen at 1, 11, 21).
      for loop in (0, 10):
        prover.log_and_apply(tape_a, state, loop)
      for loop in (1, 11):
        prover.log_and_apply(tape_b, state, loop)
      # Establish different delta_loop=5 for tape_c (seen at 12, 17, 22).
      for loop in (12, 17):
        prover.log_and_apply(tape_c, state, loop)

      # Loop 20: tape_a fails structurally with delta_loop=10 -> cooldown until loop 30.
      prover.log_and_apply(tape_a, state, 20)
      self.assertEqual(len(prove_calls), 1)
      self.assertEqual(prove_calls[0][1:], (10, 20))

      # Loop 21: tape_b has same delta_loop=10 inside [20, 30) -> skipped!
      prover.log_and_apply(tape_b, state, 21)
      self.assertEqual(len(prove_calls), 1)

      # Loop 22: tape_c has different delta_loop=5 -> still attempted!
      prover.log_and_apply(tape_c, state, 22)
      self.assertEqual(len(prove_calls), 2)
      self.assertEqual(prove_calls[1][1:], (5, 22))

      # Loop 31: past cooldown [20, 30) for delta_loop=10 -> tape_b is attempted again!
      prover.log_and_apply(tape_b, state, 31)
      self.assertEqual(len(prove_calls), 3)
      self.assertEqual(prove_calls[2][1:], (10, 31))


class ModBlocksTest(unittest.TestCase):
  def _make_options(self, *, mod_blocks=True, prover_level=Proof_System.ProverLevel.EXP, debug_reprove=True):
    parser = OptionParser()
    Simulator.add_option_group(parser)
    opts, _ = parser.parse_args([])
    opts.prover_level = prover_level
    opts.mod_blocks = mod_blocks
    opts.debug_reprove = debug_reprove
    opts.compute_steps = True
    opts.verbose_prover = False
    opts.verbose_simulator = False
    opts.html_format = False
    opts.full_reps = False
    return opts

  def test_bb5_mod4_meta_rule_proven_inf_and_reproved(self):
    # Block size 1 TM with a diff=-4 Collatz rule; mod_blocks specializes mod 4
    # and proves a depth-2 infinite meta-rule (verified by --debug-reprove).
    base_tm = IO.parse_tm("0RB1LC_1LA1RB_1LB0RD_---0LE_1LD0RA")
    tm = Turing_Machine.Backsymbol_Macro_Machine(base_tm)
    opts = self._make_options(mod_blocks=True, prover_level=Proof_System.ProverLevel.EXP, debug_reprove=True)
    sim = Simulator.Simulator(tm, opts)
    sim.loop_run(1000)
    self.assertEqual(sim.op_state, Turing_Machine.INF_REPEAT)
    self.assertEqual(sim.inf_reason, io_pb2.INF_PROOF_SYSTEM)
    self.assertGreaterEqual(sim.prover.num_meta_diff_rules, 1)

  def test_bb5_mod2_meta_rule_proven_inf_and_reproved(self):
    # Block size 2 TM with a diff=-2 Collatz rule; mod_blocks specializes mod 2
    # and proves a depth-2 infinite meta-rule (verified by --debug-reprove).
    base_tm = IO.parse_tm("0RB0LC_1LA1RB_1RD1LE_1LB0RB_---1LC")
    tm = Turing_Machine.Backsymbol_Macro_Machine(Turing_Machine.Block_Macro_Machine(base_tm, 2))
    opts = self._make_options(mod_blocks=True, prover_level=Proof_System.ProverLevel.EXP, debug_reprove=True)
    sim = Simulator.Simulator(tm, opts)
    sim.loop_run(2000)
    self.assertEqual(sim.op_state, Turing_Machine.INF_REPEAT)
    self.assertEqual(sim.inf_reason, io_pb2.INF_PROOF_SYSTEM)
    self.assertGreaterEqual(sim.prover.num_meta_diff_rules, 1)

  def test_mod_rule_rejects_wrong_parity(self):
    # A Diff_Rule requiring (x >= 2, x ≡ 0 mod 2) must reject odd inputs (x = 3)
    # and accept even inputs (x = 4).
    base_tm = IO.parse_tm("1RB---_---0LA")
    opts = self._make_options(mod_blocks=True)
    prover = Proof_System.Proof_System(base_tm, opts, "")

    x = Algebraic_Expression.Variable()
    init_tape = Tape.Chain_Tape()
    init_tape.init(0, Turing_Machine.RIGHT, opts)
    init_tape.tape[1].append(Tape.Repeated_Symbol(1, 2 * Algebraic_Expression.VariableToExpression(x) + 2))

    diff_tape = Tape.Chain_Tape()
    diff_tape.init(0, Turing_Machine.RIGHT, opts)
    diff_tape.tape[1].append(Tape.Repeated_Symbol(1, -2))

    rule = Proof_System.Diff_Rule(
      init_tape,
      diff_tape,
      base_tm.init_state,
      Algebraic_Expression.ConstantToExpression(4),
      num_loops=2,
      rule_num=0,
      depth=1,
      states_last_seen={0: Algebraic_Expression.ConstantToExpression(0)},
    )
    self.assertIn("≡ 0 mod 2", repr(rule))

    odd_tape = Tape.Chain_Tape()
    odd_tape.init(0, Turing_Machine.RIGHT, opts)
    odd_tape.tape[1].append(Tape.Repeated_Symbol(1, 3))
    ok, reason = prover.apply_diff_rule(rule, (base_tm.init_state, odd_tape, 0))
    self.assertFalse(ok)
    self.assertEqual(reason, Proof_System.UNPROVEN_PARITY)

    even_tape = Tape.Chain_Tape()
    even_tape.init(0, Turing_Machine.RIGHT, opts)
    even_tape.tape[1].append(Tape.Repeated_Symbol(1, 6))
    ok, res = prover.apply_diff_rule(rule, (base_tm.init_state, even_tape, 0))
    self.assertTrue(ok)
    prover_result, _ = res
    self.assertEqual(prover_result.condition, Proof_System.APPLY_RULE)
    # 6 -> 4 -> 2 -> 0 (3 iterations * 4 steps = 12 base steps).
    self.assertEqual(prover_result.num_base_steps, 12)

  def test_mod_blocks_7x2_n6_fraction_and_symbolic_expint(self):
    # Regression test: previously crashed with `Fraction * ConstInt` during Iterated_Rule
    # substitution and `TypeError: Cannot compare Expressions` on symbolic ExpInt divmod.
    base_tm = IO.parse_tm("1RB1LB_1LC1RE_0LD1LC_1LE1RZ_1RF0LG_1RG1RA_0RC0RF")
    tm = Turing_Machine.Backsymbol_Macro_Machine(Turing_Machine.Block_Macro_Machine(base_tm, 6))
    opts = self._make_options(mod_blocks=True, prover_level=Proof_System.ProverLevel.ITERATED, debug_reprove=True)
    opts.compute_steps = False
    sim = Simulator.Simulator(tm, opts)
    sim.loop_run(10_000)
    self.assertEqual(sim.op_state, Turing_Machine.HALT)

  def test_mod_blocks_7x2_a11_pavel_fractional_expint_min_exp(self):
    # Regression test: substituting a mod-blocks fractional assignment into an ExpInt
    # exponent produced Fraction(10, 3) for min_exp in ExpTerm.eval().
    base_tm = IO.parse_tm("1RB0RA_1LC1LF_1RD0LB_1RA1LE_1RZ0LC_1RG1LD_0RG0RF")
    tm = Turing_Machine.Backsymbol_Macro_Machine(Turing_Machine.Block_Macro_Machine(base_tm, 2))
    opts = self._make_options(mod_blocks=True, prover_level=Proof_System.ProverLevel.EXP, debug_reprove=True)
    sim = Simulator.Simulator(tm, opts)
    sim.loop_run(5_000)
    self.assertNotEqual(sim.op_state, Turing_Machine.HALT)

  def test_ae_min_for_var_expint_coef(self):
    # Regression test (2x6_bm12_threw_exception.pb): _ae_min_for_var previously raised
    # TypeError: unsupported operand type(s) for //: 'int' and 'ExpInt'.
    import math
    import Exp_Int

    x = Algebraic_Expression.Variable()
    xe = Algebraic_Expression.VariableToExpression(x)
    big_coef = Exp_Int.exp_int(2, 1013)
    big_val = 2**1013

    self.assertEqual(Proof_System._ae_min_for_var(big_coef * xe + 0, x), 0)
    self.assertEqual(Proof_System._ae_min_for_var(big_coef * xe + (big_val - 1), x), 0)
    self.assertEqual(Proof_System._ae_min_for_var(big_coef * xe + (big_val + 5), x), 1)
    self.assertEqual(Proof_System._ae_min_for_var(big_coef * xe + (3 * big_val + 7), x), 3)
    self.assertEqual(Proof_System._ae_min_for_var(big_coef * xe + (-1), x), -1)
    self.assertEqual(Proof_System._ae_min_for_var(big_coef * xe + (-big_val - 1), x), -2)
    self.assertEqual(Proof_System._floor_div_const(-math.inf, big_coef), -math.inf)


if __name__ == "__main__":
  unittest.main()
