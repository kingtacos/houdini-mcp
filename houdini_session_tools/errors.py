"""One error shape for the bridge, Python client and MCP responses."""
from pathlib import Path


def error_details(error, method=None):
    cause = error.__cause__ or error
    details = {"type": type(cause).__name__, "message": str(error) or type(cause).__name__}
    if method:
        details["method"] = method
    if hasattr(error, "rolled_back"):
        details["rolled_back"] = error.rolled_back
    for name in ('diagnostics', 'source_restored', 'restore_errors', 'timings', 'save_context',
                 'request_id', 'request_status'):
        for owner in (error, cause):
            if hasattr(owner, name):
                details[name] = getattr(owner, name)
                break
    # Python source locations, never source text or frame locals. Keep responses bounded.
    if method == 'execute_python':
        frames = []
        traceback = cause.__traceback__
        while traceback is not None:
            code = traceback.tb_frame.f_code
            frames.append({'file': Path(code.co_filename).name[:200],
                           'line': traceback.tb_lineno, 'function': code.co_name[:100]})
            traceback = traceback.tb_next
        if isinstance(cause, SyntaxError):
            frames.append({'file': Path(cause.filename or '<Houdini Session Tools>').name[:200],
                           'line': cause.lineno, 'function': '<module>'})
        if frames:
            details['traceback'] = frames[-8:]
    return details


class BridgeError(RuntimeError):
    def __init__(self, details):
        self.details = details
        super().__init__(details["message"])
