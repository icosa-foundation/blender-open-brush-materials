"""Scalar expressions, as a graph where equal expressions are the same object.

Building them simplifies as it goes, so constants disappear and nothing is worked out twice.
This module doesn't need Blender.
"""

import math

_BINARY = {'add', 'sub', 'mul', 'div', 'pow', 'min', 'max', 'mod', 'lt', 'gt', 'eq'}
_UNARY = {'floor', 'ceil', 'trunc', 'fract', 'sqrt', 'sin', 'cos', 'exp', 'log2', 'abs', 'sign', 'to_linear', 'to_srgb'}


class Expr:
    __slots__ = ('op', 'args')
    _all = {}

    def __new__(cls, op, args):
        key = (op, args)
        found = cls._all.get(key)
        if found is None:
            found = object.__new__(cls)
            found.op, found.args = op, args
            cls._all[key] = found
        return found

    @property
    def value(self):
        """The number, or None if this isn't a constant."""
        return self.args[0] if self.op == 'const' else None

    def children(self):
        return [a for a in self.args if isinstance(a, Expr)]

    def __repr__(self):
        if self.op == 'const':
            return f"{self.args[0]:g}"
        return f"{self.op}({', '.join(map(repr, self.args))})"


def const(value) -> Expr:
    return Expr('const', (float(value) + 0.0,))


def symbol(name, index=0) -> Expr:
    """A value that comes from outside, such as one part of an attribute."""
    return Expr('input', (name, index))


ZERO, ONE = const(0), const(1)


def srgb_to_linear(x):
    return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4


def linear_to_srgb(x):
    return x * 12.92 if x <= 0.0031308 else 1.055 * x ** (1 / 2.4) - 0.055


def calculate(op, *v):
    """Works out one operation the way Blender does, where dividing by 0 gives 0."""
    a = v[0]
    b = v[1] if len(v) > 1 else 0
    if op == 'add': return a + b
    if op == 'sub': return a - b
    if op == 'mul': return a * b
    if op == 'div': return a / b if b else 0.0
    if op == 'pow':
        if a < 0 and b != int(b) or a == 0 and b < 0:
            return 0.0
        try:
            return float(a ** b)
        except OverflowError:
            return 3.4e38
    if op == 'min': return min(a, b)
    if op == 'max': return max(a, b)
    if op == 'mod': return a - b * math.floor(a / b) if b else 0.0
    if op == 'lt': return float(a < b)
    if op == 'gt': return float(a > b)
    if op == 'eq': return float(abs(a - b) <= 1e-5)
    if op == 'select': return v[1] if a > 0.5 else v[2]
    if op == 'floor': return float(math.floor(a))
    if op == 'ceil': return float(math.ceil(a))
    if op == 'trunc': return float(math.trunc(a))
    if op == 'fract': return a - math.floor(a)
    if op == 'sqrt': return math.sqrt(a) if a > 0 else 0.0
    if op == 'sin': return math.sin(a)
    if op == 'cos': return math.cos(a)
    if op == 'exp': return math.exp(min(a, 88))
    if op == 'log2': return math.log2(a) if a > 0 else 0.0
    if op == 'abs': return abs(a)
    if op == 'sign': return float((a > 0) - (a < 0))
    if op == 'to_linear': return srgb_to_linear(a)
    if op == 'to_srgb': return linear_to_srgb(a)
    raise ValueError(op)


def make(op, *args) -> Expr:
    if all(a.op == 'const' for a in args):
        return const(calculate(op, *(a.value for a in args)))
    a = args[0]
    b = args[1] if len(args) > 1 else None
    if op in ('add', 'mul', 'min', 'max', 'eq') and a.op == 'const':
        a, b = b, a  # Constants second
    if op == 'add':
        if b is ZERO: return a
        if b.op == 'const' and a.op == 'add' and a.args[1].op == 'const':
            return make('add', a.args[0], const(a.args[1].value + b.value))
        if b.op == 'const' and a.op == 'sub' and a.args[0].op == 'const':
            return make('sub', const(a.args[0].value + b.value), a.args[1])
        if b.op == 'mul' and b.args[1].op == 'const' and b.args[1].value == -1:
            return make('sub', a, b.args[0])
    elif op == 'sub':
        if b is ZERO: return a
        if a is b: return ZERO
        if b.op == 'const': return make('add', a, const(-b.value))
        if a.op == 'const' and b.op == 'sub' and b.args[0].op == 'const':
            return make('add', b.args[1], const(a.value - b.args[0].value))  # 1 - (1 - x)
        if a.op == 'const' and b.op == 'add' and b.args[1].op == 'const':
            return make('sub', const(a.value - b.args[1].value), b.args[0])
        if a is ZERO: return make('mul', b, const(-1))
    elif op == 'mul':
        if b is ZERO: return ZERO
        if b is ONE: return a
        if b.op == 'const' and a.op == 'mul' and a.args[1].op == 'const':
            return make('mul', a.args[0], const(a.args[1].value * b.value))
    elif op == 'div':
        if a is ZERO: return ZERO
        if b.op == 'const' and b.value: return make('mul', a, const(1 / b.value))
    elif op == 'pow':
        if b is ONE: return a
        if b is ZERO: return ONE
        if b.op == 'const' and b.value == 2: return make('mul', a, a)
    elif op in ('min', 'max'):
        if a is b: return a
        if b.op == 'const' and a.op == op and a.args[1].op == 'const':
            return make(op, a.args[0], const(calculate(op, a.args[1].value, b.value)))
    elif op == 'select':
        c = args[2]
        if a.op == 'const': return b if a.value > 0.5 else c
        if b is c: return b
        if b is ONE and c is ZERO: return a
        if b is ZERO and c is ONE: return make('sub', ONE, a)
        return Expr('select', args)
    elif op == 'to_linear' and a.op == 'to_srgb' or op == 'to_srgb' and a.op == 'to_linear':
        return a.args[0]
    return Expr(op, (a, b) if op in _BINARY else (a,))


def rebuild(expr, args) -> Expr:
    if expr.op in _BINARY or expr.op in _UNARY or expr.op == 'select':
        return make(expr.op, *args)
    return Expr(expr.op, args)


def walk(roots):
    """Everything the expressions depend on, dependencies first."""
    seen, stack = set(), [(root, False) for root in reversed(roots)]
    while stack:
        expr, done = stack.pop()
        if done:
            yield expr
        elif expr not in seen:
            seen.add(expr)
            stack.append((expr, True))
            stack.extend((child, False) for child in expr.children() if child not in seen)


def inputs(roots) -> set:
    return {e.args[0] for e in walk(roots) if e.op == 'input'}


def split_lit(expr, index):
    """Writes an expression as (amount of the lit surface color, what's added to it).

    `lit` is a stand-in for what the lights do, which isn't known until Blender renders.
    """
    has_lit, results = set(), {}
    for e in walk([expr]):
        if e.op == 'input' and e.args[0] == 'lit':
            has_lit.add(e)
            results[e] = (ONE if e.args[1] == index else ZERO, ZERO)
            continue
        if not any(child in has_lit for child in e.children()):
            results[e] = (ZERO, e)
            continue
        has_lit.add(e)
        parts = [results[child] for child in e.args]
        if e.op in ('add', 'sub'):
            results[e] = tuple(make(e.op, parts[0][i], parts[1][i]) for i in (0, 1))
        elif e.op == 'mul' and not (e.args[0] in has_lit and e.args[1] in has_lit):
            lit, other = (0, 1) if e.args[0] in has_lit else (1, 0)
            results[e] = tuple(make('mul', part, e.args[other]) for part in parts[lit])
        elif e.op == 'select' and e.args[0] not in has_lit:
            results[e] = tuple(make('select', e.args[0], parts[1][i], parts[2][i]) for i in (0, 1))
        else:  # Not linear, such as a clamp. Leave it off.
            results[e] = parts[0] if e.args[0] in has_lit else parts[1]
    return results[expr]


def evaluate(roots, values, call=None):
    """Works out expressions as numbers. `values(op, args)` supplies inputs, textures and so on."""
    known = {}
    for e in walk(roots):
        if e.op == 'const':
            known[e] = e.value
        elif e.op in _BINARY or e.op in _UNARY or e.op == 'select':
            known[e] = calculate(e.op, *(known[a] for a in e.args))
        else:
            known[e] = values(e.op, [known[a] if isinstance(a, Expr) else a for a in e.args])
    return [known[root] for root in roots]
