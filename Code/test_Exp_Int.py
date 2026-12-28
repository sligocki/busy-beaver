#! /usr/bin/env python3

import pickle
import sys
import unittest

import Exp_Int
import io_pb2
from Algebraic_Expression import ConstantToExpression, Variable, VariableToExpression
from Exp_Int import exp_int, sign, try_eval
from Halting_Lib import get_big_int, set_big_int
from Iterated_Expression import Iterated_Expression
from NatExpr import approx_and_full_str


class ExpIntTest(unittest.TestCase):
  def test_sign(self):
    self.assertEqual(sign(138), 1)
    self.assertEqual(sign(-127), -1)
    self.assertEqual(sign(0), 0)
    a = exp_int(7, exp_int(7, 7))
    b = exp_int(7, exp_int(7, 8))
    self.assertLess(a, b)
    self.assertEqual(sign(a - b), -1)
    self.assertEqual(sign(b - a), 1)
    self.assertEqual(sign(a - a), 0)
    self.assertEqual(sign(-a), -1)
    self.assertEqual(sign(-exp_int(7, 7) + 3), -1)

  def test_eval(self):
    self.assertEqual(try_eval(exp_int(2, 13)), 2**13)
    self.assertEqual(
      try_eval((47 * exp_int(3, 21) + 20 * exp_int(3, 11) - 5) / 2),
      (47 * 3**21 + 20 * 3**11 - 5) / 2,
    )
    self.assertEqual(try_eval(exp_int(2, exp_int(2, exp_int(2, 2)))), 2 ** (2 ** (2**2)))
    self.assertEqual(try_eval(-exp_int(7, 7) + 3), 3 - 7**7)

  def test_compare_close_ratios(self):
    mid = exp_int(7, exp_int(7, 7))
    low = 4 * mid / 5
    high = 6 * mid / 5
    self.assertGreater(mid, low)
    self.assertLess(low, mid)
    self.assertEqual(sign(mid - low), 1)
    self.assertEqual(sign(low - mid), -1)

    self.assertLess(mid, high)
    self.assertGreater(high, mid)
    self.assertEqual(sign(high - mid), 1)
    self.assertEqual(sign(mid - high), -1)

    self.assertLess(low, high)
    self.assertGreater(high, low)
    self.assertEqual(sign(high - low), 1)
    self.assertEqual(sign(low - high), -1)

  def test_compare_close(self):
    x = exp_int(7, 7)
    a = (7**10 + 1) * exp_int(7, x)
    b = exp_int(7, x + 10)
    self.assertGreater(a, b)
    self.assertLess(-a, -b)
    self.assertEqual(sign(a - b), 1)
    self.assertEqual(sign(b - a), -1)

  def test_compare_closer(self):
    x = exp_int(7, exp_int(7, 7))
    a = (7**10 + 1) * exp_int(7, x)
    b = exp_int(7, x + 10)
    self.assertGreater(a, b)
    self.assertLess(-a, -b)
    self.assertEqual(sign(a - b), 1)
    self.assertEqual(sign(b - a), -1)

  def test_add(self):
    x = (11 * exp_int(3, 13875) - 3) / 2
    y = (4 * exp_int(3, x) + 6) / 4

    self.assertTrue(Exp_Int.struct_eq(y + 4, (4 * exp_int(3, x) + 22) / 4))
    self.assertTrue(Exp_Int.struct_eq(y - 4, (4 * exp_int(3, x) - 10) / 4))

    # Make sure we can simplify this expression
    self.assertEqual(y - (y - 4), 4)
    self.assertTrue(Exp_Int.struct_eq(y + y, 2 * y))
    # TODO: Fix this
    # self.assertTrue(Exp_Int.struct_eq((x+y)*(x+y), x*x + 2*x*y + y*y))

  def text_compare(self):
    x = (11 * exp_int(3, 13875) - 3) / 2
    y = (4 * exp_int(3, x) + 6) / 4
    self.assertGreater(y, x)
    self.assertLess(-y, -x)
    self.assertLess(x, y)
    self.assertGreater(-x, -y)

  def test_mod_6x2_t15(self):
    # From https://www.sligocki.com/2022/06/21/bb-6-2-t15.html
    k2 = 22143
    A3 = (exp_int(3, k2 + 3) - 11) / 2
    (k3, r3) = divmod(A3, 4)
    self.assertEqual(r3, 3)

    A4 = (exp_int(3, k3 + 3) + 1) / 2
    (k4, r4) = divmod(A4, 4)
    self.assertEqual(r4, 1)

    A5 = (exp_int(3, k4 + 3) - 11) / 2
    (k5, r5) = divmod(A5, 4)
    self.assertEqual(r5, 3)

    A6 = (exp_int(3, k5 + 3) + 1) / 2
    (k6, r6) = divmod(A6, 4)
    self.assertEqual(r6, 2)

  def test_protobuf(self):
    x = 138
    for n in range(100):
      x = 13 * exp_int(5, x) - 1

    x_proto = io_pb2.BigInt()
    set_big_int(x_proto, x)
    x_pb_bytes = x_proto.SerializeToString()
    x_pb_reparsed = io_pb2.BigInt()
    x_pb_reparsed.ParseFromString(x_pb_bytes)
    self.assertTrue(Exp_Int.struct_eq(get_big_int(x_pb_reparsed), x))

  def test_tex_formula(self):
    self.assertEqual(Exp_Int.tex_formula(42), "42")

    t1 = Exp_Int.ExpTerm(2, 1, 5)
    self.assertEqual(Exp_Int.tex_formula(t1), "2^{ 5 }")

    t2 = Exp_Int.ExpTerm(2, 3, 5)
    self.assertEqual(Exp_Int.tex_formula(t2), r"3 \cdot 2^{ 5 }")

    e1 = exp_int(2, 5)
    self.assertEqual(Exp_Int.tex_formula(e1), "2^{ 5 }")
    self.assertEqual(e1.tex_formula(), "2^{ 5 }")

    e2 = exp_int(2, 5) + 3
    self.assertEqual(Exp_Int.tex_formula(e2), "3 + 2^{ 5 }")

    e3 = (exp_int(2, 5) + 3) / 7
    self.assertEqual(Exp_Int.tex_formula(e3), r"\frac{ 3 + 2^{ 5 } }{ 7 }")

    e4 = Exp_Int.ExpInt([Exp_Int.ExpTerm(2, 3, 5), Exp_Int.ExpTerm(2, 1, 4)], const=1, denom=5)
    self.assertEqual(Exp_Int.tex_formula(e4), r"\frac{ 1 + 3 \cdot 2^{ 5 } + 2^{ 4 } }{ 5 }")

    e5 = exp_int(3, exp_int(2, 5))
    self.assertEqual(Exp_Int.tex_formula(e5), "3^{ 2^{ 5 } }")

  def test_deep_tower(self):
    # Tests that deep towers (depth > recursion limit) do not cause
    # RecursionError for is_const, struct_eq, tex_formula, to_BigInterval, and str.
    from NatExpr import approx_or_full_str

    old_limit = sys.getrecursionlimit()
    try:
      sys.setrecursionlimit(200)
      x = 2
      for _ in range(300):
        x = exp_int(2, x)
      self.assertEqual(x.depth, 300)
      self.assertTrue(x.is_const)
      self.assertTrue(Exp_Int.struct_eq(x, x))
      latex = Exp_Int.tex_formula(x)
      self.assertTrue(len(latex) > 1000)
      bi = x.to_BigInterval()
      self.assertEqual(bi.lower.args, (19432, 297))
      self.assertTrue(len(str(x)) > 1000)
      self.assertIn("chars_)", approx_and_full_str(x, max_chars=100))
      self.assertTrue(approx_or_full_str(x, max_chars=100).startswith("["))
    finally:
      sys.setrecursionlimit(old_limit)

  def test_max_depth_exceeded(self):
    x = 2
    for _ in range(Exp_Int.MAX_DEPTH):
      x = exp_int(2, x)
    with self.assertRaises(Exp_Int.ExpIntGaveUp):
      exp_int(2, x)

  def test_lazy_formula_str(self):
    x = exp_int(2, 500)
    # formula_str should not be computed initially in __dict__
    self.assertNotIn("formula_str", x.__dict__)
    self.assertNotIn("formula_str", x.terms[0].__dict__)
    # Accessing formula_str computes and caches it
    expected = "(2^500)"
    self.assertEqual(x.formula_str, expected)
    self.assertEqual(str(x), expected)
    self.assertIn("formula_str", x.__dict__)

  def test_legacy_unpickle_eval(self):
    import pickle

    x = exp_int(2, 500)
    del x._uparrow_size_approx
    x.terms[0].__dict__.pop("_uparrow_size_approx", None)
    # Simulate legacy object having tower_value in __dict__ and no _uparrow_size_approx
    x.__dict__["tower_value"] = (1, 150.5)
    x.terms[0].__dict__["tower_value"] = (1, 150.5)

    data = pickle.dumps(x)
    loaded = pickle.loads(data)

    self.assertTrue(hasattr(loaded, "_uparrow_size_approx"))
    self.assertTrue(loaded > 100)

  def test_legacy_unpickle_nested_iterated(self):
    # Regression test for ExpInt containing Expression / Iterated_Expression / Iterated_Math
    # pickled before is_const became an instance attribute (commit 782328e).
    x = Variable(10)
    expr_x = VariableToExpression(x)
    step = exp_int(2, expr_x) + 1
    it_expr = Iterated_Expression(step, x, 10, exp_int(2, 200))
    it_math = it_expr + ConstantToExpression(7)
    outer = 3 * exp_int(2, it_math) + 6

    # Strip is_const from nested Expression / Iterated_Expression / Iterated_Math objects
    # and simulate stale ExpInt/ExpTerm state without _uparrow_size_approx.
    for obj in (
      it_expr,
      it_math,
      it_math.const,
      step,
      step.terms[0].exponent,
      outer,
      outer.terms[0],
      outer.terms[0].exponent,
    ):
      obj.__dict__.pop("is_const", None)
      obj.__dict__.pop("_uparrow_size_approx", None)

    loaded = pickle.loads(pickle.dumps(outer))
    self.assertTrue(loaded.is_const)
    self.assertTrue(loaded > 100)
    self.assertIn("10↑↑", approx_and_full_str(loaded))

  def test_deep_nonconst_substitute_variables_min_val(self):
    from Algebraic_Expression import min_val, substitute, variables
    from Iterated_Expression import Iterated_Expression

    n_var = Variable(20)
    y_var = Variable(21)
    v = Variable(22)
    expr_n = VariableToExpression(n_var)
    step = -6 + exp_int(2, 2 * VariableToExpression(v) + 11)

    # Mirror the alternating ExpInt <-> Iterated_Math <-> Iterated_Expression
    # chain from deep iterated proofs (exceeds default/10k recursion limits when
    # walked recursively via substitute).
    orig_max_depth = Exp_Int.MAX_DEPTH
    old_limit = sys.getrecursionlimit()
    try:
      Exp_Int.MAX_DEPTH = 3000
      cur = expr_n + 3
      for _ in range(900):
        it = Iterated_Expression(step, v, 2, cur)
        cur = -3 + exp_int(2, exp_int(2, 2 * it + 12))

      self.assertFalse(cur.is_const)
      self.assertEqual(variables(cur), {n_var})
      self.assertEqual(min_val(cur), cur.min_val())

      sys.setrecursionlimit(200)
      sub_var = substitute(cur, {n_var: VariableToExpression(y_var) + 1})
      self.assertEqual(variables(sub_var), {y_var})

      sub_const = substitute(cur, {n_var: 5})
      self.assertTrue(sub_const.is_const)
      self.assertEqual(variables(sub_const), frozenset())
      self.assertTrue(sub_const > 100)
      self.assertFalse(sub_const < 100)
    finally:
      sys.setrecursionlimit(old_limit)
      Exp_Int.MAX_DEPTH = orig_max_depth

  def test_branching_dag_nonconst_substitute_and_exact_int_div(self):
    from fractions import Fraction
    from Algebraic_Expression import min_val, substitute, variables
    from Iterated_Expression import Iterated_Expression

    n_var = Variable(23)
    y_var = Variable(24)
    v = Variable(25)
    step = 2 * VariableToExpression(v) + 1

    cur = VariableToExpression(n_var) + 2
    for _ in range(80):
      cur = Iterated_Expression(step, v, cur, cur) + 1

    self.assertEqual(variables(cur), {n_var})
    self.assertGreaterEqual(min_val(cur), 2)

    sub_dag = substitute(cur, {n_var: VariableToExpression(y_var) + 4})
    self.assertEqual(variables(sub_dag), {y_var})
    self.assertGreaterEqual(min_val(sub_dag), 6)

    # Exact rational/int division when substituted ExpInt collapses to an int.
    halved = exp_int(2, VariableToExpression(n_var)) / 2
    res_zero = substitute(halved, {n_var: 0})
    self.assertIsInstance(res_zero, Fraction)
    self.assertEqual(res_zero, Fraction(1, 2))
    res_three = substitute(halved, {n_var: 3})
    self.assertEqual(Exp_Int.try_eval(res_three), 4)

  def test_nonconst_expint_with_const_term_and_neg_min_exp(self):
    from Algebraic_Expression import min_val, variables

    u = Variable(26)
    expr_u = VariableToExpression(u)

    # Non-const ExpInt whose ExpTerm is constant (const is non-const).
    mixed = exp_int(2, 5) + expr_u
    self.assertFalse(mixed.is_const)
    self.assertEqual(Exp_Int.try_eval(min_val(mixed)), 32)
    self.assertEqual(variables(mixed), {u})

    # Non-const ExpTerm whose exponent min_val is negative.
    nested = exp_int(2, -3 + 3 * exp_int(2, 2 * expr_u - 1))
    self.assertFalse(nested.is_const)
    self.assertEqual(min_val(nested), 1)

    # Const ExpTerm with zero exponent.
    zero_exp = Exp_Int.ExpTerm(2, 3, 0)
    self.assertEqual(Exp_Int.try_eval(zero_exp), 3)
    self.assertEqual(zero_exp.min_val(), 3)
    self.assertEqual(zero_exp.variables(), frozenset())

  def test_nonconst_expint_with_fractional_min_exp(self):
    from Algebraic_Expression import min_val, substitute

    u = Variable(27)
    expr_u = VariableToExpression(u)

    # Fractional Expression exponent whose min_val is Fraction(10, 3) -> floor is 3 -> 2^3 = 8.
    e = exp_int(2, expr_u + 4)
    sub = substitute(e, {u: (expr_u - 2) / 3})
    self.assertFalse(sub.is_const)
    self.assertEqual(Exp_Int.try_eval(min_val(sub)), 8)

    # Negative fractional min_val clamps to 0 -> 2^0 = 1.
    e_neg = exp_int(2, (expr_u - 5) / 3)
    self.assertEqual(Exp_Int.try_eval(min_val(e_neg)), 1)

  def test_bug_normalize(self):
    # Simplified version of issue
    x = exp_int(7, exp_int(7, exp_int(7, 7))) + exp_int(7, 1 + exp_int(7, exp_int(7, 7)))
    self.assertEqual(sign(x - x), 0)

    # Came up while simulating 1RB1LC_1LC1LB_0LE0LD_0LC1LB_1RF0RA_0RE---
    a = 5 * exp_int(2, 81 + 25 * exp_int(2, 5 * exp_int(2, 95)))
    b = exp_int(2, -12 + 25 * exp_int(2, 5 * exp_int(2, 95)))
    x = a + b
    self.assertEqual(sign(x + (-x)), 0)

  def test_combine_close_exponents_and_eval_sign(self):
    # Regression test: exponents ~7.9e14 (bit_length 50) differing by 42 where
    # prec_mult truncation previously inverted the relative magnitudes of the two terms.
    e1 = Exp_Int.ExpInt([Exp_Int.ExpTerm(2, -51, 44)], 1688849860263924, 1)
    e2 = Exp_Int.ExpInt([Exp_Int.ExpTerm(2, -51, 44)], 1688849860263882, 1)
    t1 = Exp_Int.ExpTerm(2, 51, e1)
    t2 = Exp_Int.ExpTerm(2, -211106232532979, e2)

    # Via addition/subtraction (normalizes into a single term).
    combined = 51 * exp_int(2, e1) - 211106232532979 * exp_int(2, e2) - 4
    self.assertEqual(len(combined.terms), 1)
    self.assertEqual(combined.terms[0].coef, 51 * 2**42 - 211106232532979)
    self.assertEqual(sign(combined), 1)
    self.assertGreater(combined, 2**20)
    self.assertEqual(sign(-combined), -1)

    # Via direct ExpInt construction (uncombined terms) uses exact comparison in eval().
    direct = Exp_Int.ExpInt([t1, t2], -4, 1)
    self.assertEqual(sign(direct), 1)
    self.assertGreater(direct, 2**20)

    # Negative dominant term with close exponents.
    t2_bigger = Exp_Int.ExpTerm(2, -(51 * 2**42 + 1), e2)
    direct_neg = Exp_Int.ExpInt([t1, t2_bigger], -4, 1)
    self.assertEqual(sign(direct_neg), -1)
    self.assertLess(direct_neg, 0)

    # Huge non-int exponents differing by a small constant combine in a - b.
    x = exp_int(7, exp_int(7, 7))
    a = (7**10 + 1) * exp_int(7, x)
    b = exp_int(7, x + 10)
    self.assertEqual(sign(a - b), 1)
    self.assertEqual(sign(b - a), -1)
    self.assertEqual(len((a - b).terms), 1)

    # Long chain of spaced-out terms respects MAX_COMBINE_BITS and stays bounded.
    chain = exp_int(2, 2000)
    for k in range(1, 10):
      chain = chain + exp_int(2, 2000 + 500 * k)
    self.assertGreater(len(chain.terms), 1)
    for term in chain.terms:
      self.assertLessEqual(abs(term.coef).bit_length(), Exp_Int.MAX_COMBINE_BITS + 10)

  def test_nonconst_exp_diff_sign_and_min(self):
    # Exponents differing by a huge ExpInt (not just a constant) still determine sign.
    e_big = -4 + 2 * exp_int(5, -4 + 2 * exp_int(5, 14))
    e_small = e_big - 31240 - 2 * exp_int(5, 31239)
    diff = exp_int(5, e_big) - exp_int(5, e_small) - 15622
    self.assertEqual(sign(diff), 1)
    self.assertGreater(exp_int(5, e_big), exp_int(5, e_small))
    self.assertLess(exp_int(5, e_small), exp_int(5, e_big))

    # Equal-tower ExpInts compare accurately so min() never picks the larger one.
    e_inner = exp_int(2, exp_int(2, 9) / 2)
    g = (16 + exp_int(2, (4 + e_inner) / 2)) / 2
    h = (-6 + exp_int(2, (2 + e_inner) / 2)) / 2
    g2, h1 = g - 2, h - 1
    self.assertGreater(g2, h1)
    self.assertLess(h1, g2)
    self.assertIs(min(g2, h1), h1)
    self.assertIs(min(h1, g2), h1)
    self.assertEqual(sign(g2 - h1), 1)

  def test_mixed_base_add_mul_and_zero_eq(self):
    # Small mixed-base addition evaluates cleanly; large mixed-base addition is supported.
    small_sum = 40531158447265625 * exp_int(2, 110) + 1041 * exp_int(5, 22)
    self.assertEqual(try_eval(small_sum), 40531158447265625 * 2**110 + 1041 * 5**22)

    big_sum = exp_int(2, 2000) + exp_int(5, 2000)
    self.assertEqual(len(big_sum.terms), 2)
    self.assertEqual(sign(big_sum), 1)
    self.assertGreater(big_sum, exp_int(2, 2000))

    # Multiplying two large ExpInts with different bases raises ExpIntGaveUp.
    with self.assertRaises(Exp_Int.ExpIntGaveUp):
      _ = exp_int(2, 2000) * exp_int(5, 2000)

    # ExpInt equal to 0 or 1 compares equal to int/ConstInt.
    zero_exp = (-5103 + 7 * exp_int(3, 6)) / 2
    self.assertEqual(zero_exp, 0)
    self.assertEqual(0, zero_exp)
    self.assertNotEqual(zero_exp, 1)
    one_exp = (-5101 + 7 * exp_int(3, 6)) / 2
    self.assertEqual(one_exp, 1)
    self.assertEqual(hash(zero_exp), hash(0))
    self.assertEqual(hash(one_exp), hash(1))

    # Huge and non-const ExpInts are hashable (used in rule signature tuples).
    big_a = exp_int(2, 2000)
    big_b = exp_int(2, 2000) + 0
    self.assertEqual(big_a, big_b)
    self.assertEqual(hash(big_a), hash(big_b))
    self.assertIn((big_a,), {(big_b,): True})
    nonconst = exp_int(2, VariableToExpression(Variable(99)))
    self.assertIn((nonconst,), {(nonconst,): True})

  def test_const_int_float_comparisons(self):
    import math
    from NatExpr import ConstInt

    c = ConstInt(10)
    self.assertTrue(-math.inf < c)
    self.assertTrue(-math.inf <= c)
    self.assertFalse(-math.inf > c)
    self.assertFalse(-math.inf >= c)
    self.assertTrue(c > -math.inf)
    self.assertTrue(c >= -math.inf)
    self.assertTrue(c < math.inf)
    self.assertTrue(c <= math.inf)
    self.assertTrue(c > 9.5)
    self.assertTrue(c < 10.5)
    self.assertTrue(9.5 < c)
    self.assertTrue(10.5 > c)

  def test_disable_expint_add_mul(self):
    from optparse import OptionParser
    from Big_Interval import BigInterval
    from Macro import Simulator, Tape, Turing_Machine
    import IO

    prev_add = Exp_Int.ALLOW_ADD
    prev_mul = Exp_Int.ALLOW_MUL
    self.addCleanup(setattr, Exp_Int, "ALLOW_ADD", prev_add)
    self.addCleanup(setattr, Exp_Int, "ALLOW_MUL", prev_mul)

    # CLI options default to enabled and can be turned off independently.
    parser = OptionParser()
    Simulator.add_option_group(parser)
    opts_default, _ = parser.parse_args([])
    self.assertTrue(opts_default.expint_add)
    self.assertTrue(opts_default.expint_mul)

    opts_no_add, _ = parser.parse_args(["--no-expint-add"])
    self.assertFalse(opts_no_add.expint_add)
    self.assertTrue(opts_no_add.expint_mul)

    opts_no_mul, _ = parser.parse_args(["--no-expint-mul"])
    self.assertTrue(opts_no_mul.expint_add)
    self.assertFalse(opts_no_mul.expint_mul)

    opts_off, _ = parser.parse_args(["--no-expint-add", "--no-expint-mul"])
    self.assertFalse(opts_off.expint_add)
    self.assertFalse(opts_off.expint_mul)

    tm = IO.parse_tm("1RB1RZ_1LA1LB")
    big_a = exp_int(2, 2000)
    big_b = exp_int(2, 2001)
    small = exp_int(2, 5)
    sym_a = exp_int(2, VariableToExpression(Variable(1)))
    sym_b = exp_int(2, VariableToExpression(Variable(2)))

    # --no-expint-add only disables add/sub, leaving mul enabled.
    Simulator.Simulator(tm, opts_no_add)
    self.assertFalse(Exp_Int.ALLOW_ADD)
    self.assertTrue(Exp_Int.ALLOW_MUL)
    with self.assertRaises(Exp_Int.ExpIntGaveUp):
      _ = big_a + big_b
    with self.assertRaises(Exp_Int.ExpIntGaveUp):
      _ = big_a - big_b
    with self.assertRaises(Exp_Int.ExpIntGaveUp):
      _ = sym_a + sym_b
    self.assertEqual((big_a * big_b).terms[0].exponent, 4001)

    # --no-expint-mul only disables mul, leaving add/sub enabled.
    Simulator.Simulator(tm, opts_no_mul)
    self.assertTrue(Exp_Int.ALLOW_ADD)
    self.assertFalse(Exp_Int.ALLOW_MUL)
    with self.assertRaises(Exp_Int.ExpIntGaveUp):
      _ = big_a * big_b
    with self.assertRaises(Exp_Int.ExpIntGaveUp):
      _ = sym_a * sym_b
    self.assertEqual(len((big_a + big_b).terms), 1)

    # Both disabled.
    Simulator.Simulator(tm, opts_off)
    self.assertFalse(Exp_Int.ALLOW_ADD)
    self.assertFalse(Exp_Int.ALLOW_MUL)
    with self.assertRaises(Exp_Int.ExpIntGaveUp):
      _ = big_a + big_b
    with self.assertRaises(Exp_Int.ExpIntGaveUp):
      _ = big_a * big_b

    # Scalar operations and small-ExpInt operations still work.
    self.assertEqual((big_a + 5).const, 5)
    self.assertEqual((big_a - 3).const, -3)
    self.assertEqual((big_a * 3).terms[0].coef, 3)
    self.assertEqual((big_a + small).const, 32)
    self.assertEqual((big_a * small).terms[0].exponent, 2005)
    self.assertEqual(big_a % 7, pow(2, 2000, 7))

    # Tape metrics (get_macro_size, get_nonzeros, get_span) still work with multiple ExpInt blocks.
    tape = Tape.Chain_Tape()
    tape.init(0, Turing_Machine.RIGHT, opts_off)
    tape.tape[0].append(Tape.Repeated_Symbol(1, big_a))
    tape.tape[1].append(Tape.Repeated_Symbol(1, big_b))
    self.assertEqual(tape.get_macro_size(), big_b)
    self.assertIsInstance(tape.get_nonzeros(lambda s: s, 0), BigInterval)
    self.assertIsInstance(tape.get_span(tm, None), BigInterval)

    # Re-enabling via Simulator restores ALLOW_ADD and ALLOW_MUL.
    Simulator.Simulator(tm, opts_default)
    self.assertTrue(Exp_Int.ALLOW_ADD)
    self.assertTrue(Exp_Int.ALLOW_MUL)
    self.assertEqual(len((big_a + big_b).terms), 1)
    self.assertEqual((big_a * big_b).terms[0].exponent, 4001)

  def test_cmp_abs_exp_terms_huge_int_and_float_top(self):
    # Regression test: prec_mult returns an arbitrary-precision int for exponents
    # >= 2**50 (potentially > 10**308) and a float for smaller exponents. Comparing
    # such terms in _cmp_abs_exp_terms must not raise OverflowError.
    huge_exp = 10**400
    small_exp = 2000
    a = exp_int(2, huge_exp)
    b = exp_int(3, small_exp)
    self.assertIsInstance(a.terms[0].uparrow_size_approx[2], int)
    self.assertIsInstance(b.terms[0].uparrow_size_approx[2], float)

    s = a + b
    self.assertEqual(sign(s), 1)
    self.assertEqual(sign(a - b), 1)
    self.assertEqual(sign(b - a), -1)
    self.assertGreater(a, b)
    self.assertLess(b, a)

    # Also test same-base ExpInt exponents with tied uparrow_size_approx whose
    # exact difference is a huge int (> 10**308).
    base_tower = exp_int(2, exp_int(2, 2000))
    t_big = exp_int(2, base_tower + huge_exp)
    t_small = exp_int(2, base_tower)
    self.assertEqual(t_big.terms[0].uparrow_size_approx, t_small.terms[0].uparrow_size_approx)
    self.assertEqual(sign(t_big - t_small), 1)
    self.assertEqual(sign(t_small - t_big), -1)

  def test_normalize_cancels_base_factor_from_denom(self):
    # Regression test for 4x3_exception.pb:{15,76,87}:
    # ExpTerm.normalize() absorbs factors of `base` from `coef` into `exponent`
    # (2 * 2^10 -> 2^11), so ExpInt.normalize() must also cancel `base` from `denom`
    # when it divides `const` and every term (including ConstInt exponents).
    from NatExpr import ConstInt

    e1 = Exp_Int.ExpInt([Exp_Int.ExpTerm(2, 1, ConstInt(11))], 6, 2)
    self.assertEqual(e1.denom, 1)
    self.assertEqual(e1.const, 3)
    self.assertEqual(e1.terms[0].exponent, 10)

    # Nested tower from 4x3_exception.pb:15:
    # 2^((4 + 2^((6 + 2^((6 + 2^11)/2))/2))/2) vs 2^(4 + 2^(2 + 2^(2 + 2^10)))
    # The first simplifies to 2^(2 + 2^(2 + 2^(2 + 2^10))), which is 1/4 of the second.
    nested = Exp_Int.ExpInt(
      [
        Exp_Int.ExpTerm(
          2,
          1,
          Exp_Int.ExpInt([Exp_Int.ExpTerm(2, 1, Exp_Int.ExpInt([Exp_Int.ExpTerm(2, 1, ConstInt(11))], 6, 2))], 6, 2),
        )
      ],
      4,
      2,
    )
    direct = 4 + exp_int(2, 2 + exp_int(2, 2 + exp_int(2, 10)))
    self.assertEqual(nested.denom, 1)
    self.assertEqual(sign(exp_int(2, nested) - exp_int(2, direct)), -1)
    self.assertEqual(sign(exp_int(2, direct) - exp_int(2, nested)), 1)

  def test_exp_ge_2_cases(self):
    from Iterated_Expression import Iterated_Expression

    x = Variable()
    xe = VariableToExpression(x)

    # Constant ints
    self.assertFalse(Exp_Int._exp_ge_2(1))
    self.assertTrue(Exp_Int._exp_ge_2(2))
    # Huge constant ExpInt (try_eval is None)
    huge_pos = exp_int(2, exp_int(2, 100))
    huge_neg = -huge_pos
    self.assertTrue(Exp_Int._exp_ge_2(huge_pos))
    self.assertFalse(Exp_Int._exp_ge_2(huge_neg))
    # Symbolic ExpInt
    self.assertTrue(Exp_Int._exp_ge_2(exp_int(2, xe + 1)))  # min_val = 2 >= 2
    self.assertFalse(Exp_Int._exp_ge_2(exp_int(2, xe)))  # min_val = 1 < 2
    self.assertTrue(Exp_Int._exp_ge_2(exp_int(2, xe + exp_int(2, 100))))  # huge const min_val
    # Symbolic Expression
    self.assertTrue(Exp_Int._exp_ge_2(xe + 2))
    self.assertFalse(Exp_Int._exp_ge_2(xe + 1))
    # Unsupported symbolic type (Iterated_Expression)
    self.assertFalse(Exp_Int._exp_ge_2(Iterated_Expression(exp_int(2, xe), x, 1, xe)))

  def test_tighten_sub_lower_and_term_substitute(self):
    from Big_Interval import BigInterval, Knuth10
    from NatExpr import to_BigInterval

    # 1. Same-base symbolic exponent difference: 2^(E + 5) - 2^E where E = 2^100
    #    Naive interval subtraction loses precision (both terms overlap at the same tower),
    #    so _tighten_sub_lower proves lower bound >= (2^(E+5)) / 2 > 0.
    big_e = exp_int(2, 100)
    expr_same = exp_int(2, big_e + 5) - exp_int(2, big_e)
    bi_same = to_BigInterval(expr_same)
    self.assertGreater(bi_same.lower, Knuth10(0))
    self.assertLessEqual(bi_same.lower, bi_same.upper)

    # 2. Same-base with huge ExpInt exponent difference: 2^(E + 2^50) - 2^E
    expr_huge_diff = exp_int(2, big_e + exp_int(2, 50)) - exp_int(2, big_e)
    bi_huge_diff = to_BigInterval(expr_huge_diff)
    self.assertGreater(bi_huge_diff.lower, Knuth10(0))

    # 3. Same-base where diff is too small for 2*M*d_j <= a* * b^diff (e.g. 2^(E+1) - 3*2^E < 0)
    #    _tighten_sub_lower must return None (soundness: must not falsely prove positive lower bound).
    p_term = Exp_Int.ExpTerm(2, 1, big_e + 1)
    n_term = Exp_Int.ExpTerm(2, -3, big_e)
    e_bad = Exp_Int.ExpInt([p_term, n_term], 0, 1)
    p_bi = BigInterval(2) ** to_BigInterval(big_e + 1)
    n_bi = BigInterval(3) * (BigInterval(2) ** to_BigInterval(big_e))
    self.assertIsNone(e_bad._tighten_sub_lower([(p_term, p_bi)], [(n_term, n_bi)]))

    # 4. Different base negative term that overlaps -> returns None
    n_diff_base = Exp_Int.ExpTerm(3, -1, big_e)
    self.assertIsNone(e_bad._tighten_sub_lower([(p_term, p_bi)], [(n_diff_base, p_bi)]))

    # 5. Multiple negative terms where one is dominated via fast BigInterval check
    small_neg = Exp_Int.ExpTerm(2, -1, 10)
    small_bi = BigInterval(1024)
    tight = e_bad._tighten_sub_lower([(p_term, p_bi)], [(small_neg, small_bi)])
    self.assertIsNotNone(tight)
    self.assertGreater(tight, Knuth10(0))

    # 6. ExpTerm.substitute directly
    x = Variable()
    xe = VariableToExpression(x)
    t_sym = Exp_Int.ExpTerm(2, 3, xe + 1)
    sub_val = t_sym.substitute({x: 4})
    self.assertEqual(Exp_Int.try_eval(sub_val), 3 * (2**5))

  def test_large_const_dominates_negative_exp_term(self):
    # Regression test (4x3_bm2_unknown_threw_exception.pb): a large int const (>= 2^EXP_THRESHOLD)
    # added to a negative ExpTerm like -7 * 2^1000 must evaluate with the correct positive sign.
    neg_term = -7 * exp_int(2, 1000)
    big_const = 13 * (2**1000)
    direct = Exp_Int.ExpInt([Exp_Int.ExpTerm(2, -7, 1000)], const=big_const, denom=1)
    self.assertEqual(direct.sign, 1)
    self.assertTrue(direct > 2**20)
    self.assertEqual(Exp_Int.try_eval(direct), 6 * (2**1000))

    via_add = neg_term + big_const
    self.assertEqual(via_add.sign, 1)
    self.assertTrue(via_add > 2**20)
    self.assertEqual(Exp_Int.try_eval(via_add), 6 * (2**1000))

    # Exact cancellation to 0
    zero = neg_term + 7 * (2**1000)
    self.assertEqual(zero.sign, 0)
    self.assertEqual(Exp_Int.try_eval(zero), 0)
    self.assertEqual(zero, 0)

  def test_struct_eq_and_sign_with_evaluable_expint_exponent(self):
    # Regression test (4x3_bm2_unknown_threw_exception.pb & 2x6_bm12_threw_exception.pb):
    # 2^(2 + 2^10) and 2^1026 have equal evaluable exponents and must cancel inside towers.
    e_formula = exp_int(2, 2 + exp_int(2, 10))
    e_int = exp_int(2, 1026)
    self.assertTrue(Exp_Int.struct_eq(e_formula, e_int))
    self.assertEqual(Exp_Int._struct_hash(e_formula), Exp_Int._struct_hash(e_int))

    t_pos = exp_int(2, 1 + exp_int(2, 2 + e_formula))
    t_neg = exp_int(2, exp_int(2, 2 + e_int))
    diff = t_pos - t_neg
    self.assertEqual(diff.sign, 1)


if __name__ == "__main__":
  unittest.main()
