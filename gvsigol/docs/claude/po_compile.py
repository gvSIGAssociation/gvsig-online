# -*- coding: utf-8 -*-
"""
Compilador mínimo .po -> .mo (no hay gettext/msgfmt/polib en los contenedores ni en el host).

    python3 po_compile.py fichero.po [fichero.mo]      # compila
    python3 po_compile.py --check fichero.po fichero.mo  # compara con un .mo existente (mismo catálogo)

Formato .mo como Tools/i18n/msgfmt.py de CPython. Omite las entradas «fuzzy» y las vacías, como msgfmt.
"""
import array
import ast
import gettext
import io
import struct
import sys


def parse(path):
    """{(msgctxt, msgid[, msgid_plural]): msgstr | [msgstr0, msgstr1…]} sin fuzzy ni vacías."""
    entries = {}
    state = {}
    section = None
    fuzzy = False

    def flush():
        nonlocal state, fuzzy
        # La cabecera (msgid "") se conserva aunque sea fuzzy, como GNU msgfmt: lleva el charset
        if 'msgid' in state and (not fuzzy or state['msgid'] == ''):
            msgid = state['msgid']
            ctxt = state.get('msgctxt')
            key_id = msgid if ctxt is None else ctxt + '\x04' + msgid
            if 'msgid_plural' in state:
                forms = [state[k] for k in sorted(k for k in state if isinstance(k, tuple))]
                if any(forms) or msgid == '':
                    entries[key_id + '\x00' + state['msgid_plural']] = '\x00'.join(f for f in forms)
            elif state.get('msgstr') or msgid == '':
                entries[key_id] = state.get('msgstr', '')
        state = {}
        fuzzy = False

    with open(path, encoding='utf-8') as fh:
        for raw in fh:
            line = raw.strip()
            if line.startswith('#,') and 'fuzzy' in line:
                if 'msgid' in state and 'msgstr' in state or any(isinstance(k, tuple) for k in state):
                    flush()
                fuzzy = True
                continue
            if not line:
                # Línea en blanco: fin de entrada. Una marca fuzzy suelta (p. ej. de una entrada obsoleta
                # «#~») no debe pasar a la entrada siguiente.
                if 'msgstr' in state or any(isinstance(k, tuple) for k in state):
                    flush()
                else:
                    state, fuzzy = {}, False
                continue
            if line.startswith('#'):
                continue
            if line.startswith('msgctxt'):
                if 'msgstr' in state or any(isinstance(k, tuple) for k in state):
                    keep = fuzzy
                    flush()
                    fuzzy = keep
                section = 'msgctxt'
                state[section] = ast.literal_eval(line[7:].strip())
            elif line.startswith('msgid_plural'):
                section = 'msgid_plural'
                state[section] = ast.literal_eval(line[12:].strip())
            elif line.startswith('msgid'):
                if 'msgstr' in state or any(isinstance(k, tuple) for k in state):
                    keep = fuzzy
                    flush()
                    fuzzy = keep
                section = 'msgid'
                state[section] = ast.literal_eval(line[5:].strip())
            elif line.startswith('msgstr['):
                idx = int(line[7:line.index(']')])
                section = ('msgstr', idx)
                state[section] = ast.literal_eval(line[line.index(']') + 1:].strip())
            elif line.startswith('msgstr'):
                section = 'msgstr'
                state[section] = ast.literal_eval(line[6:].strip())
            elif line.startswith('"') and section is not None:
                state[section] += ast.literal_eval(line)
    flush()
    return entries


def generate(entries):
    keys = sorted(entries.keys())
    offsets, ids, strs = [], b'', b''
    for key in keys:
        k, v = key.encode('utf-8'), entries[key].encode('utf-8')
        offsets.append((len(ids), len(k), len(strs), len(v)))
        ids += k + b'\0'
        strs += v + b'\0'
    keystart = 7 * 4 + 16 * len(keys)
    valuestart = keystart + len(ids)
    koffsets, voffsets = [], []
    for o1, l1, o2, l2 in offsets:
        koffsets += [l1, o1 + keystart]
        voffsets += [l2, o2 + valuestart]
    output = struct.pack('Iiiiiii', 0x950412de, 0, len(keys), 7 * 4, 7 * 4 + len(keys) * 8, 0, 0)
    output += array.array('i', koffsets + voffsets).tobytes()
    return output + ids + strs


def catalog(mo_bytes):
    return gettext.GNUTranslations(io.BytesIO(mo_bytes))._catalog


if __name__ == '__main__':
    if sys.argv[1] == '--check':
        built = catalog(generate(parse(sys.argv[2])))
        with open(sys.argv[3], 'rb') as fh:
            existing = catalog(fh.read())
        same = built == existing
        missing = set(existing) - set(built)
        extra = set(built) - set(existing)
        diff = [k for k in set(built) & set(existing) if built[k] != existing[k]]
        print('{} idéntico={} entradas={} faltan={} sobran={} distintas={}'.format(
            sys.argv[2], same, len(built), len(missing), len(extra), len(diff)))
        sys.exit(0 if same else 1)
    po = sys.argv[1]
    mo = sys.argv[2] if len(sys.argv) > 2 else po[:-3] + '.mo'
    with open(mo, 'wb') as fh:
        fh.write(generate(parse(po)))
    print('compilado', mo)
