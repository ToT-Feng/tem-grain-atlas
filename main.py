
import colorsys
import io
import json
import math
import os
import re
import tkinter as tk
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from tkinter import colorchooser, filedialog as fd, messagebox as mb, simpledialog as sd, ttk

import gemmi
from PIL import Image, ImageDraw, ImageTk
from zipfile import ZipFile
from engine import image_from
from slides import DEFAULT_STYLE, describe, rendered

from atlas_data import Project, composition, quantify, rows, uid, map_labels
from imaging import image, pixel_size, preview, register
from saed import Studio


IMAGES = [('显微图像', '*.tif *.tiff *.png *.jpg *.jpeg')]
IDENTITY = [1, 0, 0, 0, 1, 0]
PREFS = Path(os.getenv('LOCALAPPDATA', Path.home())) / 'TEM 晶粒图谱' / 'recent.json'
COLORS = ['#5ad2cb', '#ffb35e', '#c8a2ff', '#a8e16f', '#ff8293', '#74b9ff']


class EmbeddedStudio(Studio):
    def __init__(self, window, callback):
        self.destination = None
        self.linked_hrtem = False
        self.callback = callback
        super().__init__(window)
        ttk.Button(window, text='归入晶粒图谱', command=self.archive).pack(side='bottom', pady=4)

    def open_project(self):
        if self.destination:
            mb.showinfo('衍射标定', '请使用独立入口打开其他 SAED 项目。', parent=self.root)
        else:
            super().open_project()

    def open_linked(self, path):
        super().open_project(str(path))
        self.project_path = None

    def archive(self):
        if self.busy or self.active is None:
            return
        item = self.items[self.active]
        if self.destination:
            project, _, _, key = self.destination
            raw = project.content(key)
            origin = item.get('hrtem')
            if self.linked_hrtem:
                source = self.hr_sources.get(origin['source_id']) if origin else None
                if not source or source['data'] != raw:
                    raise ValueError('请先将关联高分辨原图的 FFT 转入并选中该花样')
            elif origin or item['data'] != raw:
                raise ValueError('请选中进入标定时关联的衍射花样')
        with TemporaryDirectory(dir=self.workspace) as folder:
            saved = self.project_path
            try:
                self.project_path = Path(folder) / '标定.saed'
                self.save_project()
                payload = self.project_path.read_bytes()
            finally:
                self.project_path = saved
        self.callback(self, item, payload)


class Atlas:
    def __init__(self, root):
        self.root = root
        self.project = None
        self.view_id = self.grain_id = self.point_id = None
        self.layer = 0
        self.measurement_id = None
        self.map_key = None
        self.ink = {}
        self.stroke = None
        self.pen_color = '#ffdf36'
        self.pen_width = tk.IntVar(value=5)
        self.eraser_width = tk.IntVar(value=20)
        self.tool = None
        self.pending = []
        self.zoom = 1
        self.pan = [0, 0]
        self.drag = None
        self.left_press = None
        self.panning = False
        self.images = {}
        self.windows = set()
        self.origins = {}
        self.recent = []
        try:
            self.recent = json.loads(PREFS.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            pass
        self.root.geometry('1390x860')
        self.root.minsize(1030, 640)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self.root.bind('<Control-s>', lambda _: self.save())
        ttk.Style().theme_use('clam')
        self.build()

    def error(self, exc):
        mb.showerror('操作失败', str(exc), parent=self.root)

    def action(self, fn):
        def invoke():
            try:
                return fn()
            except Exception as exc:
                self.error(exc)
        return invoke

    def bar(self, parent, actions):
        strip = ttk.Frame(parent)
        strip.pack(fill='x', pady=3)
        for title, command in actions:
            ttk.Button(strip, text=title, command=self.action(command)).pack(side='left', padx=2)
        return strip

    @property
    def data(self):
        return self.project.data

    @property
    def view(self):
        return self.data['views'][self.view_id]

    @property
    def grain(self):
        return self.data['grains'][self.grain_id]

    @property
    def owner(self):
        return self.grain['points'][self.point_id] if self.point_id else self.grain

    def build(self):
        for widget in self.root.winfo_children():
            if not isinstance(widget, tk.Toplevel):
                widget.destroy()
        self.root.title('TEM 晶粒图谱' + (f' — {self.project.folder.name}' if self.project else ''))
        body = ttk.Frame(self.root, padding=12)
        body.pack(fill='both', expand=True)
        if not self.project:
            home = ttk.Frame(body, padding=30)
            home.place(relx=.5, rely=.43, anchor='center')
            ttk.Label(home, text='TEM 晶粒图谱', font=('Microsoft YaHei UI', 29, 'bold')).pack(anchor='w', pady=18)
            self.bar(home, [('新建项目', self.new), ('打开项目', self.open), ('独立 SAED 标定', self.studio)])
            ttk.Label(home, text='最近项目').pack(anchor='w', pady=(22, 6))
            for entry in self.recent[:8]:
                ttk.Button(home, text=entry, command=self.action(lambda path=entry: self.open(path))).pack(fill='x', pady=2)
            return
        self.bar(body, [('首页', self.home), ('新建项目', self.new), ('打开项目', self.open),
                        ('保存 Ctrl+S', self.save), ('备份项目包', self.package),
                        ('样品备注', self.note), ('独立 SAED 标定', self.studio)])
        pane = ttk.Panedwindow(body, orient='horizontal')
        pane.pack(fill='both', expand=True)
        left, center, right = (ttk.Frame(pane, padding=5) for _ in range(3))
        for panel, weight in ((left, 1), (center, 6), (right, 2)):
            pane.add(panel, weight=weight)
        ttk.Label(left, text='总览图与放大图').pack(anchor='w')
        self.views = ttk.Treeview(left, show='tree', height=4, selectmode='browse')
        self.views.column('#0', width=170)
        self.views.pack(fill='x', pady=5)
        self.views.bind('<<TreeviewSelect>>', self.choose_view)
        self.bar(left, [('加总览图', self.add_view), ('框选放大图', lambda: self.begin('child'))])
        self.bar(left, [('加入图层', self.add_layer), ('配准', self.align), ('图像来源', self.layer_source)])
        self.bar(left, [('切换图层', self.toggle_layer), ('删除当前图层', self.remove_layer)])
        self.layer_choices = ttk.Frame(left)
        self.layer_choices.pack(fill='x', pady=(4, 0))
        self.layer_name = ttk.Label(left, wraplength=210)
        self.layer_name.pack(fill='x', pady=(2, 5))
        self.bar(left, [('导入面扫', self.add_maps), ('删除面扫', self.remove_map)])
        ttk.Label(left, text='面扫').pack(anchor='w')
        mapping = ttk.Frame(left)
        mapping.pack(fill='x')
        self.maps = ttk.Treeview(mapping, show='tree', height=5, selectmode='browse')
        self.maps.column('#0', width=170)
        scroll = ttk.Scrollbar(mapping, orient='vertical', command=self.maps.yview)
        self.maps.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.maps.pack(side='left', fill='x', expand=True)
        self.maps.bind('<<TreeviewSelect>>', self.choose_map)
        ttk.Label(left, text='晶粒').pack(anchor='w', pady=(10, 0))
        self.grains = ttk.Treeview(left, show='tree', height=9, selectmode='browse')
        self.grains.column('#0', width=170)
        self.grains.pack(fill='both', expand=True, pady=4)
        self.grains.bind('<<TreeviewSelect>>', self.choose_grain)
        self.bar(left, [('合并', self.merge), ('合并历史', self.restore), ('删除晶粒', self.delete_grain)])
        controls = self.bar(center, [('打点', lambda: self.begin('grain')),
                                     ('描边 / 重画', lambda: self.begin('outline')),
                                     ('关联 / 匹配', self.link), ('适合窗口', self.fit),
                                     ('删除标记', self.remove_mark)])
        self.mode = ttk.Combobox(controls, state='readonly', width=12,
                                 values=['物相分布', '数据覆盖', '标定进度'])
        self.mode.set('物相分布')
        self.mode.pack(side='right')
        self.mode.bind('<<ComboboxSelected>>', lambda _: self.draw())
        self.bar(center, [('标定比例尺', lambda: self.begin('scale')),
                          ('测距', lambda: self.begin('measure')), ('测量记录', self.measurements),
                          ('采集点', lambda: self.begin('point')), ('删除测点', self.delete_point)])
        tools = self.bar(center, [('隐藏标注', self.toggle_annotations),
                                  ('画笔', lambda: self.begin('pen')),
                                  ('橡皮擦', lambda: self.begin('eraser')),
                                  ('全部清除', self.clear_ink), ('画笔颜色', self.choose_pen)])
        self.visibility = tools.winfo_children()[0]
        self.pen_toggle = tools.winfo_children()[1]
        self.pen_button = tools.winfo_children()[-1]
        self.pen_button.configure(text=f'画笔 {self.pen_color}')
        for label, variable in [('笔宽', self.pen_width), ('擦宽', self.eraser_width)]:
            ttk.Label(tools, text=label).pack(side='left', padx=2)
            ttk.Spinbox(tools, from_=1, to=200, width=4, textvariable=variable).pack(side='left')
        self.canvas = tk.Canvas(center, background='#141c27', highlightthickness=0)
        self.canvas.pack(fill='both', expand=True)
        self.canvas.bind('<Configure>', lambda _: self.draw())
        self.canvas.bind('<Button-1>', self.action_event(self.press_left))
        self.canvas.bind('<B1-Motion>', self.action_event(self.drag_tool))
        self.canvas.bind('<ButtonRelease-1>', self.action_event(self.release_tool))
        self.inset = None
        self.canvas.bind('<Button-3>', lambda e: setattr(self, 'drag', (e.x, e.y)))
        self.canvas.bind('<B3-Motion>', self.move)
        self.canvas.bind('<ButtonRelease-3>', lambda _: setattr(self, 'drag', None))
        self.canvas.bind('<MouseWheel>', self.wheel)
        self.root.bind('<Return>', lambda e: self.action(self.finish)() if self.tool == 'outline' and e.widget == self.canvas else None)
        self.root.bind('<Escape>', lambda _: self.cancel_tool())
        self.status = ttk.Label(center, wraplength=750)
        self.status.pack(fill='x', pady=4)
        self.detail = ttk.Label(right, justify='left', wraplength=270)
        self.detail.pack(anchor='w')
        self.bar(right, [('编辑晶粒', self.edit_grain), ('编辑测点', self.edit_point),
                         ('物相配色', self.edit_palette), ('标注颜色', self.edit_color)])
        self.points = ttk.Treeview(right, show='tree', height=5, selectmode='browse')
        self.points.column('#0', width=230)
        self.points.pack(fill='x', pady=5)
        self.points.bind('<<TreeviewSelect>>', self.choose_point)
        self.points.bind('<Delete>', self.action_event(lambda _: self.delete_point()))
        self.canvas.bind('<Delete>', self.action_event(self.delete_selected))
        self.bar(right, [('选文件', self.add_attachments), ('按文件夹分组', self.group_import), ('删除附件', self.delete_attachments)])
        self.attachments = ttk.Treeview(right, columns=('kind',), show='tree headings', height=9)
        self.attachments.heading('#0', text='附件')
        self.attachments.heading('kind', text='类型')
        self.attachments.column('#0', width=160)
        self.attachments.column('kind', width=85)
        self.attachments.pack(fill='both', expand=True, pady=5)
        self.attachments.bind('<Delete>', self.action_event(lambda _: self.delete_attachments()))
        self.attachments.bind('<Double-1>', lambda _: self.action(self.show_attachment)())
        self.bar(right, [('查看 / 溯源', self.show_attachment), ('SAED / FFT 标定', self.calibrate), ('EDS 定量', self.eds)])
        self.refresh()

    def action_event(self, fn):
        return lambda event: self.action(lambda: fn(event))()

    def save(self):
        if self.project:
            self.remember_view()
            if self.palette:
                self.data['phase_colors'] = dict(self.palette)
            self.project.save()
            self.refresh('项目已保存')
            return True

    def switch_ok(self):
        if not self.project or not self.project.dirty:
            return True
        answer = mb.askyesnocancel('未保存的修改', '保存当前项目的修改？\n是：保存　否：放弃　取消：继续编辑', parent=self.root)
        return answer is not None and (not answer or self.save())

    def home(self):
        if self.switch_ok():
            self.activate(None)

    def close(self):
        if self.switch_ok():
            self.root.destroy()

    def activate(self, project):
        self.project = project
        self.measurement_id = None
        self.images.clear()
        self.palette = dict(project.data.get('phase_colors', {})) if project else {}
        self.ink.clear()
        self.stroke = None
        views = project.data['views'] if project else {}
        last = project.data.get('last_view') if project else None
        self.view_id = last if last in views else next(iter(views), None)
        self.grain_id = self.point_id = None
        self.load_view()
        self.tool, self.pending = None, []
        if project:
            label = str(project.folder.resolve())
            self.recent = [label] + [item for item in self.recent if item != label]
            PREFS.parent.mkdir(parents=True, exist_ok=True)
            PREFS.write_text(json.dumps(self.recent[:10], ensure_ascii=False), encoding='utf-8')
        self.build()

    def new(self):
        parent = fd.askdirectory(title='选择项目的上级文件夹', parent=self.root)
        if not parent:
            return
        name = sd.askstring('新建项目', '样品名称（项目文件夹名）', parent=self.root)
        if not name:
            return
        name = name.strip()
        if not name or name in ('.', '..') or re.search(r'[<>:"/\\|?*]', name):
            raise ValueError('请输入有效的 Windows 文件夹名')
        folder = Path(parent) / name
        if folder.exists():
            raise ValueError('项目目录已存在')
        if self.switch_ok():
            self.activate(Project(folder))

    def open(self, path=None):
        path = path or fd.askopenfilename(filetypes=[('图谱或项目包', '*.json *.tematlas')], parent=self.root)
        if not path or not self.switch_ok():
            return
        source = Path(path)
        if source.suffix.lower() == '.tematlas':
            folder = fd.askdirectory(title='选择用于解包的空文件夹', parent=self.root)
            if folder:
                self.activate(Project.unpack(source, folder))
        else:
            folder = source if source.is_dir() else source.parent
            project = Project(folder)
            if not project.file.is_file():
                raise ValueError('目录中没有图谱.json')
            self.activate(project)

    def package(self):
        if self.project.dirty:
            if not mb.askyesno('备份项目', '先保存当前修改，再生成完整项目包？', parent=self.root):
                return
            self.save()
        target = fd.asksaveasfilename(defaultextension='.tematlas', initialfile=self.project.folder.name,
                                     filetypes=[('TEM 晶粒图谱项目包', '*.tematlas')], parent=self.root)
        if target:
            self.project.package(target)
            self.refresh('项目包已保存')

    def note(self):
        window = tk.Toplevel(self.root)
        window.title('样品备注')
        editor = tk.Text(window, width=65, height=14, wrap='word')
        editor.pack(fill='both', expand=True, padx=10, pady=10)
        editor.insert('1.0', self.data['note'])
        project = self.project
        def commit():
            if self.project is project:
                self.data['note'] = editor.get('1.0', 'end-1c')
                self.refresh()
            window.destroy()
        self.bar(window, [('应用', commit)])

    def frame(self, key):
        if key not in self.images:
            if len(self.images) >= 6:
                self.images.pop(next(iter(self.images)))
            self.images[key] = image(self.project.content(key))
        return self.images[key]

    def add_view(self, parent=None, box=None):
        path = fd.askopenfilename(filetypes=IMAGES, parent=self.root)
        if not path:
            return
        image(Path(path).read_bytes())
        key = self.project.add_file(path)
        view_id = uid()
        self.data['views'][view_id] = dict(name=Path(path).stem, parent=parent, box=box,
            layers=[dict(file=key, transform=IDENTITY)], scale=pixel_size(self.project.content(key)), measurements={})
        if parent is None:
            self.open_view(view_id)
        else:
            self.refresh('点击矩形框查看局部放大图')
        return view_id

    def add_layer(self):
        if not self.view_id:
            return
        if len(self.view['layers']) >= 2:
            mb.showinfo('加入图层', '每个视场最多保留两张图层。请先删除一张再添加。', parent=self.root)
            return
        path = fd.askopenfilename(filetypes=IMAGES, parent=self.root)
        if path:
            image(Path(path).read_bytes())
            key = self.project.add_file(path)
            self.view['layers'].append(dict(file=key, transform=IDENTITY[:]))
            self.map_key = None
            self.layer = len(self.view['layers']) - 1
            self.refresh('可直接叠放，或使用配准调整当前位置')

    def reference_file(self):
        return self.view.get('reference_file') or self.view['layers'][0]['file']

    def remove_layer(self):
        if not self.view_id:
            return
        if self.map_key:
            return self.remove_map()
        layers = self.view['layers']
        if len(layers) == 1:
            mb.showinfo('删除图层', '每个视场至少保留一张图层。', parent=self.root)
            return
        key = layers[self.layer]['file']
        name = self.data['files'][key]['name']
        if not mb.askyesno('删除图层', f'从当前视场移除「{name}」？\n晶粒标记、测点和测量位置会保留。', parent=self.root):
            return
        self.view['reference_file'] = self.reference_file()
        del layers[self.layer]
        self.layer = min(self.layer, len(layers) - 1)
        self.refresh('图层已移除，按 Ctrl+S 保存')

    def layer_source(self):
        if self.view_id:
            self.show_attachment(self.current_layer()['file'])

    def scan_group(self, layer):
        entry = self.data['files'][layer['file']]
        match = re.match(r'^(?:(\d+)#\s*)?(\d{2,})(?=[\s_-])', Path(entry['name']).stem)
        if not match:
            return None
        width, height = layer.get('size') or self.frame(layer['file']).size
        return f'{match[1] or ""}#{match[2]}:{width}x{height}'

    def scan_peers(self, layer):
        group = self.scan_group(layer)
        if not group:
            return []
        return [other for other in self.view.get('maps', {}).values()
                if other is not layer and self.scan_group(other) == group]

    def align(self):
        if not self.view_id or self.current_layer()['file'] == self.reference_file():
            return
        layer = self.current_layer()
        window = tk.Toplevel(self.root)
        window.title('配准到基准图层')
        project, view_id = self.project, self.view_id
        peers = self.scan_peers(layer)
        sync = tk.BooleanVar(window, value=True)
        if peers:
            ttk.Checkbutton(window, text=f'同步到同组的其他 {len(peers)} 张面扫图',
                            variable=sync).grid(row=6, columnspan=2, pady=4)
        matrix = layer['transform'][:]
        a, b, tx, c, d, ty = matrix
        entries = []
        values = (tx, ty, math.degrees(math.atan2(c, a)), math.hypot(a, c))
        for index, (label, value) in enumerate(zip(('水平平移 px', '垂直平移 px', '旋转 °', '缩放倍率'), values)):
            ttk.Label(window, text=label).grid(row=index, column=0, padx=8, pady=4)
            entry = ttk.Entry(window)
            entry.insert(0, f'{value:.7g}')
            entry.grid(row=index, column=1)
            entries.append(entry)
        status = ttk.Label(window, text='移动图层与基准图层叠加预览')
        status.grid(row=4, columnspan=2, pady=5)
        comparison = ttk.Label(window)
        comparison.grid(row=5, columnspan=2)
        reference = self.frame(self.reference_file())
        moving = self.frame(layer['file'])
        def parse():
            x, y, angle, scale = [float(entry.get()) for entry in entries]
            if not all(map(math.isfinite, (x, y, angle, scale))) or scale <= 0:
                raise ValueError('请输入有效变换')
            t = math.radians(angle)
            return [scale * math.cos(t), -scale * math.sin(t), x,
                    scale * math.sin(t), scale * math.cos(t), y]
        def show():
            from PIL import Image
            factor = min(550/reference.width, 420/reference.height)
            size = tuple(max(1, round(n*factor)) for n in reference.size)
            overlay = Image.blend(reference.resize(size), preview(moving, parse(), size, factor), .48)
            comparison.image = ImageTk.PhotoImage(overlay)
            comparison.configure(image=comparison.image)
        def automatic():
            transform, count = register(reference, moving)
            a, _, x, c, _, y = transform
            for entry, value in zip(entries, (x, y, math.degrees(math.atan2(c, a)), math.hypot(a, c))):
                entry.delete(0, 'end')
                entry.insert(0, f'{value:.9g}')
            status.configure(text=f'自动匹配内点 {count} 个，请核对叠加预览')
            show()
        def apply():
            if self.project is project and view_id in self.data['views']:
                transform = parse()
                layer['transform'] = transform
                count = 0
                if sync.get() and (group := self.scan_group(layer)):
                    for other in peers:
                        other['transform'] = transform[:]
                    self.view.setdefault('scan_transforms', {})[group] = transform[:]
                    count = len(peers)
                self.refresh(f'已配准当前图层，已同步 {count} 张面扫图。按 Ctrl+S 保存。')
            window.destroy()
        buttons = ttk.Frame(window)
        buttons.grid(row=7, columnspan=2, pady=5)
        self.bar(buttons, [('预览', show), ('自动配准', automatic), ('确认应用', apply)])
        show()

    def choose_view(self, _=None):
        selected = self.views.selection()
        if selected and selected[0] != self.view_id:
            self.open_view(selected[0])

    def remember_view(self):
        if self.view_id:
            self.data['last_view'] = self.view_id
            self.view['observation'] = dict(file=self.current_layer()['file'], zoom=self.zoom,
                                            pan=self.pan[:], visible=self.visible)

    def load_view(self):
        state = self.view.get('observation', {}) if self.view_id else {}
        self.zoom = state.get('zoom', 1)
        self.pan = list(state.get('pan', [0, 0]))
        self.visible = state.get('visible', True)
        self.layer, self.map_key = 0, None
        if self.view_id:
            key = state.get('file')
            if key in self.view.get('maps', {}):
                self.map_key = key
            else:
                self.layer = next((i for i, layer in enumerate(self.view['layers'])
                                   if layer['file'] == key), 0)

    def open_view(self, view_id):
        self.close_inset()
        self.remember_view()
        self.view_id = view_id
        self.load_view()
        self.cancel_tool()
        self.refresh()

    def current_layer(self):
        if self.map_key:
            return self.view['maps'][self.map_key]
        return self.view['layers'][self.layer]

    def choose_layer(self, index):
        if self.view_id and 0 <= index < len(self.view['layers']):
            self.layer, self.map_key = index, None
            self.refresh_layers()
            self.draw()

    def toggle_layer(self):
        if self.view_id:
            self.choose_layer(self.layer if self.map_key else (self.layer + 1) % len(self.view['layers']))

    def add_maps(self):
        if not self.view_id:
            return
        paths = fd.askopenfilenames(title='批量导入元素分布图', filetypes=IMAGES, parent=self.root)
        if not paths:
            return
        loaded = []
        for name in paths:
            path = Path(name)
            raw = path.read_bytes()
            loaded.append((path, raw, image(raw).size))
        for path, raw, size in loaded:
            key = self.project.add_file(path, raw)
            layer = dict(file=key, size=list(size))
            group = self.scan_group(layer)
            transform = self.view.get('scan_transforms', {}).get(group)
            if group and transform is None:
                candidates = [*self.view['layers'], *self.view.get('maps', {}).values()]
                transform = next((other['transform'] for other in candidates
                                  if other['transform'] != IDENTITY and self.scan_group(other) == group), None)
            layer['transform'] = (transform or IDENTITY)[:]
            self.view.setdefault('maps', {})[key] = layer
        self.map_key = key
        self.refresh(f'已导入 {len(loaded)} 张面扫图。选中图层后可按需配准。')

    def remove_map(self):
        if not self.map_key:
            return
        name = self.data['files'][self.map_key]['name']
        if mb.askyesno('删除面扫', f'从当前视场移除「{name}」？', parent=self.root):
            del self.view['maps'][self.map_key]
            self.map_key = None
            self.refresh('已移除面扫图层，按 Ctrl+S 保存')

    def choose_map(self, _=None):
        selection = self.maps.selection()
        if self.view_id and selection and selection[0] != self.map_key:
            self.map_key = selection[0]
            self.refresh_layers()
            self.draw()

    def refresh_layers(self):
        for button in self.layer_choices.winfo_children():
            button.destroy()
        self.visibility.configure(text='隐藏标注' if self.visible else '显示标注')
        if not self.view_id:
            self.maps.delete(*self.maps.get_children())
            self.layer_name.configure(text='')
            return
        for index, _ in enumerate(self.view['layers']):
            button = ttk.Button(self.layer_choices, text=f'图层 {index + 1}', width=8,
                                command=self.action(lambda i=index: self.choose_layer(i)))
            button.grid(row=index // 2, column=index % 2, sticky='ew', padx=2, pady=1)
            if not self.map_key and self.layer == index:
                button.state(['disabled'])
        names = {key: self.data['files'][key]['name'] for key in self.view.get('maps', {})}
        labels = map_labels(names)
        self.sync_tree(self.maps, {k: (v, {}) for k, v in labels.items()}, self.map_key)
        if self.map_key:
            self.maps.see(self.map_key)
        elif self.maps.selection():
            self.maps.selection_remove(*self.maps.selection())
        self.layer_name.configure(text=self.data['files'][self.current_layer()['file']]['name'])

    def toggle_annotations(self):
        if self.view_id:
            self.measurement_id = None
            self.visible = not self.visible
            self.close_inset()
            self.visibility.configure(text='隐藏标注' if self.visible else '显示标注')
            self.draw()

    def choose_grain(self, _=None):
        selected = self.grains.selection()
        if selected and selected[0] != self.grain_id:
            self.measurement_id = None
            self.grain_id, self.point_id = selected[0], None
            self.refresh()

    def choose_point(self, _=None):
        selected = self.points.selection()
        if selected:
            point_id = None if selected[0] == 'grain' else selected[0]
            if self.point_id != point_id:
                self.measurement_id = None
                self.point_id = point_id
                self.refresh()

    def sync_tree(self, tree, records, selected):
        def reconcile(parent, entries):
            desired = set(entries)
            for key in tree.get_children(parent):
                if key not in desired:
                    tree.delete(key)
            for key, (label, children) in entries.items():
                if not tree.exists(key):
                    tree.insert(parent, 'end', iid=key, text=label, open=True)
                else:
                    tree.item(key, text=label)
                reconcile(key, children)
        reconcile('', records)
        if selected and tree.exists(selected) and tree.selection() != (selected,):
            tree.selection_set(selected)

    def refresh(self, message=None):
        def views(parent):
            return {key: (entry['name'], views(key)) for key, entry in self.data['views'].items() if entry['parent'] == parent}
        self.sync_tree(self.views, views(None), self.view_id)
        self.sync_tree(self.grains, {k: (g['name'], {}) for k, g in self.data['grains'].items()}, self.grain_id)
        self.refresh_layers()
        self.ensure_palette()
        self.attachments.delete(*self.attachments.get_children())
        items = {}
        details = '请选择或标记一颗晶粒'
        if self.grain_id:
            grain = self.grain
            items = {'grain': ('晶粒级附件', {})}
            items.update({key: (point['name'], {}) for key, point in grain['points'].items()})
            phase = '多相' if grain['mode'] == '多相' else grain['phase'] or '待定'
            details = f"{grain['name']}  ·  {phase}\n{grain['note']}"
            if self.view_id and (mark := grain['marks'].get(self.view_id)) and mark.get('outline'):
                area = self.area(mark['outline'])
                if area is not None:
                    details += f'\n面积 {area:.5g} nm² · 等效直径 {2*math.sqrt(area/math.pi):.5g} nm'
            for key, kind in self.owner['attachments'].items():
                self.attachments.insert('', 'end', iid=key, text=self.data['files'][key]['name'], values=(kind,))
            if self.point_id:
                details += f"\n{self.owner['name']}  ·  {self.owner.get('phase') or '物相待定'}"
        self.sync_tree(self.points, items, self.point_id or 'grain')
        self.detail.configure(text=details)
        self.status.configure(text=message or ('有未保存的修改' if self.project.dirty else '项目已保存'))
        self.draw()

    def fit(self):
        self.zoom, self.pan = 1, [0, 0]
        self.draw()

    def wheel(self, event):
        if self.view_id:
            old = self.xy(event)
            self.zoom = max(.15, min(15, self.zoom * (1.18 if event.delta > 0 else 1/1.18)))
            self.geometry()
            mapped = self.screen(old)
            self.pan[0] += event.x - mapped[0]
            self.pan[1] += event.y - mapped[1]
            self.draw()

    def move(self, event):
        if self.drag and self.view_id:
            self.pan[0] += event.x - self.drag[0]
            self.pan[1] += event.y - self.drag[1]
            self.drag = event.x, event.y
            self.draw()

    def geometry(self):
        ref = self.frame(self.reference_file())
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        self.factor = self.zoom * min(w/ref.width, h/ref.height)
        self.offset = ((w-ref.width*self.factor)/2+self.pan[0], (h-ref.height*self.factor)/2+self.pan[1])

    def screen(self, point):
        return tuple(base + value*self.factor for base, value in zip(self.offset, point))

    def xy(self, event):
        return [(event.x-self.offset[0])/self.factor, (event.y-self.offset[1])/self.factor]

    def flatten(self, points):
        return [v for point in points for v in self.screen(point)]

    def color(self, grain):
        mode = self.mode.get()
        owners = [grain, *grain['points'].values()]
        calibrated = [entry for owner in owners for entry in owner['saed'].values()]
        if mode == '数据覆盖':
            formats = {kind for owner in owners for kind in owner['attachments'].values()}
            count = sum(kind in formats for kind in ('衍射','高分辨')) + bool(formats & {'EDS谱线','EDS成分','EDS特征线','EDS图像'})
            return ['#9ba5b2', '#ffbc69', '#7dc1ff', '#68deb0', '#68deb0'][count], f'{count} 类数据'
        if mode == '标定进度':
            if any(entry.get('phases') and entry.get('status') != '已确认' for entry in calibrated):
                return '#ffbc69', '待复核'
            if any(entry.get('status') == '已确认' for entry in calibrated) or grain['phase']:
                return '#68deb0', '已标定'
            return '#9ba5b2', '待标定'
        return self.phase_color(grain['phase'], grain['mode'] == '多相')

    def ensure_palette(self):
        phases = {g['phase'] for g in self.data['grains'].values()}
        phases.update(p.get('phase', '') for g in self.data['grains'].values()
                      for p in g['points'].values())
        if any(g['mode'] == '多相' for g in self.data['grains'].values()):
            phases.add('多相')
        palette = self.palette
        used = {color.lower() for color in palette.values()}
        for phase in sorted(phases):
            if not phase or phase in palette:
                continue
            color = next((c for c in COLORS if c not in used), None)
            index = 0
            while not color or color in used:
                rgb = colorsys.hsv_to_rgb(index * .61803398875 % 1, .62 + .1 * (index % 3), .95)
                color = '#%02x%02x%02x' % tuple(round(v * 255) for v in rgb)
                index += 1
            palette[phase] = color
            used.add(color)

    def phase_color(self, phase, multi=False):
        label = '多相' if multi else phase or '待定'
        return self.palette.get(label, '#a8b4c3'), label

    def edit_palette(self):
        palette = self.palette
        phase = self.pick('物相配色', [(key, f'{key}    {value}') for key, value in sorted(palette.items())])
        if not phase:
            return
        color = colorchooser.askcolor(palette[phase], title=phase, parent=self.root)[1]
        if not color:
            return
        used = [key for key, value in palette.items() if key != phase and value.lower() == color.lower()]
        if used and not mb.askyesno('颜色重复', f'该颜色已用于 {", ".join(used)}。仍要使用吗？', parent=self.root):
            return
        palette[phase] = color
        self.data['phase_colors'] = dict(palette)
        self.refresh()

    def edit_color(self):
        if not self.view_id:
            return
        options = []
        for grain in self.data['grains'].values():
            mark = grain['marks'].get(self.view_id)
            if mark:
                options.append((mark, f"晶粒 · {grain['name']}"))
                for i, extra in enumerate(mark.get('extra', []), 1):
                    options.append((extra, f"晶粒 · {grain['name']} · 附加标记 {i}"))
            for point in grain['points'].values():
                if point['view'] == self.view_id:
                    options.append((point, f"{grain['name']} · {point['name']}"))
        for key, child in self.data['views'].items():
            if child['parent'] == self.view_id:
                options.append((child, f"放大框 · {child['name']}"))
        for key, points in self.view['measurements'].items():
            options.append((key, f'测量线 · {self.distance(points)}'))
        target = self.pick('选择标注', options)
        if target is None:
            return
        if isinstance(target, str):
            record = self.view.setdefault('measurement_colors', {})
            field = target
        else:
            record, field = target, 'color'
        if field in record and mb.askyesno('标注颜色', '恢复默认颜色？选择「否」重新选色。', parent=self.root):
            del record[field]
        else:
            color = colorchooser.askcolor(record.get(field, COLORS[0]), parent=self.root)[1]
            if not color:
                return
            record[field] = color
        self.refresh()

    def draw(self):
        self.canvas.delete('all')
        if not self.view_id:
            self.canvas.create_text(25, 28, anchor='nw', text='添加总览图开始标记', fill='white')
            return
        self.geometry()
        layer = self.current_layer()
        a, b, x, c, d, y = layer['transform']
        origin_x, origin_y = self.offset
        matrix = [a, b, x+origin_x/self.factor, c, d, y+origin_y/self.factor]
        rendered = preview(self.frame(layer['file']), matrix,
                           (max(1,self.canvas.winfo_width()), max(1,self.canvas.winfo_height())), self.factor)
        self.photo = ImageTk.PhotoImage(rendered)
        self.canvas.create_image(0, 0, image=self.photo, anchor='nw', tags='background')
        self.draw_ink()
        if not self.visible:
            return
        legend = {}
        for key, child in self.data['views'].items():
            if child['parent'] == self.view_id:
                box = self.flatten(child['box'])
                box_color = child.get('color', '#5ad2cb')
                self.canvas.create_rectangle(*box, outline=box_color, width=2, dash=(5,3), tags=(f'view:{key}',))
                self.canvas.create_text(box[0]+6, box[1]+6, anchor='nw', text=child['name'], fill=box_color, tags=(f'view:{key}',))
        for key, grain in self.data['grains'].items():
            mark = grain['marks'].get(self.view_id)
            color, label = self.color(grain)
            if mark:
                legend[label] = color
                color = mark.get('color', color)
                tag = f'grain:{key}'
                if mark.get('outline'):
                    multi = self.mode.get() == '物相分布' and grain['mode'] == '多相'
                    self.canvas.create_polygon(*self.flatten(mark['outline']), fill=color, stipple='gray25',
                                               outline=color, dash=(5,3) if multi else '',
                                               width=3 if key == self.grain_id else 2, tags=(tag,))
                anchor = mark.get('point') or mark['outline'][0]
                self.dot(anchor, grain['name'], color, tag)
                for extra in mark.get('extra', []):
                    extra_color = extra.get('color', color)
                    if extra.get('outline'):
                        self.canvas.create_polygon(*self.flatten(extra['outline']), fill=extra_color, stipple='gray25',
                                                   outline=extra_color, width=2, tags=(tag,))
                    if extra.get('point'):
                        self.dot(extra['point'], grain['name'], extra_color, tag)
            for point_id, point in grain['points'].items():
                if point['view'] != self.view_id:
                    continue
                point_color = self.phase_color(point.get('phase', ''))[0] if self.mode.get() == '物相分布' else color
                point_color = point.get('color', point_color)
                tag = f'point:{key}:{point_id}'
                if len(point['shape']) > 1:
                    self.canvas.create_polygon(*self.flatten(point['shape']), fill='', outline=point_color, width=2, tags=(tag,))
                self.dot(point['shape'][0], point['name'], point_color, tag)
        for key, points in self.view['measurements'].items():
            color = self.view.get('measurement_colors', {}).get(key, '#ffe98f')
            selected = key == self.measurement_id
            tag = f'measurement:{key}'
            self.canvas.create_line(*self.flatten(points), fill=color, width=5 if selected else 2, tags=(tag,))
            x, y = self.screen(points[1])
            font = ('Microsoft YaHei UI', 9, 'bold' if selected else 'normal')
            self.canvas.create_text(x+6, y, anchor='w', fill=color, text=self.distance(points),
                                    font=font, tags=(tag,))
        if self.tool == 'child' and len(self.pending) == 2:
            self.canvas.create_rectangle(*self.flatten(self.pending), outline='#5ad2cb',
                                         width=2, dash=(5, 3))
        elif len(self.pending) > 1:
            self.canvas.create_line(*self.flatten(self.pending), fill='white', dash=(3,3), width=2)
        for point in self.pending:
            x, y = self.screen(point)
            self.canvas.create_oval(x-3, y-3, x+3, y+3, fill='white')
        for index, (label, color) in enumerate(sorted(legend.items())):
            self.canvas.create_text(12, 12+index*19, anchor='nw', fill=color, text=f'● {label}')

    def choose_pen(self):
        chosen = colorchooser.askcolor(self.pen_color, parent=self.root)[1]
        if chosen:
            self.pen_color = chosen
            self.pen_button.configure(text=f'画笔 {chosen}')

    def clear_ink(self):
        self.ink.pop(self.view_id, None)
        if self.tool in ('pen', 'eraser'):
            self.cancel_tool()
            self.status.configure(text='已清除当前视场笔迹，已退出绘制模式')
        else:
            self.draw()

    def paint(self, event):
        erase = self.tool == 'eraser'
        width = (self.eraser_width if erase else self.pen_width).get()
        if not 1 <= width <= 200:
            raise ValueError('笔宽和擦宽须在 1 到 200 之间')
        if self.view_id not in self.ink:
            if erase:
                return
            self.ink[self.view_id] = Image.new('RGBA', self.frame(self.reference_file()).size)
        brush = ImageDraw.Draw(self.ink[self.view_id])
        point = self.xy(event)
        color = (0, 0, 0, 0) if erase else self.pen_color
        pixels = max(1, round(width / self.factor))
        brush.line([tuple(self.stroke), tuple(point)], fill=color, width=pixels)
        x, y = point
        r = (pixels-1)/2
        brush.ellipse((x-r, y-r, x+r, y+r), fill=color)
        self.stroke = point
        self.draw_ink()

    def draw_ink(self):
        self.canvas.delete('ink')
        if self.view_id in self.ink:
            x, y = self.offset
            matrix = [1, 0, x/self.factor, 0, 1, y/self.factor]
            self.ink_photo = ImageTk.PhotoImage(preview(self.ink[self.view_id], matrix,
                                                (self.photo.width(), self.photo.height()), self.factor))
            self.canvas.create_image(0, 0, image=self.ink_photo, anchor='nw', tags='ink')
            self.canvas.tag_raise('ink', 'background')

    def dot(self, point, label, color, tag):
        x, y = self.screen(point)
        self.canvas.create_oval(x-5,y-5,x+5,y+5, fill=color, outline='#172030', tags=(tag,))
        self.canvas.create_text(x+8,y, text=label, anchor='w', fill=color, font=('Microsoft YaHei UI', 9, 'bold'), tags=(tag,))

    def begin(self, tool):
        if not self.view_id:
            return
        if tool == 'pen' and self.tool == 'pen':
            self.cancel_tool()
            self.status.configure(text='已退出画笔，笔迹保留在当前视场')
            return
        if tool in ('point', 'link') and not self.grain_id:
            raise ValueError('请先选择晶粒')
        if tool not in ('pen', 'eraser') and not self.visible:
            self.toggle_annotations()
        self.stroke = None
        self.measurement_id = None
        self.tool, self.pending = tool, []
        self.pen_toggle.configure(text='退出画笔' if tool == 'pen' else '画笔')
        self.canvas.focus_set()
        instructions = {'pen': '按住左键绘制，再次点击画笔或按 Esc 退出，笔迹保留',
                        'eraser': '按住左键擦除临时笔迹，Esc 退出',
                        'child': '按住左键拖出矩形，松开后选择局部放大图，Esc 取消',
                        'outline': '依次点击轮廓顶点，按 Enter 完成，Esc 取消'}
        self.close_inset()
        self.status.configure(text=instructions.get(tool, '在图中选点，Esc 取消'))
        self.draw()

    def cancel_tool(self):
        self.measurement_id = None
        self.left_press = self.drag = None
        self.panning = False
        self.stroke = None
        self.tool, self.pending = None, []
        if self.project:
            self.pen_toggle.configure(text='画笔')
            self.draw()

    def press_left(self, event):
        if not self.view_id or self.tool:
            return self.click(event)
        self.left_press = (event.x, event.y)
        self.panning = False

    def click(self, event):
        if not self.view_id:
            return
        if self.tool in ('pen', 'eraser'):
            self.stroke = self.xy(event)
            self.paint(event)
            return
        if not self.tool:
            if not self.visible:
                return
            self.canvas.focus_set()
            tags = self.canvas.gettags('current')
            nearby = self.canvas.find_overlapping(event.x-4, event.y-4, event.x+4, event.y+4)
            for item in reversed(nearby):
                for tag in self.canvas.gettags(item):
                    if tag.startswith('measurement:'):
                        self.measurement_id = tag.split(':', 1)[1]
                        self.draw()
                        self.status.configure(text='已选中测距，按 Delete 删除，Esc 取消选择')
                        return
            if self.measurement_id:
                self.measurement_id = None
                self.draw()
            for tag in tags:
                if tag.startswith('view:'):
                    self.show_inset(tag.split(':', 1)[1])
                    return
            for tag in tags:
                parts = tag.split(':')
                if parts[0] in ('grain', 'point'):
                    self.grain_id = parts[1]
                    self.point_id = parts[2] if len(parts) > 2 else None
                    self.refresh()
                    return
            point = self.xy(event)
            for key, child in reversed(list(self.data['views'].items())):
                if child['parent'] != self.view_id:
                    continue
                (x1, y1), (x2, y2) = child['box']
                if min(x1, x2) <= point[0] <= max(x1, x2) and min(y1, y2) <= point[1] <= max(y1, y2):
                    self.show_inset(key)
                    break
            return
        point = self.xy(event)
        ref = self.frame(self.reference_file())
        if not (0 <= point[0] < ref.width and 0 <= point[1] < ref.height):
            return
        if self.tool == 'child':
            self.pending = [point, point]
            self.draw()
            return
        self.pending.append(point)
        limit = {'grain': 1, 'link': 1, 'point': 1, 'scale': 2, 'measure': 2}.get(self.tool)
        if limit == len(self.pending):
            self.finish()
        else:
            self.draw()

    def drag_tool(self, event):
        if self.left_press is not None and not self.tool:
            if not self.panning:
                if math.dist(self.left_press, (event.x, event.y)) < 4:
                    return
                self.panning = True
                self.drag = self.left_press
            return self.move(event)
        if self.tool in ('pen', 'eraser') and self.stroke is not None:
            return self.paint(event)
        if self.tool != 'child' or not self.pending:
            return
        ref = self.frame(self.reference_file())
        x, y = self.xy(event)
        self.pending[1] = [max(0, min(ref.width, x)), max(0, min(ref.height, y))]
        self.draw()

    def release_tool(self, event):
        if self.left_press is not None:
            self.drag_tool(event)
            self.left_press = self.drag = None
            if not self.panning and not self.tool:
                self.click(event)
            self.panning = False
            return
        if self.tool in ('pen', 'eraser'):
            if self.stroke is not None and self.xy(event) != self.stroke:
                self.paint(event)
            self.stroke = None
            return
        if self.tool != 'child' or not self.pending:
            return
        self.drag_tool(event)
        (x1, y1), (x2, y2) = self.pending
        if min(abs(x2-x1), abs(y2-y1)) * self.factor < 8:
            self.pending = []
            self.draw()
            self.status.configure(text='请拖出至少 8 × 8 屏幕像素的矩形')
            return
        box = [[min(x1,x2), min(y1,y2)], [max(x1,x2), max(y1,y2)]]
        self.cancel_tool()
        return self.add_view(self.view_id, box)

    def close_inset(self):
        if self.inset is not None:
            self.inset.destroy()
            self.inset = None

    def show_inset(self, view_id):
        self.close_inset()
        child = self.data['views'][view_id]
        self.inset = tk.Frame(self.canvas, bg='#202d3a', highlightbackground='#5ad2cb',
                              highlightthickness=1)
        self.inset.place(relx=.98, rely=.03, relwidth=.47, relheight=.48, anchor='ne')
        tools = ttk.Frame(self.inset, padding=3)
        tools.pack(fill='x')
        ttk.Button(tools, text='关闭', width=5, command=self.close_inset).pack(side='right')
        ttk.Button(tools, text='进入编辑', command=self.action(lambda: self.open_view(view_id))).pack(side='right', padx=3)
        label = ttk.Label(tools, text=child['name'])
        label.pack(side='left', fill='x', expand=True)
        panel = tk.Canvas(self.inset, background='#141c27', highlightthickness=0)
        panel.pack(fill='both', expand=True)
        layer = child['layers'][0]
        reference = self.frame(child.get('reference_file') or layer['file'])
        frame = self.frame(layer['file'])

        def render(event):
            factor = min(event.width/reference.width, event.height/reference.height)
            dimensions = (max(1, round(reference.width*factor)), max(1, round(reference.height*factor)))
            panel.photo = ImageTk.PhotoImage(preview(frame, layer['transform'], dimensions, factor))
            panel.delete('all')
            panel.create_image(event.width/2, event.height/2, image=panel.photo)

        panel.bind('<Configure>', self.action_event(render))

    def finish(self):
        points, tool = self.pending[:], self.tool
        if tool == 'outline' and len(points) < 3:
            raise ValueError('请至少标出三个顶点')
        self.cancel_tool()
        if tool in ('grain', 'link', 'outline'):
            if tool == 'grain' or not self.grain_id:
                self.grain_id = self.project.new_grain()
            mark = self.grain['marks'].setdefault(self.view_id, {})
            mark['outline' if tool == 'outline' else 'point'] = points if tool == 'outline' else points[0]
            self.point_id = None
        elif tool == 'point':
            self.point_id = uid()
            taken = {p['name'] for p in self.grain['points'].values()}
            i = 1
            while f'P-{i:02}' in taken:
                i += 1
            self.grain['points'][self.point_id] = dict(name=f'P-{i:02}', view=self.view_id,
                shape=points, phase='', note='', attachments={}, saed={})
        elif tool == 'scale':
            pixels = math.dist(*points)
            if pixels <= 0:
                raise ValueError('标尺两端必须分开')
            value = sd.askfloat('尺寸标定', '线段实际长度（nm；1 µm = 1000 nm）', minvalue=1e-12, parent=self.root)
            if value:
                self.view['scale'] = [value/pixels]*2
        elif tool == 'measure':
            self.view['measurements'][uid()] = points
        self.refresh()

    def distance(self, points):
        scale = self.view['scale']
        if not scale:
            return f'{math.dist(*points):.5g} px'
        length = math.hypot(*[(points[1][i]-points[0][i])*scale[i] for i in range(2)])
        return f'{length/1000:.5g} µm' if length >= 1000 else f'{length:.5g} nm'

    def area(self, outline):
        scale = self.view['scale']
        if scale:
            return abs(sum(x*v-u*y for (x,y),(u,v) in zip(outline, outline[1:]+outline[:1])))*scale[0]*scale[1]/2

    def measurements(self):
        if not self.view_id:
            return
        entries = self.view['measurements']
        key = self.pick('测量记录', [(k, f'{i}. {self.distance(p)}') for i,(k,p) in enumerate(entries.items(),1)])
        if key:
            self.delete_measurement(key)

    def delete_selected(self, _):
        if self.measurement_id:
            self.delete_measurement(self.measurement_id)
        elif self.point_id:
            self.delete_point()

    def delete_measurement(self, key):
        points = self.view['measurements'].get(key)
        if points and mb.askyesno('删除测距', f'删除这条 {self.distance(points)} 的测量线？', parent=self.root):
            del self.view['measurements'][key]
            self.view.get('measurement_colors', {}).pop(key, None)
            self.measurement_id = None
            self.refresh('测距已删除，按 Ctrl+S 保存')

    def delete_grain(self):
        if not self.grain_id:
            return
        grain = self.grain
        if not mb.askyesno('删除晶粒',
                           f"删除 {grain['name']} 的整条记录？\n"
                           f"将移除所有视图中的标记及 {len(grain['points'])} 个测点、附件关联和标定记录。\n"
                           "已归档的原始文件仍保存在项目文件夹内。",
                           parent=self.root):
            return
        del self.data['grains'][self.grain_id]
        self.grain_id = self.point_id = None
        self.cancel_tool()
        self.refresh('晶粒已删除，按 Ctrl+S 保存')

    def delete_point(self):
        if not self.grain_id or not self.point_id:
            self.status.configure(text='请先在图上或右侧列表中选中测点')
            return
        point = self.owner
        message = f"删除晶粒 {self.grain['name']} 的测点 {point['name']}？"
        if point['attachments'] or point['saed'] or point.get('eds'):
            message += '\n将同时移除该测点的附件关联、标定和定量记录。原始文件及项目归档文件会保留。'
        if not mb.askyesno('删除测点', message, parent=self.root):
            return
        del self.grain['points'][self.point_id]
        self.point_id = None
        self.cancel_tool()
        self.refresh('测点已删除，按 Ctrl+S 保存')

    def remove_mark(self):
        if self.measurement_id:
            return self.delete_measurement(self.measurement_id)
        if self.point_id:
            return self.delete_point()
        if self.view_id and self.grain_id and self.view_id in self.grain['marks']:
            if mb.askyesno('删除图上标记', '移除当前图上的点和轮廓？晶粒记录和数据会保留。', parent=self.root):
                del self.grain['marks'][self.view_id]
                self.refresh()


    def pick(self, title, options):
        if not options:
            mb.showinfo(title, '当前没有可选记录', parent=self.root)
            return None
        window = tk.Toplevel(self.root)
        window.title(title)
        window.transient(self.root)
        window.grab_set()
        box = tk.Listbox(window, width=65, height=min(15, max(4, len(options))), exportselection=False)
        box.pack(padx=10, pady=10, fill='both', expand=True)
        for _, label in options:
            box.insert('end', label)
        box.selection_set(0)
        answer = []
        def confirm(_=None):
            if box.curselection():
                answer.append(options[box.curselection()[0]][0])
                window.destroy()
        box.bind('<Double-1>', confirm)
        window.bind('<Return>', confirm)
        self.bar(window, [('确认', confirm), ('取消', window.destroy)])
        box.focus_set()
        self.root.wait_window(window)
        return answer[0] if answer else None

    def link(self):
        if not self.view_id:
            return
        candidates = []
        view = self.view
        if view['parent']:
            x1,y1 = view['box'][0]
            x2,y2 = view['box'][1]
            for key, grain in self.data['grains'].items():
                mark = grain['marks'].get(view['parent'], {})
                position = mark.get('point') or (mark.get('outline') or [None])[0]
                if position and min(x1,x2) <= position[0] <= max(x1,x2) and min(y1,y2) <= position[1] <= max(y1,y2):
                    candidates.append(key)
        options = [(k, f"{'位置候选 · ' if k in candidates else ''}{g['name']}")
                   for k,g in sorted(self.data['grains'].items(), key=lambda item: item[0] not in candidates)]
        choice = self.pick('选择要关联的已有晶粒', options)
        if choice:
            self.grain_id, self.point_id = choice, None
            self.refresh()
            self.begin('link')

    def edit_record(self, record, title, grain=False):
        window = tk.Toplevel(self.root)
        window.title(title)
        window.transient(self.root)
        window.grab_set()
        fields = {}
        for label, key in (('编号', 'name'), ('主物相' if grain else '物相', 'phase'), ('备注', 'note')):
            ttk.Label(window, text=label).pack(anchor='w', padx=12, pady=(6,0))
            field = ttk.Entry(window, width=48)
            field.insert(0, record[key])
            field.pack(padx=12, pady=3)
            fields[key] = field
        mode = None
        if grain:
            mode = ttk.Combobox(window, state='readonly', values=('主物相','多相'))
            mode.set(record['mode'])
            mode.pack(padx=12, pady=4)
        def apply():
            new = {key: field.get().strip() for key,field in fields.items()}
            records = self.data['grains'] if grain else self.grain['points']
            if not new['name'] or any(r is not record and r['name'].casefold() == new['name'].casefold() for r in records.values()):
                raise ValueError('编号不能为空且必须唯一')
            record.update(new)
            if mode:
                record['mode'] = mode.get()
            window.destroy()
            self.refresh()
        self.bar(window, [('应用', apply), ('取消', window.destroy)])

    def edit_grain(self):
        if self.grain_id:
            self.edit_record(self.grain, '编辑晶粒', True)

    def edit_point(self):
        if self.point_id:
            self.edit_record(self.owner, '编辑测点')

    def merge(self):
        if not self.grain_id:
            return
        other = self.pick('选择要并入当前晶粒的记录',
                          [(k,g['name']) for k,g in self.data['grains'].items() if k != self.grain_id])
        if not other:
            return
        keep = self.grain_id
        first, second = self.grain, self.data['grains'][other]
        merged = deepcopy(first)
        for field, label in [('phase','主物相'), ('mode','着色方式'), ('note','备注')]:
            a,b = first[field], second[field]
            if a and b and a != b:
                choice = self.pick(f'选择合并后保留的{label}', [(a, f"{first['name']} · {a}"), (b, f"{second['name']} · {b}")])
                if choice is None:
                    return
                merged[field] = choice
            elif b:
                merged[field] = b
        for key, mark in second['marks'].items():
            if key not in merged['marks']:
                merged['marks'][key] = deepcopy(mark)
            else:
                existing = merged['marks'][key]
                duplicates = {field:value for field,value in mark.items() if field in ('point','outline') and field in existing and value != existing[field]}
                existing.setdefault('extra', []).extend(mark.get('extra', []))
                if duplicates:
                    existing['extra'].append(duplicates)
                for field, value in mark.items():
                    if field != 'extra':
                        existing.setdefault(field, value)
        for field in ('points','attachments','saed','eds','eds_line_mode'):
            if field in second:
                merged.setdefault(field, {}).update(deepcopy(second[field]))
        names = set()
        for point in merged['points'].values():
            label = point['name']
            suffix = 2
            while point['name'].casefold() in names:
                point['name'] = f'{label}-{suffix}'
                suffix += 1
            names.add(point['name'].casefold())
        if not mb.askyesno('合并晶粒', f"{second['name']} → {first['name']}\n保留双方标记、测点、附件和标定记录。", parent=self.root):
            return
        self.data['history'].append(dict(keep=keep, removed=other, first=deepcopy(first),
                                         second=deepcopy(second), merged=deepcopy(merged), restored=False))
        self.data['grains'][keep] = merged
        del self.data['grains'][other]
        self.point_id = None
        self.refresh()

    def restore(self):
        grains = self.data['grains']
        eligible = []
        occupied = set()
        for index in reversed(range(len(self.data['history']))):
            record = self.data['history'][index]
            if record['restored']:
                continue
            keep, removed = record['keep'], record['removed']
            if keep in grains and removed not in grains and keep not in occupied:
                eligible.append((index, f"{record['first']['name']} + {record['second']['name']}"))
            occupied.update((keep, removed))
        index = self.pick('合并历史 · 恢复记录', eligible)
        if index is None:
            return
        record = self.data['history'][index]
        current = grains[record['keep']]
        restored = [deepcopy(record['first']), deepcopy(record['second'])]
        baseline = record['merged']
        for field in ('marks','points','attachments','saed','eds','eds_line_mode'):
            for key,value in current.get(field, {}).items():
                if baseline.get(field, {}).get(key) == value:
                    continue
                old_owner = next((i for i,row in enumerate(restored) if key in row.get(field, {})), None)
                if old_owner is not None and field == 'points':
                    changed = deepcopy(value)
                    if baseline[field][key]['name'] == value['name']:
                        changed['name'] = restored[old_owner][field][key]['name']
                    restored[old_owner][field][key] = changed
                    continue
                name = value.get('name', key) if isinstance(value,dict) else key
                if field in ('attachments','saed'):
                    name = self.data['files'].get(key, {}).get('name', name)
                if field == 'marks':
                    name = self.data['views'][key]['name']
                if field in ('saed','eds','eds_line_mode') and sum(key in g['attachments'] for g in restored) == 1:
                    selected = next(i for i,g in enumerate(restored) if key in g['attachments'])
                    restored[selected].setdefault(field, {})[key] = deepcopy(value)
                    continue
                selected = self.pick(f'恢复时分配 {name}', [(i,g['name']) for i,g in enumerate(restored)])
                if selected is None:
                    return
                restored[selected].setdefault(field, {})[key] = deepcopy(value)
        for field in ('name','note','phase','mode'):
            if current[field] != baseline[field]:
                restored[0][field] = current[field]
        taken = {g['name'].casefold() for key,g in grains.items() if key != record['keep']}
        for grain in restored:
            original = grain['name']
            while grain['name'].casefold() in taken:
                value = sd.askstring('恢复晶粒', f'{original} 的编号已占用，请输入新编号', parent=self.root)
                if not value or not value.strip():
                    return
                grain['name'] = value.strip()
            taken.add(grain['name'].casefold())
        for key, grain in zip((record['keep'],record['removed']),restored):
            grains[key] = grain
        record['restored'] = True
        self.grain_id, self.point_id = record['keep'], None
        self.refresh('合并已恢复，保存项目后保留本次修改')

    def import_kind(self, path):
        name = path.name.lower()
        if 'composition' in name:
            return 'EDS成分'
        if 'summed-lines' in name:
            return 'EDS特征线'
        if path.suffix.lower() in ('.csv','.xlsx'):
            if composition(rows(path.name, path.read_bytes())):
                return 'EDS成分'
            return 'EDS谱线'
        if 'eds' in name:
            return 'EDS图像'
        if any(clue in name for clue in ('saed','diff','衍射')):
            return '衍射'
        if any(clue in name for clue in ('hrtem','高分辨')):
            return '高分辨'
        return '其他'

    def add_attachments(self):
        if not self.grain_id:
            raise ValueError('请先选择晶粒或采集点')
        paths = fd.askopenfilenames(parent=self.root, title='选择附件')
        for raw in paths:
            path = Path(raw)
            kind = self.import_kind(path)
            if kind == '其他':
                kind = self.pick(f'附件类型 · {path.name}', [(k,k) for k in ('衍射','高分辨','EDS图像','其他')])
                if not kind:
                    continue
            self.owner['attachments'][self.project.add_file(path)] = kind
        self.refresh()

    def destinations(self):
        result = []
        for key, grain in self.data['grains'].items():
            result.append(((key,None), f"{grain['name']} · 晶粒"))
            result.extend(((key,p),f"{grain['name']} · {v['name']}") for p,v in grain['points'].items())
        return result

    def group_import(self):
        folder = fd.askdirectory(parent=self.root, title='选择包含 EDS 文件的目录')
        if not folder:
            return
        groups = {}
        for path in sorted(Path(folder).iterdir()):
            if path.suffix.lower() not in ('.csv','.xlsx','.tif','.tiff','.png','.jpg','.jpeg') or not path.is_file():
                continue
            prefix = re.split(r'[\s-]+(?:Spectra from|EDS\b)', path.stem, maxsplit=1, flags=re.I)[0]
            groups.setdefault(prefix.strip(), []).append(path)
        selected = set()
        while True:
            group = self.pick('预览文件分组', [(prefix, f"{prefix} · {len(paths)} 文件")
                    for prefix,paths in groups.items() if prefix not in selected])
            if not group:
                break
            paths = groups[group]
            if not mb.askyesno('确认这组文件', '\n'.join(path.name for path in paths), parent=self.root):
                continue
            destination = self.pick('将此组分配到', self.destinations())
            if destination:
                self.grain_id, self.point_id = destination
                for path in paths:
                    kind = self.import_kind(path)
                    self.owner['attachments'][self.project.add_file(path)] = kind
                selected.add(group)
                self.refresh()
            else:
                break

    def delete_attachments(self):
        if not self.grain_id:
            return
        keys = self.attachments.selection()
        if not keys:
            return
        if not mb.askyesno('删除附件', f'移除选中的 {len(keys)} 个附件及其关联的定量或标定结果？\n项目归档和原始文件会保留。', parent=self.root):
            return
        for key in keys:
            for field in ('attachments', 'saed', 'eds', 'eds_line_mode'):
                self.owner.get(field, {}).pop(key, None)
        self.refresh('附件已移除，按 Ctrl+S 保存')

    def selected_file(self):
        entries = self.attachments.selection()
        return entries[0] if entries else None

    def show_attachment(self, key=None):
        key = key or self.selected_file()
        if not key:
            return
        entry = self.data['files'][key]
        window = tk.Toplevel(self.root)
        window.title(entry['name'])
        source = ttk.Entry(window, width=90)
        source.insert(0, entry['origin'])
        source.configure(state='readonly')
        source.pack(fill='x', padx=10, pady=8)
        def copy_path():
            window.clipboard_clear()
            window.clipboard_append(entry['origin'])
        def open_source():
            os.startfile(entry['origin'])
        self.bar(window, [('复制原始路径', copy_path), ('打开原始文件', open_source)])
        raw = self.project.content(key)
        if Path(entry['name']).suffix.lower() in ('.png','.jpg','.jpeg','.tif','.tiff'):
            saved = self.owner['saed'].get(key) if self.grain_id else None
            if saved and self.owner['attachments'].get(key) == '衍射':
                destination = (self.project, self.grain_id, self.point_id, key)
                self.attachment_preview(window, raw, saved, destination)
            else:
                frame = image(raw)
                frame.thumbnail((950,650))
                window.photo = ImageTk.PhotoImage(frame)
                ttk.Label(window, image=window.photo).pack()
        elif entry['name'].lower().endswith(('.csv','.xlsx')):
            text = tk.Text(window, width=95, height=24)
            text.pack(fill='both', expand=True)
            table = rows(entry['name'], raw)
            text.insert('1.0', '\n'.join('\t'.join(str(value or '') for value in line) for line in table[:200]))
            text.configure(state='disabled')

    def attachment_preview(self, window, raw, saved, destination):
        with ZipFile(io.BytesIO(self.project.content(saved['archive']))) as archive:
            data = json.loads(archive.read('project.json'))
            index = saved.get('active', 0)
            item = data['items'][index]
            source = image_from(archive.read(f'images/{index}'))
        groups = item.get('groups', [])
        if not groups:
            source.thumbnail((950, 650))
            window.photo = ImageTk.PhotoImage(source)
            ttk.Label(window, image=window.photo).pack()
            return
        options = data.get('opts', {})
        style = dict(DEFAULT_STYLE, **data.get('style', {}))
        controls = ttk.Frame(window)
        controls.pack(fill='x', padx=8, pady=4)
        choice = ttk.Combobox(controls, state='readonly', width=12,
                              values=[f'第 {i+1} 套' for i in range(len(groups))])
        choice.current(min(saved.get('group', 0), len(groups)-1))
        choice.pack(side='left')
        toggle = ttk.Button(controls)
        toggle.pack(side='left', padx=4)
        ttk.Button(controls, text='进入标定',
                   command=self.action(lambda: self.studio(destination))).pack(side='left')
        panel = ttk.Label(window)
        panel.pack()
        def show(original=False):
            if original:
                frame = image(raw)
                frame.thumbnail((950,650))
            else:
                record = dict(item, groups=[groups[choice.current()]], four_index=options.get('four_index'))
                geometry = describe(source, record, style, options.get('more', False))
                frame = rendered(source, geometry, min(950/source.width, 650/source.height, 1))
            panel.photo = ImageTk.PhotoImage(frame)
            panel.configure(image=panel.photo)
            toggle.configure(text='查看标注' if original else '查看原图',
                             command=self.action(lambda: show(not original)))
        choice.bind('<<ComboboxSelected>>', self.action_event(lambda _: show()))
        show()

    def eds(self):
        if not self.grain_id:
            return
        files = self.owner['attachments']
        project, owner = self.project,self.owner
        table_key = self.pick('选择仪器 EDS 定量成分表', [(k,self.data['files'][k]['name']) for k,v in files.items() if v=='EDS成分'])
        if not table_key:
            return
        table = composition(rows(self.data['files'][table_key]['name'], self.project.content(table_key)))
        if not table:
            raise ValueError('表格缺少元素、at.% 或 wt.% 列')
        stem = self.data['files'][table_key]['name'].split('-Spectra from')[0]
        line_file = next((k for k,v in files.items() if v == 'EDS特征线'
                          and self.data['files'][k]['name'].split('-Spectra from')[0] == stem), None)
        if line_file:
            lines = rows(self.data['files'][line_file]['name'], project.content(line_file))
            for entry in table:
                prefix = f"{entry['element']}-{entry.get('family','K')}"
                selected = [line for line in lines if len(line) >= 5 and str(line[0]).startswith(prefix)]
                if selected:
                    entry['line intensity'] = sum(float(line[2]) for line in selected)
        window = tk.Toplevel(self.root)
        window.title('EDS 元素定量')
        header = ('纳入','元素','仪器 at.%','仪器 wt.%','净峰 counts','k 因子','吸收系数','重算 at.%','重算 wt.%')
        for index,label in enumerate(header):
            ttk.Label(window, text=label).grid(row=0,column=index,padx=7,pady=6)
        use_lines = tk.BooleanVar(window, value=bool(owner.get('eds_line_mode',{}).get(table_key)))
        inputs = []
        masses = {}
        saved = owner.get('eds',{}).get(table_key,{})
        for index, entry in enumerate(table,1):
            symbol = entry['element']
            masses[symbol] = gemmi.Element(symbol).weight
            initial = saved.get(symbol, {})
            include = tk.BooleanVar(window, value=initial.get('include',True))
            ttk.Checkbutton(window, variable=include).grid(row=index,column=0)
            for column,value in enumerate((symbol, *(f"{float(entry.get(k,0)):.5g}" for k in ('atomic fraction','mass fraction','net intensity'))),1):
                ttk.Label(window,text=value).grid(row=index,column=column)
            params = []
            for column,key in enumerate(('k-factor','absorption correction'),5):
                field = ttk.Entry(window,width=10)
                field.insert(0,str(initial.get(key, entry.get(key,1))))
                field.grid(row=index,column=column,padx=5,pady=2)
                params.append(field)
            output = [ttk.Label(window,text='—') for _ in range(2)]
            for column,label in enumerate(output,7):
                label.grid(row=index,column=column)
            inputs.append((entry,include,params,output))
        def calculate(save=False):
            config = {}
            included = []
            for entry,include,params,_ in inputs:
                factor, correction = [float(field.get()) for field in params]
                if not all(math.isfinite(v) and v > 0 for v in (factor,correction)):
                    raise ValueError('校正参数应为有限正数')
                config[entry['element']] = {'include':include.get(),'k-factor':factor,'absorption correction':correction}
                if include.get():
                    counts = entry.get('line intensity', entry.get('net intensity')) if use_lines.get() else entry.get('net intensity')
                    if counts is None:
                        raise ValueError(f"{entry['element']} 缺少净峰强度，请同时导入定量谱线文件")
                    included.append((dict(entry, **{'net intensity': counts}),factor,correction))
            result = quantify(included,masses)
            for entry,_,_,labels in inputs:
                values = result.get(entry['element'])
                for label,value in zip(labels,values or (None,None)):
                    label.configure(text=f'{value:.6g}' if value is not None else '—')
                if values:
                    config[entry['element']]['at_percent'], config[entry['element']]['wt_percent'] = values
            if save:
                if self.project is not project:
                    raise ValueError('请回到定量所属项目后保存')
                owner.setdefault('eds',{})[table_key] = config
                owner.setdefault('eds_line_mode',{})[table_key] = use_lines.get()
                self.refresh('重算结果已应用，Ctrl+S 写入项目')
        spectra = [(k,self.data['files'][k]['name']) for k,v in files.items() if v=='EDS谱线']
        def open_spectrum():
            prefix = self.data['files'][table_key]['name'].split('-Spectra from')[0]
            matching = [item for item in spectra if Path(item[1]).stem == prefix]
            key = matching[0][0] if len(matching)==1 else self.pick('选择关联能谱',spectra)
            if key:
                self.spectrum(key)
        buttons = ttk.Frame(window)
        buttons.grid(row=len(inputs)+1,columnspan=9)
        ttk.Checkbutton(buttons, text='使用特征线表的峰强之和', variable=use_lines,
                        state='normal' if line_file else 'disabled').pack()
        self.bar(buttons,[('查看关联谱图',open_spectrum),('重算',calculate),('应用重算结果',lambda:calculate(True))])
        ttk.Label(window,text='以仪器拟合的净峰强度为输入，应用 k 因子及吸收系数后归一化。').grid(row=len(inputs)+2,columnspan=9,pady=7)
        if saved:
            calculate()

    def spectrum(self,key):
        entry = self.data['files'][key]
        table = rows(entry['name'],self.project.content(key))
        def parse(line):
            try:
                return tuple(float(v) for v in line[:5]) if len(line)>=2 else None
            except (TypeError,ValueError):
                return None
        spectrum = [p for line in table if (p:=parse(line)) and all(map(math.isfinite,p)) and p[0]>=0]
        if len(spectrum)<2:
            raise ValueError('谱线表没有可绘制的能量和计数')
        spectrum.sort()
        window=tk.Toplevel(self.root)
        window.title(entry['name'])
        canvas=tk.Canvas(window,width=900,height=440,background='#172030')
        canvas.pack()
        palette=['#6be0a7','#f6bb69','#8cb9ff','#eca2dd']
        enabled=[tk.BooleanVar(window,value=i==0) for i in range(4)]
        def plot():
            canvas.delete('all')
            values = [value for row in spectrum for value,flag in zip(row[1:],enabled) if flag.get()]
            ymax, ymin = max([1, *values]), min([0, *values])
            xmax=max(1,spectrum[-1][0])
            for i,color in enumerate(palette):
                points=[v for row in spectrum if len(row)>i+1 for v in
                        (65+800*row[0]/xmax,370-340*(row[i+1]-ymin)/(ymax-ymin))]
                if enabled[i].get() and len(points)>=4:
                    canvas.create_line(*points,fill=color)
            for i in range(6):
                x=65+i*160
                canvas.create_text(x,389,text=f'{i*xmax/5000:.1f}',fill='white')
                y=370-i*68
                canvas.create_text(55,y,text=f'{ymin+(ymax-ymin)*i/5:.3g}',anchor='e',fill='white')
            canvas.create_line(65,30,65,370,865,370,fill='white')
            canvas.create_text(450,415,text='能量 (keV)',fill='white')
            canvas.create_text(20,20,text='counts',fill='white',anchor='w')
        frame=ttk.Frame(window)
        frame.pack()
        for label,flag in zip(('实测谱','背景','拟合谱','残差'),enabled):
            ttk.Checkbutton(frame,text=label,variable=flag,command=plot).pack(side='left')
        plot()


    def calibrate(self):
        if not self.grain_id:
            return
        key = self.selected_file()
        supported = {'衍射', '高分辨'}
        if self.owner['attachments'].get(key) not in supported:
            key = self.pick('选择衍射或高分辨图像', [(k, f"{self.data['files'][k]['name']} · {kind}")
                            for k, kind in self.owner['attachments'].items() if kind in supported])
        if key:
            self.studio((self.project,self.grain_id,self.point_id,key))

    def studio(self, destination=None):
        window = tk.Toplevel(self.root)
        studio = EmbeddedStudio(window,self.store_saed)
        studio.workspace = Path(os.environ.get('LOCALAPPDATA',str(Path.home()))) / 'TEM 晶粒图谱'
        studio.workspace.mkdir(parents=True,exist_ok=True)
        studio.destination = destination
        if destination:
            project, gid, pid, key = destination
            grain = project.data['grains'][gid]
            owner = grain['points'][pid] if pid else grain
            studio.linked_hrtem = owner['attachments'][key] == '高分辨'
            saved = owner['saed'].get(key)
            if saved:
                with TemporaryDirectory(dir=studio.workspace) as folder:
                    local = Path(folder) / '标定.saed'
                    local.write_bytes(project.content(saved['archive']))
                    studio.open_linked(local)
                index = saved.get('active', 0)
                if 0 <= index < len(studio.items):
                    studio.focus(index)
            elif studio.linked_hrtem:
                studio.register_hrtem(project.data['files'][key]['name'], project.content(key))
                studio.open_fft()
            else:
                studio.add(project.data['files'][key]['name'],project.content(key))
                studio.refresh()
                studio.focus(0)
            if saved and studio.item() and studio.item()['groups']:
                studio.group = min(saved.get('group', 0), len(studio.item()['groups']) - 1)
                studio.export_view.set(True)
                studio.show()
            studio.status.set('可识别标尺、重选端点或输入像素。标定后点「归入晶粒图谱」。')
        return studio

    def store_saed(self, studio, item, payload):
        linked = studio.destination
        if linked:
            project, grain_id, point_id, key = linked
            if project is not self.project or grain_id not in project.data['grains']:
                raise ValueError('请回到对应样品及晶粒后再归档')
        else:
            if self.project:
                option = self.pick('选择归档项目',[('current', self.project.folder.name),('open','打开其他样品项目')])
                if option is None:
                    return
                if option == 'open':
                    before = self.project
                    self.open()
                    if self.project is before:
                        return
            else:
                self.open()
            if not self.project:
                return
            destination = self.pick('选择晶粒或采集点',self.destinations())
            if not destination:
                return
            project = self.project
            grain_id,point_id = destination
            key = None
        grain = project.data['grains'][grain_id]
        owner = grain['points'].get(point_id) if point_id else grain
        if owner is None:
            raise ValueError('这个采集点已变更，请从项目重新进入标定')
        if linked and key not in owner['attachments']:
            raise ValueError('对应附件已删除，请重新添加后再标定')
        if key is None and item.get('hrtem'):
            source = studio.hr_sources[item['hrtem']['source_id']]
            key = self.archive_bytes(project, source['name'], source['data'], source.get('source_path', ''))
            owner['attachments'][key] = '高分辨'
        if key is None:
            origin = item.get('source_path','')
            key = self.archive_bytes(project,item['name'],item['data'],origin)
            owner['attachments'][key] = '衍射'
        archive = self.archive_bytes(project,Path(item['name']).stem+'.saed',payload,'')
        phases = [group['candidates'][group['selected']]['phase'] for group in item['groups'] if group['candidates']]
        phase = phases[0] if len(set(phases))==1 else ''
        owner['saed'][key] = dict(archive=archive, status=item['status'], phases=phases, active=studio.active, group=studio.group)
        if phase and item['status'] == '已确认' and not owner['phase']:
            owner['phase'] = phase
        self.grain_id,self.point_id = grain_id,point_id
        self.refresh('标定结果已归入当前记录，Ctrl+S 写入项目')

    def archive_bytes(self, project, name, payload, origin):
        key = uid()
        project.data['files'][key] = dict(name=name,origin=origin,location=f'归档/{key}{Path(name).suffix.lower()}')
        project.staged[key] = payload
        return key


def main():
    root = tk.Tk()
    atlas = Atlas(root)
    root.report_callback_exception = lambda _, exception, __: atlas.error(exception)
    root.mainloop()


if __name__ == '__main__':
    main()






