"""Read-only artifact validation helpers for USB image verification."""
import json
from pathlib import Path
import stat
import struct
import unicodedata


def ordinary(path, directory=False):
    path = Path(path).absolute()
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError('Symlink artifact path')
    mode = path.stat().st_mode
    if not (stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)):
        raise ValueError('Ordinary artifact file/directory required')
    return path


def canonical(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode()


class Fat:
    """Bounded FAT32 reader; never writes a FAT or follows a host path."""
    def __init__(self, path, label):
        self.path = ordinary(path)
        self.size = self.path.stat().st_size
        self.stream = self.path.open('rb')
        try:
            boot = self.read(0, 512)
            self.sector = struct.unpack_from('<H', boot, 11)[0]
            self.cluster_sectors = boot[13]
            reserved = struct.unpack_from('<H', boot, 14)[0]
            copies = boot[16]
            total, fat_size = struct.unpack_from('<II', boot, 32)
            self.root = struct.unpack_from('<I', boot, 44)[0]
            if (boot[510:] != b'\x55\xaa' or self.sector != 512 or self.cluster_sectors not in (1,2,4,8,16,32,64,128)
                    or copies != 2 or reserved < 2 or not fat_size or total * 512 > self.path.stat().st_size
                    or struct.unpack_from('<H', boot, 17)[0] != 0 or struct.unpack_from('<H', boot, 22)[0] != 0
                    or boot[71:82].decode('ascii').rstrip() != label):
                raise ValueError('Invalid FAT32 volume geometry/label')
            self.start = (reserved + copies * fat_size) * 512
            self.cluster_bytes = self.cluster_sectors * 512
            self.count = (total - reserved - copies * fat_size) // self.cluster_sectors
            if not 65525 <= self.count < 0x0ffffff5 or fat_size * 512 < (self.count + 2) * 4:
                raise ValueError('Invalid FAT32 cluster count')
            self.table = self.read(reserved * 512, fat_size * 512)
            if self.table != self.read((reserved + fat_size) * 512, fat_size * 512):
                raise ValueError('FAT copies disagree')
            backup = struct.unpack_from('<H', boot, 50)[0]
            if not 0 < backup < reserved or self.read(backup * 512, 512) != boot:
                raise ValueError('FAT boot copies disagree')
            self.uuid = f'{struct.unpack_from("<I", boot, 67)[0]:08X}'
            self.owned = set()
            self.files = {}; self.directories = []
            self.walk(self.root, '', 0)
        except BaseException:
            self.stream.close()
            raise

    def close(self):
        self.stream.close()

    def read(self, offset, size):
        if offset < 0 or size < 0 or offset + size > self.size:
            raise ValueError('FAT read outside image')
        self.stream.seek(offset); value = self.stream.read(size)
        if len(value) != size:
            raise ValueError('Truncated FAT data')
        return value

    def chain(self, first):
        result = []
        while first < 0x0ffffff8:
            if not 2 <= first < self.count + 2 or first in self.owned:
                raise ValueError('Invalid, cyclic or cross-linked FAT chain')
            self.owned.add(first); result.append(first)
            first = struct.unpack_from('<I', self.table, first * 4)[0] & 0x0fffffff
        return result

    def walk(self, cluster, prefix, depth):
        if depth > 32 or len(self.files) + len(self.directories) > 10000:
            raise ValueError('FAT inventory exceeds limits')
        long = []; expected = 0; checksum = None
        chain = self.chain(cluster)
        if len(chain) * self.cluster_bytes > 8 * 1024**2:
            raise ValueError('FAT directory exceeds limit')
        directory = b''.join(self.read(self.start + (c-2) * self.cluster_bytes, self.cluster_bytes) for c in chain)
        seen = set()
        for offset in range(0, len(directory), 32):
            entry = directory[offset:offset+32]
            if entry[0] == 0:
                break
            if entry[0] == 0xe5:
                long = []; expected = 0; continue
            attrs = entry[11]
            if attrs == 15:
                ordinal = entry[0] & 31
                if entry[0] & 64:
                    if not 1 <= ordinal <= 20:
                        raise ValueError('Invalid FAT long filename')
                    long = [None] * ordinal; expected = ordinal; checksum = entry[13]
                if not expected or ordinal != expected or entry[13] != checksum or entry[12] or entry[26:28] != b'\0\0':
                    raise ValueError('Broken FAT long filename sequence')
                long[ordinal-1] = entry[1:11] + entry[14:26] + entry[28:32]
                expected -= 1; continue
            alias = bytearray(entry[:11]); alias[0] = 0xe5 if alias[0] == 5 else alias[0]
            if long:
                value = 0
                for byte in entry[:11]: value = (((value & 1) << 7) + (value >> 1) + byte) & 255
                if expected or value != checksum:
                    raise ValueError('FAT long filename checksum mismatch')
                name = b''.join(long).decode('utf-16le').split('\0', 1)[0].rstrip('\uffff')
            else:
                stem = alias[:8].decode('cp437').rstrip(); suffix = alias[8:].decode('cp437').rstrip()
                if entry[12] & 8: stem = stem.lower()
                if entry[12] & 16: suffix = suffix.lower()
                name = stem + ('.' + suffix if suffix else '')
            long = []; expected = 0
            if attrs & 8 or name in ('.', '..'):
                continue
            folded=unicodedata.normalize('NFC',name).casefold()
            if not name or any(c in name for c in '/\\\0') or folded in seen or attrs & 0xc0:
                raise ValueError('Unsafe or colliding FAT name')
            seen.add(folded)
            if len(self.files)+len(self.directories)>=10000:raise ValueError('FAT inventory limit')
            path = prefix + name
            first = struct.unpack_from('<H', entry, 26)[0] | struct.unpack_from('<H', entry, 20)[0] << 16
            size = struct.unpack_from('<I', entry, 28)[0]
            if attrs & 16:
                if size:
                    raise ValueError('Invalid FAT directory size')
                self.directories.append(path); self.walk(first, path + '/', depth + 1)
            else:
                blocks = self.chain(first) if first else []
                if len(blocks) != (size + self.cluster_bytes - 1) // self.cluster_bytes:
                    raise ValueError('FAT file size/chain mismatch')
                self.files[path] = (size, blocks)
