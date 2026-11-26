"""
C++ nostd emitter — single-allocation, no STL, no CRT dependency.

All variable-length data (strings, slices, optionals) lives in one Arena.
Arena size is randomized (seed-based) to avoid allocation fingerprinting.
User provides alloc/free function pointers (VirtualAlloc, HeapAlloc, malloc — whatever).
"""

import os
from typing import Dict, List

from ..ast_nodes import (
    Program, Packet, Field, DataType, Enum, EnumValue,
    TypeAlias, Import, Direction,
)
from .protocol import ProtocolLayout
from .mba import MBAEngine

# -- type maps --

CPP_TYPES = {
    'u8': 'uint8_t', 'u16': 'uint16_t', 'u32': 'uint32_t', 'u64': 'uint64_t',
    'i8': 'int8_t', 'i16': 'int16_t', 'i32': 'int32_t', 'i64': 'int64_t',
    'f32': 'float', 'f64': 'double',
    'bool': 'bool', 'string': 'StrView',
}

# nostd: string → StrView, []T → Span<T>, ?T → T*
NOSTD_WRITE = {
    'u8': 'write_u8', 'u16': 'write_u16', 'u32': 'write_u32', 'u64': 'write_u64',
    'i8': 'write_i8', 'i16': 'write_i16', 'i32': 'write_i32', 'i64': 'write_i64',
    'f32': 'write_f32', 'f64': 'write_f64',
    'bool': 'write_bool', 'string': 'write_str',
}

NOSTD_READ = {
    'u8': 'read_u8', 'u16': 'read_u16', 'u32': 'read_u32', 'u64': 'read_u64',
    'i8': 'read_i8', 'i16': 'read_i16', 'i32': 'read_i32', 'i64': 'read_i64',
    'f32': 'read_f32', 'f64': 'read_f64',
    'bool': 'read_bool', 'string': 'read_str',
}


class CppNostdGenerator:
    def __init__(self, output_dir: str, layout: ProtocolLayout, session_rotation: bool = False,
                 mba: MBAEngine = None):
        self.output_dir = output_dir
        self.layout = layout
        self.session_rotation = session_rotation
        self.mba = mba
        self.enums: Dict[str, Enum] = {}
        self.packets: Dict[str, Packet] = {}
        self.aliases: Dict[str, DataType] = {}
        self.generic_instances: Dict[tuple, str] = {}

    def generate(self, program: Program):
        self._collect(program.declarations)
        self._collect_generic_usages()
        code = self._build()
        os.makedirs(self.output_dir, exist_ok=True)
        with open(os.path.join(self.output_dir, 'protocol_nostd.hpp'), 'w', encoding='utf-8') as f:
            f.write(code)

    # -- collection --

    def _collect(self, declarations):
        for d in declarations:
            if isinstance(d, Enum):
                self.enums[d.name] = d
            elif isinstance(d, Packet):
                self.packets[d.name] = d
            elif isinstance(d, TypeAlias):
                self.aliases[d.name] = d.aliased_type
            elif isinstance(d, Import):
                self._collect(d.imported_declarations)

    def _collect_generic_usages(self):
        for packet in list(self.packets.values()):
            if packet.generic_params:
                continue
            for f in packet.fields:
                if f.generic_args and f.data_type.name in self.packets:
                    gp = self.packets[f.data_type.name]
                    if gp.generic_params:
                        args = tuple(a.name for a in f.generic_args)
                        key = (f.data_type.name, args)
                        if key not in self.generic_instances:
                            self.generic_instances[key] = f.data_type.name + '_' + '_'.join(
                                CPP_TYPES.get(a, a) for a in args
                            ).replace(' ', '')

    def _resolve_base(self, t):
        seen = set()
        while t in self.aliases and t not in seen:
            seen.add(t)
            t = self.aliases[t].name
        return t

    def _nostd_type(self, dt: DataType, generic_args=None):
        base = self._resolve_base(dt.name)
        cpp = CPP_TYPES.get(base, dt.name)
        if generic_args and dt.name in self.packets:
            key = (dt.name, tuple(a.name for a in generic_args))
            if key in self.generic_instances:
                cpp = self.generic_instances[key]
        if dt.is_array:
            elem = CPP_TYPES.get(base, dt.name)
            if dt.array_size is not None:
                return f'{elem}[{dt.array_size}]', True  # C-array, needs special decl
            return f'Span<{elem}>', False
        if dt.is_optional:
            return f'{cpp}*', False
        return cpp, False

    def _nostd_type_str(self, dt, generic_args=None):
        t, is_carray = self._nostd_type(dt, generic_args)
        return t

    def _is_primitive(self, t):
        return self._resolve_base(t) in CPP_TYPES

    def _is_enum(self, t):
        return t in self.enums

    def _enum_underlying(self, t):
        return self._resolve_base(self.enums[t].type)

    # -- build --

    def _build(self):
        L = [self._preamble(), self._arena(), self._writer(), self._reader(),
             self._opcodes(), self._enum_defs()]
        for p in self.packets.values():
            if not p.generic_params:
                L.append(f'struct {p.name};')
        L.append('')
        L.append(self._generic_instances())
        L.append(self._packet_defs())
        L.append(self._dispatch())
        L.append(self._traits())
        L.append('\n} // namespace nemesis')
        L.append('#endif // NEMESIS_PROTOCOL_NOSTD_HPP')
        return '\n'.join(L)

    # -- preamble --

    def _preamble(self):
        return '''\
// Code generated by nemesis codegen (nostd). DO NOT EDIT.
// No STL. No CRT. Single allocation. Pluggable allocator.
// All write/read are __forceinline free functions. Structs are plain POD.
#ifndef NEMESIS_PROTOCOL_NOSTD_HPP
#define NEMESIS_PROTOCOL_NOSTD_HPP

#include <cstdint>

#ifdef _MSC_VER
  #define NM_INLINE __forceinline static
#else
  #define NM_INLINE __attribute__((always_inline)) static inline
#endif

namespace nemesis {

// ---- Compiler barrier: prevents optimizer from simplifying MBA expressions ----
// Zero runtime cost on GCC/Clang (empty asm, just a hint to the optimizer).
// On MSVC: volatile store-load cycle (tiny cost, but optimizer can't see through it).
#ifdef _MSC_VER
  #define NM_BARRIER(x) do { volatile decltype(x) _nmb = (x); (x) = _nmb; } while(0)
#else
  #define NM_BARRIER(x) __asm__ volatile("" : "+r"(x) : : "memory")
#endif

// ---- Pluggable allocator ----
using AllocFn = void*(*)(uint32_t size);
using FreeFn  = void(*)(void* ptr);

// ---- Span<T> (non-owning view, POD) ----
template<typename T>
struct Span {
    T*       ptr;
    uint32_t len;
};

// ---- StrView (non-owning string, POD) ----
struct StrView {
    const char* ptr;
    uint32_t    len;
};
'''

    # -- arena --

    def _arena(self):
        return '''\
// ---- Arena (single-alloc bump allocator) ----
class Arena {
    uint8_t* buf_;
    uint32_t cap_;
    uint32_t pos_ = 0;
    FreeFn   free_;

public:
    Arena(uint32_t cap, AllocFn alloc_fn, FreeFn free_fn)
        : cap_(cap), free_(free_fn) {
        buf_ = static_cast<uint8_t*>(alloc_fn(cap));
    }
    ~Arena() { if (buf_) free_(buf_); }

    Arena(const Arena&) = delete;
    Arena& operator=(const Arena&) = delete;
    Arena(Arena&& o) : buf_(o.buf_), cap_(o.cap_), pos_(o.pos_), free_(o.free_) {
        o.buf_ = nullptr;
    }

    void* alloc(uint32_t size, uint32_t align = 1) {
        uint32_t a = (pos_ + align - 1) & ~(align - 1);
        pos_ = a + size;
        return buf_ + a;
    }

    template<typename T> T* alloc_one() {
        return static_cast<T*>(alloc(sizeof(T), alignof(T)));
    }

    template<typename T> Span<T> alloc_span(uint32_t count) {
        auto* p = static_cast<T*>(alloc(sizeof(T) * count, alignof(T)));
        return {p, count};
    }

    StrView alloc_str(const uint8_t* src, uint32_t n) {
        auto* p = static_cast<char*>(alloc(n, 1));
        for (uint32_t i = 0; i < n; i++) p[i] = static_cast<char>(src[i]);
        return {p, n};
    }

    uint8_t* raw()      const { return buf_; }
    uint32_t used()     const { return pos_; }
    uint32_t capacity() const { return cap_; }

    // Randomized arena size: min_needed + seed-derived pad
    static uint32_t calc_size(uint32_t min_needed, uint32_t seed) {
        uint32_t h = (seed ^ min_needed) * 2654435761u; // fibonacci hash
        uint32_t pad = h % 64;                          // 0..63 extra bytes
        return min_needed + pad;
    }
};
'''

    # -- writer --

    def _writer(self):
        return '''\
// ---- BufWriter (writes into raw buffer) ----
class BufWriter {
    uint8_t* buf_;
    uint32_t cap_;
    uint32_t pos_ = 0;

public:
    BufWriter(uint8_t* buf, uint32_t cap) : buf_(buf), cap_(cap) {}

    const uint8_t* data() const { return buf_; }
    uint32_t size() const { return pos_; }

    void write_u8(uint8_t v)   { buf_[pos_++] = v; }
    void write_u16(uint16_t v) { buf_[pos_] = v & 0xFF; buf_[pos_+1] = (v>>8)&0xFF; pos_ += 2; }
    void write_u32(uint32_t v) {
        for (int i = 0; i < 4; i++) buf_[pos_++] = (v >> (i*8)) & 0xFF;
    }
    void write_u64(uint64_t v) {
        for (int i = 0; i < 8; i++) buf_[pos_++] = (v >> (i*8)) & 0xFF;
    }
    void write_i8(int8_t v)    { write_u8(static_cast<uint8_t>(v)); }
    void write_i16(int16_t v)  { write_u16(static_cast<uint16_t>(v)); }
    void write_i32(int32_t v)  { write_u32(static_cast<uint32_t>(v)); }
    void write_i64(int64_t v)  { write_u64(static_cast<uint64_t>(v)); }
    void write_f32(float v) {
        uint32_t b; __builtin_memcpy(&b, &v, 4); write_u32(b);
    }
    void write_f64(double v) {
        uint64_t b; __builtin_memcpy(&b, &v, 8); write_u64(b);
    }
    void write_bool(bool v)    { write_u8(v ? 1 : 0); }
    void write_str(StrView s) {
        write_u32(s.len);
        for (uint32_t i = 0; i < s.len; i++) buf_[pos_++] = static_cast<uint8_t>(s.ptr[i]);
    }
    void write_pad(uint32_t n) {
        for (uint32_t i = 0; i < n; i++) buf_[pos_++] = 0;
    }
};
'''

    # -- reader --

    def _reader(self):
        return '''\
// ---- BufReader (reads from buffer, allocs into arena) ----
class BufReader {
    const uint8_t* data_;
    uint32_t size_;
    uint32_t pos_ = 0;
    Arena&   arena_;

public:
    BufReader(const uint8_t* data, uint32_t size, Arena& arena)
        : data_(data), size_(size), arena_(arena) {}

    uint32_t remaining() const { return size_ - pos_; }
    void skip(uint32_t n) { pos_ += n; }

    uint8_t  read_u8()  { return data_[pos_++]; }
    uint16_t read_u16() {
        uint16_t v = data_[pos_] | (static_cast<uint16_t>(data_[pos_+1]) << 8);
        pos_ += 2; return v;
    }
    uint32_t read_u32() {
        uint32_t v = 0;
        for (int i = 0; i < 4; i++) v |= static_cast<uint32_t>(data_[pos_+i]) << (i*8);
        pos_ += 4; return v;
    }
    uint64_t read_u64() {
        uint64_t v = 0;
        for (int i = 0; i < 8; i++) v |= static_cast<uint64_t>(data_[pos_+i]) << (i*8);
        pos_ += 8; return v;
    }
    int8_t   read_i8()  { return static_cast<int8_t>(read_u8()); }
    int16_t  read_i16() { return static_cast<int16_t>(read_u16()); }
    int32_t  read_i32() { return static_cast<int32_t>(read_u32()); }
    int64_t  read_i64() { return static_cast<int64_t>(read_u64()); }
    float    read_f32() { uint32_t b = read_u32(); float v; __builtin_memcpy(&v, &b, 4); return v; }
    double   read_f64() { uint64_t b = read_u64(); double v; __builtin_memcpy(&v, &b, 8); return v; }
    bool     read_bool(){ return read_u8() != 0; }
    StrView  read_str() {
        uint32_t n = read_u32();
        StrView sv = arena_.alloc_str(data_ + pos_, n);
        pos_ += n;
        return sv;
    }

    // Allocate a span in arena and read elements into it
    template<typename T, typename ReadElem>
    Span<T> read_span(ReadElem fn) {
        uint32_t n = read_u32();
        Span<T> s = arena_.alloc_span<T>(n);
        for (uint32_t i = 0; i < n; i++) s.ptr[i] = fn(*this);
        return s;
    }

    Arena& arena() { return arena_; }
};
'''

    # -- opcodes --

    def _opcodes(self):
        lines = ['// ---- Opcodes ----', '']
        lines.append('enum class Opcode : uint16_t {')
        for name, op in sorted(self.layout.opcodes.items(), key=lambda x: x[1]):
            lines.append(f'    {name} = {op},')
        lines.append('};')
        lines.append('')
        return '\n'.join(lines)

    # -- enums --

    def _enum_defs(self):
        lines = ['// ---- Enums ----', '']
        for enum in self.enums.values():
            ul = CPP_TYPES.get(self._resolve_base(enum.type), 'uint32_t')
            lines.append(f'enum class {enum.name} : {ul} {{')
            for val in enum.values:
                lines.append(f'    {val.name} = {val.value},')
            lines.append('};')
            lines.append('')
        return '\n'.join(lines)

    # -- generic instances --

    def _generic_instances(self):
        lines = []
        for (pkt_name, arg_names), concrete_name in self.generic_instances.items():
            gp = self.packets[pkt_name]
            tmap = dict(zip(gp.generic_params, arg_names))
            fields = []
            for f in gp.fields:
                resolved = tmap.get(f.data_type.name, f.data_type.name)
                fields.append(Field(f.name, DataType(resolved, f.data_type.is_array,
                              f.data_type.array_size, f.data_type.is_optional), [], f.default_value, f.bit_size))
            pkt = Packet(concrete_name, fields, [], gp.parent, Direction.INTERNAL)
            self.layout.field_orders[concrete_name] = list(fields)
            self.layout.padding[concrete_name] = [0] * len(fields)
            lines.extend(self._gen_struct(pkt))
            lines.append('')
        return '\n'.join(lines)

    # -- packets --

    def _packet_defs(self):
        lines = ['// ---- Packets ----', '']
        for p in self.packets.values():
            if p.generic_params:
                continue
            lines.extend(self._gen_struct(p))
            lines.append('')
        return '\n'.join(lines)

    def _gen_struct(self, pkt):
        N = pkt.name
        lines = [f'struct {N} {{']
        for f in pkt.fields:
            t, is_carray = self._nostd_type(f.data_type, f.generic_args or None)
            if is_carray:
                elem_base = self._resolve_base(f.data_type.name)
                elem = CPP_TYPES.get(elem_base, f.data_type.name)
                lines.append(f'    {elem} {f.name}[{f.data_type.array_size}];')
            else:
                lines.append(f'    {t} {f.name};')
        lines.append('};')
        lines.append('')
        # write — free function, __forceinline
        lines.extend(self._gen_write(pkt))
        lines.append('')
        # read — free function, __forceinline
        lines.extend(self._gen_read(pkt))
        return lines

    def _gen_write(self, pkt):
        N = pkt.name
        I = '    '  # indent inside function
        lines = [f'NM_INLINE void {N}_write(const {N}& p, BufWriter& w) {{']

        wf, pads = self.layout.wire_fields(pkt.name)

        # Build decoy schedule
        decoy_schedule = {}
        if self.mba:
            decoys = self.mba.decoy_layout(pkt.name, len(wf))
            for di, (pos, bw, val) in enumerate(decoys):
                decoy_schedule.setdefault(pos, []).append((di, bw, val))

        for i, f in enumerate(wf):
            # Decoys BEFORE this field position
            for di, bw, val in decoy_schedule.get(i, []):
                for dl in self.mba.decoy_write_cpp(pkt.name, di, bw, val):
                    lines.append(f'{I}{dl}')
            pad = pads[i] if i < len(pads) else 0
            if pad > 0:
                lines.append(f'{I}w.write_pad({pad});')
            lines.extend(self._write_field(f, I, pkt.name))

        # Trailing decoys (position == num_fields)
        for di, bw, val in decoy_schedule.get(len(wf), []):
            for dl in self.mba.decoy_write_cpp(pkt.name, di, bw, val):
                lines.append(f'{I}{dl}')

        lines.append('}')
        return lines

    def _gen_read(self, pkt):
        N = pkt.name
        I = '    '
        lines = [f'NM_INLINE void {N}_read({N}& p, BufReader& r) {{']

        wf, pads = self.layout.wire_fields(pkt.name)

        decoy_schedule = {}
        if self.mba:
            decoys = self.mba.decoy_layout(pkt.name, len(wf))
            for di, (pos, bw, val) in enumerate(decoys):
                decoy_schedule.setdefault(pos, []).append((di, bw, val))

        for i, f in enumerate(wf):
            for di, bw, val in decoy_schedule.get(i, []):
                for dl in self.mba.decoy_read_cpp(pkt.name, di, bw):
                    lines.append(f'{I}{dl}')
            pad = pads[i] if i < len(pads) else 0
            if pad > 0:
                lines.append(f'{I}r.skip({pad});')
            lines.extend(self._read_field(f, I, pkt.name))

        for di, bw, val in decoy_schedule.get(len(wf), []):
            for dl in self.mba.decoy_read_cpp(pkt.name, di, bw):
                lines.append(f'{I}{dl}')

        lines.append('}')
        return lines

    # -- write helpers --

    def _write_field(self, f, indent, pkt_name=''):
        # Resolve generic instantiation: Point<f64, i32> → Point_double_int32_t
        dt = f.data_type
        if f.generic_args and dt.name in self.packets:
            key = (dt.name, tuple(a.name for a in f.generic_args))
            if key in self.generic_instances:
                dt = DataType(self.generic_instances[key], dt.is_array, dt.array_size, dt.is_optional)
        return self._write_val(dt, f'p.{f.name}', indent, pkt_name, f.name)

    def _write_val(self, dt, acc, indent, pkt_name='', field_name=''):
        base = self._resolve_base(dt.name)

        if dt.is_optional:
            inner = DataType(dt.name, dt.is_array, dt.array_size, is_optional=False)
            lines = [f'{indent}w.write_bool({acc} != nullptr);']
            lines.append(f'{indent}if ({acc} != nullptr) {{')
            lines.extend(self._write_val(inner, f'(*{acc})', indent + '    ', pkt_name, field_name))
            lines.append(f'{indent}}}')
            return lines

        if dt.is_array and dt.array_size is None:
            elem = DataType(dt.name)
            lines = [f'{indent}w.write_u32({acc}.len);']
            lines.append(f'{indent}for (uint32_t _i = 0; _i < {acc}.len; _i++) {{')
            lines.extend(self._write_val(elem, f'{acc}.ptr[_i]', indent + '    ', pkt_name, field_name + '[]'))
            lines.append(f'{indent}}}')
            return lines

        if dt.is_array and dt.array_size is not None:
            elem = DataType(dt.name)
            lines = [f'{indent}for (uint32_t _i = 0; _i < {dt.array_size}; _i++) {{']
            lines.extend(self._write_val(elem, f'{acc}[_i]', indent + '    ', pkt_name, field_name + '[]'))
            lines.append(f'{indent}}}')
            return lines

        if self._is_enum(dt.name):
            ul = self._enum_underlying(dt.name)
            bw = self.mba.type_bit_width(ul) if self.mba else 0
            if bw:
                ctx = self.mba.field_ctx(pkt_name, field_name)
                T = CPP_TYPES[ul]
                lines = [f'{indent}{{ {T} _v = static_cast<{T}>({acc});']
                for ml in self.mba.encrypt_cpp(ctx, bw):
                    lines.append(f'{indent}    {ml}')
                lines.append(f'{indent}    w.{NOSTD_WRITE[ul]}(_v);')
                lines.append(f'{indent}}}')
                return lines
            return [f'{indent}w.{NOSTD_WRITE[ul]}(static_cast<{CPP_TYPES[ul]}>({acc}));']

        if base in NOSTD_WRITE:
            bw = self.mba.type_bit_width(base) if self.mba else 0
            if bw and base != 'string':
                ctx = self.mba.field_ctx(pkt_name, field_name)
                T = CPP_TYPES[base]
                is_float = base in ('f32', 'f64')
                int_bw = 32 if base == 'f32' else (64 if base == 'f64' else bw)
                int_T = 'uint32_t' if base == 'f32' else ('uint64_t' if base == 'f64' else T)
                lines = [f'{indent}{{']
                if is_float:
                    lines.append(f'{indent}    {int_T} _v; __builtin_memcpy(&_v, &{acc}, sizeof(_v));')
                elif base == 'bool':
                    lines.append(f'{indent}    uint8_t _v = {acc} ? 1 : 0;')
                else:
                    lines.append(f'{indent}    {T} _v = {acc};')
                for ml in self.mba.encrypt_cpp(ctx, bw):
                    lines.append(f'{indent}    {ml}')
                # Polymorphic wire encoding
                for pl in self.mba.poly_write_cpp(ctx, int_bw, '_v'):
                    lines.append(f'{indent}    {pl}')
                lines.append(f'{indent}}}')
                return lines
            return [f'{indent}w.{NOSTD_WRITE[base]}({acc});']

        # Nested struct → free function call
        type_name = dt.name
        return [f'{indent}{type_name}_write({acc}, w);']

    # -- read helpers --

    def _read_field(self, f, indent, pkt_name=''):
        dt = f.data_type
        if f.generic_args and dt.name in self.packets:
            key = (dt.name, tuple(a.name for a in f.generic_args))
            if key in self.generic_instances:
                dt = DataType(self.generic_instances[key], dt.is_array, dt.array_size, dt.is_optional)
        return self._read_val(dt, f'p.{f.name}', indent, pkt_name, f.name)

    def _read_val(self, dt, acc, indent, pkt_name='', field_name=''):
        base = self._resolve_base(dt.name)

        if dt.is_optional:
            inner = DataType(dt.name, dt.is_array, dt.array_size, is_optional=False)
            inner_type = self._nostd_type_str(inner)
            lines = [f'{indent}if (r.read_bool()) {{']
            lines.append(f'{indent}    {acc} = r.arena().alloc_one<{inner_type}>();')
            lines.extend(self._read_val(inner, f'(*{acc})', indent + '    ', pkt_name, field_name))
            lines.append(f'{indent}}}')
            return lines

        if dt.is_array and dt.array_size is None:
            elem = DataType(dt.name)
            elem_type = CPP_TYPES.get(self._resolve_base(dt.name), dt.name)
            if base in NOSTD_READ:
                ctx = self.mba.field_ctx(pkt_name, field_name + '[]') if self.mba else ''
                bw = self.mba.type_bit_width(base) if self.mba else 0
                lines = [f'{indent}{{']
                lines.append(f'{indent}    uint32_t _n = r.read_u32();')
                lines.append(f'{indent}    {acc} = r.arena().alloc_span<{elem_type}>(_n);')
                if bw and base not in ('string', 'bool'):
                    lines.append(f'{indent}    for (uint32_t _i = 0; _i < _n; _i++) {{')
                    lines.append(f'{indent}        {elem_type} _v = r.{NOSTD_READ[base]}();')
                    for ml in self.mba.decrypt_cpp(ctx, bw):
                        lines.append(f'{indent}        {ml}')
                    lines.append(f'{indent}        {acc}.ptr[_i] = _v;')
                    lines.append(f'{indent}    }}')
                else:
                    lines.append(f'{indent}    for (uint32_t _i = 0; _i < _n; _i++) {acc}.ptr[_i] = r.{NOSTD_READ[base]}();')
                lines.append(f'{indent}}}')
                return lines
            else:
                lines = [f'{indent}{{']
                lines.append(f'{indent}    uint32_t _n = r.read_u32();')
                lines.append(f'{indent}    {acc} = r.arena().alloc_span<{elem_type}>(_n);')
                lines.append(f'{indent}    for (uint32_t _i = 0; _i < _n; _i++) {acc}.ptr[_i].read(r);')
                lines.append(f'{indent}}}')
                return lines

        if dt.is_array and dt.array_size is not None:
            elem = DataType(dt.name)
            lines = [f'{indent}for (uint32_t _i = 0; _i < {dt.array_size}; _i++) {{']
            lines.extend(self._read_val(elem, f'{acc}[_i]', indent + '    ', pkt_name, field_name + '[]'))
            lines.append(f'{indent}}}')
            return lines

        if self._is_enum(dt.name):
            ul = self._enum_underlying(dt.name)
            bw = self.mba.type_bit_width(ul) if self.mba else 0
            if bw:
                ctx = self.mba.field_ctx(pkt_name, field_name)
                T = CPP_TYPES[ul]
                lines = [f'{indent}{{ {T} _v = r.{NOSTD_READ[ul]}();']
                for ml in self.mba.decrypt_cpp(ctx, bw):
                    lines.append(f'{indent}    {ml}')
                lines.append(f'{indent}    {acc} = static_cast<{dt.name}>(_v);')
                lines.append(f'{indent}}}')
                return lines
            return [f'{indent}{acc} = static_cast<{dt.name}>(r.{NOSTD_READ[ul]}());']

        if base in NOSTD_READ:
            bw = self.mba.type_bit_width(base) if self.mba else 0
            if bw and base != 'string':
                ctx = self.mba.field_ctx(pkt_name, field_name)
                T = CPP_TYPES[base]
                is_float = base in ('f32', 'f64')
                int_bw = 32 if base == 'f32' else (64 if base == 'f64' else bw)
                int_T = 'uint32_t' if base == 'f32' else ('uint64_t' if base == 'f64' else T)
                lines = [f'{indent}{{']
                lines.append(f'{indent}    {int_T} _v;')
                # Polymorphic wire decoding
                for pl in self.mba.poly_read_cpp(ctx, int_bw, '_v'):
                    lines.append(f'{indent}    {pl}')
                for ml in self.mba.decrypt_cpp(ctx, bw):
                    lines.append(f'{indent}    {ml}')
                if is_float:
                    lines.append(f'{indent}    __builtin_memcpy(&{acc}, &_v, sizeof(_v));')
                elif base == 'bool':
                    lines.append(f'{indent}    {acc} = _v != 0;')
                else:
                    lines.append(f'{indent}    {acc} = _v;')
                lines.append(f'{indent}}}')
                return lines
            return [f'{indent}{acc} = r.{NOSTD_READ[base]}();']

        # Nested struct → free function call
        type_name = dt.name
        return [f'{indent}{type_name}_read({acc}, r);']

    # -- dispatch --

    def _dispatch(self):
        lines = ['// ---- Dispatch ----', '']
        srv, cli = [], []
        for p in self.packets.values():
            if p.generic_params or p.direction == Direction.INTERNAL:
                continue
            if p.name not in self.layout.opcodes:
                continue
            if p.direction in (Direction.CLIENT, Direction.BOTH):
                srv.append(p)
            if p.direction in (Direction.SERVER, Direction.BOTH):
                cli.append(p)

        lines.extend(self._gen_dispatch('dispatch_server', 'server_handler_t', srv))
        lines.append('')
        lines.extend(self._gen_dispatch('dispatch_client', 'client_handler_t', cli))
        return '\n'.join(lines)

    def _gen_dispatch(self, fname, htype, packets):
        # Callback type: void(*)(T&, void* ctx)
        lines = [f'struct {htype} {{']
        for p in packets:
            lines.append(f'    void (*on_{p.name})({p.name}&, void* ctx) = nullptr;')
        lines.append(f'    void* ctx = nullptr;')
        lines.append('};')
        lines.append('')

        if self.session_rotation:
            lines.append(f'inline void {fname}(uint16_t opcode, uint16_t session_seed, BufReader& r, {htype}& h) {{')
            lines.append('    opcode ^= session_seed;')
        else:
            lines.append(f'inline void {fname}(uint16_t opcode, BufReader& r, {htype}& h) {{')
        lines.append('    switch (static_cast<Opcode>(opcode)) {')
        for p in packets:
            lines.append(f'    case Opcode::{p.name}: {{')
            lines.append(f'        {p.name} pkt{{}};')
            lines.append(f'        {p.name}_read(pkt, r);')
            lines.append(f'        if (h.on_{p.name}) h.on_{p.name}(pkt, h.ctx);')
            lines.append(f'        break;')
            lines.append(f'    }}')
        lines.append('    default: break;')
        lines.append('    }')
        lines.append('}')
        return lines

    # -- compile-time traits + helpers --

    def _traits(self):
        lines = ['', '// ---- Compile-time traits & helpers ----', '']

        # Base trait template
        lines.append('template<typename T> struct nm_traits;')
        lines.append('')

        # Specializations for each wire packet
        for p in self.packets.values():
            if p.generic_params or p.direction == Direction.INTERNAL:
                continue
            if p.name not in self.layout.opcodes:
                continue
            N = p.name
            lines.append(f'template<> struct nm_traits<{N}> {{')
            lines.append(f'    static constexpr Opcode opcode = Opcode::{N};')
            lines.append(f'    static constexpr uint16_t opcode_raw = {self.layout.opcodes[N]};')
            lines.append(f'    NM_INLINE void write(const {N}& p, BufWriter& w) {{ {N}_write(p, w); }}')
            lines.append(f'    NM_INLINE void read({N}& p, BufReader& r) {{ {N}_read(p, r); }}')
            lines.append(f'}};')

        # Also add traits for @internal packets (no opcode, but write/read exist)
        for p in self.packets.values():
            if p.generic_params:
                continue
            if p.direction != Direction.INTERNAL:
                continue
            N = p.name
            lines.append(f'template<> struct nm_traits<{N}> {{')
            lines.append(f'    NM_INLINE void write(const {N}& p, BufWriter& w) {{ {N}_write(p, w); }}')
            lines.append(f'    NM_INLINE void read({N}& p, BufReader& r) {{ {N}_read(p, r); }}')
            lines.append(f'}};')

        lines.append('')

        # Helper: serialize to buffer, returns bytes written
        lines.append('''\
// nm_serialize: serialize packet into buffer, returns byte count
template<typename T>
NM_INLINE uint32_t nm_serialize(const T& pkt, uint8_t* buf, uint32_t cap) {
    BufWriter w(buf, cap);
    nm_traits<T>{}.write(pkt, w);
    return w.size();
}

// nm_deserialize: deserialize packet from buffer using arena
template<typename T>
NM_INLINE void nm_deserialize(T& pkt, const uint8_t* data, uint32_t len, Arena& arena) {
    BufReader r(data, len, arena);
    nm_traits<T>{}.read(pkt, r);
}

// nm_opcode: compile-time opcode for a packet type
template<typename T>
inline constexpr uint16_t nm_opcode = nm_traits<T>::opcode_raw;
''')
        return '\n'.join(lines)
