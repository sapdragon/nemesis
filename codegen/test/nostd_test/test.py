#!/usr/bin/env python3
"""
XOR Trampoline Obfuscator v2
- Skips security cookie XORs (xor reg, rsp/rbp)
- Relocates RIP-relative addressing in stolen instructions
- Skips instructions that steal across basic block boundaries
- x64 PE only
"""

import pefile
import capstone
from capstone import x86_const
import struct
import random
import sys
import os

# ── constants ────────────────────────────────────────────────────────
SECTION_NAME   = b".tramp\x00\x00"
SECTION_SIZE   = 0x10000
JMP_SIZE       = 5

BLOCK_TERMINATORS = {
    "jmp", "je", "jne", "jz", "jnz", "jg", "jl", "jge", "jle",
    "ja", "jb", "jae", "jbe", "jo", "jno", "js", "jns", "jp", "jnp",
    "jcxz", "jecxz", "jrcxz", "loop", "loope", "loopne",
    "call", "ret", "retn", "int", "int3", "syscall", "sysenter",
    "ud2", "hlt",
}

# registers used in security cookie patterns
COOKIE_REGS = {
    x86_const.X86_REG_RSP, x86_const.X86_REG_RBP,
    x86_const.X86_REG_ESP, x86_const.X86_REG_EBP,
}

# ── junk generators ─────────────────────────────────────────────────
def junk_nop_sled(n=None):
    nops = [
        b"\x90",
        b"\x66\x90",
        b"\x0f\x1f\x00",
        b"\x0f\x1f\x40\x00",
        b"\x0f\x1f\x44\x00\x00",
    ]
    if n is None:
        n = random.randint(1, 3)
    out = b""
    for _ in range(n):
        out += random.choice(nops)
    return out

def junk_push_pop():
    reg = random.choice([0, 1, 2, 3, 5, 6, 7])
    push = bytes([0x50 + reg])
    pop  = bytes([0x58 + reg])
    mid  = junk_nop_sled(random.randint(0, 2))
    return push + mid + pop

def junk_xchg_xchg():
    r1 = random.choice([0, 1, 2, 3, 5, 6, 7])
    r2 = random.choice([0, 1, 2, 3, 5, 6, 7])
    if r1 == r2:
        r2 = (r1 + 1) % 8
        if r2 == 4:
            r2 = 5
    modrm = 0xC0 | (r1 << 3) | r2
    xchg = bytes([0x48, 0x87, modrm])  # REX.W — 64-bit xchg, won't zero upper 32
    return xchg + junk_nop_sled(random.randint(0, 1)) + xchg

def junk_lea_self():
    reg = random.choice([0, 1, 2, 3, 6, 7])
    modrm = 0x40 | (reg << 3) | reg
    return bytes([0x48, 0x8D, modrm, 0x00])

def generate_junk():
    generators = [junk_nop_sled, junk_push_pop, junk_xchg_xchg, junk_lea_self]
    n = random.randint(2, 4)
    out = b""
    for _ in range(n):
        out += random.choice(generators)()
    return out

# ── RIP-relative relocation ─────────────────────────────────────────
def is_rip_relative(insn):
    """Check if instruction uses RIP-relative addressing"""
    for op in insn.operands:
        if op.type == x86_const.X86_OP_MEM:
            if op.mem.base == x86_const.X86_REG_RIP:
                return True
    return False

def get_rip_disp_offset(insn_bytes, insn_size):
    """
    Find the offset of the RIP-relative displacement within the instruction bytes.
    In x64, RIP-relative uses ModRM with mod=00, rm=101 (disp32).
    The displacement is always the last 4 bytes before any immediate.
    
    Strategy: the disp32 for [RIP+disp32] is encoded right after the ModRM/SIB,
    and we know the total instruction size. We scan for the ModRM byte pattern.
    """
    # We need to find where the disp32 lives in the instruction encoding.
    # For RIP-relative: ModRM has mod=00, r/m=101
    # This means ModRM & 0xC7 == 0x05
    
    # Skip prefixes
    i = 0
    # REX prefix range: 0x40-0x4F
    # Legacy prefixes: 0x66, 0x67, 0xF0, 0xF2, 0xF3, 0x26, 0x2E, 0x36, 0x3E, 0x64, 0x65
    legacy_prefixes = {0x66, 0x67, 0xF0, 0xF2, 0xF3, 0x26, 0x2E, 0x36, 0x3E, 0x64, 0x65}
    
    while i < insn_size:
        b = insn_bytes[i]
        if b in legacy_prefixes:
            i += 1
            continue
        if 0x40 <= b <= 0x4F:  # REX
            i += 1
            continue
        break
    
    # Now at opcode
    opcode_start = i
    if insn_bytes[i] == 0x0F:
        i += 1
        if i < insn_size and insn_bytes[i] in (0x38, 0x3A):
            i += 1  # 3-byte opcode
        i += 1  # 2nd/3rd opcode byte
    else:
        i += 1  # 1-byte opcode
    
    # Now at ModRM
    if i >= insn_size:
        return None
    
    modrm = insn_bytes[i]
    mod = (modrm >> 6) & 3
    rm  = modrm & 7
    
    if mod == 0 and rm == 5:
        # RIP-relative! disp32 starts at i+1
        disp_offset = i + 1
        if disp_offset + 4 <= insn_size:
            return disp_offset
    
    return None

def relocate_rip_relative(insn, original_va, new_va):
    """
    Relocate a RIP-relative instruction from original_va to new_va.
    Returns new instruction bytes with adjusted displacement.
    """
    insn_bytes = bytearray(insn.bytes)
    insn_size  = insn.size
    
    disp_offset = get_rip_disp_offset(insn_bytes, insn_size)
    if disp_offset is None:
        return None  # can't relocate, skip this instruction
    
    # original displacement
    old_disp = struct.unpack_from("<i", insn_bytes, disp_offset)[0]
    
    # absolute target = original_rip_at_next_insn + old_disp
    original_next_rip = original_va + insn_size
    abs_target = original_next_rip + old_disp
    
    # new displacement = abs_target - new_rip_at_next_insn
    new_next_rip = new_va + insn_size
    new_disp = abs_target - new_next_rip
    
    # check if fits in int32
    if new_disp > 0x7FFFFFFF or new_disp < -0x80000000:
        return None  # too far, can't relocate with disp32
    
    struct.pack_into("<i", insn_bytes, disp_offset, new_disp)
    return bytes(insn_bytes)

# ── security cookie detection ───────────────────────────────────────
def is_security_cookie_xor(insn):
    """
    Detect xor reg, rsp / xor reg, rbp patterns used for security cookies.
    Also skip xor rsp, reg / xor rbp, reg.
    """
    if len(insn.operands) != 2:
        return False
    
    op0 = insn.operands[0]
    op1 = insn.operands[1]
    
    # xor reg, rsp/rbp  or  xor rsp/rbp, reg
    if op0.type == x86_const.X86_OP_REG and op0.reg in COOKIE_REGS:
        return True
    if op1.type == x86_const.X86_OP_REG and op1.reg in COOKIE_REGS:
        return True
    
    return False

# ── PE manipulation ─────────────────────────────────────────────────
def align(value, alignment):
    return (value + alignment - 1) & ~(alignment - 1)

def add_section(pe, name, size):
    file_align = pe.OPTIONAL_HEADER.FileAlignment
    sect_align = pe.OPTIONAL_HEADER.SectionAlignment

    last_section = pe.sections[-1]

    new_va = align(
        last_section.VirtualAddress + last_section.Misc_VirtualSize,
        sect_align
    )
    new_raw_offset = align(
        last_section.PointerToRawData + last_section.SizeOfRawData,
        file_align
    )
    raw_size = align(size, file_align)

    header = bytearray(40)
    header[0:len(name)] = name[:8]
    struct.pack_into("<I", header, 8,  size)
    struct.pack_into("<I", header, 12, new_va)
    struct.pack_into("<I", header, 16, raw_size)
    struct.pack_into("<I", header, 20, new_raw_offset)
    struct.pack_into("<I", header, 36, 0xE0000060)  # READ|EXEC|CODE|INITIALIZED

    section_table_offset = (
        pe.OPTIONAL_HEADER.get_file_offset() +
        pe.FILE_HEADER.SizeOfOptionalHeader
    )
    new_header_offset = section_table_offset + pe.FILE_HEADER.NumberOfSections * 40

    first_section_raw = pe.sections[0].PointerToRawData
    if new_header_offset + 40 > first_section_raw:
        print("[!] No room for new section header!")
        sys.exit(1)

    data = bytearray(pe.__data__)
    data[new_header_offset:new_header_offset + 40] = header

    if len(data) < new_raw_offset + raw_size:
        data += b"\x00" * (new_raw_offset + raw_size - len(data))

    struct.pack_into("<H", data,
        pe.FILE_HEADER.get_file_offset() + 2,
        pe.FILE_HEADER.NumberOfSections + 1
    )

    new_image_size = align(new_va + size, sect_align)
    struct.pack_into("<I", data,
        pe.OPTIONAL_HEADER.get_file_offset() + 56,
        new_image_size
    )

    return bytes(data), new_va, new_raw_offset, raw_size

def make_jmp(from_va, to_va):
    rel = to_va - (from_va + JMP_SIZE)
    return b"\xE9" + struct.pack("<i", rel)

def find_text_section(pe):
    for s in pe.sections:
        if b".text" in s.Name:
            return s
    for s in pe.sections:
        if s.Characteristics & 0x20000000:
            return s
    return None

# ── main logic ──────────────────────────────────────────────────────
def process(input_path, output_path, skip_zero_xors=True, max_patches=0):
    print(f"[*] Loading {input_path}")
    pe = pefile.PE(input_path)

    if pe.FILE_HEADER.Machine != 0x8664:
        print("[!] Only x64 PE supported")
        sys.exit(1)

    image_base = pe.OPTIONAL_HEADER.ImageBase
    text_section = find_text_section(pe)
    if not text_section:
        print("[!] No .text section found")
        sys.exit(1)

    text_va   = text_section.VirtualAddress
    text_raw  = text_section.PointerToRawData
    text_size = text_section.SizeOfRawData
    text_data = pe.__data__[text_raw:text_raw + text_size]

    print(f"[*] .text at VA 0x{text_va:X}, size 0x{text_size:X}")

    # disassemble
    md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
    md.detail = True

    instructions = list(md.disasm(text_data, text_va))
    print(f"[*] Disassembled {len(instructions)} instructions")

    xor_candidates = []
    skipped_cookie  = 0
    skipped_rip_far = 0
    skipped_small   = 0

    for i, ins in enumerate(instructions):
        if ins.mnemonic != "xor":
            continue

        # skip xor reg, reg (zeroing)
        if skip_zero_xors and len(ins.operands) == 2:
            op0 = ins.operands[0]
            op1 = ins.operands[1]
            if (op0.type == x86_const.X86_OP_REG and
                op1.type == x86_const.X86_OP_REG and
                op0.reg == op1.reg):
                continue

        # skip security cookie xors
        if is_security_cookie_xor(ins):
            skipped_cookie += 1
            continue

        # gather stolen bytes
        stolen_insns = [ins]
        total_len = ins.size
        idx = i + 1

        while total_len < JMP_SIZE and idx < len(instructions):
            next_ins = instructions[idx]
            if next_ins.mnemonic in BLOCK_TERMINATORS:
                break
            # don't steal security cookie instructions either
            if (next_ins.mnemonic == "xor" and
                hasattr(next_ins, 'operands') and
                is_security_cookie_xor(next_ins)):
                break
            stolen_insns.append(next_ins)
            total_len += next_ins.size
            idx += 1

        if total_len < JMP_SIZE:
            skipped_small += 1
            continue

        # check if any stolen instruction has RIP-relative that needs relocation
        has_rip_rel = any(is_rip_relative(si) for si in stolen_insns)

        xor_candidates.append({
            "va":            ins.address,
            "file_offset":   text_raw + (ins.address - text_va),
            "stolen_insns":  stolen_insns,
            "stolen_len":    total_len,
            "has_rip_rel":   has_rip_rel,
            "disasm":        f"{ins.mnemonic} {ins.op_str}",
        })

    print(f"[*] Found {len(xor_candidates)} patchable XOR instructions")
    print(f"[*] Skipped {skipped_cookie} security cookie XORs")
    print(f"[*] Skipped {skipped_small} too-small instructions")

    if not xor_candidates:
        print("[!] Nothing to patch")
        sys.exit(0)

    if max_patches > 0:
        random.shuffle(xor_candidates)
        xor_candidates = xor_candidates[:max_patches]
        print(f"[*] Limiting to {max_patches} patches")

    # add new section
    data, tramp_va, tramp_raw, tramp_raw_size = add_section(
        pe, SECTION_NAME, SECTION_SIZE
    )
    data = bytearray(data)

    print(f"[*] Added section at VA 0x{tramp_va:X}, raw 0x{tramp_raw:X}")

    tramp_cursor = 0
    patched = 0
    reloc_fixed = 0
    reloc_skipped = 0

    for cand in xor_candidates:
        junk_before = generate_junk()
        junk_after  = generate_junk()

        # build relocated stolen bytes
        relocated_bytes = bytearray()
        current_tramp_va = tramp_va + tramp_cursor + len(junk_before)
        reloc_ok = True

        for si in cand["stolen_insns"]:
            if is_rip_relative(si):
                new_bytes = relocate_rip_relative(
                    si, si.address, current_tramp_va + len(relocated_bytes)
                )
                if new_bytes is None:
                    reloc_ok = False
                    break
                relocated_bytes += new_bytes
                reloc_fixed += 1
            else:
                relocated_bytes += bytearray(si.bytes)

        if not reloc_ok:
            reloc_skipped += 1
            continue

        # build trampoline
        tramp_body = junk_before + bytes(relocated_bytes) + junk_after

        return_va = cand["va"] + cand["stolen_len"]
        jmp_back  = make_jmp(tramp_va + tramp_cursor + len(tramp_body), return_va)

        trampoline = tramp_body + jmp_back
        total_tramp = len(trampoline)

        if tramp_cursor + total_tramp > SECTION_SIZE:
            print("[!] Trampoline section full, stopping")
            break

        # write trampoline
        tramp_file_pos = tramp_raw + tramp_cursor
        data[tramp_file_pos:tramp_file_pos + total_tramp] = trampoline

        # patch original
        jmp_to_tramp = make_jmp(cand["va"], tramp_va + tramp_cursor)
        nop_pad = b"\x90" * (cand["stolen_len"] - JMP_SIZE)
        patch = jmp_to_tramp + nop_pad

        off = cand["file_offset"]
        data[off:off + cand["stolen_len"]] = patch

        rip_tag = " [RIP-fixed]" if cand["has_rip_rel"] else ""
        print(f"  [+] {cand['disasm']:40s} @ 0x{cand['va']:X} -> 0x{tramp_va + tramp_cursor:X}{rip_tag}")

        tramp_cursor += total_tramp
        patched += 1

    with open(output_path, "wb") as f:
        f.write(bytes(data))

    print(f"\n[*] Done!")
    print(f"[*] Patched:         {patched}")
    print(f"[*] RIP-relocated:   {reloc_fixed}")
    print(f"[*] Skipped (reloc): {reloc_skipped}")
    print(f"[*] Section used:    {tramp_cursor} / {SECTION_SIZE} bytes")
    print(f"[*] Output:          {output_path}")

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="XOR Trampoline Obfuscator v2")
    parser.add_argument("input",  help="Input PE (x64)")
    parser.add_argument("output", help="Output PE")
    parser.add_argument("--include-zero-xors", action="store_true",
                        help="Also patch xor reg,reg (zeroing idioms)")
    parser.add_argument("--max-patches", type=int, default=0,
                        help="Max number of XORs to patch (0 = all)")
    args = parser.parse_args()

    process(
        args.input,
        args.output,
        skip_zero_xors=not args.include_zero_xors,
        max_patches=args.max_patches,
    )