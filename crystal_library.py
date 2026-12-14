
"""Crystal phase library editor and local catalog persistence."""
import json
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import gemmi

from engine import HEADERS, PHASES, import_phases, validate_phase

SYSTEMS = {
    'triclinic': '三斜',
    'monoclinic': '单斜',
    'orthorhombic': '正交',
    'tetragonal': '四方',
    'trigonal': '三方',
    'hexagonal': '六方',
    'cubic': '立方',
}
SYSTEM_NAMES = {label: key for key, label in SYSTEMS.items()}
GROUPS = {key: [] for key in SYSTEMS}
for group in gemmi.spacegroup_table():
    GROUPS[group.crystal_system_str()].append(f'{group.number}  ·  {group.xhm()}')
BG = '#f1f5f9'
PANEL = '#ffffff'
INK = '#14273c'
SECONDARY = '#4e6478'
ACCENT = '#146c76'

def load_catalog(path):
    try:
        return [validate_phase(row) for row in json.loads(path.read_text(encoding='utf-8'))]
    except (OSError, ValueError, TypeError):
        return list(PHASES)

def save_catalog(path, phases):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(phases,ensure_ascii=False,indent=2),encoding='utf-8')
    temporary.replace(path)

class CrystalLibrary(tk.Toplevel):
    def __init__(self, parent, phases, chosen, on_save, on_scope):
        super().__init__(parent)
        self.title('晶体库')
        self.geometry('1060x650')
        self.minsize(900,560)
        self.configure(bg=BG)
        self.transient(parent)
        self.grab_set()
        self.phases=list(phases)
        self.selected_names=set(chosen)
        self.on_save=on_save
        self.on_scope=on_scope
        self.editing=None
        self.name=tk.StringVar()
        self.system=tk.StringVar(value='立方')
        self.group=tk.StringVar()
        self.search=tk.StringVar()
        self.cell=[tk.StringVar() for _ in range(6)]
        self.feedback=tk.StringVar()
        self.styles()

        base=tk.Frame(self,bg=BG,padx=16,pady=16)
        base.pack(fill='both',expand=True)
        base.columnconfigure(0,weight=1,uniform='panel')
        base.columnconfigure(1,weight=1,uniform='panel')
        base.rowconfigure(0,weight=1)
        left=tk.Frame(base,bg=PANEL,highlightbackground='#d9e3ec',highlightthickness=1,padx=16,pady=14)
        right=tk.Frame(base,bg=PANEL,highlightbackground='#d9e3ec',highlightthickness=1,padx=16,pady=14)
        left.grid(row=0,column=0,sticky='nsew',padx=(0,7))
        right.grid(row=0,column=1,sticky='nsew',padx=(7,0))

        head=self.header(left,'我的晶体库')
        self.button(head,'新增',self.new,primary=True).pack(side='right')
        query=tk.Frame(left,bg=PANEL)
        query.pack(fill='x',pady=(13,10))
        self.label(query,'搜索物相').pack(side='left',padx=(0,8))
        ttk.Entry(query,textvariable=self.search).pack(side='left',fill='x',expand=True)
        list_area=tk.Frame(left,bg=PANEL)
        list_area.pack(fill='both',expand=True)
        columns=('use','name','system','edit','delete')
        self.tree=ttk.Treeview(list_area,columns=columns,show='headings',selectmode='browse',style='Crystal.Treeview')
        for key,label,width,anchor in [
            ('use','匹配',45,'center'),('name','物相命名',155,'w'),
            ('system','晶系',70,'center'),('edit','编辑',48,'center'),('delete','删除',48,'center')]:
            self.tree.heading(key,text=label)
            self.tree.column(key,width=width,stretch=key=='name',anchor=anchor,minwidth=width)
        self.tree.tag_configure('alternate',background='#f4f8fb')
        self.tree.pack(side='left',fill='both',expand=True)
        sb=ttk.Scrollbar(list_area,orient='vertical',command=self.tree.yview)
        sb.pack(side='right',fill='y')
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind('<Button-1>',self.click)
        self.tree.bind('<<TreeviewSelect>>',self.load_selected)
        self.search.trace_add('write',lambda *_:self.refresh())
        controls=tk.Frame(left,bg=PANEL)
        controls.pack(fill='x',pady=(12,0))
        self.button(controls,'搜索勾选物相',self.finish_checked,primary=True).pack(side='right')
        self.button(controls,'Excel 模板',self.template).pack(side='right',padx=(0,6))

        head=self.header(right,'编辑晶体参数')
        self.button(head,'导入参数文件',self.upload).pack(side='right')
        form=tk.Frame(right,bg=PANEL)
        form.pack(fill='x',pady=(22,0))
        form.columnconfigure(1,weight=1)
        self.label(form,'物相命名').grid(row=0,column=0,sticky='w',padx=(0,12),pady=8)
        self.name_entry=ttk.Entry(form,textvariable=self.name)
        self.name_entry.grid(row=0,column=1,sticky='ew',pady=8)
        self.label(form,'所属晶系').grid(row=1,column=0,sticky='w',padx=(0,12),pady=8)
        systems=ttk.Combobox(form,state='readonly',textvariable=self.system,values=tuple(SYSTEM_NAMES))
        systems.grid(row=1,column=1,sticky='ew',pady=8)
        systems.bind('<<ComboboxSelected>>',lambda _:self.set_system())
        self.label(form,'空间群').grid(row=2,column=0,sticky='w',padx=(0,12),pady=8)
        self.group_box=ttk.Combobox(form,textvariable=self.group)
        self.group_box.grid(row=2,column=1,sticky='ew',pady=8)
        self.label(form,'可从列表选择，或输入空间群编号及符号。',muted=True).grid(row=3,column=1,sticky='w')
        self.label(right,'晶胞参数',bold=True).pack(anchor='w',pady=(28,10))
        metrics=tk.Frame(right,bg=PANEL)
        metrics.pack(fill='x')
        for col in (1,3,5):
            metrics.columnconfigure(col,weight=1)
        for j,label in enumerate(('a (Å)','b (Å)','c (Å)','α (°)','β (°)','γ (°)')):
            row,col=divmod(j,3)
            self.label(metrics,label).grid(row=row,column=col*2,sticky='w',padx=(0,5),pady=7)
            ttk.Entry(metrics,textvariable=self.cell[j],width=7).grid(row=row,column=col*2+1,sticky='ew',padx=(0,9))
        self.label(right,'',muted=True,textvariable=self.feedback,wraplength=440).pack(anchor='w',pady=(14,0))
        footer=tk.Frame(right,bg=PANEL)
        footer.pack(side='bottom',fill='x')
        self.button(footer,'清空',self.new).pack(side='right',padx=(7,0))
        self.button(footer,'保存修改',self.save,primary=True).pack(side='right')
        self.refresh(0 if self.phases else None)
        if self.phases:
            self.edit(0)
        else:
            self.new()

    @staticmethod
    def styles():
        style=ttk.Style()
        style.configure('Crystal.Treeview',rowheight=34,background=PANEL,fieldbackground=PANEL,foreground=INK)
        style.configure('Crystal.Treeview.Heading',background='#e7eff5',foreground=INK,padding=(5,7))
        style.map('Crystal.Treeview',background=[('selected','#d5edf1')],foreground=[('selected',INK)])
        style.configure('Crystal.TButton',background='#e8f1f4',foreground=ACCENT,padding=(10,5))
        style.map('Crystal.TButton',background=[('active','#dbeaed')])
        style.configure('CrystalPrimary.TButton',background=ACCENT,foreground='white',padding=(10,5))
        style.map('CrystalPrimary.TButton',background=[('active','#125963')],foreground=[('active','white')])

    @staticmethod
    def label(parent,text,bold=False,muted=False,**options):
        font=('Microsoft YaHei UI',11,'bold') if bold else ('Microsoft YaHei UI',9)
        return tk.Label(parent,text=text,bg=PANEL,fg=SECONDARY if muted else INK,font=font,anchor='w',**options)

    def header(self,parent,text):
        row=tk.Frame(parent,bg=PANEL)
        row.pack(fill='x')
        tk.Label(row,text=text,fg=INK,bg=PANEL,font=('Microsoft YaHei UI',15,'bold')).pack(side='left')
        return row

    @staticmethod
    def button(parent,text,callback,primary=False):
        return ttk.Button(parent,text=text,command=callback,style='CrystalPrimary.TButton' if primary else 'Crystal.TButton')

    def refresh(self,index=None):
        scroll=self.tree.yview()[0]
        self.tree.delete(*self.tree.get_children())
        query=self.search.get().strip().casefold()
        for j,row in enumerate(self.phases):
            name=row[0]
            group=gemmi.find_spacegroup_by_name(str(row[-1]))
            system=SYSTEMS[group.crystal_system_str()]
            if query and query not in f'{name} {system} {group.number} {group.xhm()}'.casefold():
                continue
            self.tree.insert('','end',iid=str(j),values=('☑' if name in self.selected_names else '☐',name,system,'编辑','删除'),
                             tags=('alternate',) if j%2 else ())
        self.tree.yview_moveto(scroll)
        if index is not None and self.tree.exists(str(index)):
            self.tree.selection_set(str(index))
            self.tree.see(str(index))

    def click(self,event):
        row=self.tree.identify_row(event.y)
        column=self.tree.identify_column(event.x)
        if not row:
            return
        index=int(row)
        if column=='#1':
            name=self.phases[index][0]
            if name in self.selected_names:
                self.selected_names.remove(name)
            else:
                self.selected_names.add(name)
            self.tree.set(row,'use','☑' if name in self.selected_names else '☐')
            return 'break'
        if column=='#4':
            self.tree.selection_set(row)
            self.edit(index)
            self.name_entry.focus_set()
            return 'break'
        if column=='#5':
            self.delete(index)
            return 'break'

    def load_selected(self,_event=None):
        rows=self.tree.selection()
        if rows and self.editing!=int(rows[0]):
            self.edit(int(rows[0]))

    def set_system(self,group=None):
        options=GROUPS[SYSTEM_NAMES[self.system.get()]]
        self.group_box['values']=options
        self.group.set(f'{group.number}  ·  {group.xhm()}' if group else options[0])

    def edit(self,index):
        self.editing=index
        row=self.phases[index]
        self.name.set(row[0])
        group=gemmi.find_spacegroup_by_name(str(row[-1]))
        self.system.set(SYSTEMS[group.crystal_system_str()])
        self.set_system(group)
        for var,value in zip(self.cell,row[1:7]):
            var.set(f'{value:.12g}')
        self.feedback.set(f'点阵 {group.centring_type()} · 空间群 {group.number}')

    def new(self):
        self.editing=None
        self.tree.selection_remove(self.tree.selection())
        self.name.set('')
        self.system.set('立方')
        self.set_system()
        for var in self.cell:
            var.set('')
        self.feedback.set('')
        self.name_entry.focus_set()

    def persist(self,phases,checked):
        try:
            self.on_save(phases,checked)
        except OSError as error:
            messagebox.showerror('晶体库保存失败',str(error),parent=self)
            return False
        self.phases=phases
        self.selected_names=checked
        return True

    def save(self):
        index=len(self.phases) if self.editing is None else self.editing
        try:
            symbol=self.group.get().split('·',1)[-1].strip()
            row=validate_phase((self.name.get(),*(v.get() for v in self.cell),symbol))
            if any(i!=index and p[0]==row[0] for i,p in enumerate(self.phases)):
                raise ValueError('已经有同名物相。')
            group=gemmi.find_spacegroup_by_name(row[-1])
            if SYSTEMS[group.crystal_system_str()]!=self.system.get():
                raise ValueError('空间群与所选晶系不一致。')
            if not gemmi.UnitCell(*row[1:7]).is_compatible_with_spacegroup(group):
                raise ValueError('晶胞参数与所选空间群的对称性不一致。')
        except (ValueError,TypeError) as error:
            messagebox.showerror('请检查晶体参数',str(error),parent=self)
            return
        target=self.phases.copy()
        checked=self.selected_names.copy()
        if index<len(target):
            if target[index][0] in checked:
                checked.remove(target[index][0])
                checked.add(row[0])
            target[index]=row
        else:
            target.append(row)
        if self.persist(target,checked):
            self.edit(index)
            self.refresh(index)
            self.feedback.set(f'已保存 {row[0]} · {group.centring_type()} 点阵')

    def delete(self,index):
        name=self.phases[index][0]
        if not messagebox.askyesno('删除物相',f'从晶体库删除「{name}」？',parent=self):
            return
        target=self.phases[:index]+self.phases[index+1:]
        if self.persist(target,self.selected_names-{name}):
            self.new()
            if target:
                next_index=min(index,len(target)-1)
                self.edit(next_index)
                self.refresh(next_index)
            else:
                self.refresh()

    def upload(self):
        path=filedialog.askopenfilename(parent=self,filetypes=[('晶体参数文件','*.cif *.xlsx')])
        if not path:
            return
        try:
            records=import_phases(path)
        except (OSError,ValueError,RuntimeError) as error:
            messagebox.showerror('导入失败',str(error),parent=self)
            return
        target=self.phases.copy()
        checked=self.selected_names.copy()
        existing={row[0] for row in target}
        for row in records:
            name=row[0]
            n=2
            while name in existing:
                name=f'{row[0]} ({n})'
                n+=1
            existing.add(name)
            target.append((name,*row[1:]))
        if records and self.persist(target,checked):
            self.search.set('')
            self.refresh(len(target)-len(records))
            self.edit(len(target)-len(records))
            self.feedback.set(f'已导入 {len(records)} 个物相。')

    def template(self):
        from openpyxl import Workbook
        path=filedialog.asksaveasfilename(parent=self,initialfile='晶体库模板.xlsx',defaultextension='.xlsx')
        if path:
            try:
                book=Workbook()
                book.active.append(HEADERS)
                book.active.append(PHASES[3])
                book.save(path)
            except OSError as error:
                messagebox.showerror('模板保存失败',str(error),parent=self)

    def finish_checked(self):
        names=[row[0] for row in self.phases if row[0] in self.selected_names]
        if not names:
            messagebox.showwarning('匹配范围','请至少勾选一个物相。',parent=self)
            return
        self.on_scope(names)
        self.destroy()

