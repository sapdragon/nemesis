"""
C++ code emitter (header-only).

Generates protocol.hpp with:
  - ByteWriter / ByteReader
  - Opcodes
  - Enum types
  - Packet structs + write(ByteWriter&) / read(ByteReader&)
  - Dispatch tables (per-side)
  - Session rotation support (optional)
"""

import os
from typing import Dict, List

from ..ast_nodes import (
    Program, Packet, Field, DataType, Enum, EnumValue,
    TypeAlias, Import, Direction,
)
from .protocol import ProtocolLayout

# ---------------------------------------------------------------------------
# Type mapping
# ---------------------------------------------------------------------------

CPP_TYPES = {
    'u8': 'uint8_t', 'u16': 'uint16_t', 'u32': 'uint32_t', 'u64': 'uint64_t',
    'i8': 'int8_t', 'i16': 'int16_t', 'i32': 'int32_t', 'i64': 'int64_t',
    'f32': 'float', 'f64': 'double',
    'bool': 'bool', 'string': 'std::string',
}

WRITE_METHOD = {
    'u8': 'write_u8', 'u16': 'write_u16', 'u32': 'write_u32', 'u64': 'write_u64',
    'i8': 'write_i8', 'i16': 'write_i16', 'i32': 'write_i32', 'i64': 'write_i64',
    'f32': 'write_f32', 'f64': 'write_f64',
    'bool': 'write_bool', 'string': 'write_string',
}

READ_METHOD = {
    'u8': 'read_u8', 'u16': 'read_u16', 'u32': 'read_u32', 'u64': 'read_u64',
    'i8': 'read_i8', 'i16': 'read_i16', 'i32': 'read_i32', 'i64': 'read_i64',
    'f32': 'read_f32', 'f64': 'read_f64',
    'bool': 'read_bool', 'string': 'read_string',
}


class CppGenerator:
    def __init__(self, output_dir: str, layout: ProtocolLayout, session_rotation: bool = False):
        self.output_dir = output_dir
        self.layout = layout
        self.session_rotation = session_rotation
        self.enums: Dict[str, Enum] = {}
        self.packets: Dict[str, Packet] = {}
        self.aliases: Dict[str, DataType] = {}
        self.generic_instances: Dict[tuple, str] = {}

    def generate(self, program: Program):
        self._collect(program.declarations)
        self._collect_generic_usages()
        code = self._build()
        os.makedirs(self.output_dir, exist_ok=True)
        with open(os.path.join(self.output_dir, 'protocol.hpp'), 'w', encoding='utf-8') as f:
            f.write(code)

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
                    generic_pkt = self.packets[f.data_type.name]
                    if generic_pkt.generic_params:
                        arg_names = tuple(a.name for a in f.generic_args)
                        key = (f.data_type.name, arg_names)
                        if key not in self.generic_instances:
                            concrete = f.data_type.name + '_' + '_'.join(
                                CPP_TYPES.get(a, a) for a in arg_names
                            ).replace(' ', '')
                            self.generic_instances[key] = concrete

    def _resolve_base(self, type_name: str) -> str:
        seen = set()
        cur = type_name
        while cur in self.aliases and cur not in seen:
            seen.add(cur)
            cur = self.aliases[cur].name
        return cur

    def _cpp_type(self, dt: DataType, generic_args=None) -> str:
        base = self._resolve_base(dt.name)
        cpp_base = CPP_TYPES.get(base, dt.name)

        if generic_args and dt.name in self.packets:
            arg_names = tuple(a.name for a in generic_args)
            key = (dt.name, arg_names)
            if key in self.generic_instances:
                cpp_base = self.generic_instances[key]

        if dt.is_array:
            elem = CPP_TYPES.get(base, dt.name)
            if dt.array_size is not None:
                return f'std::array<{elem}, {dt.array_size}>'
            return f'std::vector<{elem}>'
        if dt.is_optional:
            return f'std::optional<{cpp_base}>'
        return cpp_base

    def _is_primitive(self, type_name):
        return self._resolve_base(type_name) in CPP_TYPES

    def _is_enum(self, type_name):
        return type_name in self.enums

    def _enum_underlying(self, type_name):
        return self._resolve_base(self.enums[type_name].type)

    # -- build full file ---------------------------------------------------

    def _build(self):
        L = [self._preamble(), self._byte_writer(), self._byte_reader(),
             self._opcodes(), self._enum_defs()]

        # Forward declarations
        for p in self.packets.values():
            if not p.generic_params:
                L.append(f'struct {p.name};')
        L.append('')

        L.append(self._packet_defs())
        L.append(self._dispatch())
        L.append('')
        L.append('} // namespace nemesis')
        L.append('#endif // NEMESIS_PROTOCOL_HPP')
        return '\n'.join(L)

    def _preamble(self):
        return '''\
// Code generated by nemesis codegen. DO NOT EDIT.
// Requires C++20.
#ifndef NEMESIS_PROTOCOL_HPP
#define NEMESIS_PROTOCOL_HPP

#include <cstdint>
#include <string>
#include <string_view>
#include <vector>
#include <array>
#include <span>
#include <optional>
#include <stdexcept>
#include <functional>
#include <bit>

namespace nemesis {
'''

    def _byte_writer(self):
        return '''\
// ---------- ByteWriter ----------

class ByteWriter {
    std::vector<uint8_t> buf_;
public:
    [[nodiscard]] std::span<const uint8_t> data() const { return buf_; }
    [[nodiscard]] size_t size() const { return buf_.size(); }
    void clear() { buf_.clear(); }
    void reserve(size_t n) { buf_.reserve(n); }

    void write_u8(uint8_t v)   { buf_.push_back(v); }
    void write_u16(uint16_t v) { buf_.push_back(v & 0xFF); buf_.push_back((v >> 8) & 0xFF); }
    void write_u32(uint32_t v) {
        for (int i = 0; i < 4; i++) buf_.push_back(static_cast<uint8_t>(v >> (i * 8)));
    }
    void write_u64(uint64_t v) {
        for (int i = 0; i < 8; i++) buf_.push_back(static_cast<uint8_t>(v >> (i * 8)));
    }
    void write_i8(int8_t v)    { write_u8(static_cast<uint8_t>(v)); }
    void write_i16(int16_t v)  { write_u16(static_cast<uint16_t>(v)); }
    void write_i32(int32_t v)  { write_u32(static_cast<uint32_t>(v)); }
    void write_i64(int64_t v)  { write_u64(static_cast<uint64_t>(v)); }
    void write_f32(float v)    { write_u32(std::bit_cast<uint32_t>(v)); }
    void write_f64(double v)   { write_u64(std::bit_cast<uint64_t>(v)); }
    void write_bool(bool v)    { write_u8(v ? 1 : 0); }
    void write_string(std::string_view s) {
        write_u32(static_cast<uint32_t>(s.size()));
        buf_.insert(buf_.end(), s.begin(), s.end());
    }
    void write_pad(size_t n)   { buf_.insert(buf_.end(), n, 0); }
};
'''

    def _byte_reader(self):
        return '''\
// ---------- ByteReader ----------

class ByteReader {
    const uint8_t* data_;
    size_t size_;
    size_t pos_ = 0;

    void ensure(size_t n) const {
        if (pos_ + n > size_) throw std::runtime_error("nemesis: short read");
    }
public:
    explicit ByteReader(std::span<const uint8_t> buf)
        : data_(buf.data()), size_(buf.size()) {}
    ByteReader(const uint8_t* data, size_t size) : data_(data), size_(size) {}

    [[nodiscard]] size_t remaining() const { return size_ - pos_; }
    void skip(size_t n) { ensure(n); pos_ += n; }

    [[nodiscard]] uint8_t  read_u8()  { ensure(1); return data_[pos_++]; }
    [[nodiscard]] uint16_t read_u16() {
        ensure(2);
        uint16_t v = data_[pos_] | (static_cast<uint16_t>(data_[pos_+1]) << 8);
        pos_ += 2; return v;
    }
    [[nodiscard]] uint32_t read_u32() {
        ensure(4); uint32_t v = 0;
        for (int i = 0; i < 4; i++) v |= static_cast<uint32_t>(data_[pos_+i]) << (i*8);
        pos_ += 4; return v;
    }
    [[nodiscard]] uint64_t read_u64() {
        ensure(8); uint64_t v = 0;
        for (int i = 0; i < 8; i++) v |= static_cast<uint64_t>(data_[pos_+i]) << (i*8);
        pos_ += 8; return v;
    }
    [[nodiscard]] int8_t   read_i8()  { return static_cast<int8_t>(read_u8()); }
    [[nodiscard]] int16_t  read_i16() { return static_cast<int16_t>(read_u16()); }
    [[nodiscard]] int32_t  read_i32() { return static_cast<int32_t>(read_u32()); }
    [[nodiscard]] int64_t  read_i64() { return static_cast<int64_t>(read_u64()); }
    [[nodiscard]] float    read_f32() { return std::bit_cast<float>(read_u32()); }
    [[nodiscard]] double   read_f64() { return std::bit_cast<double>(read_u64()); }
    [[nodiscard]] bool     read_bool(){ return read_u8() != 0; }
    [[nodiscard]] std::string read_string() {
        uint32_t n = read_u32();
        ensure(n);
        std::string s(reinterpret_cast<const char*>(data_ + pos_), n);
        pos_ += n; return s;
    }
};
'''

    # -- opcodes -----------------------------------------------------------

    def _opcodes(self):
        lines = ['// ---------- Opcodes ----------', '']
        lines.append('enum class Opcode : uint16_t {')
        for name, op in sorted(self.layout.opcodes.items(), key=lambda x: x[1]):
            lines.append(f'    {name} = {op},')
        lines.append('};')
        lines.append('')
        return '\n'.join(lines)

    # -- enums -------------------------------------------------------------

    def _enum_defs(self):
        lines = ['// ---------- Enums ----------', '']
        for enum in self.enums.values():
            ul = CPP_TYPES.get(self._resolve_base(enum.type), 'uint32_t')
            lines.append(f'enum class {enum.name} : {ul} {{')
            for val in enum.values:
                lines.append(f'    {val.name} = {val.value},')
            lines.append('};')
            lines.append('')
        return '\n'.join(lines)

    # -- packets -----------------------------------------------------------

    def _packet_defs(self):
        lines = ['// ---------- Packets ----------', '']

        # Generate concrete generic instantiations
        for (pkt_name, arg_names), concrete_name in self.generic_instances.items():
            generic_pkt = self.packets[pkt_name]
            type_map = dict(zip(generic_pkt.generic_params, arg_names))
            concrete_fields = []
            for f in generic_pkt.fields:
                resolved = type_map.get(f.data_type.name, f.data_type.name)
                concrete_fields.append(Field(
                    f.name, DataType(resolved, f.data_type.is_array, f.data_type.array_size, f.data_type.is_optional),
                    [], f.default_value, f.bit_size
                ))
            concrete_pkt = Packet(concrete_name, concrete_fields, [], generic_pkt.parent, Direction.INTERNAL)
            self.layout.field_orders[concrete_name] = list(concrete_fields)
            self.layout.padding[concrete_name] = [0] * len(concrete_fields)
            lines.extend(self._gen_struct(concrete_pkt))
            lines.append('')

        for packet in self.packets.values():
            if packet.generic_params:
                continue
            lines.extend(self._gen_struct(packet))
            lines.append('')
        return '\n'.join(lines)

    def _gen_struct(self, packet):
        lines = [f'struct {packet.name} {{']
        # static opcode
        if packet.name in self.layout.opcodes:
            lines.append(f'    static constexpr Opcode kOpcode = Opcode::{packet.name};')
            lines.append('')
        # fields
        for f in packet.fields:
            ctype = self._cpp_type(f.data_type, f.generic_args if f.generic_args else None)
            if f.data_type.is_array and f.data_type.array_size is not None:
                # std::array has type inside, no separate size
                lines.append(f'    {ctype} {f.name}{{}};')
            else:
                lines.append(f'    {ctype} {f.name}{{}};')
        lines.append('')
        # write
        lines.extend(self._gen_write(packet))
        lines.append('')
        # read
        lines.extend(self._gen_read(packet))
        lines.append('};')
        return lines

    def _gen_write(self, packet):
        lines = ['    void write(ByteWriter& w) const {']
        wire_fields, pads = self.layout.wire_fields(packet.name)
        for i, f in enumerate(wire_fields):
            pad = pads[i] if i < len(pads) else 0
            if pad > 0:
                lines.append(f'        w.write_pad({pad});')
            lines.extend(self._write_field(f, '        '))
        lines.append('    }')
        return lines

    def _gen_read(self, packet):
        lines = ['    void read(ByteReader& r) {']
        wire_fields, pads = self.layout.wire_fields(packet.name)
        for i, f in enumerate(wire_fields):
            pad = pads[i] if i < len(pads) else 0
            if pad > 0:
                lines.append(f'        r.skip({pad});')
            lines.extend(self._read_field(f, '        '))
        lines.append('    }')
        return lines

    # -- write helpers -----------------------------------------------------

    def _write_field(self, field, indent):
        return self._write_value(field.data_type, f'{field.name}', indent)

    def _write_value(self, dt, accessor, indent):
        base = self._resolve_base(dt.name)

        if dt.is_optional:
            inner_dt = DataType(dt.name, dt.is_array, dt.array_size, is_optional=False)
            lines = [f'{indent}w.write_bool({accessor}.has_value());']
            lines.append(f'{indent}if ({accessor}.has_value()) {{')
            lines.extend(self._write_value(inner_dt, f'{accessor}.value()', indent + '    '))
            lines.append(f'{indent}}}')
            return lines

        if dt.is_array and dt.array_size is None:
            elem_dt = DataType(dt.name)
            lines = [f'{indent}w.write_u32(static_cast<uint32_t>({accessor}.size()));']
            lines.append(f'{indent}for (const auto& _e : {accessor}) {{')
            lines.extend(self._write_value(elem_dt, '_e', indent + '    '))
            lines.append(f'{indent}}}')
            return lines

        if dt.is_array and dt.array_size is not None:
            elem_dt = DataType(dt.name)
            lines = [f'{indent}for (const auto& _e : {accessor}) {{']
            lines.extend(self._write_value(elem_dt, '_e', indent + '    '))
            lines.append(f'{indent}}}')
            return lines

        if self._is_enum(dt.name):
            ul = self._enum_underlying(dt.name)
            cpp_ul = CPP_TYPES[ul]
            method = WRITE_METHOD[ul]
            return [f'{indent}w.{method}(static_cast<{cpp_ul}>({accessor}));']

        if base in WRITE_METHOD:
            return [f'{indent}w.{WRITE_METHOD[base]}({accessor});']

        return [f'{indent}{accessor}.write(w);']

    # -- read helpers ------------------------------------------------------

    def _read_field(self, field, indent):
        return self._read_value(field.data_type, f'{field.name}', indent)

    def _read_value(self, dt, accessor, indent):
        base = self._resolve_base(dt.name)

        if dt.is_optional:
            inner_dt = DataType(dt.name, dt.is_array, dt.array_size, is_optional=False)
            cpp_inner = self._cpp_type(inner_dt)
            lines = [f'{indent}if (r.read_bool()) {{']
            lines.append(f'{indent}    {cpp_inner} _tmp{{}};')
            lines.extend(self._read_value(inner_dt, '_tmp', indent + '    '))
            lines.append(f'{indent}    {accessor} = std::move(_tmp);')
            lines.append(f'{indent}}}')
            return lines

        if dt.is_array and dt.array_size is None:
            elem_dt = DataType(dt.name)
            cpp_elem = CPP_TYPES.get(base, dt.name)
            lines = [f'{indent}{{']
            lines.append(f'{indent}    uint32_t _n = r.read_u32();')
            lines.append(f'{indent}    {accessor}.resize(_n);')
            lines.append(f'{indent}    for (uint32_t _i = 0; _i < _n; _i++) {{')
            lines.extend(self._read_value(elem_dt, f'{accessor}[_i]', indent + '        '))
            lines.append(f'{indent}    }}')
            lines.append(f'{indent}}}')
            return lines

        if dt.is_array and dt.array_size is not None:
            elem_dt = DataType(dt.name)
            lines = [f'{indent}for (auto& _e : {accessor}) {{']
            lines.extend(self._read_value(elem_dt, '_e', indent + '    '))
            lines.append(f'{indent}}}')
            return lines

        if self._is_enum(dt.name):
            ul = self._enum_underlying(dt.name)
            method = READ_METHOD[ul]
            return [f'{indent}{accessor} = static_cast<{dt.name}>(r.{method}());']

        if base in READ_METHOD:
            return [f'{indent}{accessor} = r.{READ_METHOD[base]}();']

        return [f'{indent}{accessor}.read(r);']

    # -- dispatch ----------------------------------------------------------

    def _dispatch(self):
        lines = ['// ---------- Dispatch ----------', '']

        server_handles = []
        client_handles = []
        for p in self.packets.values():
            if p.generic_params or p.direction == Direction.INTERNAL:
                continue
            if p.name not in self.layout.opcodes:
                continue
            if p.direction in (Direction.CLIENT, Direction.BOTH):
                server_handles.append(p)
            if p.direction in (Direction.SERVER, Direction.BOTH):
                client_handles.append(p)

        # Using std::function callbacks
        lines.extend(self._gen_dispatch_func('dispatch_server', server_handles))
        lines.append('')
        lines.extend(self._gen_dispatch_func('dispatch_client', client_handles))
        return '\n'.join(lines)

    def _gen_dispatch_func(self, func_name, packets):
        # Build handler type
        handler_name = func_name.replace('dispatch_', '') + '_handler_t'
        lines = []
        lines.append(f'// Handler map type for {func_name}')
        lines.append(f'struct {handler_name} {{')
        for p in packets:
            lines.append(f'    std::function<void({p.name}&)> on_{p.name};')
        lines.append('};')
        lines.append('')

        if self.session_rotation:
            lines.append(f'inline void {func_name}(uint16_t opcode, uint16_t session_seed, ByteReader& r, {handler_name}& h) {{')
            lines.append('    opcode ^= session_seed;')
        else:
            lines.append(f'inline void {func_name}(uint16_t opcode, ByteReader& r, {handler_name}& h) {{')

        lines.append('    switch (static_cast<Opcode>(opcode)) {')
        for p in packets:
            lines.append(f'    case Opcode::{p.name}: {{')
            lines.append(f'        {p.name} pkt;')
            lines.append(f'        pkt.read(r);')
            lines.append(f'        if (h.on_{p.name}) h.on_{p.name}(pkt);')
            lines.append(f'        break;')
            lines.append(f'    }}')
        lines.append('    default:')
        lines.append('        throw std::runtime_error("nemesis: unknown opcode");')
        lines.append('    }')
        lines.append('}')
        return lines
