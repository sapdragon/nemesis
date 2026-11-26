#!/usr/bin/env python3
"""
Nemesis codegen CLI.

Usage:
  python generate_code.py <input.ns> <output_dir> [options]

Options:
  --lang c|cpp|cpp-nostd|go|all   Target language (default: all)
  --seed N                        Protocol seed for opcode/field shuffle (default: 0)
  --session-rotation              Enable session XOR rotation on opcodes
  --max-padding N                 Max random padding bytes between fields (default: 7)
"""

import sys
import os
import argparse

from nemesis_parser.lexer import Lexer
from nemesis_parser.parser import Parser
from nemesis_parser.codegen import (
    CGenerator, GoGenerator, CppGenerator, CppNostdGenerator,
    ProtocolConfig, ProtocolLayout,
)
from nemesis_parser.codegen.mba import MBAEngine

ALL_LANGS = ['c', 'cpp', 'cpp-nostd', 'go']


def main():
    parser = argparse.ArgumentParser(description='Nemesis protocol code generator')
    parser.add_argument('input_file', help='Input .ns file')
    parser.add_argument('output_dir', help='Output directory')
    parser.add_argument('--lang', choices=ALL_LANGS + ['all'], default='all',
                        help='Target language (default: all)')
    parser.add_argument('--seed', type=int, default=0,
                        help='Protocol seed for opcode/field shuffle')
    parser.add_argument('--session-rotation', action='store_true',
                        help='Enable session XOR rotation on opcodes')
    parser.add_argument('--max-padding', type=int, default=7,
                        help='Max random padding bytes (default: 7)')
    parser.add_argument('--mba', type=int, default=0, metavar='DEPTH',
                        help='MBA obfuscation depth (0=off, 3-6 recommended)')
    parser.add_argument('--mba-expand', type=int, default=1, metavar='N',
                        help='MBA expression expansion depth (default: 1)')

    args = parser.parse_args()

    with open(args.input_file, 'r') as f:
        code = f.read()

    lexer = Lexer(code)
    tokens = lexer.tokenize()
    ns_parser = Parser(tokens, args.input_file)
    ast = ns_parser.parse()

    config = ProtocolConfig(
        seed=args.seed,
        session_rotation=args.session_rotation,
        max_padding=args.max_padding,
    )
    layout = ProtocolLayout(ast, config)
    mba = MBAEngine(args.seed, args.mba, args.mba_expand) if args.mba > 0 else None

    langs = [args.lang] if args.lang != 'all' else ALL_LANGS

    for lang in langs:
        out = os.path.join(args.output_dir, lang)
        if lang == 'c':
            CGenerator(out).generate(ast)
            print(f'  C        -> {out}/')
        elif lang == 'cpp':
            CppGenerator(out, layout, args.session_rotation).generate(ast)
            print(f'  C++20    -> {out}/')
        elif lang == 'cpp-nostd':
            CppNostdGenerator(out, layout, args.session_rotation, mba).generate(ast)
            print(f'  C++ nstd -> {out}/')
        elif lang == 'go':
            GoGenerator(out, layout, args.session_rotation).generate(ast)
            print(f'  Go       -> {out}/')

    # Print opcode table
    print(f'\nOpcodes (seed={args.seed}):')
    for name, op in sorted(layout.opcodes.items(), key=lambda x: x[1]):
        pkt = ns_parser.defined_packets.get(name)
        direction = pkt.direction.value if pkt else '?'
        print(f'  {op:3d}  {name:30s}  @{direction}')

    if args.session_rotation:
        print('\nSession rotation: ENABLED (runtime XOR)')
    if mba:
        print(f'MBA obfuscation: depth={args.mba}, expand={args.mba_expand}')
    print('\nDone.')


if __name__ == '__main__':
    main()
