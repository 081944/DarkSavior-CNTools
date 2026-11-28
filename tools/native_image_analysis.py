"""Bounded SH-2 data-flow analysis of the reviewed compressed tile-copy ABI.

Finds code by instruction signatures and resolves addresses from self-relations.
No PROGRAM number, primary table location, image index or rectangle is input.
Results describe possible native paths, not scene reachability or final maps.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import hashlib
import struct
from program004_image_assets import decode_ring_lzss


# The complete instruction body of the reviewed upload wrapper, before its
# literal pool. Literal values (addresses) are deliberately read from the file.
COPY = bytes.fromhex(
    '2f862f962fa62fb62fc62fe64f227fdc6ef368436b536a636973e24032fc6c22'
    'd617d118e24432fc6522410b64e3548924488d0ee24c56816582d11367b3'
    '2f1632fc6222d1112f262fc62f96410b2fa67f14e24c32fc6222d10d6793'
    '66a365b364832f262fe6410b2fc67f0c6fe37f244f266ef66cf66bf66af6'
    '69f6000b68f6')
UNPACK = bytes.fromhex('4f2267636655d103410b666d4f26000b0009')
# Reviewed rectangle writer body, with its final literal pool excluded.
RECT_SHA = '536ea69e79ebec2bee430f89faeeb975e7261ca09cd9a5c77ff49ca6630700a4'
RECT_BYTES = 0xF4
MAX_SET = 32
STACK = 0xF0000000
PALETTE_COPY = bytes.fromhex(
    '2f86e1100517d61552619125321c031a081a48158f0773ff6845613373ff411522818df97202'
    'e700931737538d0e616351616233323c77017310321c612371087206622137538ff32121616371106010cb802100000b68f6')
PALETTE_SELECT = bytes.fromhex('2f864f22d106410b6843388cd105381cd105e501410b64834f26000b68f6')
PALETTE_FIXED = bytes.fromhex('d612911d5261d312e70f321c6035617377ff411522018df972025361921191116033011d02155361920d910d60330215616371106210e080600c220b000b2120')
PALETTE_PAIR = bytes.fromhex('d612911e5261d312e71f321c6035617377ff411522018df972025361911292126033022d01255361910e920e6033022d0125616371106210e080600c220b000b2120')


def word(data, at):
    return struct.unpack_from('>H', data, at)[0]


def literal(data, pc):
    op = word(data, pc)
    if op >> 12 == 13:
        at = ((pc + 4) & ~3) + (op & 255) * 4
        return struct.unpack_from('>I', data, at)[0]
    if op >> 12 != 9:
        raise ValueError('instruction is not a PC-relative literal load')
    at = pc + 4 + (op & 255) * 2
    return struct.unpack_from('>h', data, at)[0] & 0xFFFFFFFF


def positions(data, pattern):
    at = data.find(pattern)
    while at >= 0:
        if at % 2 == 0:
            yield at
        at = data.find(pattern, at + 1)


def providers(data):
    found = []
    for at in positions(data, COPY):
        try:
            unpack_address = literal(data, at + 0x22)
            rect_address = literal(data, at + 0x58)
            for unpack in positions(data, UNPACK):
                base = unpack_address - unpack
                rect = rect_address - base
                if base % 4 or not (0x200000 <= base < 0x300000 or 0x6000000 <= base < 0x6100000):
                    continue
                if rect < 0 or rect + RECT_BYTES > len(data):
                    continue
                if hashlib.sha256(data[rect:rect + RECT_BYTES]).hexdigest() != RECT_SHA:
                    continue
                found.append({'base': base, 'copy_offset': at, 'unpack_offset': unpack,
                              'rectangle_offset': rect, 'copy_address': base + at})
        except struct.error:
            continue
    return found


def palette_functions(data, base):
    result={}
    uploaders=set(positions(data,PALETTE_COPY))
    for name,pattern in [('select',PALETTE_SELECT),('fixed',PALETTE_FIXED),('pair',PALETTE_PAIR)]:
        for at in positions(data,pattern):
            if name=='select' and literal(data,at+0x10)-base not in uploaders:
                continue
            result[base+at]=(name,at)
    return result


def pointer_tables(data, base, calls):
    """Close a pointer run at its first payload, starting at actual reads."""
    result={}
    def target(at):
        if at%4 or not 0<=at<=len(data)-4:return None
        value=struct.unpack_from('>I',data,at)[0]-base
        return value if at+4<=value<len(data) else None
    for call in calls:
        for seed in call['source_pointer_reads']:
            if target(seed) is None:continue
            left=right=seed
            while seed-left<16384 and target(left-4) is not None:left-=4
            while right-seed<16384 and target(right+4) is not None:right+=4
            end=right+4
            values=[target(at) for at in range(left,end,4)]
            if len(values)>=2 and min(values)==end:
                result[left]={'offset':left,'end':end,'count':len(values),
                              'target_offsets':values,
                              'basis':'observed pointer reads; run closes at first payload'}
    for call in calls:
        call['pointer_table_entries']=[{'table_offset':table['offset'],'index':i}
            for table in result.values() for i,target_offset in enumerate(table['target_offsets'])
            if target_offset==call['header_offset'] and table['offset']+i*4 in call['source_pointer_reads']]
    return list(result.values())


def palette_event(data,base,helper,argument):
    kind,at=helper
    if kind=='select':
        selector=single(argument)
        if selector is None or selector>0x10000:return None
        uploader=literal(data,at+0x10)-base
        source=literal(data,at+0xC)+selector*2-base
        count=16*(word(data,at+0x12)&255)
        dest=literal(data,uploader+0xA)
        context=literal(data,uploader+6)
        copies={i+4:i+3 for i in range(0,count,16)};sets={}
    else:
        source=literal(data,at+6)-base
        count=(word(data,at+8)&255)+1
        dest=literal(data,at+2);context=literal(data,at)
        if kind=='fixed':
            copies={(literal(data,at+0x1C)-dest)//2:(literal(data,at+0x1E)-dest)//2}
            sets={(literal(data,at+0x28)-dest)//2:literal(data,at+0x2A)&65535}
        else:
            copies={(literal(data,at+0x1C)-dest)//2:(literal(data,at+0x1E)-dest)//2,
                    (literal(data,at+0x28)-dest)//2:(literal(data,at+0x2A)-dest)//2}
            sets={}
    if not 1<=count<=256 or not 0<=source<=len(data)-count*2:return None
    if any(not 0<=x<count or not 0<=y<count for x,y in copies.items()):return None
    if any(not 0<=x<count for x in sets):return None
    original=list(struct.unpack_from('>'+str(count)+'H',data,source));colors=original.copy()
    for x,y in copies.items():colors[x]=original[y]
    for x,y in sets.items():colors[x]=y
    return {'helper_offset':at,'source_offset':source,'colors':count,'words':colors,
            'relative_color_index':dest//2,'context_address':context,
            'copy_original_entries':copies,'set_entries':sets,
            'image_binding':'requires ordered scene/control-flow proof'}


@dataclass(frozen=True)
class Value:
    values: frozenset[int] | None = None
    reads: frozenset[int] = frozenset()
    origin: tuple | None = None


UNKNOWN = Value()


def val(number):
    return Value(frozenset([number & 0xFFFFFFFF]))


def calc(a, b, fn):
    reads = a.reads | b.reads
    if a.values is None or b.values is None:
        return Value(None, reads)
    values = frozenset(fn(x, y) & 0xFFFFFFFF for x in a.values for y in b.values)
    return Value(values if len(values) <= MAX_SET else None, reads)


def single(v):
    return next(iter(v.values)) if v.values is not None and len(v.values) == 1 else None


def signed(x):
    return x - 0x100000000 if x & 0x80000000 else x


@dataclass
class State:
    pc: int
    regs: list = field(default_factory=lambda: [UNKNOWN] * 15 + [val(STACK)])
    memory: dict = field(default_factory=dict)
    predicate: tuple | None = None
    macl: Value = UNKNOWN
    steps: int = 0
    opaque_calls: tuple = ()
    assumed_memory: dict = field(default_factory=dict)
    def clone(self):
        return State(self.pc, self.regs.copy(), self.memory.copy(), self.predicate,
                     self.macl, self.steps, self.opaque_calls, self.assumed_memory)


def load(data, base, state, address, size, signed_load=True):
    if address.values is None:
        return UNKNOWN
    values, reads = set(), set(address.reads)
    for ptr in address.values:
        if (ptr, size) in state.memory:
            item = state.memory[ptr, size]
            if item.values is None:
                return UNKNOWN
            values.update(item.values)
            reads.update(item.reads)
        elif 0 <= ptr - base <= len(data) - size:
            number = int.from_bytes(data[ptr - base:ptr - base + size], 'big', signed=signed_load)
            values.add(number & 0xFFFFFFFF)
            reads.add(ptr - base)
        else:
            if (ptr, size) in state.assumed_memory:
                item = state.assumed_memory[ptr, size]
                values.update(item.values)
                continue
            return Value(origin=(ptr, size)) if len(address.values) == 1 else UNKNOWN
    return Value(frozenset(values) if len(values) <= MAX_SET else None, frozenset(reads))


def store(state, address, size, value):
    if address.values is None:
        # Unknown object stores cannot establish file-backed constants.
        return
    for ptr in address.values:
        for key in list(state.memory):
            if key[0] < ptr + size and ptr < key[0] + key[1]:
                state.memory.pop(key)
        state.memory[ptr, size] = value if len(address.values) == 1 else UNKNOWN


def instruction(data, base, state, pc):
    """Known data instructions only. Unsupported opcodes stop this path."""
    op = word(data, pc)
    n, m = (op >> 8) & 15, (op >> 4) & 15
    r = state.regs
    hi, lo = op >> 12, op & 15
    if hi in (9, 13):
        r[n] = val(literal(data, pc))
    elif hi == 14:
        r[n] = val((op & 255) - (256 if op & 128 else 0))
    elif hi == 7:
        r[n] = calc(r[n], val((op & 255) - (256 if op & 128 else 0)), lambda a,b:a+b)
    elif hi == 6 and lo == 3:
        r[n] = r[m]
    elif hi == 6 and lo in (0,1,2,4,5,6):
        size = 1 << (lo & 3)
        r[n] = load(data, base, state, r[m], size)
        if lo >= 4 and n != m:
            r[m] = calc(r[m], val(size), lambda a,b:a+b)
    elif hi == 5:
        r[n] = load(data, base, state, calc(r[m], val(lo*4), lambda a,b:a+b), 4)
    elif hi == 1:
        store(state, calc(r[n], val(lo*4), lambda a,b:a+b), 4, r[m])
    elif hi == 2 and lo in (0,1,2,4,5,6):
        size = 1 << (lo & 3)
        if lo >= 4:
            r[n] = calc(r[n], val(size), lambda a,b:a-b)
        store(state, r[n], size, r[m])
    elif hi == 0 and lo in (12,13,14):
        r[n] = load(data, base, state, calc(r[0],r[m],lambda a,b:a+b),1 << (lo-12))
    elif hi == 0 and lo in (4,5,6):
        store(state,calc(r[0],r[n],lambda a,b:a+b),1 << (lo-4),r[m])
    elif hi == 6 and lo in (12,13,14,15):
        mask = 255 if lo in (12,14) else 65535
        source=r[m]
        converted=calc(source,val(mask),lambda a,b: (a&b) - ((b+1) if lo>=14 and (a&((b+1)//2)) else 0))
        r[n] = Value(converted.values,converted.reads,source.origin)
    elif hi == 3 and lo in (8,12):
        r[n] = calc(r[n],r[m],(lambda a,b:a+b) if lo==12 else (lambda a,b:a-b))
    elif hi == 2 and lo in (9,10,11):
        fn = {9:lambda a,b:a&b,10:lambda a,b:a^b,11:lambda a,b:a|b}[lo]
        r[n] = calc(r[n],r[m],fn)
    elif op & 0xFF00 in (0xC900,0xCA00,0xCB00):
        fn = {0xC900:lambda a,b:a&b,0xCA00:lambda a,b:a^b,0xCB00:lambda a,b:a|b}[op&0xFF00]
        r[0] = calc(r[0],val(op&255),fn)
    elif op & 0xF0FF in (0x4000,0x4008,0x4018,0x4028,0x4001,0x4009,0x4019,0x4029):
        shift = {0:1,8:2,0x18:8,0x28:16,1:1,9:2,0x19:8,0x29:16}[op&255]
        r[n] = calc(r[n],val(shift),(lambda a,b:a>>b) if op&1 else (lambda a,b:a<<b))
        if op&255 in (0,1): state.predicate=None
    elif hi == 0 and lo == 7:
        state.macl=calc(r[n],r[m],lambda a,b:a*b)
    elif op & 0xF0FF == 0x001A:
        r[n]=state.macl
    elif hi == 3 and lo in (0,2,3,6,7):
        state.predicate=(lo,n,m,r[n],r[m])
    elif hi == 2 and lo == 8:
        state.predicate=('tst',n,m,r[n],r[m])
    elif op & 0xF0FF in (0x4011,0x4015):
        state.predicate=(3 if op&255==0x11 else 7,n,-1,r[n],val(0))
    elif op & 0xFF00 == 0x8800:
        state.predicate=(0,0,-1,r[0],val((op&255)-(256 if op&128 else 0)))
    elif op & 0xF0FF == 0x4010:
        r[n]=calc(r[n],val(1),lambda a,b:a-b)
        state.predicate=(0,n,-1,r[n],val(0))
    elif op == 0x4F22:
        r[15]=calc(r[15],val(4),lambda a,b:a-b)
        store(state,r[15],4,UNKNOWN)
    elif op == 0x4F26:
        r[15]=calc(r[15],val(4),lambda a,b:a+b)
    elif op & 0xFF00 == 0xC700:
        r[0]=val(base+((pc+4)&~3)+(op&255)*4)
    elif op in (0x0009,0x0008,0x0018):
        if op != 0x0009: state.predicate=('fixed',op==0x18)
    else:
        return False
    return True


def branch(state, truth):
    pred=state.predicate
    if pred is None:return True
    if pred[0]=='fixed':return pred[1]==truth
    kind,n,m,a,b=pred
    fn={0:lambda x,y:x==y,2:lambda x,y:x>=y,3:lambda x,y:signed(x)>=signed(y),
        6:lambda x,y:x>y,7:lambda x,y:signed(x)>signed(y),'tst':lambda x,y:(x&y)==0}[kind]
    av=a.values
    # A proven unsigned upper bound makes an unknown selector finite.
    bound=single(b)
    if av is None and bound is not None and not truth and kind in (2,6):
        limit=bound+(kind==6)
        if 0 <= limit <= MAX_SET: av=frozenset(range(limit))
    if av is None or b.values is None:return True
    pairs=[(x,y) for x in av for y in b.values if fn(x,y)==truth]
    if not pairs:return False
    if n>=0:state.regs[n]=Value(frozenset(x for x,y in pairs),a.reads)
    if m>=0 and m!=n:state.regs[m]=Value(frozenset(y for x,y in pairs),b.reads)
    if a.origin and all(0<=x<128 for x,y in pairs):
        state.memory[a.origin]=state.regs[n]
    return True


def menu_selector_domains(data, base):
    """Recognize linked field initialization, bounded +/- updates and commit.

    This proves a menu transition preserves a domain, NOT a global invariant:
    saved settings, other writers and opaque callees remain unverified. All
    addresses, registers, field offsets and limits come from the input code.
    """
    def read_literal(pc):
        try:
            return literal(data, pc)
        except struct.error:
            return None

    def step(state, pc):
        try:
            return instruction(data, base, state, pc)
        except (struct.error, IndexError):
            return False

    def transition(start, field_register, initial):
        state = State(start)
        address = STACK + 0x100
        state.regs[field_register] = val(address)
        state.memory[address, 4] = val(initial)
        for _ in range(16):
            pc = state.pc
            if not 0 <= pc < len(data) - 3:
                return None
            op = word(data, pc)
            if op >> 12 == 10:
                if not step(state, pc + 2):
                    return None
                disp = op & 4095
                end = pc + 4 + (disp - (4096 if disp & 2048 else 0)) * 2
                return end, single(state.memory.get((address, 4), UNKNOWN))
            if op & 0xFF00 in (0x8900, 0x8B00, 0x8D00, 0x8F00):
                choices = []
                for truth in (False, True):
                    child = state.clone()
                    if branch(child, truth):
                        choices.append((truth, child))
                if len(choices) != 1:
                    return None
                truth, state = choices[0]
                delayed = bool(op & 0x400)
                if delayed and not step(state, pc + 2):
                    return None
                disp = (op & 255) - (256 if op & 128 else 0)
                taken = truth == (not bool(op & 0x200))
                state.pc = pc + 4 + disp * 2 if taken else pc + (4 if delayed else 2)
                if not start <= state.pc < start + 32:
                    return state.pc, single(state.memory.get((address, 4), UNKNOWN))
            elif step(state, pc):
                state.pc += 2
            else:
                return None
        return None

    result = []
    for setup in range(0, len(data) - 8, 2):
        a, b, c = (word(data, setup + i) for i in (0, 2, 4))
        offset_reg = (a >> 8) & 15
        field_reg, object_reg = (b >> 8) & 15, (b >> 4) & 15
        if a >> 12 != 9 or b & 0xF00F != 0x6003:
            continue
        if c != (0x300C | field_reg << 8 | offset_reg << 4):
            continue
        field_offset = read_literal(setup)
        if field_offset is None:
            continue
        # The setting byte is copied to exactly the object field addressed above.
        initializers = []
        for pc in range(max(0, setup - 96), setup - 6, 2):
            op = word(data, pc); reg = (op >> 8) & 15
            if op >> 12 != 13 or word(data, pc + 2) != 0x6000 | reg << 8 | reg << 4:
                continue
            store_op = 0x0006 | object_reg << 8 | reg << 4
            before = (pc >= 2 and word(data, pc - 2) >> 8 == 0x90
                      and read_literal(pc - 2) == field_offset and word(data, pc + 4) == store_op)
            after = (word(data, pc + 4) >> 8 == 0x90 and read_literal(pc + 4) == field_offset
                     and word(data, pc + 6) == store_op)
            if before or after:
                address = read_literal(pc)
                if address is not None and not base <= address < base + len(data):
                    initializers.append((pc, address))
        if len(initializers) != 1:
            continue
        init_pc, global_address = initializers[0]
        # Do not search across a second construction of this field register.
        stop = min(setup + 512, len(data) - 16)
        for pc in range(setup + 6, stop, 2):
            if word(data, pc) & 0xF00F == 0x6003 and (word(data, pc) >> 8) & 15 == field_reg:
                stop = pc
                break
        updates = []
        for pc in range(setup + 6, stop, 2):
            op = word(data, pc); reg = (op >> 8) & 15
            if op != 0x6002 | reg << 8 | field_reg << 4:
                continue
            # Only short compare/update blocks; never interpret a following call.
            next_op = word(data, pc + 2)
            if next_op != 0x4015 | reg << 8 and next_op >> 12 != 14:
                continue
            samples = [transition(pc, field_reg, x) for x in range(128)]
            if any(sample is None for sample in samples) or len({s[0] for s in samples}) != 1:
                continue
            values = [s[1] for s in samples]
            if values == [max(0, x - 1) for x in range(128)]:
                updates.append(('decrement', pc, samples[0][0], None))
            for limit in range(1, MAX_SET):
                if values == [x + 1 if x < limit else x for x in range(128)]:
                    updates.append(('increment', pc, samples[0][0], limit))
        pairs = [(down, up) for down in updates for up in updates
                 if down[0] == 'decrement' and up[0] == 'increment' and down[2] == up[2]]
        if len(pairs) != 1:
            continue
        down, up = pairs[0]
        # Recognize the big-endian low-byte commit; literal loads may occur
        # before or after it. Reject unrelated nearby stores.
        commits = []
        for pc in range(max(down[1], up[1]) + 2, min(stop, down[2]), 2):
            state = State(pc)
            state.regs[field_reg] = val(STACK + 0x100)
            state.memory[STACK + 0x103, 1] = val(73)
            for cursor in range(pc, min(pc + 14, stop), 2):
                op = word(data, cursor)
                if not (op >> 12 in (9, 13, 7) or op & 0xF00F in (0x6003, 0x6000, 0x2000)):
                    break
                if not step(state, cursor):
                    break
                if op & 0xF00F == 0x2000:
                    if single(state.memory.get((global_address, 1), UNKNOWN)) == 73:
                        commits.append(cursor)
                    break
        if len(set(commits)) != 1:
            continue
        result.append({'address': global_address, 'size': 1,
                       'values': list(range(up[3] + 1)), 'field_offset': field_offset,
                       'initialize_offset': init_pc, 'field_address_offset': setup,
                       'decrement_offset': down[1], 'increment_offset': up[1],
                       'commit_offset': commits[0], 'update_join_offset': down[2],
                       'scope': 'conditional menu domain, not a proven global invariant',
                       'requires': 'valid initial setting and no interfering writes, including opaque callees'})
    # Conflicting candidates must not silently choose a domain.
    return [item for item in result if sum(x['address'] == item['address'] for x in result) == 1]


def analyze(data: bytes, *, max_steps=150000, _selector_assumptions=None) -> dict:
    engines=providers(data)
    if len(engines)!=1:
        return {'providers':engines,'calls':[], 'status':'no-unique-copy-provider'}
    engine=engines[0];base=engine['base']
    palettes=palette_functions(data,base);palette_calls={};unresolved={}
    # Real function prologues and pointer-referenced block entries supply roots.
    roots=set(positions(data,bytes.fromhex('4f22')))
    for offset in range(0,len(data)-3,4):
        target=int.from_bytes(data[offset:offset+4],'big')-base
        if 0 <= target < len(data)-2 and target%2==0 and word(data,target)>>12 in (2,4,13,14):
            roots.add(target)
    queue=deque(State(root, assumed_memory=_selector_assumptions or {}) for root in sorted(roots))
    seen=set();calls={};steps=0;barriers=set()
    while queue and steps<max_steps:
        s=queue.popleft()
        try:
            while 0 <= s.pc < len(data)-3 and s.steps<600 and steps<max_steps:
                key=(s.pc,tuple(s.regs),tuple(sorted(s.memory.items())),s.predicate,s.macl)
                if key in seen:break
                seen.add(key);s.steps+=1;steps+=1
                pc=s.pc;op=word(data,pc)
                if op==0x000B:break
                if op&0xFF00 in (0x8900,0x8B00,0x8D00,0x8F00):
                    disp=(op&255)-(256 if op&128 else 0)
                    delayed=bool(op&0x0400)
                    for truth in (False,True):
                        child=s.clone()
                        if not branch(child,truth):continue
                        if delayed and not instruction(data,base,child,pc+2):continue
                        taken=truth==(not bool(op&0x0200))
                        child.pc=pc+4+disp*2 if taken else pc+(4 if delayed else 2)
                        queue.append(child)
                    break
                if op>>12==10:
                    disp=op&4095;disp-=4096 if disp&2048 else 0
                    if not instruction(data,base,s,pc+2):break
                    s.pc=pc+4+disp*2;continue
                if op&0xF0FF==0x402B:
                    target=s.regs[(op>>8)&15]
                    if not instruction(data,base,s,pc+2):break
                    if target.values is not None:
                        for address in target.values:
                            child=s.clone();child.pc=address-base;queue.append(child)
                    break
                if op&0xF0FF==0x400B or op>>12==11:
                    if op>>12==11:
                        disp=op&4095;disp-=4096 if disp&2048 else 0
                        target=base+pc+4+disp*2
                    else:target=single(s.regs[(op>>8)&15])
                    if not instruction(data,base,s,pc+2):break
                    if target==engine['copy_address']:
                        args=[load(data,base,s,calc(s.regs[15],val(i*4),lambda a,b:a+b),4) for i in range(4)]
                        w=single(s.regs[7]);h=single(args[0]);attr=single(args[2]);flag=single(args[3])
                        if w and h and 1<=w<=128 and 1<=h<=128 and flag is not None and args[1].values is not None:
                            for address in args[1].values:
                                header=address-base
                                if 0<=header<len(data)-2:
                                    record={'call_offset':pc,'header_offset':header,'tile_dimensions':[w,h],
                                        'order':'column-major' if flag else 'row-major','flag':flag,
                                        'map_attribute':attr,'source_pointer_reads':sorted(args[1].reads),
                                        'preceding_opaque_calls':list(s.opaque_calls),
                                        'confidence':'bounded path under SH-2 callee-saved register ABI',
                                        'final_display_layout':'not inferred','palette_binding':'unresolved'}
                                    calls[(pc,header,w,h,flag,attr)]=record
                        else:
                            unresolved[pc]={'call_offset':pc,'tile_dimensions':[w,h],
                                'reason':'source pointer or geometry depends on unresolved runtime values'}
                    else:
                        s.opaque_calls=(s.opaque_calls+(pc,))[-12:]
                    if target in palettes:
                        event=palette_event(data,base,palettes[target],s.regs[4])
                        if event:
                            event['call_offset']=pc
                            palette_calls[(pc,event['source_offset'])]=event
                    # SH-2 ABI: r0-r7 are volatile, r8-r14 and caller stack are preserved.
                    s.regs[:8]=[UNKNOWN]*8;s.predicate=None;s.macl=UNKNOWN
                    s.memory={k:v for k,v in s.memory.items() if STACK-0x10000<=k[0]<=STACK+0x10000}
                    s.pc=pc+4;continue
                if not instruction(data,base,s,pc):
                    barriers.add(pc);break
                s.pc=pc+2
        except (struct.error,IndexError):
            barriers.add(s.pc)
    for record in calls.values():
        try:
            header=record['header_offset'];packed=word(data,header)
            raw=decode_ring_lzss(data,header+2,packed)
            required=record['tile_dimensions'][0]*record['tile_dimensions'][1]*32
            record.update(compressed_bytes=packed,decoded_bytes=len(raw),
                          decoded_sha256=hashlib.sha256(raw).hexdigest(),
                          payload_fit='complete' if required==len(raw) else 'partial' if required<len(raw) else 'overrun')
        except ValueError as error:
            record.update(payload_fit='invalid-stream',decode_error=str(error))
    tables=pointer_tables(data,base,calls.values())
    result = {'providers':engines,'calls':sorted(calls.values(),key=lambda c:(c['call_offset'],c['header_offset'])),
            'pointer_tables':tables,
            'palette_calls':sorted(palette_calls.values(),key=lambda c:(c['call_offset'],c['source_offset'])),
            'unresolved_calls':list(unresolved.values()),
            'status':'budget-exhausted' if queue else 'bounded-analysis-complete',
            'steps':steps,'unsupported_offsets':sorted(barriers),
            'limitations':['static file memory; scene reachability and runtime writes not proven',
                           'function calls use standard SH-2 preserved-register ABI',
                           'unknown instructions stop a path; loops and total work are bounded']}
    if _selector_assumptions is None:
        domains = menu_selector_domains(data, base)
        result['selector_domains'] = domains
        result['conditional_calls'] = []
        if domains:
            assumptions = {(d['address'], d['size']): Value(frozenset(d['values'])) for d in domains}
            conditional = analyze(data, max_steps=max_steps, _selector_assumptions=assumptions)
            identity = lambda c: (c['call_offset'], c['header_offset'], tuple(c['tile_dimensions']), c['flag'], c['map_attribute'])
            existing = {identity(c) for c in result['calls']}
            for call in conditional['calls']:
                if identity(call) not in existing:
                    call['confidence'] = 'conditional on menu selector domains at runtime reads'
                    call['selector_assumptions'] = domains
                    result['conditional_calls'].append(call)
            result['conditional_analysis'] = {'status': conditional['status'], 'steps': conditional['steps']}
    return result
