"""
Classes to do various algebraic operations on different abstract expression
which contain number and variables.
"""

import math
import operator
import string
from fractions import Fraction
from functools import reduce

from Big_Interval import BigInterval
from NatExpr import _EMPTY_VAR_LEVELS, ConstInt, NatExpr, expr_str, get_var_levels, is_const, to_BigInterval


class BadOperation(Exception):
  """This operation cannot be performed on this Expression."""


def is_expr(value):
  return isinstance(value, Expression)


def simp_frac(val):
  """Simplify Fraction -> int if it is integral."""
  if isinstance(val, Fraction) and val.denominator == 1:
    return int(val)
  else:
    return val


def div(a, b):
  """Return a / b as either int or Fraction."""
  try:
    return simp_frac(Fraction(int(a), int(b)))
  except (ValueError, TypeError, OverflowError):
    return a / b


def as_const(x):
  assert is_const(x)
  if isinstance(x, Expression):
    return x.const
  else:
    return x


def _eval_dag(root, fast_leaf, get_children, combine):
  """Iteratively evaluate an expression DAG post-order without recursion."""
  hit, val = fast_leaf(root)
  if hit:
    return val

  memo = {}
  stack = [(root, False)]

  def resolve(node):
    h, v = fast_leaf(node)
    if h:
      return v
    return memo[id(node)]

  while stack:
    node, visited = stack.pop()
    nid = id(node)
    if nid in memo:
      continue
    h, v = fast_leaf(node)
    if h:
      memo[nid] = v
      continue
    if visited:
      memo[nid] = combine(node, resolve)
    else:
      stack.append((node, True))
      for child in get_children(node):
        ch, _ = fast_leaf(child)
        if not ch and id(child) not in memo:
          stack.append((child, False))

  return memo[id(root)]


def _min_fast_leaf(v):
  t = type(v)
  if t is int or t is ConstInt:
    return (True, v)
  if t is Fraction:
    return (True, math.floor(v))
  d = getattr(v, "__dict__", None)
  if d is not None:
    if "_cached_min_val" in d:
      return (True, d["_cached_min_val"])
    if "min_value" in d and t.__name__ in ("ExpInt", "ExpTerm"):
      return (True, d["min_value"])
  if is_const(v):
    c = as_const(v)
    return (True, math.floor(c) if type(c) is Fraction else c)
  if not hasattr(v, "_min_children"):
    res = v.min_val() if hasattr(v, "min_val") else v
    return (True, math.floor(res) if type(res) is Fraction else res)
  return (False, None)


def _min_combine_cached(node, resolve):
  res = node._min_combine(resolve)
  if type(res) is Fraction:
    res = math.floor(res)
  d = getattr(node, "__dict__", None)
  if d is not None:
    d["_cached_min_val"] = res
  return res


def min_val(x):
  t = type(x)
  if t is int or t is ConstInt:
    return x
  if t is Fraction:
    return math.floor(x)
  if t is Expression:
    d = x.__dict__
    if "_cached_min_val" in d:
      return d["_cached_min_val"]
    if type(x.const) is int and all(type(term.coef) is int for term in x.terms):
      res = -math.inf if any(term.coef < 0 for term in x.terms) else x.const
      d["_cached_min_val"] = res
      return res
  return _eval_dag(
    x,
    _min_fast_leaf,
    lambda node: node._min_children(),
    _min_combine_cached,
  )


def always_ge(a, b):
  return min_val(a - b) >= 0


def always_gt(a, b):
  return min_val(a - b) > 0


def _var_fast_leaf(v):
  if isinstance(v, Variable):
    return (True, frozenset((v,)))
  d = getattr(v, "__dict__", None)
  if d is not None:
    if "_cached_vars" in d:
      return (True, d["_cached_vars"])
    if "vars" in d and type(v).__name__ in ("ExpInt", "ExpTerm"):
      return (True, d["vars"])
  if is_const(v):
    return (True, frozenset())
  if not hasattr(v, "_var_children"):
    return (True, v.variables() if hasattr(v, "variables") else frozenset())
  return (False, None)


def _var_combine_cached(node, resolve):
  res = node._var_combine(resolve)
  d = getattr(node, "__dict__", None)
  if d is not None:
    d["_cached_vars"] = res
  return res


def variables(x):
  t = type(x)
  if t is int or t is ConstInt:
    return frozenset()
  d = getattr(x, "__dict__", None)
  if d is not None and "_cached_vars" in d:
    return d["_cached_vars"]
  if getattr(x, "is_const", False):
    return frozenset()
  return _eval_dag(
    x,
    _var_fast_leaf,
    lambda node: node._var_children(),
    _var_combine_cached,
  )


def substitute(x, assignment):
  def fast_leaf(v):
    if isinstance(v, Variable):
      return (True, assignment.get(v, v))
    if is_const(v):
      return (True, as_const(v))
    if not hasattr(v, "_sub_children"):
      return (True, v.substitute(assignment) if hasattr(v, "substitute") else v)
    return (False, None)

  return _eval_dag(
    x,
    fast_leaf,
    lambda node: node._sub_children(),
    lambda node, resolve: node._sub_combine(resolve, assignment),
  )


class Variable:
  """A distinct variable in an algebraic expression"""

  num_vars = 0

  def __init__(self, id=None):
    if id is None:
      self.id = Variable.num_vars
      Variable.num_vars += 1
    else:
      self.id = id

  def __repr__(self):
    # Variables are initially printed as letters and thereafter as <x#>
    if self.id <= 25:
      return "%c" % (self.id + ord("a"))
    else:
      return "<x%d>" % self.id

  def __eq__(self, other):
    return self.id == other.id

  def __hash__(self):
    return hash(self.id)

  @property
  def var_levels(self) -> dict:
    return {self: 1}


def Variable_from_string(input):
  if input[0] == "<" and input[1] == "x":
    return Variable(int(input[2:-1]))
  elif len(input) == 1 and input[0] in string.ascii_lowercase:
    return Variable(ord(input[0]) - ord("a"))
  else:
    raise ValueError("Unable to interpret '%s' as a Term" % (input,))


class Var_Power:
  """A variable raised to some power (eg: a^3)"""

  def __init__(self, variable, power):
    self.var = variable
    self.pow = power

  def __repr__(self):
    if self.pow == 1:
      return repr(self.var)
    else:
      return "%s^%s" % (repr(self.var), repr(self.pow))

  def substitute(self, subs):
    """Substitute values from dict 'subs' to get an int."""
    if self.var in subs:
      if self.pow == 1:
        return subs[self.var]
      else:
        return subs[self.var] ** self.pow
    else:
      return VariableToExpression(self.var) ** self.pow


def Var_Power_from_string(input):
  input = input.split("^")

  vari = Variable_from_string(input[0])

  if len(input) == 2:
    power = int(input[1])
  else:
    power = 1

  return Var_Power(vari, power)


class Term:
  """A term in a (multi-variable) polynomial (eg: 4 x^3 y^2)"""

  def __init__(self, var_powers, coefficient):
    self.vars = var_powers  # Always assumed to be a non-empty tuple
    self.coef = coefficient

  def _str_tokens(self):
    r = " ".join([repr(v) for v in self.vars])
    if self.coef == 1:
      return (r,)
    elif self.coef == -1:
      return ("-" + r,)
    else:
      coef_tok = self.coef if isinstance(self.coef, (int, NatExpr)) else repr(self.coef)
      return (coef_tok, " " + r)

  def __repr__(self):
    return expr_str(self)

  def substitute(self, subs):
    """Substitute values from dict 'subs' to get an int."""
    return reduce(operator.mul, [vp.substitute(subs) for vp in self.vars]) * substitute(self.coef, subs)


def Term_from_string(input):
  input_split = input.split()

  try:
    coef = int(input_split[0])
    var_powers = input_split[1:]
  except ValueError:
    if input_split[0][0] == "-":
      coef = -1
      input_split[0] = input_split[0][1:]
    else:
      coef = 1
    var_powers = input_split

  var_powers = tuple([Var_Power_from_string(var_power) for var_power in var_powers])

  return Term(var_powers, coef)


class Expression(NatExpr):
  """A sum of Terms."""

  def __init__(self, terms, constant):
    self.terms = terms
    self.const = constant
    self.is_const = len(self.terms) == 0 and is_const(self.const)
    self.var_levels = self._compute_var_levels()

  def _compute_var_levels(self) -> dict:
    if self.is_const:
      return _EMPTY_VAR_LEVELS
    lvls = dict(get_var_levels(self.const))
    for term in self.terms:
      for v, lvl in get_var_levels(term.coef).items():
        if lvl > lvls.get(v, 0):
          lvls[v] = lvl
      for vp in term.vars:
        if 1 > lvls.get(vp.var, 0):
          lvls[vp.var] = 1
    return lvls

  def __setstate__(self, state):
    self.__dict__.update(state)
    self.is_const = len(self.terms) == 0 and is_const(self.const)
    self.var_levels = self._compute_var_levels()

  def _str_tokens(self):
    if len(self.terms) == 0:
      c_tok = self.const if isinstance(self.const, (int, NatExpr)) else repr(self.const)
      return (c_tok,)
    tokens = ["("]
    for i, t in enumerate(self.terms):
      if i > 0:
        tokens.append(" + ")
      tokens.append(t)
    if self.const != 0:
      c_tok = self.const if isinstance(self.const, (int, NatExpr)) else repr(self.const)
      tokens.extend((" + ", c_tok))
    tokens.append(")")
    return tokens

  def __repr__(self):
    return expr_str(self)

  def __add__(self, other):
    if is_expr(other):
      return Expression(term_sum(self.terms, other.terms), simp_frac(self.const + other.const))
    else:
      return Expression(self.terms, simp_frac(self.const + other))

  def __mul__(self, other):
    if is_expr(other):
      return expr_prod(self, other)
    elif other == 0:
      return Expression([], 0)
    else:
      new_terms = tuple([Term(t.vars, simp_frac(t.coef * other)) for t in self.terms])
      return Expression(new_terms, simp_frac(self.const * other))

  def __pow__(self, power):
    """x^n == x * x^(n-1)"""
    assert isinstance(power, int), (self, power)
    prod = 1
    for _ in range(power):
      prod *= self
    return prod

  def __neg__(self):
    """-x == -1*x"""
    return self.__mul__(-1)

  def __sub__(self, other):
    """x - y == x + -y"""
    return self.__add__(other.__neg__())

  def __radd__(self, other):
    """x+y == y+x"""
    return self.__add__(other)

  def __rmul__(self, other):
    """x*y == y*x"""
    return self.__mul__(other)

  def __rsub__(self, other):
    """x - y == -y + x"""
    return (self.__neg__()).__add__(other)

  def __truediv__(self, other):
    """Divide the expression by a scalar."""
    other = int(other) if isinstance(other, NatExpr) else other
    assert isinstance(other, int), (self, other, type(other))
    if other == 1:
      return self
    return Expression(
      terms=tuple(Term(var_powers=term.vars, coefficient=div(term.coef, other)) for term in self.terms),
      constant=div(self.const, other),
    )

  # Needed various places where we do a // b knowing that b | a ...
  __floordiv__ = __truediv__

  def __divmod__(self, other):
    other = int(other) if isinstance(other, NatExpr) else other
    if other == 1:
      return (self, 0)
    if isinstance(other, int) and other > 0:
      if all(isinstance(term.coef, (int, ConstInt)) and int(term.coef) % other == 0 for term in self.terms):
        q_const, r = divmod(self.const, other)
        q_terms = tuple(Term(var_powers=term.vars, coefficient=int(term.coef) // other) for term in self.terms)
        return (Expression(q_terms, q_const), r)
    raise NotImplementedError("Cannot mod Expression by non-1 value")

  def __mod__(self, other):
    _, r = divmod(self, other)
    return r

  def __lt__(self, other):
    raise TypeError("Cannot compare Expressions")

  def try_eval(self):
    if not self.is_const:
      return None
    if isinstance(self.const, NatExpr):
      return self.const.try_eval()
    return self.const

  def to_BigInterval(self, env=None):
    return to_BigInterval(self, env)

  def _bi_children(self, env):
    if self.is_const:
      yield self.const
      return
    assert env is not None, self
    for term in self.terms:
      for vp in term.vars:
        yield vp.var
      if not (isinstance(term.coef, int) and term.coef < 0):
        yield term.coef
    if not (isinstance(self.const, int) and self.const < 0):
      yield self.const

  def _bi_combine(self, resolve, env):
    if self.is_const:
      return resolve(self.const)
    pos_bi = BigInterval(0)
    neg_bi = BigInterval(0)
    for term in self.terms:
      term_val = BigInterval(1)
      for vp in term.vars:
        base_bi = resolve(vp.var)
        term_val = term_val * (base_bi if vp.pow == 1 else (base_bi ** BigInterval(vp.pow)))
      if isinstance(term.coef, int) and term.coef < 0:
        neg_bi = neg_bi + term_val * BigInterval(-term.coef)
      else:
        pos_bi = pos_bi + term_val * resolve(term.coef)
    if isinstance(self.const, int) and self.const < 0:
      neg_bi = neg_bi + BigInterval(-self.const)
    else:
      pos_bi = pos_bi + resolve(self.const)
    return pos_bi - neg_bi

  @property
  def uparrow_size_approx(self):
    assert self.is_const, self
    if isinstance(self.const, NatExpr):
      return self.const.uparrow_size_approx
    return (2, 0, abs(self.const))

  def _sub_children(self):
    for term in self.terms:
      yield term.coef
    yield self.const

  def _sub_combine(self, resolve, subs):
    val = 0
    for term in self.terms:
      term_val = reduce(operator.mul, [vp.substitute(subs) for vp in term.vars]) * resolve(term.coef)
      val = val + term_val
    val = val + resolve(self.const)
    return simp_frac(val)

  def substitute(self, subs):
    """Substitute values from dict 'subs' to get an int."""
    return substitute(self, subs)

  def _min_children(self):
    for term in self.terms:
      yield term.coef
    yield self.const

  def _min_combine(self, resolve):
    for term in self.terms:
      if resolve(term.coef) < 0:
        return -math.inf
    return resolve(self.const)

  def min_val(self):
    """Minimum value over all non-negative variable assignment."""
    return min_val(self)

  def __eq__(self, other):
    other = NatExpr.wrap(other)
    if other.is_inf:
      return False

    diff = self - other
    if diff.const != 0:
      return False
    for term in diff.terms:
      if term.coef != 0:
        return False
    # diff = 0 x + 0 y z + ... + 0 = 0
    return True

  def __ne__(self, other):
    return not self == other

  def is_var_plus_const(self):
    """Is this expression of the form x + 5 (var + const)."""
    return (
      len(self.terms) == 1
      and self.terms[0].coef == 1
      and len(self.terms[0].vars) == 1
      and self.terms[0].vars[0].pow == 1
      and is_const(self.const)
    )

  def as_strictly_linear(self):
    """Returns (var, slope, const) if this is a linear (non-constant) expression."""
    if (
      len(self.terms) == 1
      and is_const(self.terms[0].coef)
      and len(self.terms[0].vars) == 1
      and self.terms[0].vars[0].pow == 1
      and is_const(self.const)
    ):
      return (self.terms[0].vars[0].var, self.terms[0].coef, self.const)

  def variable_restricted(self):
    """Returns the single variable in this expression of form x + 12."""
    if self.is_var_plus_const():
      return self.terms[0].vars[0].var
    else:
      raise BadOperation("Expression %s is not of correct form" % self)

  def _var_children(self):
    for term in self.terms:
      yield term.coef
    yield self.const

  def _var_combine(self, resolve):
    vars_set = set()
    for term in self.terms:
      vars_set.update(vp.var for vp in term.vars)
      vars_set.update(resolve(term.coef))
    vars_set.update(resolve(self.const))
    assert all(isinstance(v, Variable) for v in vars_set)
    return frozenset(vars_set)

  def variables(self):
    return variables(self)

  def variable(self):
    """Returns the single variable in this expression if it exists."""
    if len(self.terms) == 1 and len(self.terms[0].vars) == 1:
      return self.terms[0].vars[0].var
    else:
      raise BadOperation("Expression %s is not of correct form" % self)

  def scalars(self):
    """Returns a list of all scalars (coefficients and constant)."""
    return [term.coef for term in self.terms] + [self.const]


Algebraic_Expression = Expression


def Expression_from_string(input):
  if input[0] == "(":
    input = input[1:-1]

  terms = input.split("+")
  terms = [term.strip() for term in terms]

  last_terms = terms[-1].split("-")
  last_terms = [last_term.strip() for last_term in last_terms]

  if len(last_terms) == 2:
    last_terms[1] = "-" + last_terms[1]

  if last_terms[0] == "":
    last_terms = last_terms[1:]

  terms[-1:] = last_terms

  try:
    coef = int(terms[-1])
    terms = terms[:-1]
  except ValueError:
    coef = 0

  terms = tuple([Term_from_string(term) for term in terms])

  return Expression(terms, coef)


def term_sum(terms1, terms2):
  """Add 2 lists of terms"""
  new_terms = []
  i = j = 0
  while i < len(terms1) and j < len(terms2):
    t1, t2 = terms1[i], terms2[j]
    c = compare_terms(t1, t2)
    if c == 0:  # if t1 == t2
      sum_coef = simp_frac(t1.coef + t2.coef)
      if sum_coef != 0:
        new_terms.append(Term(t1.vars, sum_coef))
      i += 1
      j += 1
    elif c < 0:  # if t1 < t2
      new_terms.append(t1)
      i += 1
    else:  # if t1 > t2
      new_terms.append(t2)
      j += 1
  # Append the rest of the terms in the only remaining list
  new_terms.extend(terms1[i:])
  new_terms.extend(terms2[j:])
  return new_terms


def compare_terms(t1, t2):
  """Compare 2 Terms in an arbitrary, but consistent manner."""
  vars1 = t1.vars
  vars2 = t2.vars

  # Shorter terms precede longer terms
  if len(vars1) < len(vars2):
    return -1
  elif len(vars1) > len(vars2):
    return +1

  # Same length
  for vp1, vp2 in zip(vars1, vars2):
    # Older variables precede younger variables
    if vp1.var.id < vp2.var.id:
      return -1
    elif vp1.var.id > vp2.var.id:
      return +1

    # Variables to smaller exponents precede those with larger exponents
    if vp1.pow < vp2.pow:
      return -1
    elif vp1.pow > vp2.pow:
      return +1

  # Otherwise the two terms are completely identical
  return 0


def expr_prod(e1: Expression, e2: Expression) -> Expression:
  assert isinstance(e1, Expression), e1
  assert isinstance(e2, Expression), e2
  new_expr = Expression([], 0)
  for t1 in e1.terms:
    for t2 in e2.terms:
      new_term = Term(vars_prod(t1.vars, t2.vars), t1.coef * t2.coef)
      new_expr += Expression([new_term], 0)
    new_expr += Expression([t1], 0) * e2.const
  new_expr += e2 * e1.const
  return new_expr


def vars_prod(vars1, vars2):
  new_vars = []
  i = j = 0
  while i < len(vars1) and j < len(vars2):
    vp1, vp2 = vars1[i], vars2[j]
    if vp1.var.id < vp2.var.id:
      new_vars.append(vp1)
      i += 1
    elif vp1.var.id > vp2.var.id:
      new_vars.append(vp2)
      j += 1
    else:  # vp1.var.id == vp2.var.id
      new_vars.append(Var_Power(vp1.var, vp1.pow + vp2.pow))
      i += 1
      j += 1
  new_vars.extend(vars1[i:])
  new_vars.extend(vars2[j:])
  return new_vars


def NewVariableExpression():
  """Produce an expression containing only a new variable."""
  return VariableToExpression(Variable())


def VariableToExpression(var):
  """Produce Algebraic Expression from a lone variable."""
  vp = Var_Power(var, 1)
  term = Term([vp], 1)
  expr = Expression([term], 0)
  return expr


def ConstantToExpression(const):
  """Produce an Algebraic Expression from a lone constant."""
  return Expression([], const)


def VarPlusConstExpression(var, const):
  assert not is_expr(const), const
  vp = Var_Power(var, 1)
  term = Term([vp], 1)
  expr = Expression([term], const)
  return expr
