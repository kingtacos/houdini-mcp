"""execute_python(dry_run=True): run the code, then undo its scene changes (artist request 2026-11-18).

Undo takes back scene edits only. A definition or file write stays written (F96), so code that looks like one
is refused before it runs; for HDA saves use hda_inplace.inplace_edit(..., dry_run=True), which reports what
the queued writes would change without writing.
"""
import re

FILE_WRITES = re.compile(r'updateFromNode|setParmTemplateGroup\s*\(|setExtraFileOption|addSection|installFile|'
                         r'copyToHDAFile|\.save\s*\(|saveAs|hipFile\.save|shutil\.|os\.(remove|rename|replace|'
                         r'unlink|makedirs|mkdir)|\.write_(text|bytes)|open\s*\([^)]*[\'"][wa]|inplace_edit|'
                         r'matchCurrentDefinition|destroyDefinition')


def refuse_file_writes(code):
    """dry_run: undo takes back scene edits, not files. Refuse code that writes definitions or files."""
    found = FILE_WRITES.search(code or '')
    if found:
        raise PermissionError('dry_run only covers scene edits that undo can take back; this code writes '
                              'files or definitions (%r). Use inplace_edit(..., dry_run=True) for HDA '
                              'saves.' % found.group(0))
