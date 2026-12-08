#! /usr/bin/env python3
"""
Unit test for "Numbers/Algebraic_Expression.py"
"""

import pickle
import unittest

import Algebraic_Expression
from Exp_Int import exp_int


def expr(expr_str):
  return Algebraic_Expression.Expression_from_string(expr_str)


class SystemTest(unittest.TestCase):
  def test_parsing(self):
    self.assertEqual(str(expr("13")), "13")
    self.assertEqual(str(expr("x + 1")), "(x + 1)")
    self.assertEqual(str(expr("2 x - 5")), "(2 x + -5)")
    self.assertEqual(str(expr("2 x + -5")), "(2 x + -5)")
    self.assertEqual(str(expr("-5 x + 8")), "(-5 x + 8)")
    # Note: Perhaps this could be simplified ...
    self.assertEqual(str(expr("0 x + 8")), "(0 x + 8)")
    self.assertEqual(str(expr("2 x^2 y z^13 - 3")), "(2 x^2 y z^13 + -3)")
    self.assertEqual(str(expr("x + -1 y + 3")), "(x + -y + 3)")

  def test_equal(self):
    self.assertEqual(expr("x + 1"), expr("1 x + 1"))

  def test_always_cmp(self):
    # Always: 2x >= x
    self.assertTrue(Algebraic_Expression.always_ge(expr("2 x"), expr("x")))
    # Not always 2x > x  (could be == if x = 0)
    self.assertFalse(Algebraic_Expression.always_gt(expr("2 x"), expr("x")))

    self.assertTrue(Algebraic_Expression.always_ge(expr("x + 1"), expr("1")))
    self.assertTrue(Algebraic_Expression.always_ge(expr("x + 1"), expr("0 x + 1")))
    self.assertTrue(Algebraic_Expression.always_ge(expr("2 x + 1"), expr("x + 1")))
    self.assertTrue(Algebraic_Expression.always_gt(expr("x + 2"), expr("x + 1")))
    self.assertTrue(Algebraic_Expression.always_gt(expr("x + 2"), expr("1")))
    self.assertTrue(Algebraic_Expression.always_gt(expr("x + 1"), expr("x + 0")))
    self.assertTrue(Algebraic_Expression.always_ge(expr("x + 2 y + 1"), expr("x + y + 1")))
    self.assertTrue(Algebraic_Expression.always_ge(expr("2 x + 2 y + 1"), expr("x + 2 y + 1")))
    self.assertTrue(Algebraic_Expression.always_gt(expr("3 x + 2 y + 2"), expr("x + y + 1")))

  def test_divide(self):
    n = expr("n")
    sum_n = n * (n + 1) / 2
    n_var = n.variable()

    self.assertEqual(sum_n.substitute({n_var: 10}), 55)
    self.assertEqual(sum_n.substitute({n_var: 13}), 91)

  def test_as_strictly_linear(self):
    n = expr("n")
    n_var = n.variable()

    # Positive cases
    self.assertEqual(n.as_strictly_linear(), (n_var, 1, 0))
    self.assertEqual((n + 8).as_strictly_linear(), (n_var, 1, 8))
    self.assertEqual((n - 13).as_strictly_linear(), (n_var, 1, -13))
    self.assertEqual((2 * n - 1).as_strictly_linear(), (n_var, 2, -1))
    self.assertEqual((3 - n).as_strictly_linear(), (n_var, -1, 3))

    # Negative cases
    # Constants don't count as "strictly" linear.
    self.assertEqual(expr("813").as_strictly_linear(), None)
    self.assertEqual((n * n).as_strictly_linear(), None)
    self.assertEqual((n * expr("m")).as_strictly_linear(), None)

    # Non-constant offset
    from Exp_Int import exp_int

    symbolic_exp = exp_int(3, n + 5)
    self.assertEqual((n + symbolic_exp).as_strictly_linear(), None)
    self.assertFalse((n + symbolic_exp).is_var_plus_const())

  def test_non_const_scalar(self):
    from Exp_Int import exp_int

    x = expr("x")
    x_var = x.variable()
    symbolic_exp = exp_int(2, x + 5)
    wrapped = Algebraic_Expression.ConstantToExpression(symbolic_exp)

    self.assertFalse(wrapped.is_const)
    self.assertEqual(wrapped.variables(), {x_var})
    self.assertEqual(int(Algebraic_Expression.min_val(wrapped)), 32)
    subbed = Algebraic_Expression.substitute(wrapped, {x_var: 1})
    self.assertEqual(int(subbed), 64)

  def test_legacy_unpickle_is_const(self):
    const_expr = Algebraic_Expression.ConstantToExpression(42)
    nested_const = Algebraic_Expression.ConstantToExpression(exp_int(2, 500))
    non_const = expr("x + 1")

    for e in (const_expr, nested_const, non_const):
      e.__dict__.pop("is_const", None)

    loaded_const = pickle.loads(pickle.dumps(const_expr))
    self.assertTrue(loaded_const.is_const)
    self.assertEqual(loaded_const.try_eval(), 42)

    loaded_nested = pickle.loads(pickle.dumps(nested_const))
    self.assertTrue(loaded_nested.is_const)
    self.assertEqual(loaded_nested.uparrow_size_approx, exp_int(2, 500).uparrow_size_approx)

    loaded_non_const = pickle.loads(pickle.dumps(non_const))
    self.assertFalse(loaded_non_const.is_const)

  def test_divmod_and_mod(self):
    e_even = expr("2 x + 14")
    q, r = divmod(e_even, 2)
    self.assertEqual(q, expr("x + 7"))
    self.assertEqual(r, 0)
    self.assertEqual(e_even % 2, 0)

    e_odd = expr("2 x + 15")
    q, r = divmod(e_odd, 2)
    self.assertEqual(q, expr("x + 7"))
    self.assertEqual(r, 1)
    self.assertEqual(e_odd % 2, 1)

    e_mod4 = expr("4 x + 8 y + 11")
    q, r = divmod(e_mod4, 4)
    self.assertEqual(q, expr("x + 2 y + 2"))
    self.assertEqual(r, 3)

    with self.assertRaises(NotImplementedError):
      divmod(expr("x + 14"), 2)
    with self.assertRaises(NotImplementedError):
      _ = expr("3 x + 14") % 2

  def test_fraction_constint_interop(self):
    from fractions import Fraction
    from NatExpr import ConstInt

    e = (expr("x") - ConstInt(6)) / 2
    sub = Algebraic_Expression.substitute(expr("2 x + 3") + ConstInt(0), {expr("x").variable(): e})
    # 2 * ((x - 6) / 2) + 3 = x - 3 (with simplified int coef, not Fraction(1, 1))
    self.assertEqual(sub, expr("x - 3"))
    self.assertEqual(type(sub.terms[0].coef), int)
    self.assertEqual(Fraction(1, 2) * ConstInt(4), Fraction(2, 1))
    self.assertEqual(ConstInt(4) * Fraction(1, 2), Fraction(2, 1))

  def test_min_val_floors_fraction(self):
    import math
    from fractions import Fraction

    self.assertEqual(Algebraic_Expression.min_val(Fraction(10, 3)), 3)
    self.assertEqual(type(Algebraic_Expression.min_val(Fraction(10, 3))), int)
    self.assertEqual(Algebraic_Expression.min_val(Fraction(-1, 3)), -1)

    e_pos = (expr("x") + 10) / 3
    self.assertEqual(Algebraic_Expression.min_val(e_pos), 3)
    self.assertEqual(type(Algebraic_Expression.min_val(e_pos)), int)

    e_neg_const = (expr("x") - 1) / 3
    self.assertEqual(Algebraic_Expression.min_val(e_neg_const), -1)

    e_neg_coef = (-expr("x") + 10) / 3
    self.assertEqual(Algebraic_Expression.min_val(e_neg_coef), -math.inf)

    e_const_frac = Algebraic_Expression.Expression((), Fraction(7, 2))
    self.assertEqual(Algebraic_Expression.min_val(e_const_frac), 3)
    self.assertEqual(type(Algebraic_Expression.min_val(e_const_frac)), int)


if __name__ == "__main__":
  unittest.main()
