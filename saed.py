
import io
import hashlib
import json
import math
import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tempfile import NamedTemporaryFile
from tkinter import colorchooser, filedialog as fd, messagebox as mb, simpledialog as sd, ttk
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
from PIL import Image, ImageGrab, ImageTk

from engine import analyze, fit, image_from, peaks, read_scale, scale_from_pixels
from crystal_library import CrystalLibrary, load_catalog, save_catalog
from annotation_grid import kept_geometry
from zone_symmetry import apply_equivalent, equivalent_indices
from slides import DEFAULT_STYLE, describe, export, format_indices, index_text, insert, rendered
from fft_workspace import FFTWorkspace
from hrtem_fft import display_bar, show_levels

IMAGES=[('衍射图片','*.png *.jpg *.jpeg *.bmp *.tif *.tiff')]
PROJECT=[('SAED 项目','*.saed')]
PREFS_DIR=Path(os.getenv('LOCALAPPDATA',str(Path.home())))/'SAED Studio'
PRESETS=PREFS_DIR/'presets.json'
CATALOG=PREFS_DIR/'crystal-library.json'

class Studio:
    def __init__(self, root):
        self.root=root
        self.items=[]
        self.images={}
        self.hr_sources={}
        self.fft_window=None
        self.project_path=None
        self.phases=load_catalog(CATALOG)
        self.custom=[]
        self.chosen=[]
        self.style=dict(DEFAULT_STYLE)
        self.tolerance=None
        self.active=None
        self.group=0
        self.zoom=1
        self.offset=(0,0)
        self.tool=None
        self.busy=False
        self.events=queue.Queue()
        self.settings={k:tk.BooleanVar(value=v) if isinstance(v,bool) else tk.StringVar(value=v) for k,v in
                       dict(mode='只复核异常图',multi=False,more=False,four_index=False,raster=False,host='自动',fixed='宽度',cm='10',page='1').items()}
        self.status=tk.StringVar(value='导入一张或多张 SAED 衍射图开始。')
        root.title('TEM 晶格与衍射标定 v2.0.2')
        root.geometry('1280x820')
        root.minsize(1050,650)
        ttk.Style().theme_use('clam')
        top=ttk.Frame(root,padding=8)
        top.pack(fill='x')
        for label,fn in [('导入图片',self.load),('HRTEM / FFT',self.open_fft),('粘贴图片',self.paste),('打开项目',self.open_project),('保存项目',self.save_project),('另存为',self.save_project_as),
                         ('晶体库',self.library),('标注样式',self.styles),('容差',self.tolerances),('批量标定',self.batch)]:
            self.button(top,label,fn)
        self.combo(top,'mode',['逐张确认','只复核异常图'],13)
        self.check(top,'multi','自动寻找多套')
        panes=ttk.Panedwindow(root,orient='horizontal')
        panes.pack(fill='both',expand=True,padx=8)
        left=ttk.Frame(panes,padding=4)
        right=ttk.Frame(panes,padding=7)
        center=ttk.Frame(panes)
        for pane,weight in [(left,1),(center,6),(right,2)]:
            panes.add(pane,weight=weight)
        ttk.Label(left,text='批量图片（点复选框勾选）').pack(anchor='w')
        self.list=tk.Listbox(left,selectmode='extended',exportselection=False,width=25)
        self.list.pack(fill='both',expand=True,pady=5)
        self.list.bind('<<ListboxSelect>>',self.select)
        self.list.bind('<Delete>',self.delete_images)
        self.list.bind('<Button-1>',self.toggle_check_at)
        self.list.bind('<space>',self.toggle_selected_checks)
        self.bar(left,[('删除所选',self.delete_images),('下一个待复核',self.review)])
        self.canvas=tk.Canvas(center,bg='#161B25',highlightthickness=0,cursor='crosshair')
        self.canvas.pack(fill='both',expand=True)
        self.canvas.bind('<Configure>',lambda _:self.preview())
        self.canvas.bind('<Button-1>',self.point)
        self.canvas.bind('<MouseWheel>',self.wheel)
        self.canvas.bind('<Button-3>',self.start_pan)
        self.canvas.bind('<B3-Motion>',self.pan)
        self.info=ttk.Label(right,wraplength=270,justify='left')
        self.info.pack(anchor='w',pady=(0,8))
        self.bar(right,[('识别标尺',self.detect_scale),('重选端点',lambda:self.start('scale')),('输入像素',self.scale_pixels)])
        self.bar(right,[('标尺应用到其他图',self.share_scale),('点选 A / A′ / B',lambda:self.start('spot'))])
        self.bar(right,[('微调坐标',self.adjust),('重算本图',self.recalc),('确认本图',self.confirm)])
        ttk.Label(right,text='斑点组').pack(anchor='w',pady=(8,0))
        self.groups=ttk.Combobox(right,state='readonly')
        self.groups.pack(fill='x')
        self.groups.bind('<<ComboboxSelected>>',self.switch)
        self.bar(right,[('添加一套',lambda:self.start('spot',True)),('删除本套',self.delete_group)])
        ttk.Label(right,text='候选物相与晶带轴').pack(anchor='w',pady=(8,0))
        self.matches=tk.Listbox(right,height=10,width=30,exportselection=False)
        self.matches.pack(fill='both',expand=True)
        self.matches.bind('<<ListboxSelect>>',self.match)
        self.details=ttk.Label(right,wraplength=265)
        self.details.pack(anchor='w',pady=5)
        row=self.bar(right,[])
        self.check(row,'more','标注更多斑点',self.preview)
        self.button(row,'增删指数',self.labels)
        self.bar(right,[('等价晶带轴',self.choose_equivalent_zone)])
        row=self.bar(right,[])
        self.overlay=tk.BooleanVar()
        ttk.Checkbutton(row,text='实测 / 理论对照',variable=self.overlay,command=self.preview).pack(side='left')
        self.check(row,'four_index','六方四指数',self.show)
        row=self.bar(right,[])
        self.export_view=tk.BooleanVar()
        self.select_export=tk.BooleanVar()
        ttk.Checkbutton(row,text='导出预览',variable=self.export_view,command=self.show_export_preview).pack(side='left')
        ttk.Checkbutton(row,text='点选保留项',variable=self.select_export,command=self.begin_export_selection).pack(side='left')
        self.button(row,'恢复自动',self.reset_export_selection)
        ttk.Label(right,text='滚轮缩放，右键拖动平移').pack(anchor='w')
        footer=ttk.Frame(root,padding=8)
        footer.pack(fill='x')
        ttk.Label(footer,text='统一单图').pack(side='left')
        self.combo(footer,'fixed',['宽度','高度'],6)
        ttk.Entry(footer,textvariable=self.settings['cm'],width=6).pack(side='left')
        ttk.Label(footer,text='cm   每页').pack(side='left')
        self.combo(footer,'page',['1','2','4'],4)
        ttk.Label(footer,text='张').pack(side='left')
        self.combo(footer,'host',['自动','WPS','PowerPoint'],11)
        self.check(footer,'raster','合成图片')
        self.button(footer,'插入勾选',self.insert_selection)
        self.button(footer,'插入全部',lambda:self.insert_selection(all_images=True))
        self.button(footer,'保存整批 PPTX',self.export_all)
        ttk.Label(root,textvariable=self.status,padding=(10,4)).pack(fill='x')
        root.bind('<Control-v>',lambda _:self.paste())
        root.after(80,self.drain)

    @staticmethod
    def button(box,label,callback):
        ttk.Button(box,text=label,command=callback).pack(side='left',padx=2,pady=2)

    def bar(self, box, buttons):
        row=ttk.Frame(box)
        row.pack(fill='x',pady=2)
        for text,fn in buttons:
            self.button(row,text,fn)
        return row

    def combo(self,box,key,values,width):
        ttk.Combobox(box,width=width,state='readonly',values=values,textvariable=self.settings[key]).pack(side='left',padx=3)

    def check(self,box,key,label,fn=None):
        ttk.Checkbutton(box,text=label,variable=self.settings[key],command=fn).pack(side='left',padx=4)

    def val(self,key):
        return self.settings[key].get()

    def item(self):
        return self.items[self.active] if self.active is not None else None

    def image(self,index):
        if index not in self.images:
            item=self.items[index]
            image=image_from(item['data'])
            if item.get('hrtem'):
                image=show_levels(np.asarray(image.convert('L')),item['hrtem']['workspace'].get('background',75)).convert('RGB')
            self.images[index]=image
        return self.images[index]

    def register_hrtem(self,name,data):
        source_id=hashlib.sha256(data).hexdigest()
        self.hr_sources.setdefault(source_id,dict(name=name,data=data,workspace={}))
        return source_id

    def open_fft(self):
        if self.busy:
            return
        origin=(self.item() or {}).get('hrtem')
        source_id=origin['source_id'] if origin else next(reversed(self.hr_sources),None)
        state=origin['workspace'] if origin else None
        if self.fft_window:
            # Restore the selected derivation when returning from the SAED image list.
            if origin and (self.fft_window.source_id!=source_id or self.fft_window.snapshot()!=state):
                self.fft_window.show_source(source_id,state)
            self.fft_window.deiconify()
            self.fft_window.lift()
        else:
            self.fft_window=FFTWorkspace(self,source_id,state)

    def accept_fft(self,source_id,workspace,levels):
        if self.busy:
            self.fft_window.status.set('SAED 正在处理，请完成后再转入。')
            return
        if not self.matching_phases():
            self.fft_window.status.set('请先在 SAED 窗口的晶体库勾选要匹配的物相。')
            self.root.lift()
            self.library()
            return
        grid=levels.shape[0]
        ruler=display_bar(workspace['pixel_nm'],grid)
        _,_,w,h=workspace['roi']
        source=self.hr_sources[source_id]['name']
        name=f'{Path(source).stem} · FFT 第 {workspace["page"]+1} 页 · {w}×{h}'
        encoded=io.BytesIO()
        Image.fromarray(levels).save(encoded,'PNG')
        self.add(name,encoded.getvalue())
        self.items[-1].update(scale=ruler,scale_bar=[],status='FFT 待标定',hrtem=dict(
            source_id=source_id,workspace=workspace,center=[grid//2,grid//2]))
        self.refresh()
        self.focus(len(self.items)-1)
        if self.fft_window:
            self.fft_window.withdraw()
        self.root.lift()
        self.batch([len(self.items)-1])

    def add(self,name,data):
        image_from(data)
        self.items.append(dict(name=name,data=data,scale=None,spots=[],trip=None,groups=[],status='未处理'))

    def load(self):
        if self.busy:
            return
        before=len(self.items)
        errors=[]
        for file in fd.askopenfilenames(filetypes=IMAGES):
            path=Path(file)
            try:
                self.add(path.name,path.read_bytes())
                self.items[-1]['source_path']=str(path.resolve())
            except Exception as e:
                errors.append(f'{path.name}：{e}')
        self.refresh()
        if self.active is None and self.items:
            self.focus(0)
        self.auto_scale_imports(self.items[before:])
        if errors:
            mb.showerror('导入失败','\n'.join(errors))

    def paste(self):
        if self.busy:
            return
        before=len(self.items)
        try:
            value=ImageGrab.grabclipboard()
            if isinstance(value,Image.Image):
                buf=io.BytesIO()
                value.save(buf,'PNG')
                self.add(f'剪贴板 {before+1}.png',buf.getvalue())
            elif isinstance(value,list):
                for file in value:
                    path=Path(file)
                    if path.suffix.lower() in ('.png','.jpg','.jpeg','.bmp','.tif','.tiff'):
                        self.add(path.name,path.read_bytes())
                        self.items[-1]['source_path']=str(path.resolve())
        except Exception as e:
            mb.showerror('粘贴失败',str(e))
        if len(self.items)>before:
            self.refresh()
            self.focus(before)
            self.auto_scale_imports(self.items[before:])

    def auto_scale_imports(self, items):
        if not items:
            return
        self.status.set(f'正在识别 {len(items)} 张新导入图片的标尺…')
        for item in items:
            item['status']='识别标尺中'
        self.refresh()
        self.show()

        def run():
            calibrated=0
            for item in items:
                try:
                    bar,value=read_scale(image_from(item['data']))
                except Exception:
                    bar,value=None,None
                if bar and value:
                    calibrated+=1
                    update=dict(scale=[*bar,value],scale_bar=bar,status='已校准标尺')
                else:
                    update=dict(scale=None,scale_bar=bar or [],status='待手动校准')
                self.events.put(('apply',lambda target=item,change=update:target.update(change)))
            missing=len(items)-calibrated
            summary=f'已自动校准 {calibrated}/{len(items)} 张图。'
            if missing:
                summary+=f'剩余 {missing} 张待手动校准，可重选端点或输入像素。'
            else:
                summary+='可以开始批量标定。'
            self.events.put(('status',summary))
        self.task(run)

    def refresh(self):
        selected=self.list.curselection()
        scroll=self.list.yview()
        self.list.delete(0,'end')
        for item in self.items:
            mark='☑' if item.get('checked') else '☐'
            self.list.insert('end',f"{mark}  {item['status']}  {item['name']}")
        for j in selected:
            if j<len(self.items):
                self.list.selection_set(j)
        if scroll:
            self.list.yview_moveto(scroll[0])

    def toggle_check_at(self,event):
        if event.x>24 or not self.items:
            return
        index=self.list.nearest(event.y)
        bounds=self.list.bbox(index)
        if not bounds or not bounds[1]<=event.y<bounds[1]+bounds[3]:
            return
        self.items[index]['checked']=not self.items[index].get('checked',False)
        self.refresh()
        self.focus(index)
        self.list.focus_set()
        return 'break'

    def toggle_selected_checks(self,_=None):
        indices=self.list.curselection()
        if indices:
            checked=not all(self.items[index].get('checked',False) for index in indices)
            for index in indices:
                self.items[index]['checked']=checked
            self.refresh()
        return 'break'

    def delete_images(self,_=None):
        selected=set(self.list.curselection())
        if self.busy or not selected:
            return 'break'
        if not mb.askyesno('删除所选图片',f'从当前项目移除 {len(selected)} 张图片及其标定结果？'):
            return 'break'
        keep=[j for j in range(len(self.items)) if j not in selected]
        old_active=self.active
        self.items=[self.items[j] for j in keep]
        self.images={new:self.images[old] for new,old in enumerate(keep) if old in self.images}
        self.active=None
        self.group=0
        self.tool=None
        self.list.selection_clear(0,'end')
        self.refresh()
        if keep:
            next_index=keep.index(old_active) if old_active in keep else min(min(selected),len(keep)-1)
            self.focus(next_index)
        else:
            self.info.config(text='')
            self.groups.config(values=[])
            self.groups.set('')
            self.matches.delete(0,'end')
            self.details.config(text='')
            self.preview()
        self.status.set(f'已从当前项目删除 {len(selected)} 张图片。')
        return 'break'

    def focus(self,index):
        self.list.selection_clear(0,'end')
        self.list.selection_set(index)
        self.list.activate(index)
        self.list.see(index)
        self.select()

    def select(self,_=None):
        selected=self.list.curselection()
        if not selected:
            return
        j=self.list.index('active')
        if j not in selected:
            j=selected[0]
        if self.active!=j:
            self.active=j
            self.group=0
            self.zoom=1
            self.offset=(0,0)
            self.tool=None
            self.show()

    def show(self):
        item=self.item()
        if not item:
            return
        s=item['scale']
        scale=f'{math.dist(s[:2],s[2:4]):.2f} px = {s[4]:g} nm⁻¹' if s else '待校准比例尺'
        if not s and item.get('scale_bar'):
            bar=item['scale_bar']
            scale=f'{math.dist(bar[:2],bar[2:4]):.2f} px · 待填写倒易单位'
        self.info.config(text=f"{item['name']}\n{item['status']} · {scale}")
        groups=item['groups']
        self.group=min(self.group,max(0,len(groups)-1))
        names=[f'第 {j+1} 套' for j in range(len(groups))]
        self.groups.config(values=names)
        self.groups.set(names[self.group] if groups else '')
        self.matches.delete(0,'end')
        self.details.config(text='')
        if groups:
            group=groups[self.group]
            for r in group['candidates']:
                self.matches.insert('end',f"{r['phase']}   {format_indices(r['zone'],self.val('four_index') and r.get('hexagonal'),zone=True)}   {r['score']:.2f}")
            self.matches.selection_set(group['selected'])
            self.errors(group['candidates'][group['selected']])
        self.preview()

    def errors(self,r):
        ea,eb,angle=r['error']
        comparison=''
        if measured:=r.get('measured'):
            a,b,c=r['theoretical_d']
            comparison=f'\ndA {measured[0]:.4f} / {a:.4f} nm · dB {measured[1]:.4f} / {b:.4f} nm\n∠AOB {measured[2]:.2f}° / {c:.2f}°（实测 / 理论）'
        self.details.config(text=f'ΔOA {ea:.2f} px · ΔOB {eb:.2f} px · Δ角 {angle:.2f}°\n匹配斑点 {len(r["spots"])} 个'+(' · 第四点待复核' if not r['fourth'] else '')+comparison)

    def switch(self,_=None):
        self.group=max(0,self.groups.current())
        self.tool=None
        self.show()

    def match(self,_=None):
        item=self.item()
        selected=self.matches.curselection()
        if self.busy or not selected or not item or not item['groups']:
            return
        group=item['groups'][self.group]
        if selected[0]!=group['selected']:
            group['selected']=selected[0]
            item['status']='待确认'
            self.refresh()
            self.errors(group['candidates'][selected[0]])
            self.preview()

    def preview(self):
        w,h=self.canvas.winfo_width(),self.canvas.winfo_height()
        self.canvas.delete('all')
        if self.active is None:
            self.canvas.create_text(w/2,h/2,text='导入衍射图后在此预览',fill='#D4DDE9',font=('Microsoft YaHei',15))
            return
        img=self.image(self.active)
        export_preview=self.export_view.get() and not self.select_export.get()
        geom=describe(img,dict(self.item(),four_index=self.val('four_index')),self.style,self.val('more')) if export_preview and (not self.tool or self.tool['name']=='label') else []
        f=max(.005,min(w/img.width,h/img.height)*self.zoom)
        x,y=(w-img.width*f)/2+self.offset[0],(h-img.height*f)/2+self.offset[1]
        self.view=(x,y,f)
        box=(max(0,-x/f),max(0,-y/f),min(img.width,(w-x)/f),min(img.height,(h-y)/f))
        if box[0]>=box[2] or box[1]>=box[3]:
            return
        render_scale=min(f,max(.005,2200/max(img.size)))
        composition=rendered(img,geom,render_scale)
        rw,rh=composition.size
        crop=composition.crop((round(box[0]*rw/img.width),round(box[1]*rh/img.height),
                               round(box[2]*rw/img.width),round(box[3]*rh/img.height)))
        self.photo=ImageTk.PhotoImage(crop.resize((max(1,round((box[2]-box[0])*f)),max(1,round((box[3]-box[1])*f)))))
        self.canvas.create_image(x+box[0]*f,y+box[1]*f,anchor='nw',image=self.photo)
        self.hit_labels=[]
        self.hit_edges=[]
        if not export_preview and not self.tool:
            self.draw_grid(x,y,f,img)
        if not self.select_export.get():
            self.plot_comparison(x,y,f,img)
        item=self.item()
        if item.get('hrtem') and not item['groups'] and not export_preview:
            for u,v in item['spots'][:35]:
                px,py=x+u*f,y+v*f
                self.canvas.create_oval(px-3,py-3,px+3,py+3,outline='#78D5F9')
        if self.tool:
            for j,(u,v) in enumerate(self.tool['points'],1):
                px,py=x+u*f,y+v*f
                self.canvas.create_oval(px-5,py-5,px+5,py+5,outline='#FFD15A',width=2)
                self.canvas.create_text(px+15,py,text=str(j),fill='#FFD15A')

    def show_export_preview(self):
        if self.export_view.get():
            self.select_export.set(False)
        self.preview()

    def begin_export_selection(self):
        if self.select_export.get():
            self.tool=None
            self.export_view.set(False)
            self.status.set('点击指数或网格线切换保留状态。亮黄色会出现在导出图中。')
        self.preview()

    def active_candidate(self):
        item=self.item()
        if not item or not item['groups']:
            return None,None
        group=item['groups'][self.group]
        return group,group['candidates'][group['selected']]

    def reset_export_selection(self):
        _,result=self.active_candidate()
        if result:
            result.pop('export_lines',None)
            result.pop('export_indices',None)
            self.preview()

    def draw_grid(self,x,y,f,img):
        item=self.item()
        groups=item['groups']
        picking=self.select_export.get()
        self.canvas.create_rectangle(x,y,x+img.width*f,y+img.height*f,outline='#578eff')
        if scale:=item.get('scale'):
            bar=item.get('scale_bar',scale[:4]) or [img.width*.018,img.height*.979,img.width*.018+math.dist(scale[:2],scale[2:4]),img.height*.979]
            a,b,c,d=bar
            self.canvas.create_line(x+a*f,y+b*f,x+c*f,y+d*f,fill='#ed3158',width=2)
            self.canvas.create_text(x+(a+c)*f/2,y+(b+d)*f/2-6,text=f'{scale[4]:g} nm⁻¹',fill='#ed3158',anchor='s')
        for j,group in enumerate(groups):
            if picking and j!=self.group:
                continue
            result=group['candidates'][group['selected']]
            points,edges,_,kept_lines,kept_labels=kept_geometry(group,result,self.val('more'),working=not picking)
            color=['#ef3159','#ff9c55','#57d4e4'][j%3]
            four=self.val('four_index') and result.get('hexagonal')
            for edge,(p,q) in edges.items():
                if not all(0<=u<=img.width and 0<=v<=img.height for u,v in (p,q)):
                    continue
                a,b,c,d=x+p[0]*f,y+p[1]*f,x+q[0]*f,y+q[1]*f
                selected=picking and edge in kept_lines
                self.canvas.create_line(a,b,c,d,fill='#ffdc59' if selected else color,width=2 if selected else 1)
                if picking:
                    self.hit_edges.append((edge,(a,b,c,d)))
            for index,(a,b) in points.items():
                if not (0<=a<=img.width and 0<=b<=img.height):
                    continue
                px,py=x+a*f,y+b*f
                tint='#ffdc59' if picking and index in kept_labels else color
                self.canvas.create_oval(px-2,py-2,px+2,py+2,outline=tint)
                label=self.canvas.create_text(px,min(y+img.height*f-8,max(y+8,py-12)),
                    text=format_indices(index,four,separated=True),fill=tint,font=('Arial',10))
                if picking:
                    self.hit_labels.append((index,self.canvas.bbox(label),(px,py)))
            a,opposite,b=result['trip']
            center=[(u+v)/2 for u,v in zip(a,opposite)]
            if not picking:
                for text,(u,v) in (('O',center),('A',a),('A′',opposite),('B',b)):
                    self.canvas.create_text(x+u*f+8,y+v*f+9,text=text,fill='#69a1ff',anchor='nw')
            self.canvas.create_text(x+img.width*f/2,y+img.height*f-(13+j*18),
                text=f"{result['phase']}   ZA = {format_indices(result['zone'],four,zone=True)}",fill='white')

    @staticmethod
    def edge_distance(x,y,edge):
        a,b,c,d=edge
        square=(c-a)**2+(d-b)**2
        ratio=min(1,max(0,((x-a)*(c-a)+(y-b)*(d-b))/square)) if square else 0
        return math.hypot(x-a-ratio*(c-a),y-b-ratio*(d-b))

    def pick_export_element(self,x,y):
        group,result=self.active_candidate()
        if not result:
            return
        _,_,_,lines,labels=kept_geometry(group,result,self.val('more'))
        for key,box,point in reversed(self.hit_labels):
            if (box and box[0]<=x<=box[2] and box[1]<=y<=box[3]) or math.dist(point,(x,y))<=4:
                labels.symmetric_difference_update({key})
                result['export_indices']=[list(hkl) for hkl in sorted(labels)]
                self.preview()
                return
        if self.hit_edges:
            key,edge=min(self.hit_edges,key=lambda hit:self.edge_distance(x,y,hit[1]))
            if self.edge_distance(x,y,edge)<=8:
                lines.symmetric_difference_update({key})
                result['export_lines']=[[list(hkl) for hkl in pair] for pair in sorted(lines)]
                self.preview()

    def plot_comparison(self,x,y,f,img):
        item=self.item()
        if not self.overlay.get() or self.tool or not item['groups']:
            return
        group=item['groups'][self.group]
        candidate=group['candidates'][group['selected']]
        for u,v in candidate.get('theoretical',[]):
            if 0<=u<img.width and 0<=v<img.height:
                px,py=x+u*f,y+v*f
                self.canvas.create_oval(px-4,py-4,px+4,py+4,outline='#51d7ff')
        for (u,v),(a,b) in candidate.get('residuals',[]):
            p,q=x+u*f,y+v*f
            px,py=x+a*f,y+b*f
            self.canvas.create_line(p,q,px,py,fill='#ffd379')
            self.canvas.create_line(px-3,py,px+3,py,fill='#ffd379')
            self.canvas.create_line(px,py-3,px,py+3,fill='#ffd379')
        if candidate.get('theoretical'):
            self.canvas.create_text(12,12,anchor='nw',text='蓝圈：理论 · 黄十字：实测',fill='#ffffff')
        else:
            self.canvas.create_text(12,12,anchor='nw',text='重新标定后可查看实测与理论对照',fill='#ffffff')

    def wheel(self,e):
        if self.active is None:
            return
        old=self.zoom
        self.zoom=max(1,min(8,self.zoom*(1.24 if e.delta>0 else 1/1.24)))
        cx,cy=self.canvas.winfo_width()/2,self.canvas.winfo_height()/2
        ratio=self.zoom/old
        self.offset=((self.offset[0]+cx-e.x)*ratio-cx+e.x,(self.offset[1]+cy-e.y)*ratio-cy+e.y) if self.zoom>1 else (0,0)
        self.preview()

    def start_pan(self,e):
        self.pan_start=e.x,e.y,self.offset

    def pan(self,e):
        x,y,(ox,oy)=self.pan_start
        self.offset=(ox+e.x-x,oy+e.y-y)
        self.preview()



    def start(self,kind,add=False):
        if self.busy or not self.item():
            return
        self.select_export.set(False)
        self.tool=dict(name=kind,points=[],add=add)
        self.status.set('依次点击比例尺两端。' if kind=='scale' else '依次点击 A、A′、B。Shift 点击可吸附到附近的斑点。')
        self.preview()

    def commit_scale(self,item,scale,bar):
        if item['scale'] and not math.isclose(item['scale'][4]/math.dist(item['scale'][:2],item['scale'][2:4]),
                                               scale[4]/math.dist(scale[:2],scale[2:4]),rel_tol=1e-7):
            if item['groups']:
                group=item['groups'][min(self.group,len(item['groups'])-1)]
                item['trip']=group['candidates'][group['selected']]['trip']
                item['manual_basis']=group.get('manual_basis',False)
            item['groups']=[]
        item['scale']=scale
        item['scale_bar']=bar or []
        if not item['groups']:
            item['status']='待重算'
        self.refresh()
        self.show()
        self.status.set(f'标尺已应用：{math.dist(scale[:2],scale[2:4]):.2f} px = {scale[4]:g} nm⁻¹。')

    def share_scale(self):
        item=self.item()
        if self.busy or not item or not item['scale']:
            self.status.set('请先校准当前图片的标尺。')
            return
        targets=[target for target in self.items if target is not item and not target.get('hrtem')]
        if not targets:
            self.status.set('请再导入至少一张图片。')
            return
        dialog=tk.Toplevel(self.root)
        dialog.title('应用当前标尺到其他图片')
        dialog.transient(self.root)
        dialog.grab_set()
        length=math.dist(item['scale'][:2],item['scale'][2:4])
        amount=item['scale'][4]
        ttk.Label(dialog,text=f'共享标尺：{length:.2f} px = {amount:g} nm⁻¹。请选择像素比例相同的图片。',padding=10).pack(anchor='w')
        body=ttk.Frame(dialog,padding=(10,0))
        body.pack(fill='both',expand=True)
        listing=tk.Listbox(body,selectmode='extended',exportselection=False,width=52,height=min(len(targets),14))
        bar=ttk.Scrollbar(body,orient='vertical',command=listing.yview)
        listing.configure(yscrollcommand=bar.set)
        listing.pack(side='left',fill='both',expand=True)
        bar.pack(side='right',fill='y')
        for target in targets:
            listing.insert('end',target['name'])
        listing.selection_set(0,'end')
        def apply():
            selected=[targets[i] for i in listing.curselection()]
            if not selected:
                return
            for target in selected:
                saved=target['scale']
                reference=target.get('scale_bar',saved[:4] if saved else None)
                adjusted=scale_from_pixels(length,amount,reference)
                if saved and not math.isclose(saved[4]/math.dist(saved[:2],saved[2:4]),amount/length,rel_tol=1e-7):
                    target['groups']=[]
                target['scale']=adjusted
                target['scale_bar']=reference or []
                if not target['groups']:
                    target['status']='已校准标尺'
            dialog.destroy()
            self.refresh()
            self.show()
            self.status.set(f'标尺已应用到 {len(selected)} 张图片。')
        self.bar(dialog,[('应用到选中图片',apply),('取消',dialog.destroy)])

    def detect_scale(self):
        item=self.item()
        if self.busy or not item:
            return
        if item.get('hrtem'):
            self.status.set('该 FFT 的标尺来自原图。请在 HRTEM / FFT 中重新标定并转入。')
            return
        # Run OCR on a worker and ask for confirmation on Tk's thread.
        self.tool=None
        self.status.set('正在检测标尺端点与倒易单位…')
        def job():
            bar,value=read_scale(image_from(item['data']))
            def apply():
                if self.item() is not item:
                    return
                if bar:
                    self.scale_pixels(bar,value,from_detection=True)
                else:
                    self.status.set('未找到标尺线。可以重新点选两端或输入像素长度。')
            self.events.put(('after_done',apply))
        self.task(job)

    def scale_pixels(self,bar=None,value=None,from_detection=False):
        item=self.item()
        if self.busy or not item:
            return
        if item.get('hrtem'):
            self.status.set('该 FFT 的标尺来自原图。请在 HRTEM / FFT 中重新标定并转入。')
            return
        old=item['scale']
        reference=bar or item.get('scale_bar',old[:4] if old else None)
        preferred=bar or (old[:4] if old else reference)
        dialog=tk.Toplevel(self.root)
        dialog.title('标尺像素校准')
        dialog.transient(self.root)
        if reference:
            original_tool=self.tool
            self.tool=dict(name='scale',points=[reference[:2],reference[2:4]])
            self.preview()
        else:
            original_tool=None
        pixels=tk.StringVar(value=f'{math.dist(preferred[:2],preferred[2:4]):.12g}' if preferred else '')
        magnitude=tk.StringVar(value=str(value if value is not None else old[4] if old and not from_detection else ''))
        unit=tk.StringVar(value='nm⁻¹')
        body=ttk.Frame(dialog,padding=12)
        body.pack()
        if from_detection:
            info='已识别标尺端点，请核对像素长度。' if value is not None else '已识别标尺端点，请补填倒易单位数值。'
            ttk.Label(body,text=info).grid(row=0,column=0,columnspan=3,sticky='w',pady=(0,8))
        ttk.Label(body,text='标尺长度（px）').grid(row=1,column=0,sticky='w',padx=(0,8))
        pixel_entry=ttk.Entry(body,textvariable=pixels,width=13)
        pixel_entry.grid(row=1,column=1,pady=4)
        ttk.Label(body,text='对应数值').grid(row=2,column=0,sticky='w')
        magnitude_entry=ttk.Entry(body,textvariable=magnitude,width=13)
        magnitude_entry.grid(row=2,column=1,pady=4)
        ttk.Combobox(body,textvariable=unit,width=6,state='readonly',values=('nm⁻¹','Å⁻¹')).grid(row=2,column=2,padx=5)
        def close():
            dialog.destroy()
            self.tool=original_tool
            self.preview()
        def use():
            try:
                length=float(pixels.get())
                amount=float(magnitude.get())*(10 if unit.get()=='Å⁻¹' else 1)
                scale=scale_from_pixels(length,amount,reference)
            except ValueError:
                mb.showerror('无效标尺','请输入大于零的像素长度和对应数值。',parent=dialog)
                return
            close()
            self.commit_scale(item,scale,reference)
        def repick():
            close()
            self.start('scale')
        dialog.protocol('WM_DELETE_WINDOW',close)
        self.bar(dialog,[('应用',use),('重选端点',repick),('取消',close)])
        dialog.bind('<Return>',lambda _:use())
        dialog.bind('<Escape>',lambda _:close())
        dialog.wait_visibility()
        dialog.grab_set()
        (magnitude_entry if pixels.get() else pixel_entry).focus_set()

    def adjust(self):
        item=self.item()
        if self.busy or not item or not item['scale']:
            return
        group=item['groups'][self.group] if item['groups'] else None
        trip=group['candidates'][group['selected']]['trip'] if group else item['trip']
        if not trip:
            self.start('spot')
            return
        popup=tk.Toplevel(self.root)
        popup.title('微调斑点坐标（像素）')
        popup.grab_set()
        body=ttk.Frame(popup,padding=12)
        body.pack()
        variables=[]
        for row,(name,p) in enumerate(zip(('A','A′','B'),trip)):
            ttk.Label(body,text=name).grid(row=row,column=0)
            xy=[tk.StringVar(value=f'{v:.2f}') for v in p]
            for col,value in enumerate(xy,1):
                ttk.Entry(body,textvariable=value,width=10).grid(row=row,column=col,padx=4,pady=4)
            variables.append(xy)
        def apply():
            try:
                points=[[float(value.get()) for value in row] for row in variables]
                img=self.image(self.active)
                if not all(0<=x<img.width and 0<=y<img.height for x,y in points):
                    raise ValueError()
            except ValueError:
                mb.showerror('无效坐标','请输入图像范围内的 X、Y 像素坐标。',parent=popup)
                return
            popup.destroy()
            self.manual_fit(points,False)
        self.bar(popup,[('应用并重算',apply),('关闭',popup.destroy)])

    def point(self,e):
        if not self.busy and self.select_export.get() and not self.tool:
            self.pick_export_element(e.x,e.y)
            return
        if self.busy or not self.tool:
            return
        x,y,f=self.view
        p=[(e.x-x)/f,(e.y-y)/f]
        img=self.image(self.active)
        if not(0<=p[0]<img.width and 0<=p[1]<img.height):
            return
        item=self.item()
        tool=self.tool
        if e.state&1 and tool['name']=='spot' and item['spots']:
            best=min(item['spots'],key=lambda k:math.dist(k,p))
            if math.dist(best,p)<12/f:
                p=best
        tool['points'].append(p)
        if tool['name']=='label':
            item['groups'][self.group].setdefault('labels',[]).append([*p,tool['text']])
            self.tool=None
        elif tool['name']=='scale' and len(tool['points'])==2:
            self.tool=None
            a,b=tool['points']
            if math.dist(a,b)<2:
                self.status.set('比例尺两端太近，请重新选择。')
            else:
                self.scale_pixels([*a,*b])
        elif tool['name']=='spot' and len(tool['points'])==3:
            self.tool=None
            item['trip']=tool['points']
            item['manual_basis']=True
            if item['scale']:
                self.manual_fit(tool['points'],tool['add'])
            else:
                self.status.set('已记录斑点，请先校准比例尺。')
        self.preview()

    def eligible(self):
        return [p for p in self.phases+self.custom if p[0] in self.chosen]

    def matching_phases(self):
        phases=self.eligible()
        if not phases:
            mb.showwarning('晶体库','请在「晶体库」勾选至少一个物相，然后点击「搜索勾选物相」。')
        return phases

    def task(self,fn):
        if self.busy:
            return
        self.busy=True
        def run():
            try:
                import pythoncom
                pythoncom.CoInitialize()
                try:
                    fn()
                finally:
                    pythoncom.CoUninitialize()
            except Exception as e:
                self.events.put(('error',f'{e}\n如需标定标尺，可重选端点或输入像素。'))
            finally:
                self.events.put(('done',None))
        threading.Thread(target=run,daemon=True).start()

    def drain(self):
        while True:
            try:
                kind,value=self.events.get_nowait()
            except queue.Empty:
                break
            if kind=='error':
                mb.showerror('处理失败',value,parent=self.root)
            elif kind=='done':
                self.busy=False
                self.refresh()
                self.show()
            elif kind=='after_done':
                self.root.after_idle(value)
            elif kind=='apply':
                value()
                self.refresh()
                self.show()
            else:
                self.status.set(value)
        self.root.after(90,self.drain)

    def manual_fit(self,points,add,lock_basis=True):
        item=self.item()
        phases=self.matching_phases()
        if not phases:
            return
        j=self.group
        def run():
            spots=item['spots'] or peaks(image_from(item['data']),(item.get('hrtem') or {}).get('center')).tolist()
            results=fit(np.asarray(spots),[points],item['scale'],phases,self.tolerance)
            def apply():
                item['spots']=spots
                if results:
                    group=dict(candidates=results,selected=0,manual_basis=lock_basis)
                    if add or not item['groups']:
                        item['groups'].append(group)
                        if self.item() is item:
                            self.group=len(item['groups'])-1
                    else:
                        item['groups'][j]=group
                    item['status']='待确认'
                self.status.set(f'找到 {len(results)} 个候选。' if results else '当前斑点与容差下没有匹配。')
            self.events.put(('apply',apply))
        self.status.set('正在匹配所选斑点…')
        self.task(run)

    def recalc(self):
        item=self.item()
        if not item or self.busy:
            return
        if not item['scale'] and item['status']=='待手动校准':
            self.status.set('请先重选标尺端点或输入像素长度。')
            return
        group,result=self.active_candidate()
        if item['scale'] and group and group.get('manual_basis'):
            self.manual_fit(result['trip'],False)
        elif item['scale'] and item['trip'] and not item['groups']:
            self.manual_fit(item['trip'],False,lock_basis=item.get('manual_basis',False))
        else:
            self.batch([self.active])

    def batch(self,indices=None):
        if indices is None:
            indices=range(len(self.items))
        if self.busy or not indices:
            return
        phases=self.matching_phases()
        if not phases:
            return
        mode,multi=self.val('mode'),self.val('multi')
        def run():
            failures=[]
            for i,j in enumerate(indices,1):
                item=self.items[j]
                if item['status']=='待手动校准' and item['scale'] is None:
                    continue
                self.events.put(('status',f'标定 {i}/{len(indices)}  {item["name"]}'))
                try:
                    detected=[]
                    center=(item.get('hrtem') or {}).get('center')
                    scale,spots,rounds,trip=analyze(image_from(item['data']),item['scale'],phases,self.tolerance,
                                                    multi,detected.append,center)
                    groups=[dict(candidates=r,selected=0) for r in rounds]
                    ambiguous=any((len(r)>1 and r[1]['score']-r[0]['score']<1.0) or not r[0]['fourth'] or
                                  (r[0]['phase'].endswith('-SiC') and any(c['phase'].endswith('-SiC') and
                                     c['phase']!=r[0]['phase'] and c['score']-r[0]['score']<5 for c in r[1:])) for r in rounds)
                    status='缺比例尺' if not scale else '未匹配' if not groups else '待确认' if ambiguous or mode=='逐张确认' else '已标定'
                    change=dict(scale=scale,spots=spots,groups=groups,trip=trip,status=status,manual_basis=False)
                    if detected:
                        change['scale_bar']=detected[0]
                except Exception as e:
                    failures.append(f'{item["name"]}：{e}')
                    change=dict(status='处理失败')
                self.events.put(('apply',lambda x=item,d=change:x.update(d)))
            self.events.put(('status','标定结束。可在左侧选图复核，再选择要插入的图片。'))
            if failures:
                self.events.put(('error','\n'.join(failures)))
        self.task(run)

    def review(self):
        if self.items:
            start=0 if self.active is None else self.active+1
            for j in range(start,start+len(self.items)):
                i=j%len(self.items)
                if self.items[i]['status'] in ('待确认','待手动校准','缺比例尺','未匹配','处理失败','待重算'):
                    self.focus(i)
                    return
        self.status.set('没有待复核图。')

    def confirm(self):
        if not self.busy and self.item() and self.item()['groups']:
            self.item()['status']='已确认'
            self.refresh()
            self.show()

    def delete_group(self):
        item=self.item()
        if not self.busy and item and item['groups']:
            item['groups'].pop(self.group)
            item['status']='待确认' if item['groups'] else '未匹配'
            self.refresh()
            self.show()

    def choose_equivalent_zone(self):
        if self.busy:
            return
        group,result=self.active_candidate()
        if not result:
            self.status.set('请先标定并选择一套斑点。')
            return
        space_group=result.get('space_group')
        if not space_group:
            space_group=next((row[-1] for row in self.phases+self.custom if row[0]==result['phase']),None)
        options=equivalent_indices(space_group,result)
        if not options:
            self.status.set('找不到该候选的空间群。请从晶体库重新匹配。')
            return
        popup=tk.Toplevel(self.root)
        popup.title('选择等价晶带轴')
        popup.transient(self.root)
        popup.grab_set()
        body=ttk.Frame(popup,padding=12)
        body.pack(fill='both',expand=True)
        ttk.Label(body,text='同一晶带轴可能有多套点位编号。请按图上的实际点位核对 A、A′、B。').pack(anchor='w',pady=(0,8))
        table=ttk.Treeview(body,columns=('zone','a','opposite','b'),show='headings',selectmode='browse',height=min(len(options),12))
        for column,label in [('zone','晶带轴'),('a','A 点指数'),('opposite','A′ 点指数'),('b','B 点指数')]:
            table.heading(column,text=label)
            table.column(column,width=118,anchor='center')
        scroll=ttk.Scrollbar(body,orient='vertical',command=table.yview)
        table.configure(yscrollcommand=scroll.set)
        table.pack(side='left',fill='both',expand=True)
        scroll.pack(side='right',fill='y')
        four=self.val('four_index') and result.get('hexagonal')
        for i,option in enumerate(options):
            a=option.reflection(result['h'])
            values=(format_indices(option.zone(result['zone']),four,zone=True,separated=True),
                    format_indices(a,four,separated=True),
                    format_indices([-v for v in a],four,separated=True),
                    format_indices(option.reflection(result['k']),four,separated=True))
            table.insert('','end',iid=str(i),values=values)
        table.selection_set('0')
        table.focus('0')
        table.focus_set()

        def apply(_=None):
            if not table.selection():
                return
            option=options[int(table.selection()[0])]
            apply_equivalent(group,result,option)
            result['space_group']=space_group
            popup.destroy()
            self.show()
            label=format_indices(result['zone'],four,zone=True,separated=True)
            self.status.set(f'已切换为 {label}，斑点指数已同步转换。')

        table.bind('<Double-1>',apply)
        table.bind('<Return>',apply)
        footer=ttk.Frame(popup,padding=(12,0,12,8))
        footer.pack(fill='x')
        self.button(footer,'应用到本套标定',apply)
        self.button(footer,'取消',popup.destroy)

    def labels(self):
        item=self.item()
        if self.busy or not item or not item['groups']:
            return
        group=item['groups'][self.group]
        result=group['candidates'][group['selected']]
        popup=tk.Toplevel(self.root)
        popup.title('增删指数')
        popup.grab_set()
        area=ttk.Frame(popup,padding=8)
        area.pack()
        a,b=result['h'],result['k']
        options=[(0,0,0),tuple(a),tuple(b),tuple(x+y for x,y in zip(a,b))]
        options=list(dict.fromkeys(options+[tuple(v) for _,v in result['spots']]))[:70]
        values={}
        for j,k in enumerate(options):
            v=tk.BooleanVar(value=list(k) not in result.get('hidden_indices',group.get('hidden',[])))
            values[k]=v
            ttk.Checkbutton(area,text=index_text(k),variable=v).grid(row=j//5,column=j%5,sticky='w')
        def apply():
            result['hidden_indices']=[list(k) for k,v in values.items() if not v.get()]
            popup.destroy()
            self.preview()
        def add():
            text=sd.askstring('添加指数','输入标注文字',parent=popup)
            if text:
                apply()
                self.tool=dict(name='label',points=[],text=text)
                self.status.set('点击预览图放置自定义标注。')
        def clear():
            group['labels']=[]
            apply()
        self.bar(popup,[('应用',apply),('添加自定义标注',add),('清除自定义标注',clear)])

    def tolerances(self):
        if self.busy:
            return
        answer=sd.askstring('批量容差','留空采用逐图估算，或输入 OA 像素、OB 像素、夹角度数，以逗号分隔。',
                            initialvalue=','.join(map(str,self.tolerance or [])))
        if answer is None:
            return
        try:
            values=tuple(map(float,answer.replace('，',',').split(','))) if answer.strip() else None
            if values and (len(values)!=3 or not all(math.isfinite(v) and v>0 for v in values) or values[-1]>90):
                raise ValueError()
            self.tolerance=values
        except ValueError:
            mb.showerror('无效容差','请输入三个正数，角度不超过 90°。')



    def library(self):
        if self.busy:
            return

        def save(phases,checked):
            save_catalog(CATALOG,phases)
            self.phases=list(phases)
            self.custom=[]
            self.chosen=[row[0] for row in phases if row[0] in checked]

        def set_scope(names):
            self.chosen=names
            self.status.set(f'标定范围：勾选的 {len(names)} 个物相。')

        CrystalLibrary(self.root,self.phases+self.custom,self.chosen,save,set_scope)

    def styles(self):
        self.export_view.set(True)
        self.show_export_preview()
        popup=tk.Toplevel(self.root)
        popup.title('标注样式')
        popup.grab_set()
        tabs=ttk.Notebook(popup)
        tabs.pack(fill='both',expand=True,padx=8,pady=8)
        general=ttk.Frame(tabs,padding=12)
        ruler=ttk.Frame(tabs,padding=12)
        tabs.add(general,text='衍射标注')
        tabs.add(ruler,text='标尺')
        try:
            presets=json.loads(PRESETS.read_text(encoding='utf-8'))
        except (OSError,ValueError):
            presets={}
        fields={k:(tk.BooleanVar(value=v) if isinstance(DEFAULT_STYLE[k],bool) else tk.StringVar(value=v))
                for k,v in dict(DEFAULT_STYLE,**self.style).items() if k in DEFAULT_STYLE}
        fonts=['Times New Roman','Arial','Calibri','Cambria','Microsoft YaHei']
        corners=['左上','右上','左下','右下']

        def color(key):
            code=colorchooser.askcolor(color=fields[key].get() or fields['color'].get(),parent=popup)[1]
            if code:
                fields[key].set(code)

        def controls(parent,specs):
            parent.columnconfigure(1,weight=1)
            for j,(key,label,options) in enumerate(specs):
                ttk.Label(parent,text=label).grid(row=j,column=0,sticky='w',padx=5,pady=4)
                value=fields[key]
                if isinstance(value,tk.BooleanVar):
                    widget=ttk.Checkbutton(parent,variable=value)
                elif options:
                    widget=ttk.Combobox(parent,textvariable=value,values=options,state='readonly',width=18)
                else:
                    widget=ttk.Entry(parent,textvariable=value,width=20)
                widget.grid(row=j,column=1,sticky='ew')
                if key.endswith('color'):
                    ttk.Button(parent,text='选择',command=lambda k=key:color(k)).grid(row=j,column=2,padx=(5,0))

        controls(general,[('font','字体',fonts),('size','字号（图像短边 %）',[]),
                          ('width','线宽（图像短边 %）',[]),('color','标注颜色',[]),
                          ('title','物相和晶带轴位置',corners)])
        basic=ttk.Frame(ruler)
        basic.pack(fill='x')
        controls(basic,[('scale','比例尺位置',corners)])
        ttk.Label(ruler,text='线宽、字号、字体和颜色留空时沿用衍射标注的设置。').pack(anchor='w',pady=(4,7))
        parts=ttk.Frame(ruler)
        parts.pack(fill='both',expand=True)
        line=ttk.LabelFrame(parts,text='标尺线',padding=8)
        line.pack(side='left',fill='both',expand=True,padx=(0,5))
        text=ttk.LabelFrame(parts,text='标尺文字',padding=8)
        text.pack(side='left',fill='both',expand=True,padx=(5,0))
        controls(line,[('scale_line_color','颜色',[]),('scale_line_width','线宽（%）',[]),
                       ('scale_line_glow','开启发光',[]),('scale_line_glow_color','发光颜色',[]),
                       ('scale_line_glow_radius','发光半径（%）',[]),('scale_line_glow_alpha','发光不透明度（%）',[])])
        controls(text,[('scale_text_color','文字颜色',[]),('scale_font','字体',['']+fonts),
                       ('scale_text_size','字号（%）',[]),('scale_text_glow','开启发光',[]),
                       ('scale_text_glow_color','发光颜色',[]),('scale_text_glow_radius','发光半径（%）',[]),
                       ('scale_text_glow_alpha','发光不透明度（%）',[])])

        presets_row=ttk.Frame(popup,padding=(12,0,12,6))
        presets_row.pack(fill='x')
        ttk.Label(presets_row,text='载入预设').pack(side='left',padx=(0,8))
        presets_box=ttk.Combobox(presets_row,values=list(presets),state='readonly')
        presets_box.pack(side='left')
        def restore(_):
            values=dict(DEFAULT_STYLE,**presets[presets_box.get()])
            for key,field in fields.items():
                field.set(values[key])
        presets_box.bind('<<ComboboxSelected>>',restore)

        def apply():
            import re
            style={k:v.get() for k,v in fields.items()}
            try:
                limits={'size':(1,16),'width':(.08,5),'scale_text_size':(.5,16),'scale_line_width':(.03,5)}
                for prefix in ('scale_line','scale_text'):
                    limits[prefix+'_glow_radius']=(.05,4)
                    limits[prefix+'_glow_alpha']=(0,100)
                for key,(low,high) in limits.items():
                    if not style[key] and key in ('scale_text_size','scale_line_width'):
                        continue
                    style[key]=float(style[key])
                    if not low<=style[key]<=high:
                        raise ValueError()
                for key,value in style.items():
                    if key.endswith('color') and not (value=='' and key in ('scale_line_color','scale_text_color')):
                        if not re.fullmatch(r'#[a-fA-F0-9]{6}',value):
                            raise ValueError()
            except ValueError:
                mb.showerror('样式无效','请检查颜色格式以及字号、线宽和发光数值。',parent=popup)
                return False
            self.style=style
            self.preview()
            return True
        def save():
            if apply() and (name:=sd.askstring('保存预设','预设名称',parent=popup)):
                presets[name]=self.style
                PRESETS.parent.mkdir(parents=True,exist_ok=True)
                PRESETS.write_text(json.dumps(presets,ensure_ascii=False,indent=2),encoding='utf-8')
                presets_box.config(values=list(presets))
        self.bar(popup,[('预览 / 应用',apply),('保存为预设',save),('关闭',popup.destroy)])

    def save_project_as(self):
        self.save_project(choose_path=True)

    def save_project(self,choose_path=False):
        if self.busy or not (self.project_path or self.items or self.hr_sources):
            return
        if self.fft_window:
            self.fft_window.remember()
        target=self.project_path
        if target is None or choose_path:
            options=dict(defaultextension='.saed',filetypes=PROJECT)
            if target is not None:
                options.update(initialdir=str(target.parent),initialfile=target.name)
            path=fd.asksaveasfilename(**options)
            if not path:
                return
            target=Path(path)
        scratch=None
        try:
            with NamedTemporaryFile(dir=target.parent,prefix='.saed-',suffix='.tmp',delete=False) as temporary:
                scratch=Path(temporary.name)
            with ZipFile(scratch,'w',ZIP_DEFLATED) as archive:
                records=[]
                for j,item in enumerate(self.items):
                    archive.writestr(f'images/{j}',item['data'])
                    records.append({k:v for k,v in item.items() if k!='data'})
                origins={}
                for source_id,source in self.hr_sources.items():
                    archive.writestr(f'hrtem/{source_id}',source['data'])
                    origins[source_id]=dict(name=source['name'],workspace=source['workspace'])
                opts={k:v.get() for k,v in self.settings.items()}
                archive.writestr('project.json',json.dumps(dict(version=2,items=records,hr_sources=origins,opts=opts,style=self.style,
                                  phases=self.phases,custom=self.custom,chosen=self.chosen,tolerance=self.tolerance),ensure_ascii=False))
            scratch.replace(target)
            self.project_path=target
            self.status.set(f'已保存项目 {target.name}')
        except Exception as e:
            mb.showerror('保存失败',str(e))
        finally:
            if scratch is not None:
                try:
                    scratch.unlink(missing_ok=True)
                except OSError:
                    pass

    def open_project(self, path=None):
        if self.busy:
            return
        path=path or fd.askopenfilename(filetypes=PROJECT)
        if not path:
            return
        try:
            with ZipFile(path) as archive:
                p=json.loads(archive.read('project.json'))
                if p['version'] not in (1,2):
                    raise ValueError('项目版本不兼容')
                items=[dict(record,data=archive.read(f'images/{j}')) for j,record in enumerate(p['items'])]
                origins={source_id:dict(source,data=archive.read(f'hrtem/{source_id}'))
                         for source_id,source in p.get('hr_sources',{}).items()}
            for item in items:
                image_from(item['data'])
                if item.get('hrtem') and item['hrtem']['source_id'] not in origins:
                    raise ValueError('项目缺少 FFT 对应的 HRTEM 原图。')
            if self.fft_window:
                self.fft_window.close()
            self.items=items
            self.hr_sources=origins
            self.images={}
            self.style=dict(DEFAULT_STYLE,**p['style'])
            self.phases=[tuple(r) for r in p['phases']] if 'phases' in p else load_catalog(CATALOG)
            defaults={r[0] for r in self.phases}
            self.custom=[tuple(r) for r in p['custom'] if r[0] not in defaults]
            self.chosen=p.get('chosen') or []
            self.tolerance=p['tolerance']
            for k,value in p['opts'].items():
                if k in self.settings:
                    self.settings[k].set(value)
            self.active=None
            self.refresh()
            if self.items:
                self.focus(0)
            self.project_path=Path(path)
            self.status.set(f'已打开 {self.project_path.name}')
        except Exception as e:
            mb.showerror('打开项目失败',str(e))

    def parameters(self):
        cm=float(self.val('cm'))
        if not math.isfinite(cm) or cm<=0:
            raise ValueError('单图尺寸必须是大于零的数值。')
        return cm,self.val('fixed'),self.style,self.val('more'),self.val('raster')

    def docs(self,indices):
        missing=[self.items[j]['name'] for j in indices if not self.items[j]['groups']]
        if missing:
            raise ValueError('请先完成这些图片的标定：'+ '、'.join(missing))
        return [(self.image(j),dict(self.items[j],four_index=self.val('four_index'))) for j in indices]

    def insert_selection(self,all_images=False):
        if self.busy:
            return
        try:
            chosen=list(range(len(self.items))) if all_images else [
                index for index,item in enumerate(self.items) if item.get('checked')
            ]
            if not chosen:
                raise ValueError('请先导入并标定图片。' if all_images else '请点击图片前面的复选框，勾选要插入的图片。')
            host,slide=insert(self.docs(chosen),*self.parameters(),self.val('host'))
            self.status.set(f'已插入到 {host} 的第 {slide} 页，共 {len(chosen)} 张。')
        except Exception as e:
            mb.showerror('插入失败',str(e))

    def export_all(self):
        if self.busy or not self.items:
            return
        try:
            docs=self.docs(range(len(self.items)))
            params=self.parameters()
            path=fd.asksaveasfilename(defaultextension='.pptx',filetypes=[('PowerPoint','*.pptx')])
            if path:
                export(path,docs,int(self.val('page')),*params)
                self.status.set(f'已保存 {Path(path).name}')
        except Exception as e:
            mb.showerror('保存 PPTX 失败',str(e))

if __name__=='__main__':
    root=tk.Tk()
    Studio(root)
    root.mainloop()




