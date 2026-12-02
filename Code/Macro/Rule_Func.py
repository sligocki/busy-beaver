"""
Func types used by Rules in Proof_System.
"""

from Algebraic_Expression import Expression, VariableToExpression, variables
from Exp_Int import ExpInt, exp_int
from Iterated_Expression import Iterated_Expression, Iterated_Math


def ceil_div(a, b):
  return ((a - 1) // b) + 1


def _expr_level(expr, var) -> int:
  """FGH growth level of `expr` as a function of `var` (0 if independent of `var`)."""
  # Constant with respect to `var`.
  if var not in variables(expr):
    return 0
  # Polynomial Algebraic_Expression: level 1 for direct occurrences of `var`,
  # plus recurse into `const` and `term.coef` in case they hold an ExpInt / Iterated_Expression.
  if isinstance(expr, Expression):
    lvls = [_expr_level(expr.const, var)]
    for term in expr.terms:
      lvls.append(_expr_level(term.coef, var))
      if any(vp.var == var for vp in term.vars):
        lvls.append(1)
    return max(lvls)
  # Exponential (e.g. b^exponent): level >= 2 if `var` appears in an exponent,
  # or higher if an exponent/coef/const itself wraps a higher-level expression.
  if isinstance(expr, ExpInt):
    max_exp = max(_expr_level(t.exponent, var) for t in expr.terms)
    exp_lvl = max(2, max_exp) if max_exp > 0 else 0
    other_lvl = max([_expr_level(expr.const, var)] + [_expr_level(t.coef, var) for t in expr.terms])
    return max(exp_lvl, other_lvl)
  # Iterated expression f^n(start):
  # - If `var` drives `num_reps`, iterating f (level `step_lvl`) raises growth to `step_lvl + 1`
  #   (composed with `num_reps` and `start`).
  # - Otherwise `var` only appears in `start` (constant `num_reps`), so growth stays at `max(start, step)`.
  if isinstance(expr, Iterated_Expression):
    reps_lvl = _expr_level(expr.num_reps, var)
    step_lvl = _expr_level(expr.step_expr, expr.var)
    start_lvl = _expr_level(expr.start_val, var)
    if reps_lvl > 0:
      return max(step_lvl + 1, reps_lvl, start_lvl)
    return max(start_lvl, step_lvl)
  # Linear combination of Iterated_Expressions: dominated by its highest-level term or const.
  if isinstance(expr, Iterated_Math):
    return max([_expr_level(expr.const, var)] + [_expr_level(t.it_expr, var) for t in expr.terms])
  # Bare Variable or other linear expression depending on `var`.
  return 1


def _iterated_func_level(step_expr, var) -> int:
  """Compute the FGH power level of `var -> step_expr(var)` when iterated.

  Level 1: additive (x -> x + c), linear when iterated (f_1).
  Level 2: multiplicative/polynomial (x -> m*x + b or x -> x^2), exponential when iterated (f_2).
  Level 3: exponential step (x -> b^x), tetration when iterated (f_3).
  Level k: f_{k-1} step, f_k when iterated.
  """
  step_lvl = _expr_level(step_expr, var)
  assert step_lvl >= 1, (step_expr, var, step_lvl)
  return step_lvl + 1


class Func:
  """Abstract base class for various classes of functions."""

  level: int

  def apply_rep(self, start, num_reps):
    raise NotImplementedError


class Iterated_Func(Func):
  """Represents a fallback function like: `x -> expr` applied N times."""

  def __init__(self, var, min_val, step_expr):
    self.var = var
    self.min = min_val
    self.step_expr = step_expr
    self.is_decreasing = False
    self.level = _iterated_func_level(step_expr, var)

    expr_vars = variables(step_expr)
    assert expr_vars.issubset({var}), f"step_expr {step_expr} contains other variables: {expr_vars}"

  def __repr__(self):
    return f"{self.step_expr}"

  __str__ = __repr__

  def apply_rep(self, start, num_reps):
    return Iterated_Expression(self.step_expr, self.var, start, num_reps)


class Subtract_Func(Func):
  """Represents a function like: `x -> x - c`"""

  level: int = 1

  def __init__(self, var, min, const):
    assert const > 0, const
    self.var = var
    self.min = min
    self.const = const
    self.is_decreasing = True
    self.has_collatz_decrease = self.const > 1

  def __repr__(self):
    return f"{self.var} - {self.const}"

  __str__ = __repr__

  def max_reps(self, start):
    # If start == self.min we can still apply_rep one more time.
    min_after = self.min - self.const
    num_reps, r = divmod(start - min_after, self.const)
    final_count = r + min_after
    return (num_reps, final_count)

  def apply_rep(self, start, num_reps):
    return start - num_reps * self.const


class Add_Func(Func):
  """Represents a function like: `x -> x + c`"""

  level: int = 1

  def __init__(self, var, min, const):
    assert const >= 0, const
    self.var = var
    self.min = min
    self.const = const
    self.is_decreasing = False

  def __repr__(self):
    return f"{self.var} + {self.const}"

  __str__ = __repr__

  def apply_rep(self, start, num_reps):
    if self.const == 0:
      return start
    return start + num_reps * self.const


class Mult_Func(Func):
  """Represents a function like: `x -> m x + b`"""

  level: int = 2

  def __init__(self, var, min, coef, const):
    assert coef > 0, coef
    self.var = var
    self.coef = coef
    self.const = const
    self.min = self.compute_min(min)
    self.is_decreasing = False
    self.expr = self.coef * VariableToExpression(self.var) + self.const

  def __repr__(self):
    return f"{self.expr}"

  __str__ = __repr__

  def compute_min(self, min):
    # Increase min enough to guarantee that this is a non-decreasing function.
    #   m x + b >= x -> x >= -b / (m-1)
    if self.const >= 0:
      return min
    else:
      min_no_decr = ceil_div(-self.const, self.coef - 1)
      return max(min, min_no_decr)

  def apply_rep(self, start, num_reps):
    # a --(1)--> (m+1) a + c  =>  a --(n)--> ((am + c) m^n - c) / m
    m = self.coef - 1
    a = start
    # We use a custom integer class for this since `num_reps` can
    # be very large!
    m_n = exp_int(base=self.coef, exponent=num_reps)
    numer = (a * m + self.const) * m_n - self.const
    assert isinstance(numer, (int, ExpInt, Expression, Iterated_Math)), numer
    if isinstance(numer, int):
      q, r = divmod(numer, m)
      assert r == 0, (numer, m, r)
      return q
    return numer / m
