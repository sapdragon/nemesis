"""
Protocol layout: opcode assignment, field shuffling, random padding.

All randomness is deterministic via seed so both sides produce identical layouts.
"""

import random
import hashlib
from dataclasses import dataclass, field as dc_field
from typing import Dict, List

from ..ast_nodes import Packet, Import, Direction


@dataclass
class ProtocolConfig:
    seed: int = 0
    session_rotation: bool = False
    max_padding: int = 7


class ProtocolLayout:
    def __init__(self, program, config: ProtocolConfig):
        self.config = config
        self.opcodes: Dict[str, int] = {}
        self.field_orders: Dict[str, list] = {}
        self.padding: Dict[str, List[int]] = {}
        self._compute(program)

    # -- public helpers ---------------------------------------------------

    def wire_fields(self, packet_name):
        """Return (fields, padding) tuple for a packet in wire order."""
        return self.field_orders.get(packet_name, []), self.padding.get(packet_name, [])

    # -- internals --------------------------------------------------------

    def _compute(self, program):
        packets = self._collect_packets(program.declarations)
        # Only non-internal, non-generic packets get opcodes
        wire_packets = [
            p for p in packets
            if p.direction != Direction.INTERNAL and not p.generic_params
        ]
        self.opcodes = self._assign_opcodes(wire_packets)

        for p in packets:
            if p.generic_params:
                continue
            if p.direction == Direction.INTERNAL:
                # Internal packets keep declaration order, no padding
                self.field_orders[p.name] = list(p.fields)
                self.padding[p.name] = [0] * len(p.fields)
            else:
                self.field_orders[p.name] = self._shuffle_fields(p)
                self.padding[p.name] = self._gen_padding(p)

    def _collect_packets(self, declarations):
        result = []
        for d in declarations:
            if isinstance(d, Packet):
                result.append(d)
            elif isinstance(d, Import):
                result.extend(self._collect_packets(d.imported_declarations))
        return result

    def _assign_opcodes(self, packets):
        """Fisher-Yates shuffle of index array seeded by config.seed."""
        rng = random.Random(self.config.seed)
        indices = list(range(len(packets)))
        for i in range(len(indices) - 1, 0, -1):
            j = rng.randint(0, i)
            indices[i], indices[j] = indices[j], indices[i]
        return {p.name: idx for p, idx in zip(packets, indices)}

    def _shuffle_fields(self, packet):
        if not packet.fields:
            return []
        h = hashlib.sha256(f"{self.config.seed}:{packet.name}".encode()).hexdigest()
        rng = random.Random(int(h[:16], 16))
        fields = list(packet.fields)
        for i in range(len(fields) - 1, 0, -1):
            j = rng.randint(0, i)
            fields[i], fields[j] = fields[j], fields[i]
        return fields

    def _gen_padding(self, packet):
        if not packet.fields:
            return []
        h = hashlib.sha256(f"{self.config.seed}:pad:{packet.name}".encode()).hexdigest()
        rng = random.Random(int(h[:16], 16))
        return [rng.randint(0, self.config.max_padding) for _ in range(len(packet.fields))]
