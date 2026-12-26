"""Small phase timings, shared by successful and failed edits."""


def attach(result, response, roundtrip=None, connection=None):
    if not isinstance(result, dict):
        return result
    if connection:
        # F59: every result says which Houdini answered. scene comes from bridges
        # that report it; older bridges simply omit it.
        target = {'connection': connection}
        if response.get('scene'):
            target['scene'] = response['scene']
        result['target'] = target
    values = dict(response.get('timings', {}))
    inner = result.get('result')
    if isinstance(inner, dict):
        values.update(inner.get('timings', {}))
    values.update(result.get('timings', {}))
    if roundtrip is not None:
        values['roundtrip_seconds'] = round(roundtrip, 6)
        measured = sum(values.get(key, 0) for key in ('queue_seconds', 'execution_seconds', 'serialization_seconds'))
        values['transport_and_wait_seconds'] = round(max(0, roundtrip - measured), 6)
    if values:
        result['timings'] = values
    return result
