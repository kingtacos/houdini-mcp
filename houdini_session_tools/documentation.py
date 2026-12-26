"""Read the installed help archives. Standard library only; no scene cooks or web fetches."""
from functools import lru_cache
from pathlib import Path, PurePosixPath
import re
import zipfile


ARCHIVES = {'node': 'nodes.zip', 'hom': 'hom.zip', 'vex': 'vex.zip'}
CATEGORY_CONTEXT = {'object': 'obj', 'driver': 'out'}


def bounded_integer(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError('%s must be an integer from %s to %s' % (name, low, high))
    return value


def sections(text, kind):
    """Recognize wiki headings, HOM members, node parameters and VEX arguments."""
    rows = []
    used = {}
    position = 0
    lines = text.splitlines(keepends=True)
    for number, line in enumerate(lines, 1):
        stripped = line.rstrip('\r\n')
        heading = re.match(r'^(={2,})\s*(.*?)\s*\1(?:\s*\(([^)]+)\))?\s*$', stripped)
        member = re.match(r'^::`?([\w]+)\s*(\([^`]*|`)', stripped)
        marker = re.match(r'^@(\w+)\s*$', stripped)
        argument = re.match(r'^:arg:([^:]+):\s*$', stripped)
        parameter = re.match(r'^([^\s:#@][^:]{0,100}):\s*$', stripped)
        title = identifier = None
        aliases = []
        if heading:
            title, identifier = heading[2], heading[3] or heading[2]
            level = len(heading[1]) - 1
        elif member:
            title = identifier = member[1]
            level = 3
        elif marker:
            title = identifier = marker[1]
            level = 1
        elif argument:
            title = identifier = argument[1]
            level = 3
        elif parameter and kind == 'node' and parameter[1] not in ('NOTE', 'TIP', 'WARNING', 'IMPORTANT'):
            title = identifier = parameter[1]
            following = []
            for next_line in lines[number:number + 3]:
                if next_line.strip() and not next_line[:1].isspace():
                    break
                following.append(next_line)
            parm_id = re.search(r'^\s*#id:[^\S\n]*([^\r\n]+)', ''.join(following), re.M)
            if parm_id:
                aliases = list(dict.fromkeys(value.strip().casefold() for value in
                                             parm_id[1].split(',') if value.strip()))
                identifier = aliases[0] if aliases else identifier
            level = 3
        if title:
            identifier = identifier.strip().casefold().replace(' ', '_')
            used[identifier] = used.get(identifier, 0) + 1
            if used[identifier] > 1:
                identifier += '~' + str(used[identifier])
            rows.append({'id': identifier, 'title': title, 'line': number,
                         'start': position, 'level': level, 'aliases': aliases})
        position += len(line)
    for index, row in enumerate(rows):
        row['end'] = next((later['start'] for later in rows[index + 1:]
                           if later['level'] <= row['level']), len(text))
    return rows


def node_identity(metadata):
    """Normalize explicit help metadata without guessing from a page filename."""
    internal = metadata.get('internal', '')
    namespace = metadata.get('namespace', '')
    version = metadata.get('version', '')
    # Some archives spell the version twice; others only embed it in #internal.
    embedded = re.search(r'::(\d+(?:\.\d+)*)$', internal)
    if embedded:
        if version and version != embedded[1]:
            return None  # Conflicting reference data must not resolve a native type.
        version = embedded[1]
        internal = internal[:embedded.start()]
    if namespace and internal.startswith(namespace + '::'):
        internal = internal[len(namespace) + 2:]
    elif not namespace and '::' in internal:
        namespace, internal = internal.rsplit('::', 1)
    return namespace, internal, version


class HelpIndex:
    def __init__(self, help_directory):
        self.directory = Path(help_directory)
        self.pages = {}
        self.missing = []
        for kind, filename in ARCHIVES.items():
            archive = self.directory / filename
            if not archive.is_file():
                self.missing.append(filename)
                continue
            with zipfile.ZipFile(archive) as bundle:
                for entry in bundle.infolist():
                    path = PurePosixPath(entry.filename)
                    if path.suffix != '.txt' or path.is_absolute() or '..' in path.parts:
                        continue
                    if entry.file_size > 4 * 1024 * 1024:
                        continue
                    text = bundle.read(entry).decode('utf-8', errors='replace')
                    metadata = {key: value.strip() for key, value in
                                re.findall(r'^#([\w]+):[^\S\n]*([^\n]*)', text, re.M)}
                    title = re.search(r'^=\s*(.*?)\s*=\s*$', text, re.M)
                    summary = re.search(r'"""(.*?)"""', text, re.S)
                    name = str(path.with_suffix(''))
                    document = kind + ':' + name
                    outline = sections(text, kind)
                    title = title[1] if title else name
                    aliases = [document, name, title, path.stem]
                    identity = node_identity(metadata) if kind == 'node' else None
                    if identity and identity[1]:
                        namespace, internal, version = identity
                        aliases.append((namespace + '::' if namespace else '') + internal +
                                       ('::' + version if version else ''))
                    if kind == 'hom':
                        aliases.extend(title + '.' + row['title'] for row in outline
                                       if row['level'] == 3)
                    self.pages[document] = {
                        'document': document, 'kind': kind, 'title': title,
                        'summary': ' '.join(summary[1].split())[:400] if summary else '',
                        'context': metadata.get('context'), 'internal': metadata.get('internal'),
                        'namespace': metadata.get('namespace', ''),
                        'version': identity[2] if identity else metadata.get('version', ''),
                        'node_identity': identity, 'tags': metadata.get('tags', ''),
                        'archive': filename, 'entry': entry.filename,
                        'text': text, 'folded': text.casefold(), 'sections': outline,
                        'aliases': [alias.casefold() for alias in aliases],
                    }

    def describe(self, page):
        return {key: page[key] for key in ('document', 'kind', 'title', 'summary',
                                          'context', 'internal', 'namespace', 'version', 'tags')}

    def search(self, query, kind='all', context=None, limit=10, offset=0):
        if not isinstance(query, str) or not query.strip() or len(query) > 200:
            raise ValueError('Supply a nonempty query of at most 200 characters')
        if kind not in ('all', *ARCHIVES):
            raise ValueError('kind must be all, node, hom or vex')
        bounded_integer(limit, 'limit', 1, 20)
        bounded_integer(offset, 'offset', 0, 100000)
        query = query.strip().casefold()
        terms = query.split()
        if len(terms) > 8:
            raise ValueError('Use at most eight search terms')
        matches = []
        for page in self.pages.values():
            if kind != 'all' and page['kind'] != kind:
                continue
            if context and page['context'] != context.casefold():
                continue
            names = ' '.join(page['aliases'])
            haystack = names + ' ' + page['folded']
            if not all(term in haystack for term in terms):
                continue
            brief = (page['summary'] + ' ' + page['tags']).casefold()
            score = (1000 if query in page['aliases'] else 0)
            score += sum(100 * (term in names) + 20 * (term in brief) for term in terms)
            matched_section = next((row for row in page['sections']
                                    if query in (row['id'], row['title'].casefold(),
                                                 (page['title'] + '.' + row['title']).casefold())
                                    or query in row['aliases']), None)
            location = matched_section['start'] if matched_section else page['folded'].find(terms[0])
            location = max(0, location)
            start = page['text'].rfind('\n', 0, location) + 1
            row = self.describe(page)
            row.update(excerpt=page['text'][start:start + 500].rstrip(),
                       excerpt_line=page['text'].count('\n', 0, start) + 1)
            if matched_section:
                row['matched_section'] = matched_section['id']
            matches.append((score, page['document'], row))
        matches.sort(key=lambda match: (-match[0], match[1]))
        return {'matches': [match[2] for match in matches[offset:offset + limit]],
                'total': len(matches),
                'next_offset': offset + limit if offset + limit < len(matches) else None}

    def read(self, document, section=None, offset=0, max_chars=6000, section_offset=0):
        bounded_integer(offset, 'offset', 0, 10000000)
        bounded_integer(max_chars, 'max_chars', 256, 12000)
        bounded_integer(section_offset, 'section_offset', 0, 100000)
        if document not in self.pages:
            raise ValueError('Documentation page not found: ' + str(document) +
                             '. Use search_docs to find a document ID.')
        page = self.pages[document]
        selected = None
        if section:
            requested = section.strip().casefold()
            # Explicit outline IDs remain usable even when duplicate labels/aliases exist.
            found = [row for row in page['sections']
                     if requested == row['id']]
            if not found:
                found = [row for row in page['sections']
                         if requested == row['title'].casefold() or requested in row['aliases']]
            if len(found) != 1:
                raise ValueError('Section not found or ambiguous: ' + section +
                                 '. Use an exact section ID from this page.')
            selected = found[0]
        start, end = (selected['start'], selected['end']) if selected else (0, len(page['text']))
        text = page['text'][start:end]
        if offset > len(text):
            raise ValueError('offset is beyond the selected page/section')
        excerpt = text[offset:offset + max_chars]
        next_offset = offset + len(excerpt) if offset + len(excerpt) < len(text) else None
        outline = page['sections'][section_offset:section_offset + 20]
        result = self.describe(page)
        result.update(text=excerpt, section=selected['id'] if selected else None,
                      offset=offset, next_offset=next_offset, total_chars=len(text),
                      start_line=page['text'].count('\n', 0, start + offset) + 1,
                      sections=[{key: row[key] for key in ('id', 'title', 'line', 'aliases')} for row in outline],
                      total_sections=len(page['sections']),
                      next_section_offset=section_offset + 20 if section_offset + 20 < len(page['sections']) else None,
                      source={'archive': str(self.directory / page['archive']),
                              'entry': page['entry']},
                      includes_expanded=False)
        return result

    def node_document(self, internal, version, context, namespace=''):
        exact = [page for page in self.pages.values() if page['kind'] == 'node'
                 and page['context'] == context
                 and page['node_identity'] == (namespace, internal, version)]
        if len(exact) != 1:
            raise ValueError('No unique bundled help page for %s/%s%s; use search_docs. '
                             'Custom HDA help and other node versions are not substituted.' %
                             (context, (namespace + '::' if namespace else '') + internal,
                              '::' + version if version else ''))
        return exact[0]['document']


@lru_cache(maxsize=2)
def cached_index(directory, fingerprints):
    # Fingerprints are part of the key so replacing an archive invalidates the index.
    return HelpIndex(directory)


def installed_index(ops):
    hfs = ops.hou.getenv('HFS')
    if not hfs:
        raise ValueError('HFS is unavailable; cannot locate installed Houdini help')
    directory = Path(hfs) / 'houdini' / 'help'
    fingerprints = []
    for filename in ARCHIVES.values():
        path = directory / filename
        stat = path.stat() if path.is_file() else None
        fingerprints.append((filename, stat.st_mtime_ns, stat.st_size) if stat else (filename, None, None))
    index = cached_index(str(directory), tuple(fingerprints))
    if not index.pages:
        raise ValueError('No bundled help archives found at ' + str(directory))
    provenance = {'houdini': ops.hou.applicationVersionString(), 'help_directory': str(directory),
                  'indexed_pages': len(index.pages), 'missing_archives': index.missing,
                  'scope': 'installed bundled help', 'parameter_schema': 'Use inspect_nodes(full=True) for live names/menu tokens'}
    return index, provenance


def search_docs(ops, **params):
    index, provenance = installed_index(ops)
    return dict(index.search(**params), provenance=provenance)


def read_docs(ops, document=None, node_path=None, node_type=None, context=None, **params):
    if sum(bool(value) for value in (document, node_path, node_type)) != 1:
        raise ValueError('Supply exactly one of document, node_path or node_type')
    index, provenance = installed_index(ops)
    resolved = None
    if node_path or node_type:
        if node_path:
            operator = ops.node(node_path).type()
        else:
            if not context:
                raise ValueError('context is required with node_type (for example sop)')
            category = next((category for name, category in ops.hou.nodeTypeCategories().items()
                             if CATEGORY_CONTEXT.get(name.casefold(), name.casefold()) == context.casefold()), None)
            operator = ops.hou.nodeType(category, node_type) if category else None
            if operator is None:
                raise ValueError('Installed node type not found: %s/%s' % (context, node_type))
        scope, namespace, internal, version = operator.nameComponents()
        if scope:
            raise ValueError('Bundled help resolution supports native node types; use document for explicit help lookup')
        category_name = operator.category().name().casefold()
        context = CATEGORY_CONTEXT.get(category_name, category_name)
        document = index.node_document(internal, version, context, namespace)
        resolved = {'path': node_path, 'node_type': operator.name(), 'context': context,
                    'version': version, 'version_match': 'exact'}
    result = index.read(document, **params)
    result.update(provenance=provenance)
    if resolved:
        result['resolved_node'] = resolved
    return result
