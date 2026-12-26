"""MCP-host orchestration and labeled video composition; no Houdini dependency."""
import os
import time
import uuid
from pathlib import Path
from .playblast_encoding import encode_movie


def capture_comparison(call, left, right, camera, first, last, increment=1, width=960, height=540,
                       left_label='Old', right_label='New', viewer=None):
    if os.environ.get('HOUDINI_CONNECTION','local') != 'local':
        raise PermissionError('Studio screenshots and clips are prohibited')
    if any(not isinstance(value,int) or isinstance(value,bool) for value in (first,last,increment,width,height)):
        raise ValueError('Frames, increment and resolution must be integers')
    if not 0 <= first <= last <= 1000000 or increment < 1:
        raise ValueError('Use a nonnegative frame range and positive increment')
    frames = list(range(first,last+1,increment))
    if len(frames)>240:
        raise ValueError('Capture at most 240 frames per branch; increase increment or shorten the range')
    if not 320 <= width <= 1920 or not 180 <= height <= 1080 or width % 2 or height % 2:
        raise ValueError('Use even dimensions: width 320–1920, height 180–1080')
    if any(not label or len(label)>80 or '\n' in label for label in (left_label,right_label)):
        raise ValueError('Labels must be one line, 1–80 characters')
    from PIL import Image, ImageDraw, ImageFont
    context=call('get_context')
    if context['connection']!='local':
        raise PermissionError('Studio screenshots and clips are prohibited')
    comparison=uuid.uuid4().hex
    timings={'left':0,'right':0}
    folders={}
    started=time.monotonic()
    for offset in range(0,len(frames),8):
        chunk=frames[offset:offset+8]
        for side,sop,peer in [('left',left,right),('right',right,left)]:
            metadata=call('capture_playblast_chunk',comparison=comparison,side=side,sop_path=sop,peer_path=peer,
                          camera_path=camera,first=chunk[0],last=chunk[-1],increment=increment,
                          width=width,height=height,viewer=viewer)
            folders[side]=Path(metadata['folder'])
            timings[side]+=metadata['capture_seconds']
    folder=folders['left'].parent
    composed=folder/'side_by_side';composed.mkdir()
    font=ImageFont.load_default(size=20)
    header=56
    for index,frame in enumerate(frames):
        image=Image.new('RGB',(width*2,height+header),(18,23,31))
        draw=ImageDraw.Draw(image)
        for column,side,label in [(0,'left',left_label),(1,'right',right_label)]:
            with Image.open(folders[side]/('frame.%04d.jpg'%frame)) as captured:
                if captured.size!=(width,height):
                    raise RuntimeError('Flipbook resolution changed during comparison')
                image.paste(captured,(column*width,header))
            draw.text((column*width+16,14),label,font=font,fill=(230,244,250))
            draw.text((column*width+width-160,14),'Frame '+str(frame),font=font,fill=(165,175,190))
        draw.line((width,0,width,height+header),fill=(90,105,120),width=2)
        image.save(composed/('frame.%04d.png'%(index+1)))
        if index==len(frames)//2: image.save(folder/'comparison_still.png')
    movie=folder/'comparison.mp4'
    encode_movie(metadata['ffmpeg'], ['-framerate',str(metadata['fps']/increment),
                 '-start_number','1','-i',str(composed/'frame.%04d.png')],
                 movie, len(frames), folder)
    return {'comparison':comparison,'video':str(movie),'still':str(folder/'comparison_still.png'),
            'sequences':{side:str(path) for side,path in folders.items()},'composite_sequence':str(composed),
            'frames':frames,'fps':metadata['fps']/increment,'resolution':[width*2,height+header],
            'left':left,'right':right,'camera':camera,'labels':[left_label,right_label],
            'capture_seconds':timings,'seconds':round(time.monotonic()-started,3),
            'connection':'local','controls':'Uses each branch current controls; does not synchronize them'}
