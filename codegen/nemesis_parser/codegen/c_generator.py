import os
from jinja2 import Environment, FileSystemLoader
from ..ast_nodes import (
    Program, Packet, Enum, EnumValue, TypeAlias, Field, DataType, Direction,
)


class CGenerator:
    def __init__(self, output_dir):
        self.output_dir = output_dir
        self.env = Environment(
            loader=FileSystemLoader(os.path.join(os.path.dirname(__file__), 'templates')),
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self.env.globals.update({
            'isinstance': isinstance,
            'Enum': Enum,
            'EnumValue': EnumValue,
            'Packet': Packet,
            'TypeAlias': TypeAlias,
            'Field': Field,
            'DataType': DataType,
            'Direction': Direction,
            'c_generator': self,
        })

    def generate(self, ast: Program):
        self._ensure_output_dir()
        self._generate_header_file(ast)
        self._generate_source_file(ast)

    def _ensure_output_dir(self):
        os.makedirs(self.output_dir, exist_ok=True)

    def _generate_header_file(self, ast: Program):
        template = self.env.get_template('packet.h.jinja2')
        output = template.render(program=ast)
        with open(os.path.join(self.output_dir, 'nemesis_packets.h'), 'w', encoding='utf-8') as f:
            f.write(output)

    def _generate_source_file(self, ast: Program):
        template = self.env.get_template('packet.c.jinja2')
        output = template.render(program=ast)
        with open(os.path.join(self.output_dir, 'nemesis_packets.c'), 'w', encoding='utf-8') as f:
            f.write(output)

    @staticmethod
    def c_type(field: Field) -> str:
        return CGenerator._resolve_c_type(field.data_type)

    @staticmethod
    def _resolve_c_type(dt: DataType) -> str:
        if dt.is_array:
            base = CGenerator._resolve_c_type(DataType(dt.name))
            if dt.array_size is not None:
                return f"{base} [{dt.array_size}]"
            return f"{base}*"

        type_map = {
            'u8': 'uint8_t', 'u16': 'uint16_t', 'u32': 'uint32_t', 'u64': 'uint64_t',
            'i8': 'int8_t', 'i16': 'int16_t', 'i32': 'int32_t', 'i64': 'int64_t',
            'f32': 'float', 'f64': 'double',
            'bool': 'bool', 'string': 'char*',
        }
        return type_map.get(dt.name, dt.name)

    @staticmethod
    def c_default_value(field: Field) -> str:
        if field.default_value is None:
            return ''
        if isinstance(field.default_value, str):
            return f' = "{field.default_value}"'
        if isinstance(field.default_value, bool):
            return f' = {"true" if field.default_value else "false"}'
        return f' = {field.default_value}'

    @staticmethod
    def generic_type_name(packet: Packet) -> str:
        if packet.generic_params:
            return f"{packet.name}_{'_'.join(packet.generic_params)}"
        return packet.name

    @staticmethod
    def direction_comment(packet: Packet) -> str:
        labels = {
            Direction.CLIENT: "client -> server",
            Direction.SERVER: "server -> client",
            Direction.BOTH: "bidirectional",
        }
        return labels.get(packet.direction, "")
