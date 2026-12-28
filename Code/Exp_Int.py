"""
Library for representing very large integers (ExpInt) of the form:
  (a b^n + c)/d
where a,b,c,d are normal int and n is either an int or ExpInt.
"""

from __future__ import annotations

import math
from fractions import Fraction
from functools import cached_property, cmp_to_key

from Algebraic_Expression import Expression, div, min_val, substitute, variables
from Big_Interval import BigInterval, Knuth10
from Math import exp_mod, gcd, int_pow, lcm, prec_add, prec_mult
from NatExpr import _EMPTY_VAR_LEVELS, ConstInt, NatExpr, cmp_expr, expr_str, get_var_levels, is_const, to_BigInterval

# If x < 10^EXP_THRESHOLD, evaluate it as an int
# if x > 10^EXP_THRESHOLD, only consider as formula
EXP_THRESHOLD = 1000
# Fail if we have too many layers of ExpInt
MAX_DEPTH = 500
# Maximum (recursive) number of ExpTerms in a single ExpInt
MAX_TERMS = 1_000_000
# Experimental gates for adding/subtracting or multiplying two ExpInts
# (controlled by -F expint-add / -F no-expint-add and -F expint-mul / -F no-expint-mul).
ALLOW_ADD = True
ALLOW_MUL = True


# Standard way to create an ExpInt
def exp_int(base: int, exponent: int | ExpInt | Expression) -> ExpInt:
  """Returns either int or ExpInt based on size of exponent."""
  base = int(base)
  assert isinstance(base, int), base
  assert isinstance(exponent, (int, NatExpr)), exponent

  if exponent == 0:
    return 1

  return ExpInt([ExpTerm(base=base, coef=1, exponent=exponent)], const=0, denom=1)


class ExpIntException(Exception):
  pass


class ExpIntGaveUp(ExpIntException):
  pass


def tex_formula(root: ExpInt | ExpTerm | int) -> str:
  root_res = []
  stack = [(root, False, root_res, [])]
  while stack:
    node, visited, parent_res, my_res = stack.pop()
    if visited:
      if isinstance(node, ExpInt):
        s = " + ".join(my_res)
        if node.const != 0:
          s = rf"{node.const} + {s}"
        if node.denom != 1:
          s = rf"\frac{{ {s} }}{{ {node.denom} }}"
        parent_res.append(s)
      elif isinstance(node, ExpTerm):
        res = rf"{node.base}^{{ {my_res[0]} }}"
        if node.coef != 1:
          res = rf"{node.coef} \cdot {res}"
        parent_res.append(res)
      else:
        parent_res.append(str(node))
    else:
      stack.append((node, True, parent_res, my_res))
      if isinstance(node, ExpInt):
        for term in reversed(node.terms):
          stack.append((term, False, my_res, []))
      elif isinstance(node, ExpTerm):
        stack.append((node.exponent, False, my_res, []))
  return root_res[0] if root_res else str(root)


_SIMPLE_TYPES = (int, Fraction, ConstInt)


def is_simple(value) -> bool:
  """Is `value` a "simple" numeric type (integer or Fraction)."""
  return type(value) in _SIMPLE_TYPES


def try_eval(x: int | NatExpr) -> int | None:
  """Return integer value (if it's small enough) or None (if too big)."""
  t = type(x)
  if t is int:
    return x
  if t is ConstInt:
    return x.val
  if t is ExpInt or t is ExpTerm:
    return x._eval_val
  if hasattr(x, "try_eval"):
    return x.try_eval()
  if isinstance(x, int):
    return x
  return None


def _struct_hash(x) -> int:
  """Lightweight structural hash consistent with struct_eq (used for fast rejection & bucketing)."""
  t = type(x)
  if t is ExpInt or t is ExpTerm:
    if x._eval_val is not None:
      return hash(x._eval_val)
    return x._shash
  if t is int:
    return hash(x)
  if t is ConstInt:
    return hash(x.val)
  if t is Fraction:
    return hash(x)
  return hash(t.__name__)


def _exp_shape_hash(e) -> int:
  """Hash of exponent's non-constant shape (equal whenever _const_exp_diff(e1, e2) is not None)."""
  t = type(e)
  if t is ExpInt:
    return e._shape_hash
  if t is ExpTerm:
    return e._shash
  if t is int:
    return 0
  if t is ConstInt:
    return 0
  # Iterated_Math / other expressions: bucket conservatively by type name
  return hash(t.__name__)


def try_simplify(x):
  """Return integer value (if it's small enough) or ExpInt (if too big)."""
  if hasattr(x, "try_simplify"):
    return x.try_simplify()
  y = try_eval(x)
  if y is not None:
    return ConstInt(y) if "ConstInt" in globals() else y
  else:
    return x


def struct_eq(a, b) -> bool:
  """Test for structural equality (not math equality)."""
  if a is b:
    return True
  if _struct_hash(a) != _struct_hash(b):
    return False
  stack = [(a, b)]
  while stack:
    x, y = stack.pop()
    if x is y:
      continue
    vx = try_eval(x)
    vy = try_eval(y)
    if vx is not None or vy is not None:
      if vx != vy:
        return False
      continue
    tx = type(x)
    ty = type(y)
    if tx is ExpTerm and ty is ExpTerm:
      if x._shash != y._shash or x.base != y.base or x.coef != y.coef:
        return False
      stack.append((x.exponent, y.exponent))
    elif tx is ExpInt and ty is ExpInt:
      if x._shash != y._shash or x.const != y.const or x.denom != y.denom or len(x.terms) != len(y.terms):
        return False
      for t1, t2 in zip(x.terms, y.terms):
        stack.append((t1, t2))
    elif is_simple(x) and is_simple(y):
      if x != y:
        return False
    elif isinstance(x, Expression) and isinstance(y, Expression):
      if x != y:
        return False
    elif tx.__name__ == ty.__name__:
      tname = tx.__name__
      if tname == "Iterated_Expression":
        if x.var != y.var or x.step_expr != y.step_expr:
          return False
        stack.append((x.start_val, y.start_val))
        stack.append((x.num_reps, y.num_reps))
      elif tname == "Iterated_Term":
        stack.append((x.coef, y.coef))
        stack.append((x.it_expr, y.it_expr))
      elif tname == "Iterated_Math":
        if len(x.terms) != len(y.terms):
          return False
        stack.append((x.const, y.const))
        for t1, t2 in zip(x.terms, y.terms):
          stack.append((t1, t2))
      else:
        return False
    else:
      return False
  return True


def fractional_height(x) -> float:
  val = uparrow_size_approx(x)
  assert val[0] == 2, val
  height, top = val[1], val[2]
  assert top > 0, x
  # Invariant: x ≈ 10^^height[^top]
  while top >= 1:
    top = math.log10(top)
    height += 1
  assert 0 <= top < 1, top
  #  10^^2.5 = 10^^2[^10^0.5] = 10^^3[^0.5]
  return height - 1 + top


def uparrow_size_approx(x):
  """
  Return y such that x ≈ 10^^y. Uses definition for fractional tetration
  as described in https://www.sligocki.com/2022/06/25/ext-up-notation.html
  """
  t = type(x)
  if t is ExpInt or t is ExpTerm:
    return x.uparrow_size_approx
  if t is int:
    return (2, 0, abs(x))
  if t is ConstInt:
    return (2, 0, abs(x.val))
  if hasattr(x, "uparrow_size_approx"):
    return x.uparrow_size_approx
  else:
    return (2, 0, abs(x))


def sign(x) -> int:
  if isinstance(x, ExpInt):
    return x.sign
  else:
    return (x > 0) - (x < 0)


def exp_int_depth(x) -> int:
  if isinstance(x, Expression):
    return max((exp_int_depth(y) for y in x.scalars()), default=0)
  d = getattr(x, "depth", None)
  if d is not None:
    return d
  return 0


class ExpTerm:
  """An integer represented by a formula: `a b^n`"""

  def __setstate__(self, state):
    self.__dict__.update(state)
    self.eval()
    self._shash = hash(("ET", self.base, self.coef, _struct_hash(self.exponent)))

  def try_eval(self) -> int | None:
    return self._eval_val

  def _bi_children(self, env):
    return (self.base, self.exponent, self.coef)

  def _bi_combine(self, resolve, env):
    return (resolve(self.base) ** resolve(self.exponent)) * resolve(self.coef)

  def to_BigInterval(self, env=None):
    return to_BigInterval(self, env)

  def __init__(self, base: int, coef: int, exponent):
    assert isinstance(base, int), base
    assert isinstance(coef, int), coef
    assert isinstance(exponent, (int, NatExpr)), exponent
    assert coef != 0

    self.base = base
    self.coef = coef
    self.exponent = exponent
    self.normalize()
    self.sign = sign(self.coef)
    self.eval()
    self.depth = exp_int_depth(self.exponent) + 1
    self._shash = hash(("ET", self.base, self.coef, _struct_hash(self.exponent)))

  def normalize(self):
    """Normalize representation"""
    (n, k) = int_pow(self.base)
    if k > 1:
      self.base = n
      self.exponent *= k
    base = self.base
    coef = self.coef
    if base == 2:
      if (coef & 1) == 0:
        shift = (coef & -coef).bit_length() - 1
        self.coef = coef >> shift
        self.exponent += shift
    elif coef % base == 0:
      shift = 0
      while coef % base == 0:
        coef //= base
        shift += 1
      self.coef = coef
      self.exponent += shift

  def eval(self):
    self.is_const = is_const(self.exponent)
    # Is this a constant? Or an expression?
    if self.is_const:
      self.vars = frozenset()
      exp_as_int = try_eval(self.exponent)

      if exp_as_int is None:
        assert hasattr(self.exponent, "uparrow_size_approx"), self.exponent
        # For large enough exponent, the coefficient and even base don't have much effect.
        val = self.exponent.uparrow_size_approx
        top = val[-1]
        assert top >= 0, top
        if val[0] == 2:
          # self = b^(10^^height[^top]) ~= 10^^(height+1)[^top]
          self.uparrow_size_approx = (2, val[1] + 1, val[2])
        else:
          # For pentation or higher, adding 1 to the base of the tower is negligible
          self.uparrow_size_approx = val
        self._eval_val = None

      else:
        assert isinstance(exp_as_int, int)
        if exp_as_int < EXP_THRESHOLD:
          # self = value = 10^^0[^value]
          v = self.coef * self.base**exp_as_int
          self._eval_val = v
          self.uparrow_size_approx = (2, 0, abs(v))

        else:
          top = prec_mult(exp_as_int, math.log10(self.base))
          top = prec_add(top, math.log10(abs(self.coef)))
          # self = 10^top = 10^^1[^top]
          self.uparrow_size_approx = (2, 1, abs(top))
          self._eval_val = None
      self._uparrow_size_approx = self.uparrow_size_approx

    else:  # not self.is_const
      self._eval_val = None
      min_coef = min_val(self.coef)
      if min_coef < 0:
        # Not guaranteed ... but not sure it's worth tracking max_val ...
        self.min_value = -math.inf
      else:
        min_exp = min_val(self.exponent)
        min_exp = max(0, min_exp)
        self.min_value = min_coef * exp_int(self.base, min_exp)
      assert is_const(self.min_value), self
      self.vars = variables(self.coef) | variables(self.exponent)

  def min_val(self):
    if self.is_const:
      val = try_eval(self)
      return val if val is not None else ExpInt([self], const=0, denom=1)
    return self.min_value

  def variables(self):
    return self.vars

  def substitute(self, assignment):
    if self.is_const:
      return self
    new_coef = substitute(self.coef, assignment)
    new_exp = substitute(self.exponent, assignment)
    return new_coef * exp_int(self.base, new_exp)

  def mod(self, m: int) -> int:
    return (exp_mod(self.base, self.exponent, m) * self.coef) % m

  def mul_int(self, n: int):
    n = int(n)
    assert isinstance(n, int), n
    assert n != 0
    if n == 1:
      return self
    if n == -1 and self.is_const:
      return self._neg_const()
    return ExpTerm(self.base, self.coef * n, self.exponent)

  def _neg_const(self):
    res = ExpTerm.__new__(ExpTerm)
    res.base = self.base
    res.coef = -self.coef
    res.exponent = self.exponent
    res.sign = -self.sign
    res.is_const = True
    res.vars = self.vars
    res._eval_val = -self._eval_val if self._eval_val is not None else None
    res.uparrow_size_approx = self.uparrow_size_approx
    res._uparrow_size_approx = self._uparrow_size_approx
    res.depth = self.depth
    res._shash = hash(("ET", res.base, res.coef, _struct_hash(res.exponent)))
    return res

  def div_int(self, n: int):
    assert isinstance(n, int), n
    assert n != 0
    (new_coef, r) = divmod(self.coef, n)
    assert r == 0, (self.coef, n, r)
    return ExpTerm(self.base, new_coef, self.exponent)

  def mul_term(self, other):
    assert isinstance(other, ExpTerm), other
    assert self.base == other.base
    return ExpTerm(self.base, self.coef * other.coef, self.exponent + other.exponent)

  def _str_tokens(self):
    if self.coef != 1:
      return (f"{self.coef} * {self.base}^", self.exponent)
    return (f"{self.base}^", self.exponent)

  @cached_property
  def formula_str(self) -> str:
    return expr_str(self)

  def __repr__(self):
    return self.formula_str

  def __str__(self):
    return self.formula_str


# Maximum bit length of a combined coefficient in normalize_terms (~10^1000).
MAX_COMBINE_BITS = int(EXP_THRESHOLD * math.log2(10))


def _const_exp_diff(e1, e2) -> int | None:
  """If e1 - e2 is an exact integer constant, return it; otherwise return None."""
  if e1 is e2:
    return 0
  v1 = try_eval(e1)
  v2 = try_eval(e2)
  if v1 is not None and v2 is not None:
    return v1 - v2
  if (v1 is None) != (v2 is None):
    return None
  if type(e1) is ExpInt and type(e2) is ExpInt:
    if e1._shape_hash != e2._shape_hash or len(e1.terms) != len(e2.terms) or e1.bases != e2.bases:
      return None
    if e1.denom == e2.denom:
      if e1._terms_shash == e2._terms_shash and all(struct_eq(t1, t2) for t1, t2 in zip(e1.terms, e2.terms)):
        diff, rem = divmod(e1.const - e2.const, e1.denom)
        return diff if rem == 0 else None
    else:
      g = gcd(e1.denom, e2.denom)
      ns = e2.denom // g
      no = e1.denom // g
      if all(
        t1.base == t2.base and ns * t1.coef == no * t2.coef and struct_eq(t1.exponent, t2.exponent)
        for t1, t2 in zip(e1.terms, e2.terms)
      ):
        common_denom = e1.denom * ns
        diff, rem = divmod(ns * e1.const - no * e2.const, common_denom)
        return diff if rem == 0 else None
    return None
  if type(e1).__name__ == "Iterated_Math" and type(e2).__name__ == "Iterated_Math":
    if len(e1.terms) == len(e2.terms) and all(struct_eq(t1, t2) for t1, t2 in zip(e1.terms, e2.terms)):
      return _const_exp_diff(e1.const, e2.const)
    return None
  if struct_eq(e1, e2):
    return 0
  return None


def _cmp_abs_exp_terms(t1: ExpTerm, t2: ExpTerm) -> int:
  """Compare |t1| vs |t2| for two constant ExpTerms with the same base."""
  u1 = t1.uparrow_size_approx
  u2 = t2.uparrow_size_approx
  # Use exact comparison when both terms are close enough in uparrow_size_approx
  # that float/truncation rounding could flip their order.
  # Avoid subtracting u1[2] - u2[2] directly: prec_mult returns an arbitrary-precision
  # int for large exponents and a float for smaller ones, so mixing a huge int (>10^308)
  # with a float in `-` raises OverflowError, whereas `<=` handles int/float safely.
  need_exact = u1 == u2 or (
    u1[0] == 2 and u1[1] == 1 and u2[0] == 2 and u2[1] == 1 and u1[2] <= u2[2] + 4 and u2[2] <= u1[2] + 4
  )
  if need_exact and t1.base == t2.base:
    d = _const_exp_diff(t1.exponent, t2.exponent)
    if d is None and isinstance(t1.exponent, ExpInt) and isinstance(t2.exponent, ExpInt):
      # Exponents can differ by a non-constant ExpInt (e.g. 5^(A) vs -5^(A - B) where
      # A >> B >> 1), giving identical uparrow_size_approx. Subtracting them cancels
      # matching leading terms at strictly lower depth to reveal the true sign.
      try:
        diff = t1.exponent - t2.exponent
      except ExpIntGaveUp:
        # ExpIntGaveUp signals a complexity/size limit (MAX_DEPTH / MAX_TERMS) and
        # must propagate so Simulator.step can cleanly stop with EXPRESSION_TOO_COMPLEX.
        raise
      except ExpIntException:
        # Other ExpIntExceptions (e.g. sign still undetermined) mean we couldn't
        # resolve the tie; fall back to uparrow_size_approx below.
        diff = None
      if diff is not None:
        if isinstance(diff, int):
          d = diff
        else:
          d_int = try_eval(diff)
          if d_int is not None:
            d = d_int
          else:
            # |e1 - e2| >= 2^EXP_THRESHOLD, so base^|e1 - e2| dwarfs any int coefficients.
            return diff.sign
    if d is not None:
      c1 = abs(t1.coef)
      c2 = abs(t2.coef)
      if d == 0:
        return (c1 > c2) - (c1 < c2)
      flip = False
      if d < 0:
        d = -d
        c1, c2 = c2, c1
        flip = True
      log2_b = math.log2(t1.base)
      # Compare c1 * base^d vs c2. Check d > c2.bit_length() + 2 first so huge int d
      # never overflows when multiplied by float log2_b.
      if d > c2.bit_length() + 2 or (c1.bit_length() - 1) + d * log2_b > c2.bit_length() + 2:
        res = 1
      elif c1.bit_length() + d * log2_b < (c2.bit_length() - 1) - 2:
        res = -1
      else:
        lhs = c1 * (t1.base**d)
        res = (lhs > c2) - (lhs < c2)
      return -res if flip else res
  return (u1 > u2) - (u1 < u2)


def normalize_terms(terms):
  """Simplify sum of ExpTerms by combining ones that we can."""
  if not terms:
    return terms
  if not all(term.is_const for term in terms):
    # For expressions, don't attempt to normalize.
    return terms

  # Allow mixed-base sums (e.g. Tape.get_macro_size() summing blocks built by rules
  # with different bases) by normalizing each base group independently.
  bases = {term.base for term in terms}
  if len(bases) > 1:
    by_base: dict[int, list[ExpTerm]] = {}
    for term in terms:
      by_base.setdefault(term.base, []).append(term)
    combined = []
    for base_terms in by_base.values():
      combined.extend(normalize_terms(base_terms))
    combined.sort(key=lambda t: t.uparrow_size_approx, reverse=True)
    return combined

  # All terms have same base
  base = terms[0].base
  log2_base = math.log2(base)

  int_terms = []
  big_terms = []
  for term in terms:
    val = try_eval(term.exponent)
    if val is not None:
      int_terms.append((val, term))
    else:
      big_terms.append(term)

  new_terms = []

  # 1. Combine terms whose exponents are too large to evaluate as int.
  if big_terms:
    big_terms.sort(key=lambda t: uparrow_size_approx(t.exponent), reverse=True)
    bucket_key = None
    # Group by exponent shape hash within each uparrow_size_approx bucket so
    # _const_exp_diff only runs on terms that can actually differ by a constant.
    # Each group entry is [g_exp, g_coef, orig_term_or_None].
    groups_by_shape: dict[int, list[list]] = {}

    def flush_groups():
      for groups in groups_by_shape.values():
        for g_exp, g_coef, orig_term in groups:
          if g_coef:
            if orig_term is not None:
              new_terms.append(orig_term)
            else:
              new_terms.append(ExpTerm(base, g_coef, g_exp))
      groups_by_shape.clear()

    for term in big_terms:
      key = uparrow_size_approx(term.exponent)
      if key != bucket_key:
        flush_groups()
        bucket_key = key
      sh = _exp_shape_hash(term.exponent)
      groups = groups_by_shape.get(sh)
      if groups is None:
        groups_by_shape[sh] = [[term.exponent, term.coef, term]]
        continue
      merged = False
      for idx, (g_exp, g_coef, _orig) in enumerate(groups):
        d = _const_exp_diff(term.exponent, g_exp)
        if d is None:
          continue
        if d == 0:
          g_coef += term.coef
          if g_coef == 0:
            groups.pop(idx)
          else:
            groups[idx][1] = g_coef
            groups[idx][2] = None
          merged = True
          break
        elif d > 0 and d <= EXP_THRESHOLD and abs(term.coef).bit_length() + d * log2_base <= MAX_COMBINE_BITS:
          g_coef = term.coef * (base**d) + g_coef
          if g_coef == 0:
            groups.pop(idx)
          else:
            groups[idx][1] = g_coef
            groups[idx][2] = None
          merged = True
          break
        elif d < 0 and -d <= EXP_THRESHOLD and abs(g_coef).bit_length() + (-d) * log2_base <= MAX_COMBINE_BITS:
          g_coef = g_coef * (base ** (-d)) + term.coef
          if g_coef == 0:
            groups.pop(idx)
          else:
            groups[idx][0] = term.exponent
            groups[idx][1] = g_coef
            groups[idx][2] = None
          merged = True
          break
      if not merged:
        groups.append([term.exponent, term.coef, term])
    flush_groups()

  # 2. Combine terms whose exponents evaluate to int.
  if int_terms:
    int_terms.sort(key=lambda pair: pair[0], reverse=True)
    prev_val = None
    prev_exp = None
    prev_coef = None
    prev_term = None
    for val, term in int_terms:
      if prev_coef is None:
        prev_val = val
        prev_exp = term.exponent
        prev_coef = term.coef
        prev_term = term
        continue
      d = prev_val - val
      if d == 0:
        prev_coef += term.coef
        prev_term = None
        if prev_coef == 0:
          prev_coef = None
      elif d <= EXP_THRESHOLD and abs(prev_coef).bit_length() + d * log2_base <= MAX_COMBINE_BITS:
        prev_coef = prev_coef * (base**d) + term.coef
        prev_val = val
        prev_exp = term.exponent
        prev_term = None
        if prev_coef == 0:
          prev_coef = None
      else:
        new_terms.append(prev_term if prev_term is not None else ExpTerm(base, prev_coef, prev_exp))
        prev_val = val
        prev_exp = term.exponent
        prev_coef = term.coef
        prev_term = term
    if prev_coef:
      new_terms.append(prev_term if prev_term is not None else ExpTerm(base, prev_coef, prev_exp))

  return new_terms


def _exp_ge_2(exp) -> bool:
  """Return True if `exp` is guaranteed >= 2 (so `exp - 1 >= 1` stays a valid positive exponent)."""
  if is_const(exp):
    v = try_eval(exp)
    if v is not None:
      return v >= 2
    return getattr(exp, "sign", 0) > 0
  if isinstance(exp, ExpInt):
    mv = exp.min_val()
    if isinstance(mv, int):
      return mv >= 2
    if isinstance(mv, ExpInt) and mv.is_const and mv.sign > 0:
      v = try_eval(mv)
      return v is None or v >= 2
    return False
  if isinstance(exp, Expression):
    mv = min_val(exp)
    return isinstance(mv, int) and mv >= 2
  return False


def _max_exp_term(terms: list[ExpTerm]) -> ExpTerm:
  """Return the dominant term by |_cmp_abs_exp_terms|, pre-filtering by uparrow_size_approx."""
  if len(terms) == 1:
    return terms[0]
  max_u = max(t.uparrow_size_approx for t in terms)
  if max_u[0] == 2 and max_u[1] == 1:
    lo = max_u[2] - 4
    top = [
      t
      for t in terms
      if t.uparrow_size_approx == max_u
      or (t.uparrow_size_approx[0] == 2 and t.uparrow_size_approx[1] == 1 and t.uparrow_size_approx[2] >= lo)
    ]
  else:
    top = [t for t in terms if t.uparrow_size_approx == max_u]
  return top[0] if len(top) == 1 else max(top, key=cmp_to_key(_cmp_abs_exp_terms))


class ExpInt(NatExpr):
  """An integer represented by a formula: `(a1 b^n1 + a2 b^n2 + ... + c) / d`"""

  # Shadow NatExpr's @property descriptor so instance attribute lookup is direct.
  uparrow_size_approx: tuple | None = None

  def try_eval(self) -> int | None:
    return self._eval_val

  def to_BigInterval(self, env=None):
    return to_BigInterval(self, env)

  def _bi_children(self, env):
    for term in self.terms:
      yield term.base
      yield term.exponent
      if not (isinstance(term.coef, int) and term.coef < 0):
        yield term.coef
    if not (isinstance(self.const, int) and self.const < 0):
      yield self.const
    if self.denom != 1:
      yield self.denom

  def _bi_combine(self, resolve, env):
    pos_bi = BigInterval(0)
    neg_bi = BigInterval(0)
    pos_items = []
    neg_items = []
    for term in self.terms:
      pow_bi = resolve(term.base) ** resolve(term.exponent)
      if isinstance(term.coef, int) and term.coef < 0:
        t_bi = pow_bi * BigInterval(-term.coef)
        neg_bi = neg_bi + t_bi
        neg_items.append((term, t_bi))
      else:
        t_bi = pow_bi * resolve(term.coef)
        pos_bi = pos_bi + t_bi
        pos_items.append((term, t_bi))
    if isinstance(self.const, int) and self.const < 0:
      c_bi = BigInterval(-self.const)
      neg_bi = neg_bi + c_bi
      neg_items.append((None, c_bi))
    else:
      pos_bi = pos_bi + resolve(self.const)
    res = pos_bi - neg_bi
    if neg_items and pos_items and res.lower < pos_bi.lower.div10() and self.is_const and env is None:
      tight_lower = self._tighten_sub_lower(pos_items, neg_items)
      if tight_lower is not None and tight_lower > res.lower:
        res = BigInterval(tight_lower, res.upper)
    if self.denom != 1:
      res = res / resolve(self.denom)
    return res

  def _tighten_sub_lower(self, pos_items, neg_items):
    """Prove a tighter lower bound for pos_bi - neg_bi when interval subtraction loses precision.

    Finds the dominant positive term p* = a* * b^{e*} and verifies that every negative
    summand t_j satisfies |t_j| <= (1 / (2 * M)) * p*, where M = len(neg_items).
    If proven, sum(|t_j|) <= p* / 2, so pos_sum - neg_sum >= p* / 2.
    """
    if len(pos_items) == 1:
      p_star, p_star_bi = pos_items[0]
    else:
      p_star = _max_exp_term([item[0] for item in pos_items])
      p_star_bi = next(bi for t, bi in pos_items if t is p_star)
    if not (isinstance(p_star.coef, int) and p_star.coef > 0 and p_star.base >= 2):
      return None

    m = len(neg_items)
    two_m_bi = BigInterval(2 * m)
    for neg_term, neg_t_bi in neg_items:
      # 1. Fast BigInterval dominance check: 2 * M * |t_j| <= p*
      if (neg_t_bi * two_m_bi).upper <= p_star_bi.lower:
        continue
      # 2. Same-base symbolic exponent difference check: b^{e* - f_j} >= ceil(2 * M * d_j / a*)
      if (
        neg_term is None
        or neg_term.base != p_star.base
        or not isinstance(p_star.exponent, (int, ConstInt, ExpInt))
        or not isinstance(neg_term.exponent, (int, ConstInt, ExpInt))
      ):
        return None
      d_j = -neg_term.coef
      need = (2 * m * d_j + p_star.coef - 1) // p_star.coef
      need_bits = need.bit_length()  # 2^need_bits > need, so b^d >= 2^d >= need for all d >= need_bits
      try:
        diff = p_star.exponent - neg_term.exponent
      except (ExpIntException, TypeError):
        return None
      diff_int = try_eval(diff)
      if diff_int is not None:
        if diff_int < 0:
          return None
        if diff_int < need_bits and p_star.coef * (p_star.base**diff_int) < 2 * m * d_j:
          return None
      else:
        if sign(diff) <= 0:
          return None
        try:
          diff_bi = to_BigInterval(diff)
        except Exception:
          return None
        if diff_bi.lower < Knuth10.upper_bound_from_int(need_bits):
          return None

    return (p_star_bi / BigInterval(2)).lower

  def __init__(self, terms: list[ExpTerm], const: int, denom: int):
    assert terms
    const = int(const)
    assert isinstance(const, int), const
    assert isinstance(denom, int), denom

    self.terms = terms
    self.const = const
    self.denom = denom

    self.normalize()
    self.depth = max(term.depth for term in self.terms)
    if self.depth > MAX_DEPTH:
      raise ExpIntGaveUp(f"Too many layers of ExpInt: {self.depth}")

    self.eval()

    bases = frozenset(term.base for term in self.terms)
    self.bases = bases
    self.base = next(iter(bases)) if len(bases) == 1 else None

    # Number of ExpTerms (recursively) inside this one.
    # Once it gets too large, we give up to avoid OOM.
    self.rec_num_terms = len(self.terms)
    for term in self.terms:
      self.rec_num_terms += getattr(term.exponent, "rec_num_terms", 0)
    if self.rec_num_terms > MAX_TERMS:
      raise ExpIntGaveUp(f"Too many subterms of ExpInt: {self.rec_num_terms}")
    self.var_levels = self._compute_var_levels()
    self._compute_hashes()

  def _compute_hashes(self):
    self._terms_shash = hash(tuple(t._shash for t in self.terms))
    self._shape_hash = hash(tuple((t.base, _struct_hash(t.exponent)) for t in self.terms))
    self._shash = hash(("EI", self.const, self.denom, self._terms_shash))

  def _compute_var_levels(self) -> dict:
    if self.is_const:
      return _EMPTY_VAR_LEVELS
    lvls: dict = {}
    for term in self.terms:
      for v, lvl in get_var_levels(term.exponent).items():
        eff = max(2, lvl)
        if eff > lvls.get(v, 0):
          lvls[v] = eff
    return lvls

  def normalize(self):
    if self.denom == 1:
      return
    common = gcd(self.const, self.denom)
    # Force denominator to be positive
    common = abs(common) * sign(self.denom)
    assert isinstance(common, int), (common, repr(self.denom))
    if common != 1:
      for term in self.terms:
        common = gcd(common, term.coef)
        assert isinstance(common, int), (common, repr(term.coef))
    if common != 1:
      self.const //= common
      self.denom //= common
      self.terms = [term.div_int(common) for term in self.terms]
    assert self.denom > 0, self

    # Also cancel factors of term.base absorbed into exponents by ExpTerm.normalize()
    # (e.g. (6 + 2^11)/2 -> 3 + 2^10).
    if self.denom > 1 and self.terms:
      const_denom_gcd = abs(gcd(self.const, self.denom))
      while const_denom_gcd > 1:
        divided = False
        for base in {term.base for term in self.terms}:
          if const_denom_gcd % base == 0 and all(
            term.coef % base == 0 or (term.base == base and _exp_ge_2(term.exponent)) for term in self.terms
          ):
            self.const //= base
            self.denom //= base
            self.terms = [
              term.div_int(base) if term.coef % base == 0 else ExpTerm(term.base, term.coef, term.exponent - 1)
              for term in self.terms
            ]
            const_denom_gcd //= base
            divided = True
            break
        if not divided:
          break

  def __int__(self) -> int:
    val = try_eval(self)
    if val is None:
      raise ValueError("Attempt to convert large ExpInt -> int")
    return val

  def eval(self):
    self.is_const = all(term.is_const for term in self.terms)
    if self.is_const:
      term_values = [term._eval_val for term in self.terms]
      if all(v is not None for v in term_values):
        # All terms are small enough to fit in `int`s. We can represent the sum
        # precisely here.
        value = (sum(term_values) + self.const) // self.denom
        self._eval_val = value
        self.uparrow_size_approx = (2, 0, abs(value))
        self._uparrow_size_approx = self.uparrow_size_approx
        self.sign = (value > 0) - (value < 0)

      else:
        # At least one term is too large to fit in an `int`.
        self._eval_val = None
        pos_terms = [term for term in self.terms if term.sign > 0]
        neg_terms = [term for term in self.terms if term.sign < 0]
        max_pos_term = _max_exp_term(pos_terms) if pos_terms else None
        max_neg_term = _max_exp_term(neg_terms) if neg_terms else None
        max_term = (
          max_pos_term
          if max_neg_term is None
          else (
            max_neg_term
            if max_pos_term is None
            else (
              max_pos_term if max_pos_term.uparrow_size_approx >= max_neg_term.uparrow_size_approx else max_neg_term
            )
          )
        )
        # If self.const is large enough to rival or exceed the largest ExpTerm
        # (which can happen when a term has exponent >= EXP_THRESHOLD but small
        # enough that const, e.g. from 2^(EXP_THRESHOLD - 1), is comparable),
        # evaluate the exact integer value so sign and size are accurate.
        max_u = max_term.uparrow_size_approx
        if (
          self.const != 0
          and max_u[0] == 2
          and type(max_u[1]) is int
          and max_u[1] == 1
          and self.const.bit_length() * 0.30103 + 10 >= max_u[2]
          and all(t._eval_val is not None or try_eval(t.exponent) is not None for t in self.terms)
        ):
          exact_sum = self.const
          for term in self.terms:
            if term._eval_val is not None:
              exact_sum += term._eval_val
            else:
              exact_sum += term.coef * (term.base ** try_eval(term.exponent))
          value = exact_sum // self.denom
          self._eval_val = value
          self.sign = (value > 0) - (value < 0)
          abs_val = abs(value)
          if abs_val.bit_length() < EXP_THRESHOLD:
            self.uparrow_size_approx = (2, 0, abs_val)
          else:
            self.uparrow_size_approx = (2, 1, math.log10(abs_val))
          self._uparrow_size_approx = self.uparrow_size_approx
          return

        if max_pos_term is None:
          self._uparrow_size_approx = max_neg_term.uparrow_size_approx
          self.sign = -1
        elif max_neg_term is None:
          self._uparrow_size_approx = max_pos_term.uparrow_size_approx
          self.sign = 1
        else:
          cmp_res = _cmp_abs_exp_terms(max_pos_term, max_neg_term)
          if cmp_res == 0:
            raise ExpIntException(
              f"Cannot evaluate sign of ExpInt: {self}    "
              f"({max_pos_term.uparrow_size_approx} == {max_neg_term.uparrow_size_approx})"
            )
          elif cmp_res < 0:
            self._uparrow_size_approx = max_neg_term.uparrow_size_approx
            self.sign = -1
          else:
            self._uparrow_size_approx = max_pos_term.uparrow_size_approx
            self.sign = 1

        # Tweak tower value for denom
        if self.denom != 1:
          val = self._uparrow_size_approx
          if val[0] == 2:
            assert val[1] >= 1, self
            if val[1] == 1:
              top = prec_add(val[2], -math.log10(self.denom))
              self._uparrow_size_approx = (2, 1, top)
        self.uparrow_size_approx = self._uparrow_size_approx

    else:  # not self.is_const
      self._eval_val = None
      assert is_const(self.denom), self
      min_terms = [term.min_val() for term in self.terms]
      if -math.inf in min_terms:
        self.min_value = -math.inf
      else:
        min_terms = sum(min_terms)
        a = min_terms + min_val(self.const)
        b = self.denom
        if isinstance(a, int):
          self.min_value = a // b
        else:
          self.min_value = a / b
        assert isinstance(self.min_value, (ExpInt, int)), self
      self.vars = set(variables(self.const) | variables(self.denom))
      for term in self.terms:
        self.vars.update(term.vars)
      self.vars = frozenset(self.vars)

  def min_val(self):
    return self.min_value

  def variables(self):
    return self.vars

  def _sub_children(self):
    for term in self.terms:
      if not term.is_const:
        yield term.exponent
    yield self.const
    yield self.denom

  def _sub_combine(self, resolve, assignment):
    numer = 0
    for term in self.terms:
      if term.is_const:
        numer = numer + term.coef * exp_int(term.base, term.exponent)
      else:
        numer = numer + term.coef * exp_int(term.base, resolve(term.exponent))
    numer = numer + resolve(self.const)
    denom = resolve(self.denom)
    if denom == 1:
      return numer
    if isinstance(numer, int) and isinstance(denom, int):
      return div(numer, denom)
    return numer / denom

  def substitute(self, assignment):
    return substitute(self, assignment)

  def tex_formula(self):
    return tex_formula(self)

  def _str_tokens(self):
    tokens = ["("]
    if self.denom != 1:
      tokens.append("(")
    if self.const != 0:
      tokens.append(f"{self.const} + ")
    for i, term in enumerate(self.terms):
      if i > 0:
        tokens.append(" + ")
      tokens.append(term)
    if self.denom != 1:
      tokens.append(f")/{self.denom}")
    tokens.append(")")
    return tokens

  @cached_property
  def formula_str(self) -> str:
    return expr_str(self)

  def __repr__(self):
    return self.formula_str

  def __str__(self):
    return self.formula_str

  # The ability to implement mod on this data structure efficiently is the
  # reason that this class works!

  def __setstate__(self, state):
    self.__dict__.update(state)
    self.eval()
    self.var_levels = self._compute_var_levels()
    self._compute_hashes()

  def __mod__(self, other):
    other_int = try_eval(other)
    if not other_int:
      raise ExpIntException(f"Cannot eval %: {self} % {other!r}")

    if other_int == 1:
      return 0

    assert isinstance(other_int, int), repr(other_int)
    # (sum(a_i b^k_i) + c) / d = n other + r
    # sum(a_i b^k_i) + c = n (d other) + rd
    # rd = (sum(a_i b^k_i) + c) % (d other)
    m = self.denom * other_int
    terms_rem = sum(term.mod(m) for term in self.terms) % m
    rd = (terms_rem + self.const) % m
    r, rdr = divmod(rd, self.denom)
    assert rdr == 0, f"ExpInt is not an integer: {self}"
    return r % other_int

  def __divmod__(self, other):
    # if other == 1:
    #   return (self, 0)

    r = self % other
    div = (self - r) / other
    return (div, r)

  def __floordiv__(self, other):
    (div, _) = divmod(self, other)
    return div

  def __add__(self, other):
    if is_simple(other):
      other_val = other.val if type(other) is ConstInt else other
      if other_val == 0:
        return self
      if self.denom == 1 and self.is_const and self._eval_val is None and type(other_val) is int:
        new_const = self.const + other_val
        u = self._uparrow_size_approx
        if (
          u[0] > 2 or type(u[1]) is not int or u[1] >= 2 or (u[1] == 1 and new_const.bit_length() * 0.30103 + 10 < u[2])
        ):
          res = ExpInt.__new__(ExpInt)
          res.terms = self.terms
          res.const = new_const
          res.denom = 1
          res.depth = self.depth
          res.is_const = True
          res._eval_val = None
          res.uparrow_size_approx = self.uparrow_size_approx
          res._uparrow_size_approx = self._uparrow_size_approx
          res.sign = self.sign
          res.bases = self.bases
          res.base = self.base
          res.rec_num_terms = self.rec_num_terms
          res.var_levels = self.var_levels
          res._shape_hash = self._shape_hash
          res._terms_shash = self._terms_shash
          res._shash = hash(("EI", res.const, 1, self._terms_shash))
          return res
      return ExpInt(
        terms=self.terms,
        const=self.const + other_val * self.denom,
        denom=self.denom,
      )

    if isinstance(other, ExpInt):
      other_int = other._eval_val
      if other_int is not None:
        return self + other_int
      self_int = self._eval_val
      if self_int is not None:
        return other + self_int
      if not ALLOW_ADD:
        raise ExpIntGaveUp("ExpInt add is disabled (use -F expint-add to enable)")
      new_denom = lcm(self.denom, other.denom)
      ns = new_denom // self.denom
      no = new_denom // other.denom
      terms_s = self.terms if ns == 1 else [term.mul_int(ns) for term in self.terms]
      terms_o = other.terms if no == 1 else [term.mul_int(no) for term in other.terms]
      terms = normalize_terms(terms_s + terms_o)
      if terms:
        return ExpInt(
          terms=terms,
          const=ns * self.const + no * other.const,
          denom=new_denom,
        )
      else:
        # If all ExpTerms cancelled out, return int
        return (ns * self.const + no * other.const) // new_denom

    if isinstance(other, Expression):
      return other + self

    return NotImplemented

  def __mul__(self, other):
    other = try_simplify(other)

    if other == 0:
      return 0

    if is_simple(other):
      return ExpInt(
        terms=[term.mul_int(other) for term in self.terms],
        const=self.const * other,
        denom=self.denom,
      )

    if isinstance(other, ExpInt):
      self_int = try_eval(self)
      if self_int is not None:
        return other * self_int
      if not ALLOW_MUL:
        raise ExpIntGaveUp("ExpInt mul is disabled (use -F expint-mul to enable)")
      if self.base is not None and self.base == other.base:
        new_terms = []
        for term_s in self.terms:
          if other.const:
            new_terms.append(term_s.mul_int(other.const))
          for term_o in other.terms:
            new_terms.append(term_s.mul_term(term_o))
        if self.const:
          for term_o in other.terms:
            new_terms.append(term_o.mul_int(self.const))
        new_terms = normalize_terms(new_terms)
        if new_terms:
          return ExpInt(new_terms, self.const * other.const, self.denom * other.denom)
        else:
          return (self.const * other.const) // (self.denom * other.denom)
      else:
        # Raise ExpIntGaveUp (not generic ExpIntException) so Simulator.step cleanly
        # records EXPRESSION_TOO_COMPLEX when rules with different bases interact.
        raise ExpIntGaveUp("ExpInt mul: base mismatch")

    if isinstance(other, Expression):
      return other * self

    return NotImplemented

  def __truediv__(self, other):
    other_int = try_eval(other)
    if not other_int:
      return NotImplemented

    return ExpInt(self.terms, self.const, self.denom * other_int)

  # Basic comparison using tower notation, with exact fallback when towers tie.
  # Without the fallback, two unequal ExpInts with the same uparrow_size_approx
  # compare as neither < nor >, which can cause min(a, b) in rule application to
  # pick the larger value and produce negative block counts.
  def _cmp_other(self, other) -> int:
    if isinstance(other, (int, ConstInt)):
      ov = other.val if isinstance(other, ConstInt) else other
      if self._eval_val is not None:
        return (self._eval_val > ov) - (self._eval_val < ov)
      u = self._uparrow_size_approx
      if u[0] == 2 and type(u[1]) is int and u[1] == 1 and ov.bit_length() * 0.30103 + 10 >= u[2]:
        try:
          return sign(self - ov)
        except ExpIntException:
          pass
    c = cmp_expr(self, other)
    if c != 0:
      return c
    if isinstance(other, ExpInt):
      if struct_eq(self, other):
        return 0
      try:
        return sign(self - other)
      except ExpIntException:
        # If the difference's sign cannot be resolved (e.g. pentation/Iterated_Expression
        # exponents), fall back to treating the towers as tied.
        return 0
    return 0

  # Needed so small ExpInts that evaluate to 0 or 1 (e.g. (-5103 + 7 * 3^6)/2 == 0)
  # match int/ConstInt checks such as removing zero-count blocks in _normalize_half_tape.
  def __eq__(self, other):
    if self is other:
      return True
    if not self.is_const:
      return False
    if isinstance(other, (int, float, ConstInt)):
      ov = other.val if isinstance(other, ConstInt) else other
      val = try_eval(self)
      if val is not None:
        return val == ov
      if isinstance(ov, int):
        u = self._uparrow_size_approx
        if u[0] == 2 and type(u[1]) is int and u[1] == 1 and ov.bit_length() * 0.30103 + 10 >= u[2]:
          return self._cmp_other(ov) == 0
      return False
    if isinstance(other, ExpInt):
      if not other.is_const:
        return False
      return self._cmp_other(other) == 0
    return NotImplemented

  def __hash__(self):
    if not self.is_const:
      return id(self)
    val = try_eval(self)
    if val is not None:
      return hash(val)
    return hash(self.sign)

  def __gt__(self, other):
    assert self.is_const, self
    other = NatExpr.wrap(other)
    if other.is_inf:
      return False
    return self._cmp_other(other) > 0

  def __ge__(self, other):
    assert self.is_const, self
    other = NatExpr.wrap(other)
    if other.is_inf:
      return False
    return self._cmp_other(other) >= 0

  # Boilerplate
  def __neg__(self):
    if self.is_const:
      res = ExpInt.__new__(ExpInt)
      res.terms = [t._neg_const() for t in self.terms]
      res.const = -self.const
      res.denom = self.denom
      res.depth = self.depth
      res.is_const = True
      res._eval_val = -self._eval_val if self._eval_val is not None else None
      res.uparrow_size_approx = self.uparrow_size_approx
      res._uparrow_size_approx = self._uparrow_size_approx
      res.sign = -self.sign
      res.bases = self.bases
      res.base = self.base
      res.rec_num_terms = self.rec_num_terms
      res.var_levels = self.var_levels
      res._shape_hash = self._shape_hash
      res._terms_shash = hash(tuple(t._shash for t in res.terms))
      res._shash = hash(("EI", res.const, res.denom, res._terms_shash))
      return res
    return self * -1

  def __sub__(self, other):
    return self + (-other)

  def __rsub__(self, other):
    return (-self) + other

  def __lt__(self, other):
    assert self.is_const, self
    other = NatExpr.wrap(other)
    if other.is_inf:
      return True
    return self._cmp_other(other) < 0

  def __le__(self, other):
    assert self.is_const, self
    other = NatExpr.wrap(other)
    if other.is_inf:
      return True
    return self._cmp_other(other) <= 0

  __radd__ = __add__
  __rmul__ = __mul__


def sum_exp_ints(items):
  """Sum a sequence of ints/ConstInts/ExpInts/NatExprs, batching multiple ExpInts in one pass."""
  int_sum = 0
  exp_ints: list[ExpInt] = []
  others = []
  for x in items:
    t = type(x)
    if t is int:
      int_sum += x
    elif t is ConstInt:
      int_sum += x.val
    elif t is ExpInt:
      ev = x._eval_val
      if ev is not None:
        int_sum += ev
      else:
        exp_ints.append(x)
    else:
      others.append(x)

  if not exp_ints:
    res = int_sum
  elif len(exp_ints) == 1:
    res = exp_ints[0] + int_sum if int_sum else exp_ints[0]
  else:
    if not ALLOW_ADD:
      raise ExpIntGaveUp("ExpInt add is disabled (use -F expint-add to enable)")
    new_denom = math.lcm(*(e.denom for e in exp_ints))
    all_terms = []
    total_const = int_sum * new_denom
    for e in exp_ints:
      scale = new_denom // e.denom
      total_const += scale * e.const
      if scale == 1:
        all_terms.extend(e.terms)
      else:
        all_terms.extend(t.mul_int(scale) for t in e.terms)
    norm_terms = normalize_terms(all_terms)
    if norm_terms:
      res = ExpInt(terms=norm_terms, const=total_const, denom=new_denom)
    else:
      res = total_const // new_denom

  for o in others:
    res = res + o
  return res
