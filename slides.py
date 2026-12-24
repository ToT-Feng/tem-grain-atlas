
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from annotation_grid import kept_geometry

PT_PER_CM = 72 / 2.54
COLORS = ['#FFFFFF','#FFD666','#74D9FF','#FFA9E1','#A3ED9C']
DEFAULT_STYLE = dict(font='Times New Roman', size=5.4, width=.72, color='#FFFFFF', title='右下', scale='左下',
                     scale_line_color='', scale_line_width='', scale_text_color='', scale_font='', scale_text_size='',
                     scale_line_glow=False, scale_line_glow_color='#000000', scale_line_glow_radius=.7, scale_line_glow_alpha=85,
                     scale_text_glow=False, scale_text_glow_color='#000000', scale_text_glow_radius=.7, scale_text_glow_alpha=85)

def index_text(values, brackets='()'):
    parts=[]
    for value in values:
        digits=str(abs(value))
        if value<0:
            digits=''.join(digit+'\u0305' for digit in digits)
        parts.append(f' {digits} ' if abs(value)>=10 else digits)
    return brackets[0] + ''.join(parts) + brackets[1]

def format_indices(values, four=False, zone=False, separated=False):
    if four and len(values)==3:
        a,b,c=values
        if zone:
            from math import gcd
            values=[2*a-b,2*b-a,-a-b,3*c]
            common=gcd(*values)
            if common:
                values=[value//common for value in values]
        else:
            values=[a,b,-a-b,c]
    brackets='[]' if zone else '()'
    if separated:
        return brackets[0]+','.join(str(value).replace('-', '−') for value in values)+brackets[1]
    return index_text(values,brackets)

def artwork(image, item, style, more=False):
    w,h = image.size
    ref = min(w,h)
    font = ref*style['size']/100
    thick = ref*style['width']/100
    geometry = []
    def label(x,y,s,color,anchor='center', size=font):
        geometry.append(('text', (x,y,s,color,anchor,size)))
    def line(x,y,u,v,color, width=thick):
        geometry.append(('line', (x,y,u,v,color,width)))
    def corner(position,row=0):
        y = font*.9+row*font*1.1 if position.startswith('上') else h-font*.95-row*font*1.1
        x = w*.04 if position.endswith('左') else w*.96
        return (x,y,'left' if position.endswith('左') else 'right')
    def normalize(position):
        return position[1] + position[0]
    for j,group in enumerate(item.get('groups',[])):
        if not group['candidates']:
            continue
        res = group['candidates'][group['selected']]
        four=item.get('four_index') and res.get('hexagonal')
        points,edges,cell,kept_lines,kept_indices=kept_geometry(group,res,more)
        color = style['color'] if j==0 else COLORS[j%len(COLORS)]
        for edge,(p,q) in edges.items():
            if edge in kept_lines:
                line(*p,*q,color)
        o,d=points[cell[0]],points[cell[2]]
        center = [(o[i]+d[i])/2 for i in range(2)]
        for k,p in points.items():
            if k not in kept_indices:
                continue
            dx,dy = p[0]-center[0],p[1]-center[1]
            length = max(1,(dx*dx+dy*dy)**.5)
            lx = min(w-font*1.45,max(font*1.45,p[0]+dx/length*font*1.1))
            ly = min(h-font*.6,max(font*.6,p[1]+dy/length*font*.85))
            label(lx,ly,format_indices(k,four),color)
        for x,y,s in group.get('labels',[]):
            label(x,y,s,color)
        same_corner = bool(item.get('scale')) and style['title']==style['scale']
        x,y,anchor = corner(normalize(style['title']),j+int(same_corner))
        label(x,y,f"{res['phase']}   ZA = {format_indices(res['zone'],four,zone=True)}",color,anchor,font*.9)
    if scale := item.get('scale'):
        x,_,anchor = corner(normalize(style['scale']))
        bar = ((scale[2]-scale[0])**2+(scale[3]-scale[1])**2)**.5
        source = item.get('scale_bar', scale[:4])
        if source and abs(source[1]-source[3])<ref*.012 and max(source[1],source[3])>h*.75:
            x1,y1,x2,y2=source
            geometry.insert(0,('mask',(max(0,min(x1,x2)-3),max(y1,y2)-ref*.063,min(w,max(x1,x2)+10),max(y1,y2)+ref*.009)))
        size=ref*float(style['scale_text_size'])/100 if style.get('scale_text_size') else font*.61
        width=ref*float(style['scale_line_width'])/100 if style.get('scale_line_width') else thick*.6
        face=style.get('scale_font') or style['font']
        text=f'{scale[4]:g} nm⁻¹'
        measured=place_text(0,0,text,'center',size,face)
        middle=x+bar/2 if anchor=='left' else x-bar/2
        half=max(bar,measured.width)/2
        if 2*half<w:
            middle=max(half,min(w-half,middle))
        inset=max(ref*.025,width*.5+1)
        gap=max(ref*.007,size*.16)
        ty=inset+measured.height+gap+width*.5 if style['scale'].endswith('上') else h-inset
        caption=place_text(middle,ty-width*.5-gap-measured.height/2,text,'center',size,face)
        scale_line=(middle-bar/2,ty,middle+bar/2,ty,style.get('scale_line_color') or style['color'],width)
        scale_text=(caption,style.get('scale_text_color') or style['color'])
        for kind,data in [('scale_line',scale_line),('scale_text',scale_text)]:
            glow=None
            if style.get(kind+'_glow'):
                glow=(style[kind+'_glow_color'],ref*float(style[kind+'_glow_radius'])/100,float(style[kind+'_glow_alpha'])/100)
            geometry.append((kind,(data,glow)))
    return geometry

@lru_cache(maxsize=128)
def font_for(name,size):

    names = {'Times New Roman':'timesbd.ttf','Arial':'arialbd.ttf','Calibri':'calibrib.ttf','Cambria':'cambriab.ttf',
             'Microsoft YaHei':'msyhbd.ttc'}
    candidate = names.get(name)
    if candidate:
        try:
            return ImageFont.truetype(str(Path('C:/Windows/Fonts')/candidate),size)
        except OSError:
            pass
    try:
        return ImageFont.truetype(name,size)
    except OSError:
        return ImageFont.load_default(size=size)

@lru_cache(maxsize=32)
def supports_superscript_minus(font):
    face=font_for(font,64)
    return bytes(face.getmask('⁻'))!=bytes(face.getmask('\U0010ffff'))

def text_runs(text,font):
    if text.endswith('⁻¹') and not supports_superscript_minus(font):
        return [(text[:-2],font),(text[-2:],'Cambria')]
    return [(text,font)]

def text_metrics(text,font):
    advance=0
    boxes=[]
    for segment,name in text_runs(text,font):
        face=font_for(name,256)
        l,t,r,b=face.getbbox(segment,anchor='ls')
        boxes.append((advance+l,t,advance+r,b))
        advance+=face.getlength(segment)
    return min(p[0] for p in boxes),min(p[1] for p in boxes),max(p[2] for p in boxes),max(p[3] for p in boxes)

@dataclass(frozen=True)
class TextPlacement:
    text: str
    font: str
    size: float
    baseline_x: float
    baseline_y: float
    left: float
    top: float
    width: float
    height: float
    bars: tuple

def place_text(x, y, source, anchor, size, font):
    # Measure at a stable resolution so the anchor does not shift with preview zoom.
    face = font_for(font, 256)
    factor = size / 256
    text = source.replace('\u0305','').replace('\u0304','')
    left, top, right, bottom = (v * factor for v in text_metrics(text,font))
    height = bottom - top
    width = right - left
    marked = []
    prefix = ''
    for char in source:
        if char in ('\u0305','\u0304'):
            if prefix:
                marked.append(len(prefix)-1)
        else:
            prefix += char
    bar_y = top - size*.11
    ink_top = bar_y-size*.027 if marked else top
    ink_left = x - {'left':0,'center':width/2,'right':width}[anchor]
    baseline_x = ink_left - left
    baseline_y = y - (ink_top+bottom)/2
    bars = []
    for index in marked:
        digit = text[index]
        # Include the kerning against the preceding character in each digit origin.
        delta = (face.getlength(text[:index+1])-face.getlength(digit))*factor
        dl, dt, dr, _ = (v*factor for v in face.getbbox(digit, anchor='ls'))
        center = baseline_x + delta + (dl+dr)/2
        half = min((dr-dl)*.42,size*.25)
        bars.append((center-half,baseline_y+dt-size*.11,center+half))
    return TextPlacement(text,font,size,baseline_x,baseline_y,ink_left,baseline_y+top,width,height,tuple(bars))

def rendered(image, geometry, multiplier=1):
    if multiplier != 1:
        image = image.resize((max(1,round(image.width*multiplier)),max(1,round(image.height*multiplier))),Image.Resampling.LANCZOS)
    else:
        image = image.copy()
    drawer = ImageDraw.Draw(image)
    for kind,data in geometry:
        if kind=='mask':
            drawer.rectangle(tuple(q*multiplier for q in data),fill='black')
            continue
        glow=None
        if kind.startswith('scale_'):
            data,glow=data
        if kind in ('line','scale_line'):
            x,y,u,v,color,width=data
            coords=tuple(q*multiplier for q in (x,y,u,v))
            width=max(1,round(width*multiplier))
            def draw(target,fill):
                target.line(coords,fill=fill,width=width)
        else:
            placement,color=data
            def draw(target,fill):
                x=placement.baseline_x*multiplier
                for segment,name in text_runs(placement.text,placement.font):
                    face=font_for(name,max(1,round(placement.size*multiplier)))
                    target.text((x,placement.baseline_y*multiplier),segment,font=face,fill=fill,anchor='ls')
                    x+=font_for(name,256).getlength(segment)*placement.size*multiplier/256
        if glow:
            tint,radius,opacity=glow
            if radius>0 and opacity>0:
                mask=Image.new('L',image.size)
                draw(ImageDraw.Draw(mask),255)
                pixels=radius*multiplier
                mask=mask.filter(ImageFilter.MaxFilter(2*min(3,max(1,round(pixels*.55)))+1))
                mask=mask.filter(ImageFilter.GaussianBlur(max(.5,pixels*.45)))
                if opacity<1:
                    mask=mask.point([round(v*opacity) for v in range(256)])
                image.paste(tint,(0,0,image.width,image.height),mask)
        draw(drawer,color)
    return image

def describe(image,item,style,more):
    result = []
    for kind,data in artwork(image,item,style,more):
        if kind != 'text':
            result.append((kind,data))
            continue
        x,y,text,color,anchor,size = data
        if not text:
            continue
        placed = place_text(x,y,text,anchor,size,style['font'])
        result.append(('text',(placed,color)))
        result.extend(('line',(x1,y1,x2,y1,color,size*.052)) for x1,y1,x2 in placed.bars)
    return result

def layout(images, page_width, page_height, count, cm, fixed):
    from math import ceil
    scales = [(1,i.height/i.width) if fixed=='宽度' else (i.width/i.height,1) for i in images]
    gap = PT_PER_CM*.35

    def grid(cols):
        rows = ceil(len(images)/cols)
        colw = [max(a for j,(a,b) in enumerate(scales) if j%cols==c) for c in range(min(cols,len(scales)))]
        rowh = [max(b for j,(a,b) in enumerate(scales) if j//cols==r) for r in range(rows)]
        capacity = min((page_width-gap*(len(colw)+1))/sum(colw),(page_height-gap*(rows+1))/sum(rowh))
        return capacity,colw,rowh,cols

    if count <= 4:
        capacity,colw,rowh,cols = grid(1 if count==1 else 2)
    else:
        capacity,colw,rowh,cols = max((grid(cols) for cols in range(1,len(images)+1)),key=lambda candidate:candidate[0])
    factor = cm*PT_PER_CM
    ox = (page_width-sum(colw)*factor-gap*(len(colw)-1))/2
    oy = (page_height-sum(rowh)*factor-gap*(len(rowh)-1))/2
    boxes = []
    for j,(a,b) in enumerate(scales):
        r,c = divmod(j,cols)
        boxes.append((ox+(sum(colw[:c])+(colw[c]-a)/2)*factor+c*gap,oy+(sum(rowh[:r])+(rowh[r]-b)/2)*factor+r*gap,a*factor,b*factor))
    return boxes

def text_box(placement, l, t, f, centered=False):
    left = l + placement.baseline_x*f
    size = placement.size*f
    width = max(size*2,placement.width*f+size*2)
    if centered:
        left=l+(placement.left+placement.width/2)*f-width/2
    # PowerPoint uses its own font line box; center its glyphs at the shared ink center.
    top = t + (placement.top+placement.height/2)*f - size*.8
    return left,top,width,size*1.6

def xml_glow(element, glow, scale):
    if not glow:
        return
    from pptx.oxml.xmlchemy import OxmlElement
    color,radius,opacity=glow
    effects=OxmlElement('a:effectLst')
    effect=OxmlElement('a:glow')
    effect.set('rad',str(round(radius*scale*12700)))
    fill=OxmlElement('a:srgbClr')
    fill.set('val',color[1:].upper())
    alpha=OxmlElement('a:alpha')
    alpha.set('val',str(round(opacity*100000)))
    fill.append(alpha)
    effect.append(fill)
    effects.append(effect)
    element.insert_element_before(effects,'a:highlight','a:uLnTx','a:uLn','a:uFillTx','a:uFill',
                                  'a:latin','a:ea','a:cs','a:sym','a:hlinkClick','a:hlinkMouseOver',
                                  'a:scene3d','a:sp3d','a:extLst')

def native_glow(shape, glow, scale, text=False):
    if not glow:
        return
    from pywintypes import com_error
    color,radius,opacity=glow
    for at_text in (True,False) if text else (False,):
        try:
            effect=shape.TextFrame2.TextRange.Font.Glow if at_text else shape.Glow
            effect.Color.RGB=int.from_bytes(bytes.fromhex(color[1:]),'little')
            effect.Radius=radius*scale
            effect.Transparency=1-opacity
            return
        except (AttributeError,TypeError,com_error):
            continue

def _png(image):
    stream = BytesIO()
    image.save(stream,'PNG')
    stream.seek(0)
    return stream

def export(path, docs, count, cm, fixed, style, more, raster):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_AUTO_SHAPE_TYPE, MSO_CONNECTOR
    from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
    from pptx.util import Pt
    ppt = Presentation()
    ppt.slide_width, ppt.slide_height = Pt(960), Pt(540)
    for start in range(0,len(docs),count):
        chunk = docs[start:start+count]
        boxes = layout([i for i,_ in chunk],960,540,count,cm,fixed)
        slide = ppt.slides.add_slide(ppt.slide_layouts[6])
        for (image,item),(l,t,w,h) in zip(chunk,boxes):
            geom = describe(image,item,style,more)
            shapes = slide.shapes
            if geom and not raster:
                shapes = shapes.add_group_shape().shapes
            shapes.add_picture(_png(rendered(image,geom,max(1,1400/min(image.size))) if raster else image), Pt(l),Pt(t),Pt(w),Pt(h))
            if raster:
                continue
            f = w/image.width
            for kind,data in geom:
                glow=None
                if kind.startswith('scale_'):
                    data,glow=data
                if kind=='mask':
                    x,y,u,v = data
                    shape = shapes.add_shape(MSO_AUTO_SHAPE_TYPE.RECTANGLE,Pt(l+x*f),Pt(t+y*f),Pt((u-x)*f),Pt((v-y)*f))
                    shape.fill.solid()
                    shape.fill.fore_color.rgb = RGBColor(0,0,0)
                    shape.line.fill.background()
                elif kind in ('line','scale_line'):
                    x,y,u,v,col,width = data
                    shape = shapes.add_connector(MSO_CONNECTOR.STRAIGHT,Pt(l+x*f),Pt(t+y*f),Pt(l+u*f),Pt(t+v*f))
                    shape.line.color.rgb = RGBColor.from_string(col[1:])
                    shape.line.width = Pt(width*f)
                    xml_glow(shape._element.spPr,glow,f)
                else:
                    placement,col = data
                    bx,by,bw,bh = text_box(placement,l,t,f,centered=kind=='scale_text')
                    frame = shapes.add_textbox(Pt(bx),Pt(by),Pt(bw),Pt(bh)).text_frame
                    frame.margin_top=frame.margin_bottom=frame.margin_left=frame.margin_right=0
                    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
                    frame.word_wrap = False
                    frame.auto_size = MSO_AUTO_SIZE.NONE
                    p = frame.paragraphs[0]
                    p.alignment = PP_ALIGN.CENTER if kind=='scale_text' else PP_ALIGN.LEFT
                    p.space_before = p.space_after = Pt(0)
                    for segment,name in text_runs(placement.text,placement.font):
                        r=p.add_run()
                        r.text=segment
                        r.font.name=name
                        r.font.bold=True
                        r.font.size=Pt(placement.size*f)
                        r.font.color.rgb=RGBColor.from_string(col[1:])
                        xml_glow(r._r.get_or_add_rPr(),glow,f)
    ppt.save(path)

def active_slide(host='自动'):
    import win32com.client
    import win32gui
    from pywintypes import com_error

    choices = [('PowerPoint.Application','PowerPoint'),('KWPP.Application','WPS')]
    opened_without_slide = []
    for prog,name in choices:
        if host not in ('自动',name):
            continue
        try:
            app = win32com.client.GetActiveObject(prog)
        except com_error:
            # PowerPoint can have an open window before it registers in the ROT.
            if name != 'PowerPoint':
                continue
            try:
                app = win32com.client.Dispatch(prog)
            except com_error:
                continue
        try:
            window = app.ActiveWindow
            presentation = window.Presentation
            try:
                slide = window.View.Slide
            except (AttributeError, com_error):
                slides = window.Selection.SlideRange
                if slides.Count != 1:
                    opened_without_slide.append(name)
                    continue
                slide = slides.Item(1)
            return app,presentation,slide,name
        except (AttributeError, com_error):
            opened_without_slide.append(name)
    if opened_without_slide:
        names = ' / '.join(opened_without_slide)
        raise RuntimeError(f'已连接 {names}。请在普通编辑视图打开文稿并选中一页幻灯片后再试。')
    target = 'PowerPoint 或 WPS 演示' if host == '自动' else host
    raise RuntimeError(f'未连接到 {target}。请先用桌面版打开可编辑的演示文稿。')

def insert(docs, cm, fixed, style, more, raster, host='自动'):
    from pywintypes import com_error

    app,ppt,slide,name = active_slide(host)
    boxes = layout([i for i,_ in docs],float(ppt.PageSetup.SlideWidth),float(ppt.PageSetup.SlideHeight),len(docs),cm,fixed)
    def rgb(color):
        return int.from_bytes(bytes.fromhex(color[1:]),'little')
    made = []
    with TemporaryDirectory(prefix='saed-') as directory:
        try:
            for j,((image,item),(l,t,w,h)) in enumerate(zip(docs,boxes)):
                geom = describe(image,item,style,more)
                first_made = len(made)
                first_shape = int(slide.Shapes.Count)+1
                file = str(Path(directory)/f'figure{j}.png')
                (rendered(image,geom,max(1,1400/min(image.size))) if raster else image).save(file)
                made.append(slide.Shapes.AddPicture(file,False,True,l,t,w,h))
                if raster:
                    continue
                f=w/image.width
                for kind,data in geom:
                    glow=None
                    if kind.startswith('scale_'):
                        data,glow=data
                    if kind=='mask':
                        x,y,u,v=data
                        shape=slide.Shapes.AddShape(1,l+x*f,t+y*f,(u-x)*f,(v-y)*f)
                        made.append(shape)
                        shape.Line.Visible=0
                        shape.Fill.Solid()
                        shape.Fill.ForeColor.RGB=0
                        shape.Fill.Transparency=0
                    elif kind in ('line','scale_line'):
                        x,y,u,v,col,width=data
                        shape=slide.Shapes.AddLine(l+x*f,t+y*f,l+u*f,t+v*f)
                        made.append(shape)
                        shape.Line.ForeColor.RGB=rgb(col)
                        shape.Line.Weight=width*f
                        native_glow(shape,glow,f)
                    else:
                        placement,col=data
                        centered=kind=='scale_text'
                        bx,by,bw,bh=text_box(placement,l,t,f,centered=centered)
                        shape=slide.Shapes.AddTextbox(1,bx,by,bw,bh)
                        made.append(shape)
                        tf=shape.TextFrame
                        for prop in ('MarginTop','MarginBottom','MarginLeft','MarginRight'):
                            setattr(tf,prop,0)
                        tf.AutoSize=0
                        tf.WordWrap=0
                        tf.VerticalAnchor=3
                        tr=tf.TextRange
                        tr.Text=placement.text
                        tr.ParagraphFormat.Alignment=2 if centered else 1
                        tr.Font.Name=placement.font
                        tr.Font.Bold=-1
                        tr.Font.Size=placement.size*f
                        tr.Font.Color.RGB=rgb(col)
                        runs=text_runs(placement.text,placement.font)
                        if len(runs)>1:
                            tr.Characters(len(runs[0][0])+1,len(runs[-1][0])).Font.Name=runs[-1][1]
                        # WPS may resize and reposition the box while setting text.
                        tf.AutoSize=0
                        shape.Width=bw
                        shape.Height=bh
                        shape.Left=bx
                        shape.Top=by
                        try:
                            bounds=shape.TextFrame2.TextRange
                            if 0 < float(bounds.BoundWidth) <= bw and 0 < float(bounds.BoundHeight) <= bh*2:
                                target_x=bx+bw/2 if centered else bx
                                actual=float(bounds.BoundLeft)+(float(bounds.BoundWidth)/2 if centered else 0)
                                shape.Left += target_x-actual
                                target=t+(placement.top+placement.height/2)*f
                                shape.Top += target-float(bounds.BoundTop)-float(bounds.BoundHeight)/2
                        except (AttributeError,TypeError,ValueError,com_error):
                            pass
                        native_glow(shape,glow,f,text=True)
                if len(made)-first_made > 1:
                    indices=tuple(range(first_shape,int(slide.Shapes.Count)+1))
                    group=slide.Shapes.Range(indices).Group()
                    made[first_made:]=[group]
        except Exception:
            for shape in reversed(made):
                try:
                    shape.Delete()
                except Exception:
                    pass
            raise
    try:
        app.ActiveWindow.Activate()
    except Exception:
        pass
    return name, int(slide.SlideIndex)





