"""Write docs/MCP_TOOLS.md: every Session Tools MCP tool, its parameters and description, straight from
the server, so any harness (Claude, Codex) reads the same current reference.
Run: .venv/bin/python scripts/tool_docs.py          (rewrite)
     .venv/bin/python scripts/tool_docs.py --check  (exit 1 when the file is out of date)"""
import asyncio
import inspect
import sys
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / 'docs' / 'MCP_TOOLS.md'


def _type(schema):
    if 'anyOf' in schema:
        return ' | '.join(_type(s) for s in schema['anyOf'])
    if 'enum' in schema:
        return ' | '.join(repr(v) for v in schema['enum'])
    kind = schema.get('type', 'any')
    if kind == 'array':
        return 'list[%s]' % _type(schema.get('items', {}))
    return {'integer': 'int', 'number': 'float', 'boolean': 'bool', 'string': 'str', 'object': 'dict',
            'null': 'None'}.get(kind, kind)


def render():
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        from houdini_session_tools import server
        tools = asyncio.run(server.mcp.list_tools())
    lines = ['# Session Tools MCP tools', '',
             'Generated from the MCP server by `scripts/tool_docs.py`; do not edit by hand. %d tools.' % len(tools),
             'Standing rules (connections, studio, publication, temp files) are in [AGENTS.md](../AGENTS.md).', '']
    for tool in sorted(tools, key=lambda t: t.name):
        props = tool.inputSchema.get('properties', {})
        required = set(tool.inputSchema.get('required', []))
        params = []
        for name, schema in props.items():
            text = '`%s`: %s' % (name, _type(schema))
            if name in required:
                text += ' (required)'
            elif 'default' in schema:
                text += ' = `%r`' % (schema['default'],)
            params.append(text)
        lines += ['## `%s`' % tool.name, '']
        if params:
            lines += ['Parameters: ' + '; '.join(params), '']
        lines += [inspect.cleandoc(tool.description or '').strip(), '']
    return '\n'.join(lines).rstrip() + '\n'


def main(args):
    text = render()
    if '--check' in args:
        if not OUT.exists() or OUT.read_text() != text:
            print('docs/MCP_TOOLS.md is out of date: run scripts/tool_docs.py')
            return 1
        print('docs/MCP_TOOLS.md is current')
        return 0
    OUT.write_text(text)
    print('wrote %s (%d lines)' % (OUT.relative_to(ROOT), text.count('\n')))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
