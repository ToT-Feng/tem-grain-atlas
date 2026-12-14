"""Tk workspace for HRTEM calibration and interactive FFT."""
import math
import queue
import threading
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageFont, ImageTk

from hrtem_fft import MAX_ROI, compute_spectrum, detect_real_bar, display_bar, load_frame, show_levels


class FFTWorkspace(tk.Toplevel):
    def __init__(self, studio, source_id=None, state=None):
        super().__init__(studio.root)
        self.studio = studio
        self.title('HRTEM / FFT')
        self.geometry('1230x790')
        self.minsize(860,580)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.source_id = None
        self.epoch = 0
        self.job_id = 0
        self.drag = None
        self.draw_ruler = False
        self.pending_fft = None
        self.running = False
        self.levels = self.spectrum = None
        self.points = []
        self.ready = False
        self.timer = None
        self.results = queue.SimpleQueue()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='HRTEM FFT')

        self.status = tk.StringVar(value='打开一张 HRTEM 原图开始。')
        self.calibration = tk.StringVar(value='像素尺寸未标定')
        self.roi_label = tk.StringVar()
        self.spectrum_label = tk.StringVar(value='等待选区')
        self.measurements = tk.StringVar(value='FFT 完成后可点击右图测量。')
        self.page = tk.StringVar(value='1')
        self.length = tk.StringVar()
        self.pixel = tk.StringVar()
        self.hann = tk.BooleanVar(value=True)
        self.live = tk.BooleanVar(value=True)
        self.background = tk.DoubleVar(value=75)
        self.build_ui()
        self.after(30,self.poll)
        if source_id:
            self.show_source(source_id,state)

    def build_ui(self):
        toolbar = ttk.Frame(self,padding=(10,8))
        toolbar.pack(fill='x')
        ttk.Button(toolbar,text='打开 HRTEM 原图',command=self.open_image).pack(side='left',padx=(0,8))
        ttk.Label(toolbar,text='页').pack(side='left')
        self.page_box = ttk.Spinbox(toolbar,from_=1,to=1,width=5,textvariable=self.page,command=self.change_page)
        self.page_box.pack(side='left',padx=(3,10))
        self.page_box.bind('<Return>',lambda _:self.change_page())
        self.page_box.state(['disabled'])
        ttk.Checkbutton(toolbar,text='Hann 窗',variable=self.hann,command=self.options_changed).pack(side='left',padx=5)
        ttk.Checkbutton(toolbar,text='实时 FFT',variable=self.live,command=self.options_changed).pack(side='left',padx=5)
        ttk.Button(toolbar,text='重置选区',command=self.reset_roi).pack(side='left',padx=5)
        ttk.Button(toolbar,text='计算 FFT',command=self.compute_now).pack(side='left',padx=5)
        ttk.Button(toolbar,text='保存项目',command=self.studio.save_project).pack(side='right')
        calibration = ttk.Frame(self,padding=(10,0,10,8))
        calibration.pack(fill='x')
        ttk.Label(calibration,text='图中标尺长度（nm）').pack(side='left')
        ttk.Entry(calibration,textvariable=self.length,width=8).pack(side='left',padx=4)
        ttk.Button(calibration,text='应用长度',command=self.apply_line).pack(side='left',padx=4)
        self.ruler_button = ttk.Button(calibration,text='画水平标尺',command=self.toggle_ruler)
        self.ruler_button.pack(side='left',padx=4)
        ttk.Label(calibration,text='像素尺寸（nm/px）').pack(side='left',padx=(15,0))
        pixel_entry = ttk.Entry(calibration,textvariable=self.pixel,width=12)
        pixel_entry.pack(side='left',padx=4)
        pixel_entry.bind('<Return>',lambda _:self.apply_pixel())
        ttk.Button(calibration,text='应用像素尺寸',command=self.apply_pixel).pack(side='left',padx=4)
        ttk.Label(calibration,textvariable=self.calibration).pack(side='left',padx=(8,0))
        ttk.Label(self,padding=(10,2),textvariable=self.status,wraplength=1100).pack(fill='x')

        panels = ttk.Panedwindow(self,orient='horizontal')
        panels.pack(fill='both',expand=True,padx=10,pady=5)
        left, right = ttk.Frame(panels,padding=4), ttk.Frame(panels,padding=4)
        panels.add(left,weight=1)
        panels.add(right,weight=1)
        ttk.Label(left,text='原图与选区').pack(anchor='w')
        ttk.Label(right,text='FFT 功率谱').pack(anchor='w')
        self.original_canvas = tk.Canvas(left,bg='#101922',highlightthickness=0,cursor='crosshair',width=420,height=360)
        self.fft_canvas = tk.Canvas(right,bg='#101922',highlightthickness=0,cursor='crosshair',width=420,height=360)
        self.original_canvas.pack(fill='both',expand=True,pady=4)
        self.fft_canvas.pack(fill='both',expand=True,pady=4)
        self.original_canvas.bind('<Configure>',lambda _:self.paint_original())
        self.fft_canvas.bind('<Configure>',lambda _:self.paint_fft())
        self.original_canvas.bind('<ButtonPress-1>',self.begin_drag)
        self.original_canvas.bind('<B1-Motion>',self.move_drag)
        self.original_canvas.bind('<ButtonRelease-1>',self.end_drag)
        self.fft_canvas.bind('<Button-1>',self.measure)
        ttk.Label(left,textvariable=self.roi_label).pack(anchor='w')
        ttk.Label(left,text='拖动框选或移动选区，按 Shift 可重新框选。').pack(anchor='w')
        ttk.Label(right,textvariable=self.spectrum_label).pack(anchor='w')
        ttk.Label(right,textvariable=self.measurements).pack(anchor='w')
        tools = ttk.Frame(self,padding=(10,4,10,10))
        tools.pack(fill='x')
        ttk.Label(tools,text='背景压暗').pack(side='left')
        ttk.Scale(tools,from_=0,to=99,variable=self.background,length=145,command=self.adjust_background).pack(side='left',padx=6)
        self.background_label = ttk.Label(tools,text='75%')
        self.background_label.pack(side='left')
        ttk.Button(tools,text='原始显示',command=self.raw_display).pack(side='left',padx=6)
        self.export_button = ttk.Button(tools,text='导出 FFT PNG',command=self.export_png,state='disabled')
        self.export_button.pack(side='right',padx=4)
        self.transfer_button = ttk.Button(tools,text='转入 SAED 并自动匹配',command=self.transfer,state='disabled')
        self.transfer_button.pack(side='right',padx=4)
        self.bind('<Escape>',lambda _:self.set_ruler_mode(False))

    def close(self):
        self.remember()
        self.executor.shutdown(wait=False,cancel_futures=True)
        self.studio.fft_window = None
        self.destroy()

    def open_image(self):
        path = filedialog.askopenfilename(parent=self,filetypes=[
            ('HRTEM 图像','*.tif *.tiff *.png *.jpg *.jpeg *.bmp *.webp'),('所有文件','*.*')])
        if not path:
            return
        try:
            path = Path(path)
            if path.stat().st_size > 512 * 1024**2:
                raise ValueError('文件超过 512 MB，请先导出所需页。')
            source_id = self.studio.register_hrtem(path.name,path.read_bytes())
            if not self.show_source(source_id) and not self.studio.hr_sources[source_id].get('workspace'):
                self.studio.hr_sources.pop(source_id,None)
        except Exception as error:
            messagebox.showerror('打开原图失败',str(error),parent=self)

    def show_source(self, source_id, state=None, page=None):
        source = self.studio.hr_sources[source_id]
        state = dict(source.get('workspace',{}) if state is None else state)
        index = int(state.get('page',0)) if page is None else page
        try:
            raw, original, count, metadata = load_frame(source['data'],index)
        except Exception as error:
            messagebox.showerror('无法读取原图',str(error),parent=self)
            return False
        self.remember()
        self.epoch += 1
        self.source_id = source_id
        self.raw, self.original, self.frame_count, self.page_index = raw, original, count, index
        self.page.set(str(index+1))
        self.page_box.configure(to=count)
        self.page_box.state(['!disabled'] if count>1 else ['disabled'])
        self.metadata = metadata
        self.bar = state.get('bar')
        self.real_length = state.get('length')
        self.pixel_nm = state.get('pixel_nm')
        self.calibration_source = state.get('calibration','')
        self.roi = tuple(state.get('roi') or (0,0,*original.size))
        self.explicit_roi = bool(state.get('explicit_roi'))
        self.hann.set(state.get('hann',True))
        self.live.set(state.get('live',True))
        self.background.set(state.get('background',75))
        self.background_label.configure(text=f'{self.background.get():.0f}%')
        self.drag = None
        self.set_ruler_mode(False)
        self.levels = self.spectrum = None
        self.invalidate('等待选区')
        self.calibration_revision = 0
        self.sync_calibration()
        self.paint_original()
        self.paint_fft()
        self.remember()
        if self.pixel_nm:
            self.status.set(f'{source["name"]} · 第 {index+1}/{count} 页')
        else:
            self.detect_calibration()
        if self.live.get() and self.explicit_roi:
            self.request_fft(False)
        return True

    def change_page(self):
        if not self.source_id:
            return
        try:
            index = int(self.page.get())-1
        except ValueError:
            index = -1
        if not 0 <= index < self.frame_count:
            self.page.set(str(self.page_index+1))
            return
        if index != self.page_index and not self.show_source(self.source_id,{},index):
            self.page.set(str(self.page_index+1))

    def snapshot(self):
        return dict(page=self.page_index,roi=list(self.roi),explicit_roi=self.explicit_roi,
                    bar=self.bar,length=self.real_length,pixel_nm=self.pixel_nm,calibration=self.calibration_source,
                    hann=self.hann.get(),live=self.live.get(),background=round(self.background.get()))

    def remember(self):
        if self.source_id in self.studio.hr_sources:
            self.studio.hr_sources[self.source_id]['workspace'] = self.snapshot()

    def detect_calibration(self):
        self.status.set('正在识别图中的水平标尺…')
        epoch, revision, image = self.epoch,self.calibration_revision,self.original
        def detect():
            import pythoncom
            pythoncom.CoInitialize()
            try:
                self.results.put(('ocr',epoch,revision,detect_real_bar(image)))
            except Exception:
                self.results.put(('ocr',epoch,revision,(None,None)))
            finally:
                pythoncom.CoUninitialize()
        threading.Thread(target=detect,daemon=True).start()

    def resolve_calibration(self,bar,length):
        if bar:
            self.bar = bar
        if bar and length:
            self.real_length = length
            self.pixel_nm = length / abs(bar[2]-bar[0])
            self.calibration_source = '图中标尺自动识别'
            self.status.set(f'已识别 {length:g} nm 水平标尺，可检查高亮位置。')
        elif self.metadata and not bar:
            self.pixel_nm,self.calibration_source = self.metadata
            self.status.set('图中标尺未识别，已采用文件中的物理像素尺寸。可手动画线校正。')
        elif bar:
            self.status.set('已找到水平标尺线。请输入标注长度，点击「应用长度」。')
        else:
            self.status.set('未找到可靠标尺。点击「画水平标尺」，沿原图标尺拖动。')
        self.sync_calibration()
        self.paint_original()
        self.paint_fft()
        self.remember()

    def sync_calibration(self):
        self.length.set(f'{self.real_length:g}' if self.real_length else '')
        self.pixel.set(f'{self.pixel_nm:.12g}' if self.pixel_nm else '')
        self.calibration.set(f'{self.calibration_source} · {self.pixel_nm:.5g} nm/px' if self.pixel_nm else '像素尺寸未标定')
        self.sync_buttons()
        self.update_measurements()

    def sync_buttons(self):
        self.export_button.configure(state='normal' if self.ready else 'disabled')
        self.transfer_button.configure(state='normal' if self.ready and self.pixel_nm else 'disabled')

    def set_ruler_mode(self,active):
        self.draw_ruler = active
        self.ruler_button.configure(text='取消画线' if active else '画水平标尺')

    def toggle_ruler(self):
        if not self.source_id or self.drag:
            return
        self.set_ruler_mode(not self.draw_ruler)
        if self.draw_ruler:
            self.calibration_revision += 1
            self.status.set('沿原图标尺拖动。线段会锁定在起点高度。')

    def apply_pixel(self):
        if not self.source_id:
            return
        try:
            value = float(self.pixel.get())
            if not math.isfinite(value) or value<=0 or not math.isfinite(1/value):
                raise ValueError()
        except (ValueError,OverflowError):
            self.status.set('请输入有效的正数像素尺寸。')
            return
        self.calibration_revision += 1
        self.pixel_nm,self.calibration_source = value,'手动输入'
        self.bar,self.real_length = None,None
        self.sync_calibration()
        self.paint_original()
        self.paint_fft()
        self.remember()
        self.status.set('已应用像素尺寸。')

    def apply_line(self,source='手动确认标尺'):
        if not self.source_id or not self.bar:
            self.status.set('请先沿原图画出水平标尺。')
            return False
        try:
            length = float(self.length.get())
            pixel = length / abs(self.bar[2]-self.bar[0])
            if not math.isfinite(pixel) or pixel<=0 or not math.isfinite(1/pixel):
                raise ValueError()
        except (ValueError,OverflowError,ZeroDivisionError):
            self.status.set('请输入标尺标注的正数长度（nm），然后点击「应用长度」。')
            return False
        self.calibration_revision += 1
        self.real_length,self.pixel_nm,self.calibration_source = length,pixel,source
        self.sync_calibration()
        self.paint_original()
        self.paint_fft()
        self.remember()
        self.status.set(f'已用 {length:g} nm 水平标尺标定。')
        return True

    @staticmethod
    def canvas_fit(canvas,width,height):
        zoom = max(.001,min((canvas.winfo_width()-4)/width,(canvas.winfo_height()-4)/height))
        return ((canvas.winfo_width()-width*zoom)/2,(canvas.winfo_height()-height*zoom)/2,zoom)

    def paint_original(self):
        if not self.source_id:
            return
        canvas = self.original_canvas
        width,height = self.original.size
        view = self.canvas_fit(canvas,width,height)
        x,y,zoom = view
        canvas.delete('all')
        if getattr(self,'source_photo_key',None) != (self.epoch,zoom):
            self.source_photo = ImageTk.PhotoImage(self.original.resize(
                (max(1,round(width*zoom)),max(1,round(height*zoom))),Image.Resampling.BILINEAR),master=self)
            self.source_photo_key = self.epoch,zoom
        canvas.create_image(x,y,anchor='nw',image=self.source_photo)
        self.source_view = view
        a,b,w,h = self.roi
        canvas.create_rectangle(x+a*zoom,y+b*zoom,x+(a+w)*zoom,y+(b+h)*zoom,outline='#5DE5C5',width=2)
        line = self.drag.get('line') if self.drag and self.drag['mode']=='bar' else self.bar
        if line:
            u,v,p,q = line
            canvas.create_line(x+u*zoom,y+v*zoom,x+p*zoom,y+q*zoom,fill='#FFC65D',width=3)
        self.roi_label.set(f'{width} × {height} px    选区 {w} × {h} px')

    def origin_coordinates(self,event,precise=False):
        x,y,zoom = self.source_view
        width,height = self.original.size
        coords = max(0,min(width,(event.x-x)/zoom)),max(0,min(height,(event.y-y)/zoom))
        return coords if precise else tuple(map(round,coords))

    def begin_drag(self,event):
        if not self.source_id or not hasattr(self,'source_view'):
            return
        mode = 'bar' if self.draw_ruler else 'select'
        x,y = self.origin_coordinates(event,mode=='bar')
        a,b,w,h = self.roi
        if mode=='select' and self.explicit_roi and not event.state&1 and a<=x<a+w and b<=y<b+h:
            mode = 'move'
        self.drag = dict(start=(x,y),mode=mode,previous=self.roi,changed=False,line=None)

    def move_drag(self,event,update=True):
        if not self.drag:
            return
        drag = self.drag
        start_x,start_y = drag['start']
        x,y = self.origin_coordinates(event,drag['mode']=='bar')
        if drag['mode']=='bar':
            drag['line'] = [start_x,start_y,x,start_y]
            self.paint_original()
            return
        if drag['mode']=='move':
            a,b,w,h = drag['previous']
            width,height = self.original.size
            roi = max(0,min(width-w,a+x-start_x)),max(0,min(height-h,b+y-start_y)),w,h
        else:
            if not drag['changed'] and (x,y)==(start_x,start_y):
                return
            roi = min(x,start_x),min(y,start_y),abs(x-start_x),abs(y-start_y)
        if roi==self.roi:
            return
        if not drag['changed']:
            self.invalidate('实时预览中…' if self.live.get() else '选区已更新')
            drag['changed'] = True
        self.roi = roi
        self.paint_original()
        if update and self.live.get():
            self.request_fft(True)

    def end_drag(self,event):
        if not self.drag:
            return
        self.move_drag(event,False)
        drag,self.drag = self.drag,None
        if drag['mode']=='bar':
            line = drag['line']
            if line and abs(line[2]-line[0])>=2:
                self.bar = line
                self.pixel_nm,self.calibration_source,self.real_length = None,'',None
                self.set_ruler_mode(False)
                if not self.apply_line('手动画线'):
                    self.sync_calibration()
                    self.paint_fft()
            else:
                self.status.set('请拖出至少 2 个原图像素的水平线。')
        elif drag['changed']:
            if min(self.roi[2:])<4:
                self.roi = drag['previous']
            else:
                self.explicit_roi = True
            self.invalidate('正在计算原始分辨率 FFT…' if self.live.get() else '等待计算 FFT')
            if self.live.get():
                self.request_fft(False)
            else:
                self.spectrum = self.levels = None
                self.paint_fft()
        self.paint_original()
        self.remember()

    def reset_roi(self):
        if not self.source_id:
            return
        self.roi = (0,0,*self.original.size)
        self.explicit_roi = False
        self.paint_original()
        self.remember()
        self.options_changed()

    def options_changed(self):
        if self.source_id:
            self.invalidate('等待计算 FFT')
            self.remember()
            if self.live.get():
                self.request_fft(bool(self.drag))
            else:
                self.spectrum = self.levels = None
                self.paint_fft()

    def compute_now(self):
        if self.source_id and not self.drag:
            self.invalidate('正在计算原始分辨率 FFT…')
            self.request_fft(False)

    def invalidate(self,message):
        self.job_id += 1
        self.pending_fft = None
        self.ready = False
        self.points.clear()
        self.spectrum_label.set(message)
        self.sync_buttons()
        self.update_measurements()

    def request_fft(self,preview):
        width,height = self.roi[2:]
        if min(width,height)<4 or max(width,height)>MAX_ROI:
            self.pending_fft = None
            self.spectrum_label.set('FFT 选区每边须在 4–2048 px 之间。')
            return
        self.pending_fft = (self.job_id,self.raw,self.roi,self.hann.get(),preview)
        if not preview:
            if self.timer:
                self.after_cancel(self.timer)
                self.timer = None
            self.start_fft()
        elif not self.timer:
            self.timer = self.after(35,self.start_fft)

    def start_fft(self):
        self.timer = None
        if self.running or not self.pending_fft:
            return
        job,self.pending_fft = self.pending_fft,None
        self.running = True
        number,raw,roi,hann,preview = job
        future = self.executor.submit(compute_spectrum,raw,roi,hann,preview)
        self.result_future(future,number,preview,roi)

    def result_future(self,future,number,preview,roi):
        results = self.results
        future.add_done_callback(lambda done:results.put(('fft',number,preview,roi,done)))

    def poll(self):
        while True:
            try:
                event = self.results.get_nowait()
            except queue.Empty:
                break
            if event[0]=='ocr':
                _,epoch,revision,payload = event
                if epoch==self.epoch and revision==self.calibration_revision:
                    self.resolve_calibration(*payload)
                continue
            _,number,preview,roi,done = event
            self.running = False
            if number==self.job_id:
                try:
                    _,self.levels = done.result()
                    self.spectrum = show_levels(self.levels,self.background.get())
                    self.ready = not preview
                    description = '拖动中预览' if preview else '原始分辨率'
                    self.spectrum_label.set(f'{description} · {roi[2]} × {roi[3]} px · FFT 网格 {self.spectrum.width}')
                except Exception as error:
                    self.levels = self.spectrum = None
                    self.spectrum_label.set(str(error))
                self.paint_fft()
                self.sync_buttons()
                self.update_measurements()
            if self.pending_fft and not self.timer:
                self.start_fft()
        self.after(30,self.poll)

    def update_measurements(self):
        if not self.ready:
            self.measurements.set('FFT 完成后可点击右图测量。')
            return
        if not self.pixel_nm:
            self.measurements.set('标定原图后可测晶面间距并转入 SAED。')
            return
        if not self.points:
            self.measurements.set('依次点击两个斑点，可测晶面间距和夹角。')
            return
        n = self.spectrum.width
        vectors = [(x-n//2,n//2-y) for x,y in self.points]
        values = [f'd{i} = {n*self.pixel_nm/math.hypot(*v):.5g} nm' for i,v in enumerate(vectors,1)]
        if len(vectors)==2:
            (a,b),(c,d) = vectors
            values.append(f'{math.degrees(math.atan2(abs(a*d-b*c),a*c+b*d)):.2f}°')
        self.measurements.set('   '.join(values))

    def measure(self,event):
        if not self.ready:
            return
        x,y,zoom = self.fft_view
        n = self.spectrum.width
        px,py = round((event.x-x)/zoom-.5), round((event.y-y)/zoom-.5)
        if not (0<=px<n and 0<=py<n) or (px,py)==(n//2,n//2):
            return
        points = [(i,j) for i in range(max(0,px-2),min(n,px+3))
                  for j in range(max(0,py-2),min(n,py+3)) if (i,j)!=(n//2,n//2)]
        x,y = max(points,key=lambda pt:self.levels[pt[1],pt[0]])
        if len(self.points)==2:
            self.points.clear()
        self.points.append((x,y))
        self.update_measurements()
        self.paint_fft()

    def adjust_background(self,value):
        self.background_label.configure(text=f'{float(value):.0f}%')
        if self.levels is not None:
            self.spectrum = show_levels(self.levels,float(value))
            self.paint_fft()

    def raw_display(self):
        self.background.set(0)
        self.adjust_background(0)

    def paint_fft(self):
        canvas = self.fft_canvas
        canvas.delete('all')
        if not self.spectrum:
            return
        n = self.spectrum.width
        x,y,zoom = self.canvas_fit(canvas,n,n)
        self.fft_view = x,y,zoom
        side = max(1,round(n*zoom))
        self.fft_photo = ImageTk.PhotoImage(self.spectrum.resize((side,side),Image.Resampling.BILINEAR),master=self)
        canvas.create_image(x,y,image=self.fft_photo,anchor='nw')
        midx,midy = x+(n//2+.5)*zoom,y+(n//2+.5)*zoom
        canvas.create_line(midx-7,midy,midx+7,midy,fill='#5DE5C5',width=1)
        canvas.create_line(midx,midy-7,midx,midy+7,fill='#5DE5C5',width=1)
        for i,(u,v) in enumerate(self.points):
            a,b = x+(u+.5)*zoom,y+(v+.5)*zoom
            color = ('#FFC65D','#78D5F9')[i]
            canvas.create_line(midx,midy,a,b,fill=color,width=1)
            canvas.create_oval(a-5,b-5,a+5,b+5,outline=color)
        bar = display_bar(self.pixel_nm,side) if self.ready else None
        if bar:
            a,b,c,d,length = bar
            canvas.create_rectangle(x+c-max(c-a,100)-5,y+b-27,x+c+5,y+b+5,fill='#111111',outline='')
            canvas.create_line(x+a,y+b,x+c,y+d,fill='white',width=2)
            canvas.create_text(x+c,y+b-5,anchor='se',text=f'{length:g} nm⁻¹',fill='white',font=('Segoe UI',11))

    def export_png(self):
        if not self.ready:
            return
        path = filedialog.asksaveasfilename(parent=self,defaultextension='.png',filetypes=[('PNG 图片','*.png')],
                                            initialfile=Path(self.studio.hr_sources[self.source_id]['name']).stem+'-FFT.png')
        if not path:
            return
        try:
            side = max(768,self.spectrum.width)
            image = self.spectrum.resize((side,side),Image.Resampling.BILINEAR).convert('RGB')
            if bar := display_bar(self.pixel_nm,side):
                a,b,c,d,length = bar
                draw = ImageDraw.Draw(image)
                try:
                    font = ImageFont.truetype('arial.ttf',max(12,round(side*.04)))
                except OSError:
                    font = ImageFont.load_default(size=max(12,round(side*.04)))
                label = f'{length:g} nm⁻¹'
                width = max(c-a,draw.textlength(label,font=font))
                pad = side*.012
                draw.rectangle((c-width-pad,b-side*.065,c+pad,b+pad),fill='#111111')
                draw.line((a,b,c,d),fill='white',width=max(2,round(side*.005)))
                draw.text((c,b-pad),label,font=font,anchor='rb',fill='white')
            image.save(path,'PNG')
            self.status.set(f'已保存 {Path(path).name}')
        except (OSError,ValueError) as error:
            messagebox.showerror('PNG 导出失败',str(error),parent=self)

    def transfer(self):
        if self.ready and self.pixel_nm:
            self.remember()
            self.studio.accept_fft(self.source_id,self.snapshot(),self.levels)

