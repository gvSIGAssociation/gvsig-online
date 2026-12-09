# -*- coding: utf-8 -*-
"""Tablas que lee el SQL de una vista y su reescritura con los nombres del destino.

Al importar, una tabla del paquete puede cargarse con otro nombre (x → x_1, porque
x ya existe) o en otro esquema. Si la vista se crea con su SQL original sigue
leyendo «x», que en el destino es otra tabla con otros datos. Aquí se localizan
las relaciones que aparecen tras FROM / JOIN (también en subconsultas y listas
separadas por comas) y se sustituyen por las cargadas.

Se trabaja sobre los tokens de sqlparse: solo cambian los nombres de relación, el
resto del texto queda igual.
"""
import sqlparse
from sqlparse import tokens as T

_CLAUSE_END = {
    'WHERE', 'GROUP BY', 'ORDER BY', 'HAVING', 'LIMIT', 'OFFSET', 'UNION', 'UNION ALL',
    'EXCEPT', 'INTERSECT', 'WINDOW', 'FETCH', 'FOR', 'SELECT', 'RETURNING', 'VALUES',
}
_SKIP_AFTER_FROM = {'LATERAL', 'ONLY'}


def _is_ws(tok):
    return tok.is_whitespace or tok.ttype in T.Comment


def _ident_value(tok):
    """Nombre real de un token identificador (sin comillas; sin comillas → minúsculas)."""
    if tok.ttype in T.Literal.String.Symbol or (tok.value.startswith('"') and tok.value.endswith('"')):
        return tok.value[1:-1].replace('""', '"'), True
    return tok.value.lower(), False


def _is_ident(tok):
    if tok.ttype in T.Name or tok.ttype in T.Literal.String.Symbol:
        return True
    # Nombres de tabla que sqlparse toma por palabra clave no reservada (p. ej. «data»).
    return tok.ttype in T.Keyword and tok.value.replace('_', '').isalnum() and tok.value.upper() not in (
        _CLAUSE_END | _SKIP_AFTER_FROM | {'FROM', 'ON', 'USING', 'AS', 'JOIN'}
    )


def quote_ident(name):
    return '"%s"' % name.replace('"', '""')


def _relation_refs(sql):
    """Devuelve (sentencias, [(tokens_nombre, esquema|None, nombre)])."""
    statements = sqlparse.parse(sql)
    refs = []
    for stmt in statements:
        toks = [t for t in stmt.flatten() if not _is_ws(t)]
        ctes = _cte_names(toks)
        first_ref = len(refs)
        depth = 0
        from_depths = set()
        expect = False
        i = 0
        while i < len(toks):
            tok = toks[i]
            val = tok.value
            if tok.ttype in T.Punctuation and val == '(':
                depth += 1
                expect = False
            elif tok.ttype in T.Punctuation and val == ')':
                from_depths.discard(depth)
                depth -= 1
                expect = False
            elif tok.ttype in T.Punctuation and val == ',':
                expect = depth in from_depths
            elif tok.ttype in T.Keyword or tok.ttype in T.Keyword.DML:
                norm = ' '.join(val.upper().split())
                if norm == 'FROM':
                    from_depths.add(depth)
                    expect = True
                elif norm.endswith('JOIN'):
                    expect = True
                elif norm in _SKIP_AFTER_FROM and expect:
                    pass
                elif expect and _is_ident(tok):
                    i = _take_relation(toks, i, refs)
                    expect = False
                    continue
                else:
                    if norm in _CLAUSE_END:
                        from_depths.discard(depth)
                    expect = False
            elif expect and _is_ident(tok):
                i = _take_relation(toks, i, refs)
                expect = False
                continue
            else:
                expect = False
            i += 1
        # Las referencias sin esquema a un CTE no son tablas.
        refs[first_ref:] = [r for r in refs[first_ref:] if r[1] is not None or r[2] not in ctes]
    return statements, refs


def _take_relation(toks, i, refs):
    """Lee «nombre» o «esquema.nombre» desde toks[i]; devuelve el índice siguiente."""
    parts = [toks[i]]
    j = i + 1
    while (
        j + 1 < len(toks)
        and toks[j].ttype in T.Punctuation and toks[j].value == '.'
        and _is_ident(toks[j + 1])
        and len(parts) < 3
    ):
        parts.append(toks[j + 1])
        j += 2
    # nombre( → llamada a función (generate_series(...), etc.), no una tabla.
    if j < len(toks) and toks[j].ttype in T.Punctuation and toks[j].value == '(':
        return j
    if len(parts) == 3:  # base.esquema.tabla: no se toca
        return j
    if len(parts) == 2:
        schema = _ident_value(parts[0])[0]
        name = _ident_value(parts[1])[0]
    else:
        schema = None
        name = _ident_value(parts[0])[0]
    nxt = toks[j] if j < len(toks) else None
    has_alias = bool(nxt is not None and (
        (nxt.ttype in T.Keyword and nxt.value.upper() == 'AS') or (_is_ident(nxt) and nxt.ttype not in T.Keyword)
        or (nxt.ttype in T.Keyword and _is_ident(nxt))
    ))
    refs.append((parts, schema, name, has_alias))
    return j


def _cte_names(toks):
    """Nombres definidos con WITH nombre AS (...): no son tablas."""
    names = set()
    for k in range(len(toks) - 2):
        if (
            _is_ident(toks[k])
            and toks[k + 1].ttype in T.Keyword and toks[k + 1].value.upper() == 'AS'
            and toks[k + 2].ttype in T.Punctuation and toks[k + 2].value == '('
        ):
            names.add(_ident_value(toks[k])[0])
    return names


def referenced_relations(sql):
    """[(esquema|None, nombre)] de las relaciones que lee la consulta."""
    try:
        _stmts, refs = _relation_refs(sql)
    except Exception:
        return []
    return [(schema, name) for _parts, schema, name, _alias in refs]


def rewrite_relations(sql, resolver):
    """Sustituye las relaciones según *resolver(esquema|None, nombre)*.

    resolver devuelve (esquema_destino, tabla_destino) o None para dejarla igual.
    Devuelve (sql_nuevo, [(origen, destino), ...]).
    """
    statements, refs = _relation_refs(sql)
    changes = []
    for parts, schema, name, has_alias in refs:
        target = resolver(schema, name)
        if not target:
            continue
        dst_schema, dst_table = target
        if (schema, name) == (dst_schema, dst_table):
            continue
        if len(parts) == 2:
            parts[0].value = quote_ident(dst_schema)
            parts[1].value = quote_ident(dst_table)
        else:
            parts[0].value = '%s.%s' % (quote_ident(dst_schema), quote_ident(dst_table))
        if not has_alias and dst_table != name:
            # Sin alias, las columnas se califican con el nombre de la tabla
            # (parcelas.id): se conserva como alias.
            parts[-1].value += ' AS %s' % quote_ident(name)
        changes.append(('%s.%s' % (schema, name) if schema else name, '%s.%s' % (dst_schema, dst_table)))
    if not changes:
        return sql, []
    return ''.join(tok.value for stmt in statements for tok in stmt.flatten()), changes
