"""What Claude reads from a tool reply: compact JSON, short target and timings (token audit, 2026-10-15).

Applied in the MCP layer only (server.CompactFastMCP), after the transport: the bridge replies,
the PCoIP framing and the dicts client.call_connection returns to the dashboard are unchanged.
- JSON text is re-serialised without indentation (FastMCP pretty-prints with indent=2).
- target {connection, scene} becomes "connection:scene" (F59 still says which Houdini answered).
- timings become seconds (the rounded round trip) unless the call took SLOW_SECONDS or more,
  when the full breakdown stays for debugging evidence.
- execute_python's {'result': {'output', 'result'}} is flattened (2026-11-18): result is the script's own
  result, and output appears only when something was printed.
Error replies (isError) are left as they are.
"""
import json

SLOW_SECONDS = 5.0


def shrink(value):
    """The top level of one reply, with target and timings shortened."""
    if not isinstance(value, dict):
        return value
    out = dict(value)
    target = out.get('target')
    if isinstance(target, dict) and set(target) <= {'connection', 'scene'} and target.get('connection'):
        out['target'] = target['connection'] + (':' + target['scene'] if target.get('scene') else '')
    inner = out.get('result')
    if isinstance(inner, dict) and set(inner) == {'output', 'result'}:
        out['result'] = inner['result']
        if inner['output']:
            out['output'] = inner['output']
    timings = out.get('timings')
    if isinstance(timings, dict):
        roundtrip = timings.get('roundtrip_seconds')
        if isinstance(roundtrip, (int, float)) and roundtrip < SLOW_SECONDS:
            del out['timings']
            out['seconds'] = round(roundtrip, 1)
    return out


def compact_text(text):
    """A reply text block: compact JSON with shrink() applied; anything else unchanged."""
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return text
    return json.dumps(shrink(value), ensure_ascii=False, separators=(',', ':'))


def compact_content(blocks):
    """FastMCP's unstructured content list, with each JSON text block compacted."""
    out = []
    for block in blocks:
        if getattr(block, 'type', None) == 'text':
            block = block.model_copy(update={'text': compact_text(block.text)})
        out.append(block)
    return out


def compact_result(result):
    """What FastMCP.call_tool returns: a content list, (content, structured), or a CallToolResult."""
    if isinstance(result, tuple) and len(result) == 2:
        return compact_content(result[0]), result[1]
    if isinstance(result, list):
        return compact_content(result)
    return result
