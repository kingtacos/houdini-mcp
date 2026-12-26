"""Disposable Houdini checks for literal edits, compact results and world bounds."""
import os
os.environ.setdefault('HOUDINI_SESSION_LEGACY_EDIT_TOOLS', '1')  # regression checks exercise retired edit tools
import json
import uuid
from pathlib import Path


def check():
    import hou
    from houdini_session_tools.operations import Operations
    from houdini_session_tools.capture import world_bounds
    from houdini_session_tools.errors import error_details
    ops = Operations(hou, Path(__file__).resolve().parents[1])
    before = (hou.frame(), tuple(hou.selectedNodes()), hou.updateModeSetting())
    with hou.undos.disabler():
        parent = hou.node('/obj').createNode('subnet','__savings_' + uuid.uuid4().hex[:8])
        parent.setDisplayFlag(False)
        try:
            parent.parmTuple('t').set((10,20,30))
            geo = parent.createNode('geo','GEO',run_init_scripts=False)
            geo.parmTuple('r').set((20,45,10)); geo.parmTuple('s').set((2,3,4))
            box = geo.createNode('box','BOX')
            a = geo.createNode('attribwrangle','REFERENCE'); a.setInput(0,box)
            a.parm('snippet').set('f@gain = 2;\n@P.x += 2;\n// repeated repeated\n')
            b = geo.createNode('attribwrangle','EDITED'); b.setInput(0,box)
            b.parm('snippet').set(a.parm('snippet').rawValue())
            source = b.parm('snippet').rawValue()
            found = ops.search_snippets(geo.path(),'repeated',context_lines=0,limit=1)
            assert len(found['nodes']) == 1 and found['nodes'][0]['occurrences'] == 2
            assert 'code' not in found['nodes'][0] and found['nodes'][0]['class'] == 'point'
            assert found['next_offset'] is not None
            page = ops.search_snippets(geo.path(),'repeated',offset=found['next_offset'])
            assert len(page['nodes']) == 1 and page['nodes'][0]['path'] != found['nodes'][0]['path']
            revision = ops.revision(b)
            def edit(find, replacement, count, revision=revision):
                return [{'path':b.path(), 'expected_revision':revision,
                    'replacements':[{'find':find,'replace':replacement,'expected_count':count}]}]
            try:
                ops.replace_snippets(edit('repeated','changed',1))
                raise AssertionError('Wrong occurrence count accepted')
            except ValueError: pass
            assert b.parm('snippet').rawValue() == source
            result = ops.replace_snippets(edit('repeated','changed',2),compact=True)
            assert result['result']['compact'] and 'diff' not in result['result']['changes'][0]
            assert result['result']['nodes'][0]['revision'] != revision and 'timings' in result['result']
            try:
                ops.replace_snippets(edit('changed','repeated',2))
                raise AssertionError('Stale replacement accepted')
            except ValueError: pass
            good = b.parm('snippet').rawValue()
            try:
                ops.replace_snippets(edit('f@gain = 2;', 'invalid vex !!!',1,ops.revision(b)),compact=True)
                raise AssertionError('Invalid VEX accepted')
            except RuntimeError as error:
                assert error_details(error)['diagnostics'][0]['errors']
            assert b.parm('snippet').rawValue() == good
            comparison = ops.compare_frames([{'left':a.path(),'right':b.path()}],[1,2],compact=True)
            assert comparison['matches'] and comparison['frames'] == [1,2] and comparison['pairs'][0]['left'] == a.path()
            b.parm('snippet').set(source + '\n@P.y += 1;')
            mismatch = ops.compare_frames([{'left':a.path(),'right':b.path()}],[1],compact=True)
            assert not mismatch['matches'] and isinstance(mismatch['frames'][0],dict) and mismatch['differences']
            b.parm('snippet').set('warning("keep this warning");')
            warning = ops.compare_frames([{'left':box.path(),'right':b.path()}],[1],attributes=['P'],compact=True)
            assert warning['matches'] and warning['warnings']
            geometry = box.geometry(); bounds = world_bounds(hou,box,geometry)
            points = [p.position()*geo.worldTransform() for p in geometry.points()]
            assert all(abs(bounds.minvec()[i]-min(p[i] for p in points)) < 1e-5 for i in range(3))
            assert all(abs(bounds.maxvec()[i]-max(p[i] for p in points)) < 1e-5 for i in range(3))
            return {'passed':True, 'checks':['bounded/paged literal search','exact counts','revision guards',
                'compact edit revisions/timings','failed VEX rollback','compact matches/full mismatches',
                'warnings retained','nested translation/rotation/nonuniform scale world bounds']}
        finally:
            parent.destroy()
            assert (hou.frame(), tuple(hou.selectedNodes()), hou.updateModeSetting()) == before


if __name__ == '__main__':
    print(json.dumps(check(),indent=2))
