"""Runs the small part of GLSL that brush shaders use, giving expressions instead of numbers.

Both sides of an `if` are followed and combined, loops are unrolled and functions are inlined.
This module doesn't need Blender.
"""

import re
from collections import namedtuple

from .expr import ONE, ZERO, Expr, const, make, symbol

_SIZES = {'float': 1, 'int': 1, 'bool': 1, 'vec2': 2, 'vec3': 3, 'vec4': 4, 'ivec2': 2}
_TYPES = set(_SIZES) | {'void', 'mat3', 'mat4', 'sampler2D'}
_QUALIFIERS = {'const', 'in', 'out', 'inout', 'uniform', 'highp', 'mediump', 'lowp', 'flat', 'varying', 'attribute'}
_TOKEN = re.compile(r'\s*(?:(\d+\.\d*(?:[eE][+-]?\d+)?f?|\.\d+(?:[eE][+-]?\d+)?f?|\d+(?:[eE][+-]?\d+)?f?)|([A-Za-z_]\w*)'
                    r'|(\+\+|--|[-+*/]=|[<>=!]=|&&|\|\||[-+*/%<>=!?:;,.(){}\[\]&]))')
_LEVELS = [['||'], ['&&'], ['&'], ['==', '!='], ['<', '>', '<=', '>='], ['+', '-'], ['*', '/', '%']]

Function = namedtuple('Function', 'name result params body')


class GlslError(Exception):
    pass


class Value:
    """A float, int, bool or vector as a list of expressions. Matrices and textures only have a type and name."""
    __slots__ = ('type', 'parts', 'name')

    def __init__(self, type_, parts, name=None):
        self.type, self.parts, self.name = type_, parts, name

    def __repr__(self):
        return f"{self.type}{self.parts or self.name}"


def scalar(expr) -> Value:
    return Value('float', [expr if isinstance(expr, Expr) else const(expr)])


def vector(parts) -> Value:
    parts = [p if isinstance(p, Expr) else const(p) for p in parts]
    return Value('float' if len(parts) == 1 else f'vec{len(parts)}', parts)


def matrix(name) -> Value:
    return Value('mat4', None, name)


def _preprocess(source):
    source = re.sub(r'/\*.*?\*/|//[^\n]*', '', source, flags=re.S)
    defines, active, lines = {}, [True], []
    for line in source.splitlines():
        text = line.strip()
        if not text.startswith('#'):
            if active[-1]:
                for name, value in defines.items():
                    line = re.sub(rf'\b{name}\b', value, line)
                lines.append(line)
            continue
        word, _, rest = text[1:].strip().partition(' ')
        rest = rest.strip()
        if word == 'define' and active[-1]:
            name, _, value = rest.partition(' ')
            defines[name] = value.strip()
        elif word == 'if':
            value = defines.get(rest, rest)
            active.append(active[-1] and value.isdigit() and int(value) != 0)
        elif word in ('ifdef', 'ifndef'):
            active.append(active[-1] and (rest in defines) == (word == 'ifdef'))
        elif word == 'else':
            active[-1] = not active[-1] and active[-2]
        elif word == 'endif':
            active.pop()
    return '\n'.join(lines)


class _Parser:
    def __init__(self, source):
        source = _preprocess(source)
        self.tokens, at = [], 0
        end = len(source.rstrip())
        while at < end:
            match = _TOKEN.match(source, at)
            if not match:
                raise GlslError(f"Can't read {source[at:at + 30]!r}")
            self.tokens.append(('num', match[1]) if match[1] else ('name', match[2]) if match[2] else ('op', match[3]))
            at = match.end()
        self.tokens.append(('end', ''))
        self.at = 0

    def peek(self, offset=0):
        return self.tokens[min(self.at + offset, len(self.tokens) - 1)][1]

    def take(self, expected=None):
        kind, text = self.tokens[self.at]
        if expected is not None and text != expected:
            raise GlslError(f"Expected {expected!r}, found {text!r} near {[t for _, t in self.tokens[self.at - 8:self.at + 4]]}")
        self.at += 1
        return text

    def accept(self, text):
        if self.peek() == text:
            self.at += 1
            return True
        return False

    def program(self):
        functions, declarations = [], []
        while self.peek():
            if self.accept(';'):
                continue
            if self.accept('precision'):
                self.take(), self.take(), self.take(';')
                continue
            qualifiers = self.qualifiers()
            type_ = self.take()
            if self.peek(1) == '(':
                name = self.take()
                self.take('(')
                params = []
                while not self.accept(')'):
                    self.qualifiers()
                    param_type = self.take()
                    if param_type != 'void':
                        params.append((param_type, self.take()))
                    self.accept(',')
                if not self.accept(';'):
                    functions.append(Function(name, type_, params, self.block()))
            else:
                declarations.append((qualifiers, self.declaration(type_)))
        return functions, declarations

    def qualifiers(self):
        found = set()
        while self.peek() in _QUALIFIERS:
            found.add(self.take())
        return found

    def declaration(self, type_):
        items = []
        while True:
            name = self.take()
            items.append((name, self.expression() if self.accept('=') else None))
            if not self.accept(','):
                self.take(';')
                return ('declare', type_, items)

    def block(self):
        self.take('{')
        body = []
        while not self.accept('}'):
            body.append(self.statement())
        return ('block', body)

    def statement(self):
        word = self.peek()
        if word == '{':
            return self.block()
        if self.accept(';'):
            return ('block', [])
        if self.accept('if'):
            self.take('(')
            condition = self.expression()
            self.take(')')
            then = self.statement()
            return ('if', condition, then, self.statement() if self.accept('else') else ('block', []))
        if self.accept('for'):
            self.take('(')
            start = self.statement()
            condition = self.expression()
            self.take(';')
            step = self.expression()
            self.take(')')
            return ('for', start, condition, step, self.statement())
        if self.accept('return'):
            value = None if self.peek() == ';' else self.expression()
            self.take(';')
            return ('return', value)
        if word in ('discard', 'continue', 'break'):
            self.take(), self.take(';')
            return (word,)
        if word in _QUALIFIERS or word in _TYPES and self.peek(1) != '(':
            self.qualifiers()
            return self.declaration(self.take())
        value = self.expression()
        self.take(';')
        return ('do', value)

    def expression(self):
        left = self.ternary()
        if self.peek() in ('=', '+=', '-=', '*=', '/='):
            op = self.take()
            right = self.expression()
            return ('assign', left, right if op == '=' else ('binary', op[0], left, right))
        return left

    def ternary(self):
        condition = self.binary(0)
        if not self.accept('?'):
            return condition
        yes = self.expression()
        self.take(':')
        return ('ternary', condition, yes, self.expression())

    def binary(self, level):
        if level == len(_LEVELS):
            return self.unary()
        left = self.binary(level + 1)
        while self.peek() in _LEVELS[level]:
            left = ('binary', self.take(), left, self.binary(level + 1))
        return left

    def unary(self):
        if self.accept('-'):
            return ('binary', '-', ('number', '0'), self.unary())
        if self.accept('+'):
            return self.unary()
        if self.accept('!'):
            return ('not', self.unary())
        if self.peek() in ('++', '--'):
            op = self.take()[0]
            target = self.unary()
            return ('assign', target, ('binary', op, target, ('number', '1')))
        return self.postfix()

    def postfix(self):
        kind, _ = self.tokens[self.at]
        text = self.take()
        if text == '(':
            value = self.expression()
            self.take(')')
        elif kind == 'num':
            value = ('number', text)
        elif self.accept('('):
            args = []
            while not self.accept(')'):
                args.append(self.expression())
                self.accept(',')
            value = ('call', text, args)
        else:
            value = ('name', text)
        while True:
            if self.accept('.'):
                value = ('part', value, self.take())
            elif self.accept('['):
                value = ('index', value, self.expression())
                self.take(']')
            elif self.peek() in ('++', '--'):
                op = self.take()[0]
                value = ('assign', value, ('binary', op, value, ('number', '1')))
            else:
                return value


class Shader:
    """A parsed shader. `run` calls main() and gives back its variables."""

    # Long functions of plain numbers, kept as one node group each instead of being inlined every time
    GROUPED = {'snoise', 'snoise2D', 'noise', 'noise3'}

    def __init__(self, source, overrides=''):
        functions, self.declarations = _Parser(source).program()
        replaced, more = _Parser(overrides).program()
        self.declarations += more
        names = {f.name for f in replaced}
        self.functions = {}
        for function in [f for f in functions if f.name not in names] + replaced:
            self.functions.setdefault(function.name, []).append(function)
        self.groups = {}  # name: (parameters, result) for GROUPED functions that were used

    def run(self, variables, builtins=None):
        machine = _Machine(self, variables, builtins or {})
        machine.call('main', [])
        return machine.scopes[0]


_RETURNED, _RESULT, _SKIPPED, DISCARDED = '%returned', '%result', '%skipped', '%discarded'


class _Machine:
    def __init__(self, shader, variables, builtins):
        self.shader, self.builtins = shader, builtins
        self.scopes = [dict(variables)]
        self.scopes[0][DISCARDED] = scalar(ZERO)
        for qualifiers, (_, type_, items) in shader.declarations:
            for name, value in items:
                if value is not None and name not in variables:
                    self.scopes[0][name] = self.convert(type_, self.eval(value))
                elif name not in self.scopes[0]:
                    if type_ == 'sampler2D':
                        self.scopes[0][name] = Value('sampler2D', None, name)
                    elif type_ in _SIZES:
                        self.scopes[0][name] = Value(type_, [ZERO] * _SIZES[type_])
                    else:
                        self.scopes[0][name] = matrix('identity')

    # Variables

    def find(self, name):
        for scope in reversed(self.scopes):
            if name in scope:
                return scope
        raise GlslError(f"Unknown name {name!r}")

    def flag(self, name):
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name].parts[0]
        return ZERO

    def convert(self, type_, value):
        if value.parts is None or type_ == value.type:
            return value
        if type_ == 'int':
            return Value('int', [make('trunc', value.parts[0])])
        return Value(type_, value.parts)

    def mix(self, condition, yes, no):
        if yes.parts is None:
            return yes
        return Value(yes.type, [make('select', condition, a, b) for a, b in zip(yes.parts, no.parts)])

    def store(self, target, value):
        if target[0] == 'name':
            scope = self.find(target[1])
            value = self.convert(scope[target[1]].type, value)
            # If this only sometimes runs, because of an earlier return or continue, keep the old value
            # the rest of the time. It doesn't matter for variables that are about to go away.
            for inner in reversed(self.scopes):
                if inner is scope:
                    break
                for flag in (_RETURNED, _SKIPPED):
                    if flag in inner:
                        value = self.mix(inner[flag].parts[0], scope[target[1]], value)
            scope[target[1]] = value
            return
        whole = self.eval(target[1])
        parts = list(whole.parts)
        if target[0] == 'part':
            for i, letter in enumerate(target[2]):
                parts['xyzw'.find(letter) if letter in 'xyzw' else 'rgba'.find(letter)] = value.parts[min(i, len(value.parts) - 1)]
        else:
            parts[self.index(target[2])] = value.parts[0]
        self.store(target[1], Value(whole.type, parts))

    def index(self, node):
        value = self.eval(node).parts[0].value
        if value is None:
            raise GlslError("Can only index with a constant")
        return int(value)

    # Statements. Each returns whether to carry on with the ones after it.

    def execute(self, node) -> bool:
        kind = node[0]
        if kind == 'block':
            self.scopes.append({})
            going = all(self.execute(statement) for statement in node[1])
            self.scopes.pop()
            return going
        if kind == 'declare':
            for name, value in node[2]:
                value = Value(node[1], [ZERO] * _SIZES[node[1]]) if value is None else self.convert(node[1], self.eval(value))
                self.scopes[-1][name] = value
        elif kind == 'do':
            self.eval(node[1])
        elif kind == 'if':
            return self.branch(self.eval(node[1]).parts[0], node[2], node[3])
        elif kind == 'for':
            self.loop(node)
        elif kind == 'return':
            if node[1] is not None:
                value, scope = self.eval(node[1]), self.find(_RESULT)
                old = scope[_RESULT]
                scope[_RESULT] = value if old is None else self.mix(self.flag(_RETURNED), old, value)
            self.find(_RETURNED)[_RETURNED] = scalar(ONE)
            return False
        elif kind == 'discard':
            stopped = self.flag(_RETURNED)
            self.scopes[0][DISCARDED] = scalar(make('max', self.flag(DISCARDED), make('sub', ONE, stopped)))
            return False
        elif kind == 'continue':
            self.find(_SKIPPED)[_SKIPPED] = scalar(ONE)
            return False
        else:
            raise GlslError(f"Can't run {kind!r}")
        return True

    def branch(self, condition, yes, no):
        if condition.value is not None:
            return self.execute(yes if condition.value > 0.5 else no)
        before = self.scopes
        results = []
        for body in (yes, no):
            self.scopes = [dict(scope) for scope in before]
            results.append((self.execute(body), self.scopes))
        (yes_going, yes_scopes), (no_going, no_scopes) = results
        self.scopes = before
        for scope, a, b in zip(before, yes_scopes, no_scopes):
            for name in set(a) & set(b):
                if a[name] is b[name]:
                    scope[name] = a[name]
                elif a[name] is None or b[name] is None:  # Only one side has returned so far
                    scope[name] = a[name] or b[name]
                else:
                    scope[name] = self.mix(condition, a[name], b[name])
        return yes_going or no_going

    def loop(self, node):
        _, start, condition, step, body = node
        self.scopes.append({})
        self.execute(start)
        for _ in range(100):
            going = self.eval(condition).parts[0].value
            if going is None:
                raise GlslError("Can only loop a constant number of times")
            if not going:
                break
            self.scopes.append({_SKIPPED: scalar(ZERO)})
            self.execute(body)
            self.scopes.pop()
            self.eval(step)
        self.scopes.pop()

    # Expressions

    def eval(self, node) -> Value:
        kind = node[0]
        if kind == 'number':
            text = node[1].rstrip('f')
            return Value('int' if text.isdigit() else 'float', [const(float(text))])
        if kind == 'name':
            if node[1] in ('true', 'false'):
                return Value('bool', [ONE if node[1] == 'true' else ZERO])
            return self.find(node[1])[node[1]]
        if kind == 'part':
            value = self.eval(node[1])
            letters = 'xyzw' if node[2][0] in 'xyzw' else 'rgba'
            return vector([value.parts[letters.index(letter)] for letter in node[2]])
        if kind == 'index':
            value = self.eval(node[1])
            if value.parts is None:  # A column of a matrix, which is always the identity here
                return vector([ONE if i == self.index(node[2]) else ZERO for i in range(4)])
            return scalar(value.parts[self.index(node[2])])
        if kind == 'not':
            return Value('bool', [make('sub', ONE, self.eval(node[1]).parts[0])])
        if kind == 'assign':
            value = self.eval(node[2])
            self.store(node[1], value)
            return value
        if kind == 'ternary':
            condition = self.eval(node[1]).parts[0]
            if condition.value is not None:
                return self.eval(node[2] if condition.value > 0.5 else node[3])
            return self.mix(condition, self.eval(node[2]), self.eval(node[3]))
        if kind == 'binary':
            return self.binary(node[1], self.eval(node[2]), self.eval(node[3]))
        return self.call(node[1], [self.eval(arg) for arg in node[2]])

    def binary(self, op, a, b):
        if a.parts is None or b.parts is None:
            return b if a.parts is None else a  # Matrices are all the identity
        if op in ('&&', '||'):
            return Value('bool', [make('min' if op == '&&' else 'max', a.parts[0], b.parts[0])])
        if op in ('==', '!='):
            same = ONE
            for x, y in zip(a.parts, b.parts):
                same = make('min', same, make('eq', x, y))
            return Value('bool', [same if op == '==' else make('sub', ONE, same)])
        if op in ('<', '>', '<=', '>='):
            result = make('lt' if op in ('<', '>=') else 'gt', a.parts[0], b.parts[0])
            return Value('bool', [result if len(op) == 1 else make('sub', ONE, result)])
        if op == '&':  # Only used with numbers like 3, to wrap around
            return Value(a.type, self.each('mod', a, scalar(make('add', b.parts[0], ONE))).parts)
        name = {'+': 'add', '-': 'sub', '*': 'mul', '/': 'div', '%': 'mod'}[op]
        both_int = a.type == b.type == 'int'
        result = self.each(name, a, b)
        if both_int:
            return Value('int', [make('trunc', result.parts[0])] if op == '/' else result.parts)
        return result

    def each(self, op, *values):
        size = max(len(v.parts) for v in values)
        return vector([make(op, *(v.parts[i if len(v.parts) > 1 else 0] for v in values)) for i in range(size)])

    def call(self, name, args):
        if name in self.builtins:
            return self.builtins[name](*args)
        if name in _SIZES:
            return self.construct(name, args)
        if name in ('mat3', 'mat4', 'inverse'):
            return args[0]
        for function in self.shader.functions.get(name, []):
            types = [type_ for type_, _ in function.params]
            if len(types) == len(args) and all(
                    a.parts is None or _SIZES.get(t) == len(a.parts) for t, a in zip(types, args)):
                if name in Shader.GROUPED and function.result == 'float':
                    return self.grouped(function, args)
                return self.inline(function, args)
        method = getattr(self, f'gl_{name}', None)
        if method is None:
            raise GlslError(f"Unknown function {name!r}")
        return method(*args)

    def inline(self, function, args):
        saved = self.scopes
        self.scopes = [saved[0], {_RETURNED: scalar(ZERO), _RESULT: None}]
        for (type_, name), value in zip(function.params, args):
            self.scopes[1][name] = self.convert(type_, value)
        self.execute(function.body)
        result = self.scopes[1][_RESULT]
        self.scopes = saved
        return None if result is None else self.convert(function.result, result)

    def grouped(self, function, args):
        flat = [part for arg in args for part in arg.parts]
        name = f'{function.name}{len(flat)}'
        if name not in self.shader.groups:
            params, i = [], 0
            for arg in args:
                params.append(vector([symbol('arg', i + j) for j in range(len(arg.parts))]))
                i += len(arg.parts)
            self.shader.groups[name] = (len(flat), self.inline(function, params).parts[0])
        return scalar(Expr('call', (name, *flat)))

    def construct(self, name, args):
        parts = [part for arg in args for part in arg.parts]
        size = _SIZES[name]
        if len(parts) == 1:
            parts *= size
        value = Value(name, parts[:size])
        if name in ('int', 'ivec2'):
            value.parts = [make('trunc', part) for part in value.parts]
        return value

    # Built-in functions

    def gl_texture(self, sampler, uv, bias=None):
        u, v = uv.parts[:2]
        return vector([Expr('texture', (sampler.name, i, u, v)) for i in range(4)])

    def gl_textureSize(self, sampler, level):
        return vector([const(512)] * 2)

    def gl_dot(self, a, b):
        total = ZERO
        for x, y in zip(a.parts, b.parts):
            total = make('add', total, make('mul', x, y))
        return scalar(total)

    def gl_length(self, a):
        return self.each('abs', a) if len(a.parts) == 1 else self.each('sqrt', self.gl_dot(a, a))

    def gl_normalize(self, a):
        return self.each('div', a, self.gl_length(a))

    def gl_cross(self, a, b):
        x, y = a.parts, b.parts
        return vector([make('sub', make('mul', x[i], y[j]), make('mul', x[j], y[i])) for i, j in ((1, 2), (2, 0), (0, 1))])

    def gl_clamp(self, x, low, high):
        return self.each('min', self.each('max', x, low), high)

    def gl_mix(self, a, b, t):
        return self.each('add', a, self.each('mul', self.each('sub', b, a), t))

    def gl_step(self, edge, x):
        return self.each('sub', scalar(ONE), self.each('lt', x, edge))

    def gl_smoothstep(self, low, high, x):
        t = self.gl_clamp(self.each('div', self.each('sub', x, low), self.each('sub', high, low)), scalar(ZERO), scalar(ONE))
        return self.each('mul', self.each('mul', t, t), self.each('sub', scalar(3), self.each('mul', t, scalar(2))))

    def gl_exp2(self, x):
        return self.each('pow', scalar(2), x)

    # How fast something changes from pixel to pixel, only used to soften edges
    def gl_dFdx(self, x):
        return vector([ZERO] * len(x.parts))

    gl_dFdy = gl_dFdx

    def gl_fwidth(self, x):
        return vector([const(0.01)] * len(x.parts))


def _elementwise(op):
    return lambda self, *args: self.each(op, *args)


for _op in ('pow', 'min', 'max', 'mod', 'floor', 'ceil', 'trunc', 'fract', 'sqrt', 'sin', 'cos', 'exp', 'log2', 'abs', 'sign'):
    setattr(_Machine, f'gl_{_op}', _elementwise(_op))
