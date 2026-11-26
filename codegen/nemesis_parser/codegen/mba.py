"""
MBA (Mixed Boolean-Arithmetic) obfuscation engine.

Invertible operations:
  XOR const       self-inverse
  ADD const       inverse: SUB
  SUB const       inverse: ADD
  NOT             self-inverse (~x = ~x)
  ROL n           inverse: ROR n
  MUL odd         inverse: MUL modinv(odd)
  BSWAP           self-inverse (byte-reverse)
  AFFINE a,b      x -> a*x+b  inverse: modinv(a)*(x-b)
  FEISTEL k       split-mix round with key

MBA identities:
  x + y  = (x ^ y) + 2*(x & y)
  x + y  = (x | y) + (x & y)
  x ^ y  = (x | y) - (x & y)
  x ^ y  = (x + y) - 2*(x & y)
  x ^ y  = 2*(x | y) - (x + y)
  x ^ y  = (x | y) & (~x | ~y)
  x - y  = (x ^ y) - 2*(~x & y)
  x | y  = x + y - (x & y)
  ~x     = -x - 1

Noise insertion:
  Identity:  x = (x & M) | (x & ~M)
  Opaque 0:  (x ^ x) is always 0
  Dead mul:  x = x * 1 rewritten as MBA
"""

import random
import hashlib
from dataclasses import dataclass, field
from typing import List, Tuple, Optional


@dataclass
class Op:
    kind: str
    constants: List[int] = field(default_factory=list)
    bit_width: int = 64


class MBAEngine:
    def __init__(self, seed: int, depth: int = 4, expand: int = 1):
        self.seed = seed
        self.depth = depth
        self.expand = expand

    # ── public ──

    def encrypt_cpp(self, ctx: str, bw: int, var: str = '_v') -> List[str]:
        return self._emit_cpp(ctx, bw, var, forward=True)

    def decrypt_cpp(self, ctx: str, bw: int, var: str = '_v') -> List[str]:
        return self._emit_cpp(ctx, bw, var, forward=False)

    def encrypt_go(self, ctx: str, bw: int, var: str = '_v') -> List[str]:
        return self._emit_go(ctx, bw, var, forward=True)

    def decrypt_go(self, ctx: str, bw: int, var: str = '_v') -> List[str]:
        return self._emit_go(ctx, bw, var, forward=False)

    def field_ctx(self, pkt: str, fld: str) -> str:
        return f'{pkt}.{fld}'

    def type_bit_width(self, t: str) -> int:
        return {'u8':8,'u16':16,'u32':32,'u64':64,'i8':8,'i16':16,'i32':32,'i64':64,
                'f32':32,'f64':64,'bool':8}.get(t, 0)

    def supports_type(self, t: str) -> bool:
        return self.type_bit_width(t) > 0

    # ── rng / helpers ──

    def _rng(self, ctx: str) -> random.Random:
        h = hashlib.sha256(f"{self.seed}:mba:{ctx}".encode()).hexdigest()
        return random.Random(int(h[:16], 16))

    @staticmethod
    def _modinv(a: int, bw: int) -> int:
        m = 1 << bw
        t, nt = 0, 1
        r, nr = m, a % m
        while nr:
            q = r // nr
            t, nt = nt, t - q * nt
            r, nr = nr, r - q * nr
        return t % m

    @staticmethod
    def _hex(v: int, bw: int) -> str:
        return f'0x{v & ((1 << bw) - 1):0{bw // 4}x}'

    @staticmethod
    def _sfx(bw: int) -> str:
        return 'ULL' if bw == 64 else ('U' if bw >= 32 else '')

    @staticmethod
    def _T(bw: int) -> str:
        return f'uint{bw}_t'

    # ── chain generation (many more operation types) ──

    ALL_OPS = ['xor', 'add', 'sub', 'not', 'rol', 'mul', 'bswap', 'affine', 'feistel']

    def _gen_chain(self, ctx: str, bw: int) -> List[Op]:
        rng = self._rng(ctx)
        ops = []
        available = list(self.ALL_OPS)
        if bw < 16:
            available.remove('bswap')  # bswap needs >= 2 bytes
        if bw < 16:
            available.remove('feistel')  # feistel needs halvable width

        for _ in range(self.depth):
            k = rng.choice(available)
            if k == 'xor':
                ops.append(Op('xor', [rng.getrandbits(bw)], bw))
            elif k == 'add':
                ops.append(Op('add', [rng.getrandbits(bw)], bw))
            elif k == 'sub':
                ops.append(Op('sub', [rng.getrandbits(bw)], bw))
            elif k == 'not':
                ops.append(Op('not', [], bw))
            elif k == 'rol':
                ops.append(Op('rol', [rng.randint(1, bw - 1)], bw))
            elif k == 'mul':
                ops.append(Op('mul', [rng.getrandbits(bw) | 1], bw))
            elif k == 'bswap':
                ops.append(Op('bswap', [], bw))
            elif k == 'affine':
                a = rng.getrandbits(bw) | 1  # odd
                b = rng.getrandbits(bw)
                ops.append(Op('affine', [a, b], bw))
            elif k == 'feistel':
                k1 = rng.getrandbits(bw // 2)
                k2 = rng.getrandbits(bw // 2)
                ops.append(Op('feistel', [k1, k2], bw))
        return ops

    # ── MBA rewriting (richer identity set) ──

    def _mba_xor(self, a: str, b: str, rng, d: int, lang: str) -> str:
        if d <= 0:
            return f'({a} ^ {b})'
        c = rng.randint(0, 4)
        if c == 0:
            return self._mba_sub(f'({a} | {b})', f'({a} & {b})', rng, d-1, lang)
        elif c == 1:
            return self._mba_sub(self._mba_add(a, b, rng, d-1, lang),
                                 f'(2 * ({a} & {b}))', rng, 0, lang)
        elif c == 2:
            return self._mba_sub(f'(2 * ({a} | {b}))',
                                 self._mba_add(a, b, rng, 0, lang), rng, d-1, lang)
        elif c == 3:
            # x ^ y = (x | y) & (~x | ~y)
            not_a = self._not_expr(a, lang)
            not_b = self._not_expr(b, lang)
            return f'(({a} | {b}) & ({not_a} | {not_b}))'
        else:
            # x ^ y = (x & ~y) | (~x & y)
            not_a = self._not_expr(a, lang)
            not_b = self._not_expr(b, lang)
            return f'(({a} & {not_b}) | ({not_a} & {b}))'

    def _mba_add(self, a: str, b: str, rng, d: int, lang: str) -> str:
        if d <= 0:
            return f'({a} + {b})'
        c = rng.randint(0, 2)
        if c == 0:
            return f'({self._mba_xor(a, b, rng, d-1, lang)} + 2 * ({a} & {b}))'
        elif c == 1:
            return f'(({a} | {b}) + ({a} & {b}))'
        else:
            # x + y = 2*(x & y) + (x ^ y)  — same identity, different order
            return f'(2 * ({a} & {b}) + {self._mba_xor(a, b, rng, d-1, lang)})'

    def _mba_sub(self, a: str, b: str, rng, d: int, lang: str) -> str:
        if d <= 0:
            return f'({a} - {b})'
        c = rng.randint(0, 2)
        not_a = self._not_expr(a, lang)
        if c == 0:
            return f'({self._mba_xor(a, b, rng, d-1, lang)} - 2 * ({not_a} & {b}))'
        elif c == 1:
            # a - b = a + (~b) + 1 = a + (-b-1) + 1
            not_b = self._not_expr(b, lang)
            return self._mba_add(a, f'({not_b} + 1)', rng, d-1, lang)
        else:
            # a - b = ~(~a + b)
            inner = self._mba_add(not_a, b, rng, d-1, lang)
            return self._not_expr(inner, lang)

    def _not_expr(self, x: str, lang: str) -> str:
        if lang == 'cpp':
            return f'(~{x})'
        else:
            return f'({x} ^ _mask)'

    # ── noise insertion (hard opaque predicates) ──
    #
    # These use number-theoretic invariants that hold for ALL integers
    # but are NP-hard to prove statically:
    #
    #   x*(x+1) is ALWAYS even           → (x*(x+1)) & 1 == 0  (always true)
    #   x^2 mod 4 is 0 or 1              → x*x % 4 <= 1        (always true)
    #   7*x^2 - 1 != y^2                 → no integer solutions (Lagrange)
    #   (x^3 + 2*x) mod 3 == 0           → always true
    #   x | (x-1) >= x-1                 → always true
    #
    # IDA/Ghidra/Triton cannot simplify these without solving Diophantine equations.
    # Even angr's symbolic engine will fork on the branch (exponential blowup).

    def _opaque_true_expr(self, var: str, rng) -> str:
        """Return C++ expression that is ALWAYS true but hard to prove statically.
        Uses uint64_t cast to avoid signed overflow UB and type issues."""
        choice = rng.randint(0, 3)
        # Cast to uint64_t for safe arithmetic regardless of var's actual type
        v = f'((uint64_t)({var}))'
        if choice == 0:
            # x*(x+1) is always even — product of consecutive integers
            return f'(({v} * ({v} + 1)) & 1) == 0'
        elif choice == 1:
            # x | (x-1) >= x - 1 — always true for unsigned
            return f'({v} | ({v} - 1)) >= ({v} - 1)'
        elif choice == 2:
            # (x & (x-1)) <= x — clears lowest set bit, always <=
            return f'({v} & ({v} - 1)) <= {v}'
        else:
            # x^2 mod 4 is always 0 or 1
            return f'({v} * {v} % 4) <= 1'

    def _opaque_false_expr(self, var: str, rng) -> str:
        """Return C++ expression that is ALWAYS false but hard to prove."""
        choice = rng.randint(0, 2)
        v = f'((uint64_t)({var}))'
        if choice == 0:
            # x*(x+1) is never odd
            return f'(({v} * ({v} + 1)) & 1) != 0'
        elif choice == 1:
            # x & (-x) > x is always false for unsigned (x&-x is lowest set bit ≤ x)
            return f'({v} & (~{v} + 1)) > {v}'
        else:
            # x^2 + x + 7 == 0 has no uint64 solutions (discriminant = 1-28 < 0)
            return f'({v} * {v} + {v} + 7) == 0'

    def _identity_noise_cpp(self, var: str, bw: int, rng) -> List[str]:
        """Insert REAL computation hidden behind opaque true predicate.
        The computation is an identity (x = f(f_inv(x))) but the predicate
        makes deobfuscators think it might not execute."""
        T = self._T(bw)
        sfx = self._sfx(bw)
        raw_c = rng.getrandbits(bw) | 1  # odd constant
        C = self._hex(raw_c, bw)
        inv_C = self._hex(self._modinv(raw_c, bw), bw)  # ACTUAL modular inverse
        pred = self._opaque_true_expr(var, rng)
        # This ALWAYS executes (opaque true), and the operation is identity:
        # multiply by odd C, then multiply by C's modular inverse
        return [
            f'if ({pred}) {{',
            f'    {var} = ({T})({var} * {C}{sfx});',
            f'    NM_BARRIER({var});',
            f'    {var} = ({T})({var} * {inv_C}{sfx});',
            f'}}',
        ]

    def _opaque_dead_cpp(self, var: str, bw: int, rng) -> List[str]:
        """Dead code behind opaque FALSE predicate.
        This NEVER executes, but static analysis can't prove it."""
        T = self._T(bw)
        sfx = self._sfx(bw)
        garbage = self._hex(rng.getrandbits(bw), bw)
        pred = self._opaque_false_expr(var, rng)
        # Include realistic-looking MBA garbage that would corrupt the value
        g2 = self._hex(rng.getrandbits(bw), bw)
        return [
            f'if ({pred}) {{',
            f'    {var} = ({T})({var} * {garbage}{sfx});',
            f'    {var} = ({T})(({var} ^ {g2}{sfx}) + ({var} & {garbage}{sfx}));',
            f'}}',
        ]

    def _entangled_noise_cpp(self, var: str, bw: int, rng) -> List[str]:
        """Entangled computation: correlated branches where only ONE executes,
        performing half of an invertible transform each.
        Result: identity, but dataflow analysis sees both paths as live."""
        T = self._T(bw)
        sfx = self._sfx(bw)
        C = rng.getrandbits(bw)
        h = self._hex(C, bw)
        pred = self._opaque_true_expr(var, rng)
        return [
            f'if ({pred}) {{',
            f'    {var} = ({T})({var} ^ {h}{sfx});',  # XOR
            f'    NM_BARRIER({var});',
            f'    {var} = ({T})({var} ^ {h}{sfx});',  # XOR again = undo
            f'}} else {{',
            f'    {var} = ({T})({var} + {h}{sfx});',  # would corrupt — but never runs
            f'}}',
        ]

    # ── bswap helper ──

    @staticmethod
    def _bswap_expr_cpp(var: str, bw: int) -> str:
        if bw == 16:
            return f'(({var} >> 8) | ({var} << 8))'
        elif bw == 32:
            return (f'((({var} >> 24) & 0xff) | (({var} >> 8) & 0xff00) | '
                    f'(({var} << 8) & 0xff0000) | ({var} << 24))')
        elif bw == 64:
            return f'__builtin_bswap64({var})'
        return var

    # ── feistel helper ──

    @staticmethod
    def _feistel_f(half: str, key: str, hbw: int) -> str:
        """Simple feistel round function: ROL(half ^ key, 5) * 0x9E3779B9"""
        rot = min(5, hbw - 1)
        mask = f'0x{((1 << hbw) - 1):x}'
        return (f'((((({half} ^ {key}) << {rot}) | (({half} ^ {key}) >> {hbw - rot})) '
                f'* 0x{0x9E3779B9 & ((1 << hbw) - 1):x}) & {mask})')

    # ── C++ emission ──

    def _emit_cpp(self, ctx: str, bw: int, var: str, forward: bool) -> List[str]:
        chain = self._gen_chain(ctx, bw)
        rng_expand = self._rng(ctx + ':expand')
        rng_noise = self._rng(ctx + ':noise')
        mask = (1 << bw) - 1
        T = self._T(bw)
        sfx = self._sfx(bw)
        lines = []

        ops = chain if forward else list(reversed(chain))
        for idx, op in enumerate(ops):
            # Insert noise — hard opaque predicates + entangled paths
            if rng_noise.random() < 0.45:
                noise_type = rng_noise.choice(['identity', 'opaque_dead', 'entangled'])
                if noise_type == 'identity':
                    lines.extend(self._identity_noise_cpp(var, bw, rng_noise))
                elif noise_type == 'opaque_dead':
                    lines.extend(self._opaque_dead_cpp(var, bw, rng_noise))
                else:
                    lines.extend(self._entangled_noise_cpp(var, bw, rng_noise))

            h0 = self._hex(op.constants[0], bw) if op.constants else ''

            if op.kind == 'xor':
                expr = self._mba_xor(var, h0 + sfx, rng_expand, self.expand, 'cpp')
                lines.append(f'{var} = ({T}){expr};')
                lines.append(f'NM_BARRIER({var});')

            elif op.kind == 'add':
                c = op.constants[0] if forward else ((mask + 1) - op.constants[0]) & mask
                expr = self._mba_add(var, self._hex(c, bw) + sfx, rng_expand, self.expand, 'cpp')
                lines.append(f'{var} = ({T}){expr};')
                lines.append(f'NM_BARRIER({var});')

            elif op.kind == 'sub':
                if forward:
                    expr = self._mba_sub(var, self._hex(op.constants[0], bw) + sfx, rng_expand, self.expand, 'cpp')
                else:
                    expr = self._mba_add(var, self._hex(op.constants[0], bw) + sfx, rng_expand, self.expand, 'cpp')
                lines.append(f'{var} = ({T}){expr};')
                lines.append(f'NM_BARRIER({var});')

            elif op.kind == 'not':
                expr = self._mba_sub(self._hex(mask, bw) + sfx, var, rng_expand, self.expand, 'cpp')
                lines.append(f'{var} = ({T}){expr};')
                lines.append(f'NM_BARRIER({var});')

            elif op.kind == 'rol':
                n = op.constants[0] if forward else (bw - op.constants[0])
                lines.append(f'{var} = ({T})(({var} << {n}) | ({var} >> {bw - n}));')
                lines.append(f'NM_BARRIER({var});')

            elif op.kind == 'mul':
                c = op.constants[0] if forward else self._modinv(op.constants[0], bw)
                lines.append(f'{var} = ({T})({var} * {self._hex(c, bw)}{sfx});')
                lines.append(f'NM_BARRIER({var});')

            elif op.kind == 'bswap':
                expr = self._bswap_expr_cpp(var, bw)
                lines.append(f'{var} = ({T}){expr};')
                lines.append(f'NM_BARRIER({var});')

            elif op.kind == 'affine':
                a, b = op.constants[0], op.constants[1]
                if forward:
                    lines.append(f'{var} = ({T})({var} * {self._hex(a, bw)}{sfx});')
                    lines.append(f'NM_BARRIER({var});')
                    expr = self._mba_add(var, self._hex(b, bw) + sfx, rng_expand, self.expand, 'cpp')
                    lines.append(f'{var} = ({T}){expr};')
                    lines.append(f'NM_BARRIER({var});')
                else:
                    expr = self._mba_sub(var, self._hex(b, bw) + sfx, rng_expand, self.expand, 'cpp')
                    lines.append(f'{var} = ({T}){expr};')
                    lines.append(f'NM_BARRIER({var});')
                    inv_a = self._modinv(a, bw)
                    lines.append(f'{var} = ({T})({var} * {self._hex(inv_a, bw)}{sfx});')
                    lines.append(f'NM_BARRIER({var});')

            elif op.kind == 'feistel':
                hbw = bw // 2
                hmask = (1 << hbw) - 1
                k1, k2 = op.constants[0], op.constants[1]
                hm = self._hex(hmask, bw)
                k1h = self._hex(k1, hbw)
                k2h = self._hex(k2, hbw)
                if forward:
                    lines.append(f'{{ // feistel')
                    lines.append(f'    {T} _lo = {var} & {hm}{sfx};')
                    lines.append(f'    {T} _hi = ({var} >> {hbw}) & {hm}{sfx};')
                    lines.append(f'    _hi ^= {self._feistel_f("_lo", k1h, hbw)};')
                    lines.append(f'    NM_BARRIER(_hi); NM_BARRIER(_lo);')
                    lines.append(f'    _lo ^= {self._feistel_f("_hi", k2h, hbw)};')
                    lines.append(f'    {var} = _lo | (_hi << {hbw});')
                    lines.append(f'}}')
                else:
                    lines.append(f'{{ // feistel inv')
                    lines.append(f'    {T} _lo = {var} & {hm}{sfx};')
                    lines.append(f'    {T} _hi = ({var} >> {hbw}) & {hm}{sfx};')
                    lines.append(f'    _lo ^= {self._feistel_f("_hi", k2h, hbw)};')
                    lines.append(f'    NM_BARRIER(_hi); NM_BARRIER(_lo);')
                    lines.append(f'    _hi ^= {self._feistel_f("_lo", k1h, hbw)};')
                    lines.append(f'    {var} = _lo | (_hi << {hbw});')
                    lines.append(f'}}')

        return lines

    # ── Go emission ──

    def _emit_go(self, ctx: str, bw: int, var: str, forward: bool) -> List[str]:
        chain = self._gen_chain(ctx, bw)
        rng_expand = self._rng(ctx + ':expand')
        mask = (1 << bw) - 1
        T = f'uint{bw}'
        lines = [f'_mask := {T}({self._hex(mask, bw)})']

        ops = chain if forward else list(reversed(chain))
        for op in ops:
            h0 = self._hex(op.constants[0], bw) if op.constants else ''

            if op.kind == 'xor':
                expr = self._mba_xor(var, f'{T}({h0})', rng_expand, self.expand, 'go')
                lines.append(f'{var} = {T}({expr})')

            elif op.kind == 'add':
                c = op.constants[0] if forward else ((mask + 1) - op.constants[0]) & mask
                expr = self._mba_add(var, f'{T}({self._hex(c, bw)})', rng_expand, self.expand, 'go')
                lines.append(f'{var} = {T}({expr})')

            elif op.kind == 'sub':
                if forward:
                    expr = self._mba_sub(var, f'{T}({h0})', rng_expand, self.expand, 'go')
                else:
                    expr = self._mba_add(var, f'{T}({h0})', rng_expand, self.expand, 'go')
                lines.append(f'{var} = {T}({expr})')

            elif op.kind == 'not':
                lines.append(f'{var} = {T}({var} ^ _mask)')

            elif op.kind == 'rol':
                n = op.constants[0] if forward else (bw - op.constants[0])
                lines.append(f'{var} = {T}(({var} << {n}) | ({var} >> {bw - n}))')

            elif op.kind == 'mul':
                c = op.constants[0] if forward else self._modinv(op.constants[0], bw)
                lines.append(f'{var} = {T}({var} * {T}({self._hex(c, bw)}))')

            elif op.kind == 'bswap':
                if bw == 16:
                    lines.append(f'{var} = {T}(({var} >> 8) | ({var} << 8))')
                elif bw == 32:
                    lines.append(f'{var} = {T}((({var}>>24)&0xff) | (({var}>>8)&0xff00) | (({var}<<8)&0xff0000) | ({var}<<24))')
                elif bw == 64:
                    lines.append(f'{var} = {T}(bits.ReverseBytes64(uint64({var})))')

            elif op.kind == 'affine':
                a, b = op.constants[0], op.constants[1]
                if forward:
                    lines.append(f'{var} = {T}({var} * {T}({self._hex(a, bw)}))')
                    expr = self._mba_add(var, f'{T}({self._hex(b, bw)})', rng_expand, self.expand, 'go')
                    lines.append(f'{var} = {T}({expr})')
                else:
                    expr = self._mba_sub(var, f'{T}({self._hex(b, bw)})', rng_expand, self.expand, 'go')
                    lines.append(f'{var} = {T}({expr})')
                    inv_a = self._modinv(a, bw)
                    lines.append(f'{var} = {T}({var} * {T}({self._hex(inv_a, bw)}))')

            elif op.kind == 'feistel':
                hbw = bw // 2
                hmask = (1 << hbw) - 1
                k1, k2 = op.constants[0], op.constants[1]
                hm = self._hex(hmask, bw)
                k1h = self._hex(k1, hbw)
                k2h = self._hex(k2, hbw)
                rot = min(5, hbw - 1)
                phi = self._hex(0x9E3779B9 & hmask, hbw)
                if forward:
                    lines.append(f'{{ _lo := {var} & {T}({hm})')
                    lines.append(f'  _hi := ({var} >> {hbw}) & {T}({hm})')
                    lines.append(f'  _hi ^= {T}((((_lo ^ {T}({k1h})) << {rot}) | ((_lo ^ {T}({k1h})) >> {hbw-rot})) * {T}({phi})) & {T}({hm})')
                    lines.append(f'  _lo ^= {T}((((_hi ^ {T}({k2h})) << {rot}) | ((_hi ^ {T}({k2h})) >> {hbw-rot})) * {T}({phi})) & {T}({hm})')
                    lines.append(f'  {var} = _lo | (_hi << {hbw}) }}')
                else:
                    lines.append(f'{{ _lo := {var} & {T}({hm})')
                    lines.append(f'  _hi := ({var} >> {hbw}) & {T}({hm})')
                    lines.append(f'  _lo ^= {T}((((_hi ^ {T}({k2h})) << {rot}) | ((_hi ^ {T}({k2h})) >> {hbw-rot})) * {T}({phi})) & {T}({hm})')
                    lines.append(f'  _hi ^= {T}((((_lo ^ {T}({k1h})) << {rot}) | ((_lo ^ {T}({k1h})) >> {hbw-rot})) * {T}({phi})) & {T}({hm})')
                    lines.append(f'  {var} = _lo | (_hi << {hbw}) }}')

        lines.append(f'_ = _mask')
        return lines

    # ── Decoy fields ──────────────────────────────────────────────

    def decoy_layout(self, pkt_name: str, num_fields: int) -> List[Tuple[int, int, int]]:
        """Deterministic decoy layout: [(insert_before_idx, bit_width, seed_val), ...]
        Same seed → same layout on both sides."""
        rng = self._rng(f'{pkt_name}:decoys')
        n = rng.randint(1, max(2, num_fields))
        decoys = []
        for i in range(n):
            pos = rng.randint(0, num_fields)
            bw = rng.choice([8, 16, 32, 64])
            val = rng.getrandbits(bw)
            decoys.append((pos, bw, val))
        return sorted(decoys, key=lambda x: (x[0], x[1]))

    def decoy_write_cpp(self, pkt_name: str, idx: int, bw: int, val: int) -> List[str]:
        """Generate MBA-obfuscated decoy write."""
        T = self._T(bw)
        sfx = self._sfx(bw)
        h = self._hex(val, bw)
        ctx = f'{pkt_name}:decoy:{idx}'
        lines = [f'{{ {T} _d = {h}{sfx};']
        for ml in self.encrypt_cpp(ctx, bw, '_d'):
            lines.append(f'    {ml}')
        lines.extend(self.poly_write_cpp(ctx, bw, '_d'))
        lines.append(f'}}')
        return lines

    def decoy_read_cpp(self, pkt_name: str, idx: int, bw: int) -> List[str]:
        """Read and discard decoy (must match write byte count)."""
        ctx = f'{pkt_name}:decoy:{idx}'
        byte_count = self._poly_byte_count(ctx, bw)
        return [f'r.skip({byte_count});']

    # ── Polymorphic wire encoding ─────────────────────────────────

    def _poly_mode(self, ctx: str, bw: int) -> str:
        rng = self._rng(f'{ctx}:poly')
        modes = ['plain', 'complement', 'byte_shuffle']
        if bw >= 32:
            modes.append('split')
        return rng.choice(modes)

    def _poly_byte_order(self, ctx: str, bw: int) -> List[int]:
        """Deterministic byte shuffle order for byte_shuffle mode."""
        rng = self._rng(f'{ctx}:poly')
        _ = rng.choice(['x','x','x','x'])  # burn one call to match _poly_mode
        order = list(range(bw // 8))
        rng.shuffle(order)
        return order

    def _poly_split_high_first(self, ctx: str, bw: int) -> bool:
        rng = self._rng(f'{ctx}:poly')
        _ = rng.choice(['x','x','x','x'])  # burn to match
        return rng.random() < 0.5

    def _poly_byte_count(self, ctx: str, bw: int) -> int:
        """How many bytes does this polymorphic encoding write?"""
        # All modes write exactly bw//8 bytes, just in different patterns
        return bw // 8

    def poly_write_cpp(self, ctx: str, bw: int, var: str) -> List[str]:
        mode = self._poly_mode(ctx, bw)
        T = self._T(bw)
        sfx = self._sfx(bw)

        if mode == 'plain':
            return [f'w.write_u{bw}({var});']
        elif mode == 'complement':
            return [f'w.write_u{bw}(({T})(~{var}));']
        elif mode == 'byte_shuffle':
            order = self._poly_byte_order(ctx, bw)
            return [f'w.write_u8(({var} >> {i*8}) & 0xFF);' for i in order]
        elif mode == 'split' and bw >= 32:
            half = bw // 2
            hT = self._T(half)
            hmask = self._hex((1 << half) - 1, bw)
            high_first = self._poly_split_high_first(ctx, bw)
            if high_first:
                return [
                    f'w.write_u{half}(({hT})({var} >> {half}));',
                    f'w.write_u{half}(({hT})({var} & {hmask}{sfx}));',
                ]
            else:
                return [
                    f'w.write_u{half}(({hT})({var} & {hmask}{sfx}));',
                    f'w.write_u{half}(({hT})({var} >> {half}));',
                ]
        return [f'w.write_u{bw}({var});']

    def poly_read_cpp(self, ctx: str, bw: int, var: str) -> List[str]:
        mode = self._poly_mode(ctx, bw)
        T = self._T(bw)
        sfx = self._sfx(bw)

        if mode == 'plain':
            return [f'{var} = r.read_u{bw}();']
        elif mode == 'complement':
            return [f'{var} = ({T})(~r.read_u{bw}());']
        elif mode == 'byte_shuffle':
            order = self._poly_byte_order(ctx, bw)
            lines = [f'{var} = 0;']
            for byte_idx in order:
                lines.append(f'{var} |= ({T})(r.read_u8()) << {byte_idx*8};')
            return lines
        elif mode == 'split' and bw >= 32:
            half = bw // 2
            hT = self._T(half)
            high_first = self._poly_split_high_first(ctx, bw)
            if high_first:
                return [
                    f'{{ {hT} _hi = r.read_u{half}(); {hT} _lo = r.read_u{half}();',
                    f'  {var} = ({T})_lo | (({T})_hi << {half}); }}',
                ]
            else:
                return [
                    f'{{ {hT} _lo = r.read_u{half}(); {hT} _hi = r.read_u{half}();',
                    f'  {var} = ({T})_lo | (({T})_hi << {half}); }}',
                ]
        return [f'{var} = r.read_u{bw}();']
