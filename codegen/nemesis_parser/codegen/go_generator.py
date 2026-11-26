"""
Go code emitter.

Generates a single protocol.go file with:
  - Writer / Reader helpers
  - Opcodes (Fisher-Yates shuffled)
  - Enum types
  - Packet structs + Write(*Writer) / Read(*Reader) error
  - Dispatch tables (per-side)
  - Session rotation support (optional)
"""

import os
from typing import Dict, List, Optional

from ..ast_nodes import (
    Program, Packet, Field, DataType, Enum, EnumValue,
    TypeAlias, Import, Direction,
)
from .protocol import ProtocolLayout

# ---------------------------------------------------------------------------
# Type mapping helpers
# ---------------------------------------------------------------------------

GO_TYPES = {
    'u8': 'uint8', 'u16': 'uint16', 'u32': 'uint32', 'u64': 'uint64',
    'i8': 'int8', 'i16': 'int16', 'i32': 'int32', 'i64': 'int64',
    'f32': 'float32', 'f64': 'float64',
    'bool': 'bool', 'string': 'string',
}

WRITE_METHOD = {
    'u8': 'WriteU8', 'u16': 'WriteU16', 'u32': 'WriteU32', 'u64': 'WriteU64',
    'i8': 'WriteI8', 'i16': 'WriteI16', 'i32': 'WriteI32', 'i64': 'WriteI64',
    'f32': 'WriteF32', 'f64': 'WriteF64',
    'bool': 'WriteBool', 'string': 'WriteString',
}

READ_METHOD = {
    'u8': 'ReadU8', 'u16': 'ReadU16', 'u32': 'ReadU32', 'u64': 'ReadU64',
    'i8': 'ReadI8', 'i16': 'ReadI16', 'i32': 'ReadI32', 'i64': 'ReadI64',
    'f32': 'ReadF32', 'f64': 'ReadF64',
    'bool': 'ReadBool', 'string': 'ReadString',
}


def _go_export(name: str) -> str:
    """Make a name exported (PascalCase)."""
    if '_' in name:
        return ''.join(w.capitalize() for w in name.split('_'))
    if not name:
        return name
    return name[0].upper() + name[1:]


# ---------------------------------------------------------------------------
# Generator
# ---------------------------------------------------------------------------

class GoGenerator:
    def __init__(self, output_dir: str, layout: ProtocolLayout, session_rotation: bool = False):
        self.output_dir = output_dir
        self.layout = layout
        self.session_rotation = session_rotation

        # collected from AST
        self.enums: Dict[str, Enum] = {}
        self.packets: Dict[str, Packet] = {}
        self.aliases: Dict[str, DataType] = {}
        # generic instantiations: (packet_name, (arg1, arg2, ...)) -> concrete_name
        self.generic_instances: Dict[tuple, str] = {}

    def generate(self, program: Program):
        self._collect(program.declarations)
        self._collect_generic_usages()
        code = self._build()
        os.makedirs(self.output_dir, exist_ok=True)
        path = os.path.join(self.output_dir, 'protocol.go')
        with open(path, 'w', encoding='utf-8') as f:
            f.write(code)

    # -- collection --------------------------------------------------------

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
        """Find all concrete usages of generic packets and register instances."""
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
                            concrete_name = f.data_type.name + ''.join(
                                _go_export(GO_TYPES.get(a, a)) for a in arg_names
                            )
                            self.generic_instances[key] = concrete_name

    # -- type resolution ---------------------------------------------------

    def _resolve_base(self, type_name: str) -> str:
        """Follow alias chain to get the underlying type name."""
        seen = set()
        cur = type_name
        while cur in self.aliases and cur not in seen:
            seen.add(cur)
            cur = self.aliases[cur].name
        return cur

    def _go_type(self, dt: DataType, generic_args: List[DataType] = None) -> str:
        base = self._resolve_base(dt.name)
        go_base = GO_TYPES.get(base, _go_export(dt.name))

        # Check if this is a generic instantiation
        if generic_args and dt.name in self.packets:
            arg_names = tuple(a.name for a in generic_args)
            key = (dt.name, arg_names)
            if key in self.generic_instances:
                go_base = self.generic_instances[key]

        if dt.is_array:
            elem = GO_TYPES.get(base, _go_export(dt.name))
            if dt.array_size is not None:
                return f'[{dt.array_size}]{elem}'
            return f'[]{elem}'
        if dt.is_optional:
            return f'*{go_base}'
        return go_base

    def _is_primitive(self, type_name: str) -> bool:
        return self._resolve_base(type_name) in GO_TYPES

    def _is_enum(self, type_name: str) -> bool:
        return type_name in self.enums

    def _enum_underlying(self, type_name: str) -> str:
        return self._resolve_base(self.enums[type_name].type)

    # -- code building -----------------------------------------------------

    def _build(self) -> str:
        L = []
        L.append(self._header())
        L.append(self._writer())
        L.append(self._reader())
        L.append(self._opcodes())
        L.append(self._enum_defs())
        L.append(self._packet_defs())
        L.append(self._dispatch())
        return '\n'.join(L)

    # -- static sections ---------------------------------------------------

    def _header(self):
        return '''\
// Code generated by nemesis codegen. DO NOT EDIT.
package protocol

import (
\t"encoding/binary"
\t"errors"
\t"fmt"
\t"math"
)

var (
\tErrShortRead = errors.New("nemesis: short read")
\t_ = fmt.Errorf
\t_ = math.Float32bits
)
'''

    def _writer(self):
        return '''\
// ---------- Writer ----------

type Writer struct{ buf []byte }

func NewWriter() *Writer              { return &Writer{} }
func (w *Writer) Bytes() []byte       { return w.buf }
func (w *Writer) Len() int            { return len(w.buf) }
func (w *Writer) Reset()              { w.buf = w.buf[:0] }
func (w *Writer) WriteU8(v uint8)     { w.buf = append(w.buf, v) }
func (w *Writer) WriteU16(v uint16)   { w.buf = binary.LittleEndian.AppendUint16(w.buf, v) }
func (w *Writer) WriteU32(v uint32)   { w.buf = binary.LittleEndian.AppendUint32(w.buf, v) }
func (w *Writer) WriteU64(v uint64)   { w.buf = binary.LittleEndian.AppendUint64(w.buf, v) }
func (w *Writer) WriteI8(v int8)      { w.buf = append(w.buf, uint8(v)) }
func (w *Writer) WriteI16(v int16)    { w.WriteU16(uint16(v)) }
func (w *Writer) WriteI32(v int32)    { w.WriteU32(uint32(v)) }
func (w *Writer) WriteI64(v int64)    { w.WriteU64(uint64(v)) }
func (w *Writer) WriteF32(v float32)  { w.WriteU32(math.Float32bits(v)) }
func (w *Writer) WriteF64(v float64)  { w.WriteU64(math.Float64bits(v)) }
func (w *Writer) WriteBool(v bool)    { if v { w.WriteU8(1) } else { w.WriteU8(0) } }
func (w *Writer) WriteString(s string) {
\tw.WriteU32(uint32(len(s)))
\tw.buf = append(w.buf, s...)
}
func (w *Writer) WritePad(n int) {
\tfor i := 0; i < n; i++ {
\t\tw.buf = append(w.buf, 0)
\t}
}
'''

    def _reader(self):
        return '''\
// ---------- Reader ----------

type Reader struct {
\tdata []byte
\tpos  int
}

func NewReader(data []byte) *Reader { return &Reader{data: data} }
func (r *Reader) Remaining() int    { return len(r.data) - r.pos }

func (r *Reader) ensure(n int) error {
\tif r.pos+n > len(r.data) {
\t\treturn ErrShortRead
\t}
\treturn nil
}

func (r *Reader) Skip(n int) error {
\tif err := r.ensure(n); err != nil { return err }
\tr.pos += n
\treturn nil
}

func (r *Reader) ReadU8() (uint8, error) {
\tif err := r.ensure(1); err != nil { return 0, err }
\tv := r.data[r.pos]; r.pos++
\treturn v, nil
}
func (r *Reader) ReadU16() (uint16, error) {
\tif err := r.ensure(2); err != nil { return 0, err }
\tv := binary.LittleEndian.Uint16(r.data[r.pos:]); r.pos += 2
\treturn v, nil
}
func (r *Reader) ReadU32() (uint32, error) {
\tif err := r.ensure(4); err != nil { return 0, err }
\tv := binary.LittleEndian.Uint32(r.data[r.pos:]); r.pos += 4
\treturn v, nil
}
func (r *Reader) ReadU64() (uint64, error) {
\tif err := r.ensure(8); err != nil { return 0, err }
\tv := binary.LittleEndian.Uint64(r.data[r.pos:]); r.pos += 8
\treturn v, nil
}
func (r *Reader) ReadI8() (int8, error)   { v, e := r.ReadU8(); return int8(v), e }
func (r *Reader) ReadI16() (int16, error) { v, e := r.ReadU16(); return int16(v), e }
func (r *Reader) ReadI32() (int32, error) { v, e := r.ReadU32(); return int32(v), e }
func (r *Reader) ReadI64() (int64, error) { v, e := r.ReadU64(); return int64(v), e }
func (r *Reader) ReadF32() (float32, error) {
\tv, e := r.ReadU32()
\treturn math.Float32frombits(v), e
}
func (r *Reader) ReadF64() (float64, error) {
\tv, e := r.ReadU64()
\treturn math.Float64frombits(v), e
}
func (r *Reader) ReadBool() (bool, error) {
\tv, e := r.ReadU8()
\treturn v != 0, e
}
func (r *Reader) ReadString() (string, error) {
\tn, err := r.ReadU32()
\tif err != nil { return "", err }
\tif err := r.ensure(int(n)); err != nil { return "", err }
\ts := string(r.data[r.pos : r.pos+int(n)])
\tr.pos += int(n)
\treturn s, nil
}
'''

    # -- opcodes -----------------------------------------------------------

    def _opcodes(self):
        lines = ['// ---------- Opcodes ----------', '', 'const (']
        for name, op in sorted(self.layout.opcodes.items(), key=lambda x: x[1]):
            lines.append(f'\tOpcode{_go_export(name)} uint16 = {op}')
        lines.append(')')
        lines.append('')
        return '\n'.join(lines)

    # -- enums -------------------------------------------------------------

    def _enum_defs(self):
        lines = ['// ---------- Enums ----------', '']
        for enum in self.enums.values():
            go_name = _go_export(enum.name)
            underlying = GO_TYPES.get(self._resolve_base(enum.type), 'uint32')
            lines.append(f'type {go_name} {underlying}')
            lines.append('const (')
            for val in enum.values:
                lines.append(f'\t{go_name}{_go_export(val.name)} {go_name} = {val.value}')
            lines.append(')')
            lines.append('')
        return '\n'.join(lines)

    # -- packets -----------------------------------------------------------

    def _packet_defs(self):
        lines = ['// ---------- Packets ----------', '']

        # Generate concrete generic instantiations first
        for (pkt_name, arg_names), concrete_name in self.generic_instances.items():
            generic_pkt = self.packets[pkt_name]
            # Build type map: generic param -> concrete type
            type_map = dict(zip(generic_pkt.generic_params, arg_names))
            # Create a concrete packet with substituted types
            concrete_fields = []
            for f in generic_pkt.fields:
                resolved = type_map.get(f.data_type.name, f.data_type.name)
                concrete_fields.append(Field(
                    f.name, DataType(resolved, f.data_type.is_array, f.data_type.array_size, f.data_type.is_optional),
                    [], f.default_value, f.bit_size
                ))
            concrete_pkt = Packet(concrete_name, concrete_fields, [], generic_pkt.parent, Direction.INTERNAL)
            # Ensure layout for this synthetic packet (no shuffle for internal)
            self.layout.field_orders[concrete_name] = list(concrete_fields)
            self.layout.padding[concrete_name] = [0] * len(concrete_fields)
            lines.extend(self._gen_struct(concrete_pkt, concrete_name))
            lines.append('')
            lines.extend(self._gen_write(concrete_pkt))
            lines.append('')
            lines.extend(self._gen_read(concrete_pkt))
            lines.append('')

        # Generate non-generic packets
        for packet in self.packets.values():
            if packet.generic_params:
                continue
            lines.extend(self._gen_struct(packet))
            lines.append('')
            lines.extend(self._gen_write(packet))
            lines.append('')
            lines.extend(self._gen_read(packet))
            lines.append('')
        return '\n'.join(lines)

    def _gen_struct(self, packet, name_override=None):
        go_name = name_override or _go_export(packet.name)
        lines = [f'type {go_name} struct {{']
        for f in packet.fields:
            fname = _go_export(f.name)
            ftype = self._go_type(f.data_type, f.generic_args if f.generic_args else None)
            lines.append(f'\t{fname} {ftype}')
        lines.append('}')
        return lines

    def _gen_write(self, packet):
        go_name = _go_export(packet.name)
        lines = [f'func (p *{go_name}) Write(w *Writer) {{']
        wire_fields, pads = self.layout.wire_fields(packet.name)
        for i, f in enumerate(wire_fields):
            pad = pads[i] if i < len(pads) else 0
            if pad > 0:
                lines.append(f'\tw.WritePad({pad})')
            lines.extend(self._write_field(f, '\t'))
        lines.append('}')
        return lines

    def _gen_read(self, packet):
        go_name = _go_export(packet.name)
        lines = [f'func (p *{go_name}) Read(r *Reader) error {{']
        lines.append('\tvar err error')
        wire_fields, pads = self.layout.wire_fields(packet.name)
        for i, f in enumerate(wire_fields):
            pad = pads[i] if i < len(pads) else 0
            if pad > 0:
                lines.append(f'\tif err = r.Skip({pad}); err != nil {{ return err }}')
            lines.extend(self._read_field(f, '\t'))
        lines.append('\t_ = err')
        lines.append('\treturn nil')
        lines.append('}')
        return lines

    # -- field write -------------------------------------------------------

    def _write_field(self, field: Field, indent: str) -> List[str]:
        dt = field.data_type
        accessor = f'p.{_go_export(field.name)}'
        return self._write_value(dt, accessor, indent)

    def _write_value(self, dt: DataType, accessor: str, indent: str) -> List[str]:
        base = self._resolve_base(dt.name)

        if dt.is_optional:
            inner_dt = DataType(dt.name, dt.is_array, dt.array_size, is_optional=False)
            lines = [f'{indent}if {accessor} != nil {{']
            lines.append(f'{indent}\tw.WriteU8(1)')
            # For struct types, Go auto-dereferences pointers for method calls
            if not self._is_primitive(dt.name) and not self._is_enum(dt.name):
                lines.extend(self._write_value(inner_dt, accessor, indent + '\t'))
            else:
                lines.extend(self._write_value(inner_dt, f'*{accessor}', indent + '\t'))
            lines.append(f'{indent}}} else {{')
            lines.append(f'{indent}\tw.WriteU8(0)')
            lines.append(f'{indent}}}')
            return lines

        if dt.is_array and dt.array_size is None:
            # slice: write length + elements
            elem_dt = DataType(dt.name)
            lines = [f'{indent}w.WriteU32(uint32(len({accessor})))']
            lines.append(f'{indent}for _, _elem := range {accessor} {{')
            lines.extend(self._write_value(elem_dt, '_elem', indent + '\t'))
            lines.append(f'{indent}}}')
            return lines

        if dt.is_array and dt.array_size is not None:
            # fixed array
            elem_dt = DataType(dt.name)
            lines = [f'{indent}for _i := range {accessor} {{']
            lines.extend(self._write_value(elem_dt, f'{accessor}[_i]', indent + '\t'))
            lines.append(f'{indent}}}')
            return lines

        # enum
        if self._is_enum(dt.name):
            ul = self._enum_underlying(dt.name)
            go_ul = GO_TYPES[ul]
            method = WRITE_METHOD[ul]
            return [f'{indent}w.{method}({go_ul}({accessor}))']

        # primitive
        if base in WRITE_METHOD:
            return [f'{indent}w.{WRITE_METHOD[base]}({accessor})']

        # nested packet
        return [f'{indent}{accessor}.Write(w)']

    # -- field read --------------------------------------------------------

    def _read_field(self, field: Field, indent: str) -> List[str]:
        dt = field.data_type
        accessor = f'p.{_go_export(field.name)}'
        return self._read_value(dt, accessor, indent)

    def _read_value(self, dt: DataType, accessor: str, indent: str) -> List[str]:
        base = self._resolve_base(dt.name)

        if dt.is_optional:
            inner_dt = DataType(dt.name, dt.is_array, dt.array_size, is_optional=False)
            go_inner = self._go_type(inner_dt)
            lines = [f'{indent}{{']
            lines.append(f'{indent}\t_has, _e := r.ReadU8()')
            lines.append(f'{indent}\tif _e != nil {{ return _e }}')
            lines.append(f'{indent}\tif _has == 1 {{')
            lines.append(f'{indent}\t\tvar _tmp {go_inner}')
            lines.extend(self._read_value(inner_dt, '_tmp', indent + '\t\t'))
            lines.append(f'{indent}\t\t{accessor} = &_tmp')
            lines.append(f'{indent}\t}}')
            lines.append(f'{indent}}}')
            return lines

        if dt.is_array and dt.array_size is None:
            elem_dt = DataType(dt.name)
            go_elem = self._go_type(elem_dt)
            lines = [f'{indent}{{']
            lines.append(f'{indent}\t_n, _e := r.ReadU32()')
            lines.append(f'{indent}\tif _e != nil {{ return _e }}')
            lines.append(f'{indent}\t{accessor} = make([]{go_elem}, _n)')
            lines.append(f'{indent}\tfor _i := range {accessor} {{')
            lines.extend(self._read_value(elem_dt, f'{accessor}[_i]', indent + '\t\t'))
            lines.append(f'{indent}\t}}')
            lines.append(f'{indent}}}')
            return lines

        if dt.is_array and dt.array_size is not None:
            elem_dt = DataType(dt.name)
            lines = [f'{indent}for _i := range {accessor} {{']
            lines.extend(self._read_value(elem_dt, f'{accessor}[_i]', indent + '\t'))
            lines.append(f'{indent}}}')
            return lines

        # enum
        if self._is_enum(dt.name):
            ul = self._enum_underlying(dt.name)
            method = READ_METHOD[ul]
            go_enum = _go_export(dt.name)
            lines = [f'{indent}{{']
            lines.append(f'{indent}\t_v, _e := r.{method}()')
            lines.append(f'{indent}\tif _e != nil {{ return _e }}')
            lines.append(f'{indent}\t{accessor} = {go_enum}(_v)')
            lines.append(f'{indent}}}')
            return lines

        # primitive
        if base in READ_METHOD:
            return [
                f'{indent}{accessor}, err = r.{READ_METHOD[base]}()',
                f'{indent}if err != nil {{ return err }}',
            ]

        # nested packet
        return [f'{indent}if err = {accessor}.Read(r); err != nil {{ return err }}']

    # -- dispatch ----------------------------------------------------------

    def _dispatch(self):
        lines = ['// ---------- Dispatch ----------', '']

        # Classify packets by who handles them:
        # Server handles: @client + @both
        # Client handles: @server + @both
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

        lines.extend(self._gen_handler_interface('ServerHandler', server_handles))
        lines.append('')
        lines.extend(self._gen_handler_interface('ClientHandler', client_handles))
        lines.append('')
        lines.extend(self._gen_dispatch_func('DispatchServer', 'ServerHandler', server_handles))
        lines.append('')
        lines.extend(self._gen_dispatch_func('DispatchClient', 'ClientHandler', client_handles))
        lines.append('')

        return '\n'.join(lines)

    def _gen_handler_interface(self, name, packets):
        lines = [f'type {name} interface {{']
        for p in packets:
            lines.append(f'\tHandle{_go_export(p.name)}(*{_go_export(p.name)})')
        lines.append('}')
        return lines

    def _gen_dispatch_func(self, func_name, handler_type, packets):
        if self.session_rotation:
            lines = [f'func {func_name}(opcode uint16, sessionSeed uint16, r *Reader, h {handler_type}) error {{']
            lines.append('\topcode ^= sessionSeed')
        else:
            lines = [f'func {func_name}(opcode uint16, r *Reader, h {handler_type}) error {{']
        lines.append('\tswitch opcode {')
        for p in packets:
            go_name = _go_export(p.name)
            lines.append(f'\tcase Opcode{go_name}:')
            lines.append(f'\t\tvar pkt {go_name}')
            lines.append(f'\t\tif err := pkt.Read(r); err != nil {{ return err }}')
            lines.append(f'\t\th.Handle{go_name}(&pkt)')
        lines.append('\tdefault:')
        lines.append(f'\t\treturn fmt.Errorf("nemesis: unknown opcode %d", opcode)')
        lines.append('\t}')
        lines.append('\treturn nil')
        lines.append('}')
        return lines
