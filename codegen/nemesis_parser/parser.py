import os
from .ast_nodes import (
    Program, Packet, Field, DataType, Enum, EnumValue,
    TypeAlias, Import, Direction,
)
from .exceptions import ParserError


PRIMITIVE_TYPES = frozenset([
    'u8', 'u16', 'u32', 'u64',
    'i8', 'i16', 'i32', 'i64',
    'f32', 'f64',
    'bool', 'string',
])

INTEGER_TYPES = frozenset([
    'u8', 'u16', 'u32', 'u64',
    'i8', 'i16', 'i32', 'i64',
])

DIRECTION_MAP = {
    'client': Direction.CLIENT,
    'server': Direction.SERVER,
    'both': Direction.BOTH,
    'internal': Direction.INTERNAL,
}


class Parser:
    def __init__(self, tokens, file_path=None):
        self.tokens = tokens
        self.current = 0
        self.defined_packets = {}
        self.defined_types = set(PRIMITIVE_TYPES)
        self.defined_enums = {}
        self.defined_aliases = {}
        self.current_generic_params = set()
        self.file_path = file_path
        self.imported_files = set()

    # ── top-level ────────────────────────────────────────────────

    def parse(self):
        declarations = []
        while self.current_token.type != 'EOF':
            declarations.append(self._top_level_declaration())
        self._check_cyclic_dependencies(declarations)
        return Program(declarations)

    def _top_level_declaration(self):
        tok = self.current_token

        # optional direction annotation before packet
        if tok.type == 'ANNOTATION':
            direction = self._parse_direction()
            if self.current_token.type != 'PACKET':
                self.error("Direction annotation can only be applied to packets")
            return self._packet(direction)

        if tok.type == 'IMPORT':
            return self._import_declaration()
        if tok.type == 'TYPE':
            return self._type_alias()
        if tok.type == 'ENUM':
            return self._enum()
        if tok.type == 'PACKET':
            return self._packet()

        self.error(f"Unexpected token: {tok.type}")

    # ── annotations ──────────────────────────────────────────────

    def _parse_direction(self):
        tok = self.expect('ANNOTATION')
        name = tok.value
        if name not in DIRECTION_MAP:
            self.error(f"Unknown annotation @{name}. Expected @client, @server, or @both")
        return DIRECTION_MAP[name]

    # ── import ───────────────────────────────────────────────────

    def _import_declaration(self):
        self.expect('IMPORT')
        path = self.expect('STRING').value.strip('"')

        if self.file_path:
            full_path = os.path.join(os.path.dirname(self.file_path), path)
        else:
            full_path = path

        if full_path in self.imported_files:
            return Import(path)

        self.imported_files.add(full_path)

        with open(full_path, 'r') as f:
            content = f.read()

        from .lexer import Lexer
        lexer = Lexer(content)
        tokens = lexer.tokenize()
        parser = Parser(tokens, full_path)
        imported_program = parser.parse()

        self.defined_packets.update(parser.defined_packets)
        self.defined_types.update(parser.defined_types)
        self.defined_enums.update(parser.defined_enums)
        self.defined_aliases.update(parser.defined_aliases)

        return Import(path, imported_program.declarations)

    # ── type alias ───────────────────────────────────────────────

    def _type_alias(self):
        self.expect('TYPE')
        name = self.expect('IDENTIFIER').value
        self.expect('=')
        aliased_type = self._data_type()
        self.defined_aliases[name] = aliased_type
        self.defined_types.add(name)
        return TypeAlias(name, aliased_type)

    # ── enum ─────────────────────────────────────────────────────

    def _enum(self):
        self.expect('ENUM')
        name = self.expect('IDENTIFIER').value
        self.expect(':')
        enum_type = self.expect('IDENTIFIER').value

        if enum_type not in INTEGER_TYPES and enum_type not in self.defined_types:
            self.error(f"Invalid enum base type: {enum_type}. Must be an integer type or a defined type")

        self.expect('{')
        values = []
        auto_value = 0
        while self.current_token.type != '}':
            val_name = self.expect('IDENTIFIER').value

            if self.current_token.type == '=':
                self.advance()
                explicit = self.expect('NUMBER').value
                values.append(EnumValue(val_name, explicit))
                auto_value = explicit + 1
            else:
                values.append(EnumValue(val_name, auto_value))
                auto_value += 1

            if self.current_token.type == ',':
                self.advance()
        self.expect('}')

        enum_node = Enum(name, enum_type, values)
        self.defined_enums[name] = enum_node
        self.defined_types.add(name)
        return enum_node

    # ── packet ───────────────────────────────────────────────────

    def _packet(self, direction=Direction.BOTH):
        self.expect('PACKET')
        name = self.expect('IDENTIFIER').value

        if name in self.defined_packets:
            self.error(f"Packet '{name}' is already defined")

        generic_params = self._generic_params() if self.current_token.type == '<' else []
        self.current_generic_params = set(generic_params)

        parent = None
        if self.current_token.type == ':':
            self.advance()
            parent = self.expect('IDENTIFIER').value
            if parent not in self.defined_packets:
                self.error(f"Parent packet '{parent}' is not defined")

        self.expect('{')
        fields = []
        while self.current_token.type != '}':
            fields.append(self._field())
        self.expect('}')

        self._check_field_uniqueness(fields, parent)

        packet = Packet(name, fields, generic_params, parent, direction)
        self.defined_packets[name] = packet
        self.current_generic_params.clear()
        return packet

    # ── field ────────────────────────────────────────────────────

    def _field(self):
        name = self.expect('IDENTIFIER').value
        self.expect(':')
        data_type = self._data_type()
        generic_args = self._generic_args() if self.current_token.type == '<' else []
        default_value = None
        bit_size = None

        if self.current_token.type == '=':
            self.advance()
            default_value = self._parse_default_value(data_type)

        if self.current_token.type == '[':
            self.advance()
            if self.current_token.value == 'bits':
                self.advance()
                self.expect(':')
                bit_size = self.expect('NUMBER').value
            self.expect(']')

        return Field(name, data_type, generic_args, default_value, bit_size)

    # ── data type ────────────────────────────────────────────────

    def _data_type(self):
        # optional marker: ?type
        is_optional = False
        if self.current_token.type == '?':
            is_optional = True
            self.advance()

        if self.current_token.type == '[':
            dt = self._array_type()
        elif self.current_token.type == 'IDENTIFIER':
            type_name = self.advance().value
            if (type_name not in self.defined_types
                    and type_name not in self.defined_packets
                    and type_name not in self.current_generic_params):
                self.error(f"Undefined type '{type_name}'")
            dt = DataType(type_name)
        else:
            self.error("Expected data type")

        if is_optional:
            dt.is_optional = True

        return dt

    def _array_type(self):
        self.expect('[')
        size = self.advance().value if self.current_token.type == 'NUMBER' else None
        self.expect(']')
        element_type = self._data_type()
        return DataType(element_type.name, is_array=True, array_size=size,
                        is_optional=element_type.is_optional)

    # ── generics ─────────────────────────────────────────────────

    def _generic_params(self):
        params = []
        self.expect('<')
        while True:
            param = self.expect('IDENTIFIER').value
            if param in params:
                self.error(f"Duplicate generic parameter '{param}'")
            params.append(param)
            if self.current_token.type == '>':
                break
            self.expect(',')
        self.expect('>')
        return params

    def _generic_args(self):
        args = []
        self.expect('<')
        while True:
            args.append(self._data_type())
            if self.current_token.type == '>':
                break
            self.expect(',')
        self.expect('>')
        return args

    # ── default values ───────────────────────────────────────────

    def _parse_default_value(self, data_type):
        type_name = data_type.name

        if type_name in INTEGER_TYPES:
            return self.expect('NUMBER').value
        if type_name in ('f32', 'f64'):
            return float(self.expect('NUMBER').value)
        if type_name == 'bool':
            value = self.expect('IDENTIFIER').value
            if value not in ('true', 'false'):
                self.error(f"Invalid boolean value: {value}")
            return value == 'true'
        if type_name == 'string':
            return self.expect('STRING').value[1:-1]

        if type_name in self.defined_enums:
            value = self.expect('IDENTIFIER').value
            enum_node = self.defined_enums[type_name]
            valid_names = {v.name for v in enum_node.values}
            if value not in valid_names:
                self.error(f"Invalid enum value: {value}")
            return value

        if type_name in self.defined_aliases:
            aliased_type = self.defined_aliases[type_name]
            return self._parse_default_value(aliased_type)

        if type_name in self.defined_packets:
            self.expect('{')
            packet = self.defined_packets[type_name]
            default_values = {}
            while self.current_token.type != '}':
                field_name = self.expect('IDENTIFIER').value
                self.expect(':')
                fld = next((f for f in packet.fields if f.name == field_name), None)
                if fld is None:
                    self.error(f"Unknown field '{field_name}' in packet '{type_name}'")
                default_values[field_name] = self._parse_default_value(fld.data_type)
                if self.current_token.type == ',':
                    self.advance()
            self.expect('}')
            return default_values

        self.error(f"Unsupported type for default value: {type_name}")

    # ── validation ───────────────────────────────────────────────

    def _check_cyclic_dependencies(self, declarations):
        def dfs(packet, visited, stack):
            visited.add(packet.name)
            stack.add(packet.name)
            if packet.parent:
                parent = self.defined_packets[packet.parent]
                if parent.name not in visited:
                    if dfs(parent, visited, stack):
                        return True
                elif parent.name in stack:
                    self.error(
                        f"Cyclic inheritance detected: {' -> '.join(stack)} -> {parent.name}"
                    )
            stack.remove(packet.name)
            return False

        visited = set()
        for decl in declarations:
            if isinstance(decl, Packet) and decl.name not in visited:
                dfs(decl, visited, set())

    def _check_field_uniqueness(self, fields, parent):
        field_names = set()
        while parent:
            parent_packet = self.defined_packets[parent]
            for fld in parent_packet.fields:
                field_names.add(fld.name)
            parent = parent_packet.parent

        for fld in fields:
            if fld.name in field_names:
                self.error(f"Duplicate field name '{fld.name}'")
            field_names.add(fld.name)

    # ── helpers ──────────────────────────────────────────────────

    def expect(self, token_type):
        if self.current_token.type == token_type:
            return self.advance()
        self.error(f"Expected {token_type}, got {self.current_token.type}")

    def advance(self):
        token = self.current_token
        self.current += 1
        return token

    @property
    def current_token(self):
        return self.tokens[self.current]

    def error(self, message):
        tok = self.current_token
        raise ParserError(f"{message} at line {tok.line}, column {tok.column}")
